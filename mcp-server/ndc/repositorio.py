"""Repositório de consultas da Nata do Campo (NDC) — laticínio do Grupo AMB.

Cobre leite, iogurte e queijo: faturamento (venda e troca), pedidos e ações de
CRM (SDR e vendedor). Fonte: views prontas em dois schemas do mesmo MySQL do
ERP (ver `ndc.conexao`). Como as views já vêm desnormalizadas (nome do cliente,
do produto e do vendedor embutidos), aqui NÃO há join com dimensão nem
resolução de surrogate key: os filtros por nome são LIKE direto na view.

Todas as queries usam placeholders (%s). Os poucos trechos de SQL montados
dinamicamente (nome da view, expressão de GROUP BY) vêm SEMPRE de dicionários
whitelist deste módulo — só a CHAVE é validada contra input; a expressão é
literal fixa.

Pegadinhas do modelo (confirmadas contra os dados em 24/08/2026):

1. A coluna `registo` (DATE) das views de faturamento está CORROMPIDA: as 4814
   linhas de venda e as 475 de troca divergem de ano/mes/dia, com valores de
   '0000-00-00' a '9962-05-06'. A data confiável é a tripla `ano`/`mes`/`dia`.
   Por isso o filtro de período compara o inteiro (ano*10000+mes*100+dia) e a
   data devolvida é reconstruída (`_DATA_FAT`). `registo` NUNCA é devolvida —
   se voltasse, o modelo reportaria datas absurdas como se fossem reais.

2. Venda e troca são universos DISJUNTOS (0 linhas em comum por
   seq_base_fat_aux): venda = operação FAT.TERCEIRO, troca = FAT.REMESSA. Por
   isso `tipo` é 'venda' (default), 'troca' ou 'ambos' — nunca há dupla
   contagem no 'ambos'.

3. `quant` MISTURA UNIDADES: o mesmo cod_produto aparece com unidade LITRO e
   GRAMA (ex.: 25019 IOGURTE MORANGO 250G), e há QUILOGRAMA no queijo. Somar
   `quant` cegamente soma litro com grama. Por isso todo agregado devolve
   `unidades` (as unidades presentes no grupo) e o agrupamento por produto
   inclui a unidade na chave.

4. `GRUPO_NEGOCIO` (BAG) do ERP NÃO se aplica aqui: nestas views `negocio` é
   sempre 'OUTROS' e `segmento` é o do ERP ('INDUSTRIA'/'FERTILIZANTES'), sem
   relação com linha de produto do laticínio. Nenhuma consulta deste módulo lê
   essa env.

5. `gold_pedidos_ndc` é grão de ITEM de pedido, não de pedido: 2611 linhas para
   1358 seq_pedido distintos. Os resumos devolvem `linhas` e
   `pedidos_distintos` separadamente.

6. `vw_acoes_vendedor` é pequena e recente (36 linhas desde 29/07/2026) — o CRM
   do NDC está no começo. `vw_acoes_sdr` tem 696 linhas desde 26/06/2026.

7. `vw_repasse_sdr_vendedor` (28 linhas) é o funil de handoff, grão de LEAD
   repassado — não de ação e não de pedido. Seu `total_pedidos`/`qtd_pedidos`
   vêm do CRM da NDC, NÃO das views de faturamento do dw_amb: são universos
   diferentes (o CRM só conhece pedidos digitados nele) e não devem ser
   somados nem confrontados 1:1 com `resumo_faturamento`.
"""

import logging
from datetime import date
from typing import Any, Optional

from .conexao import SCHEMA_CRM, SCHEMA_DW, obter_cursor

logger = logging.getLogger("ndc.repositorio")

# Limite padrão de linhas devolvidas (mesmo do repositório ERP).
LIMITE_PADRAO = 200

# --- Faturamento -------------------------------------------------------------

# Whitelist de views de faturamento. A chave é o que o chamador informa; o
# valor é o nome literal da view — nome de tabela não pode ser parametrizado.
_VIEWS_FATURAMENTO: dict[str, str] = {
    "venda": f"{SCHEMA_DW}.gold_faturamento_ndc_venda",
    "troca": f"{SCHEMA_DW}.gold_faturamento_ndc_troca",
}

# Data reconstruída a partir de ano/mes/dia (ver pegadinha 1 no docstring).
_DATA_FAT = "DATE(CONCAT(f.ano,'-',LPAD(f.mes,2,'0'),'-',LPAD(f.dia,2,'0')))"
# Mesma data como inteiro AAAAMMDD, para comparação de período sem CAST.
_YMD_FAT = "(f.ano*10000 + f.mes*100 + f.dia)"

# Colunas cruas que o SELECT interno expõe (usadas tanto no detalhe quanto como
# base do agregado). Deliberadamente sem `registo`.
_COLUNAS_FATURAMENTO = """
        f.ano, f.mes, f.dia, f.semana,
        f.num_nota, f.des_serie, f.operacao,
        f.cod_cliente, f.cliente,
        f.cod_produto, f.des_geral, f.artigo, f.unidade,
        f.cod_agente, f.agente,
        f.cod_empresa, f.cod_filial, f.filial,
        f.municipio, f.uf,
        f.quant, f.valor_total, f.tot_liq_usd, f.taxa_dolar,
        f.tipo_frete, f.transportador, f.seq_pedido
"""


def _ymd(d: date) -> int:
    """Converte uma data em inteiro AAAAMMDD (formato do filtro de período)."""
    return d.year * 10000 + d.month * 100 + d.day


def _like(termo: str) -> str:
    """Envolve o termo em % para busca parcial (collation é case-insensitive)."""
    return f"%{termo}%"


def _tipos_faturamento(tipo: str) -> list[str]:
    """Valida `tipo` e devolve as chaves de view correspondentes."""
    if tipo == "ambos":
        return ["venda", "troca"]
    if tipo not in _VIEWS_FATURAMENTO:
        raise ValueError(
            f"tipo inválido: {tipo!r}. Opções: 'venda', 'troca', 'ambos'."
        )
    return [tipo]


def _where_faturamento(
    data_inicio: date,
    data_fim: date,
    cliente: Optional[str],
    produto: Optional[str],
    agente: Optional[str],
    uf: Optional[str],
    municipio: Optional[str],
    filial: Optional[str],
) -> tuple[list[str], list[Any]]:
    """Monta as cláusulas WHERE comuns às duas views de faturamento.

    As colunas são idênticas em venda e troca, então o mesmo WHERE serve para
    as duas — no modo 'ambos' os parâmetros são repetidos por ramo do UNION.
    """
    clausulas = [f"{_YMD_FAT} >= %s", f"{_YMD_FAT} <= %s"]
    params: list[Any] = [_ymd(data_inicio), _ymd(data_fim)]

    if cliente:
        clausulas.append("f.cliente LIKE %s")
        params.append(_like(cliente))
    if produto:
        clausulas.append(
            "(f.des_geral LIKE %s OR f.artigo LIKE %s OR f.cod_produto = %s)"
        )
        params.extend([_like(produto), _like(produto), produto])
    if agente:
        clausulas.append("f.agente LIKE %s")
        params.append(_like(agente))
    if uf:
        clausulas.append("f.uf = %s")
        params.append(uf)
    if municipio:
        clausulas.append("f.municipio LIKE %s")
        params.append(_like(municipio))
    if filial:
        clausulas.append("(f.filial LIKE %s OR f.des_filial LIKE %s)")
        params.extend([_like(filial), _like(filial)])

    return clausulas, params


def faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    tipo: str = "venda",
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    agente: Optional[str] = None,
    uf: Optional[str] = None,
    municipio: Optional[str] = None,
    filial: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Faturamento NDC nota a nota, no período (linha = item de nota fiscal).

    `tipo`: 'venda' (FAT.TERCEIRO), 'troca' (FAT.REMESSA) ou 'ambos' (UNION —
    os dois conjuntos são disjuntos). Filtros por nome são LIKE parcial.
    A coluna `data` é reconstruída de ano/mes/dia (`registo` é inválida na
    origem — ver docstring do módulo).
    """
    tipos = _tipos_faturamento(tipo)
    clausulas, params_where = _where_faturamento(
        data_inicio, data_fim, cliente, produto, agente, uf, municipio, filial
    )
    where_sql = " AND ".join(clausulas)

    ramos: list[str] = []
    params: list[Any] = []
    for chave in tipos:
        ramos.append(
            f"""
        SELECT '{chave}' AS tipo, {_DATA_FAT} AS data, {_COLUNAS_FATURAMENTO}
        FROM {_VIEWS_FATURAMENTO[chave]} f
        WHERE {where_sql}"""
        )
        params.extend(params_where)

    params.extend([limite, offset])
    # num_nota é varchar: ordenar como texto colocaria '999' acima de '3103'.
    sql = f"""{' UNION ALL '.join(ramos)}
        ORDER BY data DESC, CAST(num_nota AS UNSIGNED) DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de faturamento. Expressões literais
# fixas — só a chave é validada contra input, nunca a expressão.
# Sem DATE_FORMAT de propósito: '%' exigiria escape '%%' em query parametrizada.
_GRUPOS_FATURAMENTO: dict[str, str] = {
    "mes": "CONCAT(f.ano,'-',LPAD(f.mes,2,'0'))",
    "ano": "f.ano",
    "semana": "CONCAT(f.ano,'-S',LPAD(f.semana,2,'0'))",
    "dia": "f.data",
    "produto": "CONCAT(f.des_geral,' [',f.unidade,']')",
    "cliente": "f.cliente",
    "agente": "f.agente",
    "uf": "f.uf",
    "municipio": "f.municipio",
    "filial": "f.filial",
    "operacao": "f.operacao",
    "tipo": "f.tipo",
}

# Agrupamentos de tempo: ordenar cronologicamente, não por valor.
_GRUPOS_TEMPORAIS = {"mes", "ano", "semana", "dia"}


def resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "mes",
    tipo: str = "venda",
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    agente: Optional[str] = None,
    uf: Optional[str] = None,
    municipio: Optional[str] = None,
    filial: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Faturamento NDC agregado no período: R$, volume e nº de notas por grupo.

    `agrupar_por`: uma chave de `_GRUPOS_FATURAMENTO`. `tipo`: venda|troca|ambos.
    Devolve também `unidades` (unidades de medida presentes no grupo) e
    `preco_medio` — ambos só fazem sentido quando `unidades` traz UMA unidade:
    a view mistura LITRO/GRAMA/QUILOGRAMA (ver docstring do módulo).
    """
    if agrupar_por not in _GRUPOS_FATURAMENTO:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_FATURAMENTO)}"
        )
    col_grupo = _GRUPOS_FATURAMENTO[agrupar_por]

    tipos = _tipos_faturamento(tipo)
    clausulas, params_where = _where_faturamento(
        data_inicio, data_fim, cliente, produto, agente, uf, municipio, filial
    )
    where_sql = " AND ".join(clausulas)

    # Subconsulta interna (uma view ou o UNION das duas) aliasada como `f`, para
    # que as expressões de agrupamento acima valham nos dois casos.
    ramos: list[str] = []
    params: list[Any] = []
    for chave in tipos:
        ramos.append(
            f"""
            SELECT '{chave}' AS tipo, {_DATA_FAT} AS data, {_COLUNAS_FATURAMENTO}
            FROM {_VIEWS_FATURAMENTO[chave]} f
            WHERE {where_sql}"""
        )
        params.extend(params_where)

    ordem = "grupo ASC" if agrupar_por in _GRUPOS_TEMPORAIS else "total_faturado DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo}                                    AS grupo,
            COUNT(*)                                       AS qtd_notas,
            ROUND(SUM(f.quant), 2)                         AS quantidade,
            GROUP_CONCAT(DISTINCT f.unidade ORDER BY f.unidade) AS unidades,
            ROUND(SUM(f.valor_total), 2)                   AS total_faturado,
            ROUND(SUM(f.valor_total) / NULLIF(SUM(f.quant), 0), 4) AS preco_medio,
            COUNT(DISTINCT f.cod_cliente)                  AS clientes_distintos
        FROM ({' UNION ALL '.join(ramos)}
        ) f
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# --- Pedidos -----------------------------------------------------------------

_VIEW_PEDIDOS = f"{SCHEMA_DW}.gold_pedidos_ndc"


def _where_pedidos(
    data_inicio: date,
    data_fim: date,
    status: Optional[str],
    apenas_pendentes: bool,
    cliente: Optional[str],
    produto: Optional[str],
    vendedor: Optional[str],
    uf: Optional[str],
    cidade: Optional[str],
) -> tuple[list[str], list[Any]]:
    """Monta as cláusulas WHERE do pedido (período por dat_emissao)."""
    clausulas = ["p.dat_emissao >= %s", "p.dat_emissao <= %s"]
    params: list[Any] = [data_inicio, data_fim]

    if apenas_pendentes:
        clausulas.append("p.des_status = %s")
        params.append("PENDENTE")
    elif status:
        clausulas.append("p.des_status = %s")
        params.append(status)
    if cliente:
        clausulas.append("p.nom_cliente LIKE %s")
        params.append(_like(cliente))
    if produto:
        clausulas.append("(p.des_produto LIKE %s OR p.cod_produto = %s)")
        params.extend([_like(produto), produto])
    if vendedor:
        clausulas.append("p.nom_vendedor LIKE %s")
        params.append(_like(vendedor))
    if uf:
        clausulas.append("p.des_uf = %s")
        params.append(uf)
    if cidade:
        clausulas.append("p.des_cidade LIKE %s")
        params.append(_like(cidade))

    return clausulas, params


def pedidos(
    data_inicio: date,
    data_fim: date,
    status: Optional[str] = None,
    apenas_pendentes: bool = False,
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    vendedor: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Pedidos NDC emitidos no período (linha = ITEM de pedido, não pedido).

    `apenas_pendentes=True` equivale a status 'PENDENTE' (o que ainda não foi
    atendido). Status observados: PENDENTE, ATENDIDO, EM DIGITAÇÃO.
    """
    clausulas, params = _where_pedidos(
        data_inicio, data_fim, status, apenas_pendentes,
        cliente, produto, vendedor, uf, cidade,
    )
    params.extend([limite, offset])

    sql = f"""
        SELECT
            p.seq_pedido, p.pedido_pai,
            p.dat_emissao, p.dat_inclusao, p.dat_prevista_entrega,
            p.des_status, p.des_tipo_nota, p.cod_tipo_pedido,
            p.cod_cliente, p.nom_cliente, p.des_cidade, p.des_uf,
            p.ramo_atividade,
            p.cod_produto, p.des_produto,
            p.cod_vendedor, p.nom_vendedor,
            p.qtd_pedido, p.qtd_faturada, p.vol_pendente,
            p.vlr_unitario, p.vl_total_pedido, p.vl_total_pendente,
            p.vlr_total_margem, p.vlr_total_margem_liquida,
            p.tipo_frete, p.des_obs_pedido
        FROM {_VIEW_PEDIDOS} p
        WHERE {' AND '.join(clausulas)}
        ORDER BY p.dat_emissao DESC, p.seq_pedido DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de pedidos (expressões literais fixas).
_GRUPOS_PEDIDOS: dict[str, str] = {
    "mes": "CONCAT(YEAR(p.dat_emissao),'-',LPAD(MONTH(p.dat_emissao),2,'0'))",
    "ano": "YEAR(p.dat_emissao)",
    "dia": "p.dat_emissao",
    "status": "p.des_status",
    "cliente": "p.nom_cliente",
    "produto": "p.des_produto",
    "vendedor": "p.nom_vendedor",
    "uf": "p.des_uf",
    "cidade": "p.des_cidade",
    "ramo": "p.ramo_atividade",
    "tipo_nota": "p.des_tipo_nota",
}


def resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "mes",
    status: Optional[str] = None,
    apenas_pendentes: bool = False,
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    vendedor: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Pedidos NDC agregados: valor, volume e pendência por grupo.

    Devolve `linhas` (itens) e `pedidos_distintos` separadamente, porque a view
    é de item de pedido. `volume_pendente`/`total_pendente` medem o que foi
    pedido e ainda não faturado.
    """
    if agrupar_por not in _GRUPOS_PEDIDOS:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_PEDIDOS)}"
        )
    col_grupo = _GRUPOS_PEDIDOS[agrupar_por]

    clausulas, params = _where_pedidos(
        data_inicio, data_fim, status, apenas_pendentes,
        cliente, produto, vendedor, uf, cidade,
    )
    ordem = "grupo ASC" if agrupar_por in _GRUPOS_TEMPORAIS else "total_pedido DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo}                             AS grupo,
            COUNT(*)                                AS linhas,
            COUNT(DISTINCT p.seq_pedido)            AS pedidos_distintos,
            COUNT(DISTINCT p.cod_cliente)           AS clientes_distintos,
            ROUND(SUM(p.qtd_pedido), 2)             AS qtd_pedida,
            ROUND(SUM(p.qtd_faturada), 2)           AS qtd_faturada,
            ROUND(SUM(p.vol_pendente), 2)           AS volume_pendente,
            ROUND(SUM(p.vl_total_pedido), 2)        AS total_pedido,
            ROUND(SUM(p.vl_total_pendente), 2)      AS total_pendente
        FROM {_VIEW_PEDIDOS} p
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# --- Ações do CRM (SDR e vendedor) -------------------------------------------

# As duas views compartilham o núcleo de colunas e diferem só no "dono" da
# ação. Whitelist: chave -> (view, coluna de código, coluna de nome, extras).
_VIEWS_ACOES: dict[str, tuple[str, str, str, str]] = {
    "sdr": (
        f"{SCHEMA_CRM}.vw_acoes_sdr",
        "a.cod_sdr",
        "a.nom_sdr",
        "a.atribuicao",
    ),
    "vendedor": (
        f"{SCHEMA_CRM}.vw_acoes_vendedor",
        "a.cod_vendedor",
        "a.nom_vendedor",
        "a.perfil_dono, a.origem_sdr",
    ),
}


def _config_acoes(origem: str) -> tuple[str, str, str, str]:
    """Valida `origem` ('sdr'|'vendedor') e devolve a config da view."""
    if origem not in _VIEWS_ACOES:
        raise ValueError(
            f"origem inválida: {origem!r}. Opções: {sorted(_VIEWS_ACOES)}"
        )
    return _VIEWS_ACOES[origem]


def _where_acoes(
    col_nome: str,
    data_inicio: Optional[date],
    data_fim: Optional[date],
    tipo_acao: Optional[str],
    status: Optional[str],
    alvo_tipo: Optional[str],
    alvo_status: Optional[str],
    alvo: Optional[str],
    responsavel: Optional[str],
    uf: Optional[str],
    cidade: Optional[str],
) -> tuple[list[str], list[Any]]:
    """Monta as cláusulas WHERE das views de ação (período por data_acao)."""
    clausulas: list[str] = []
    params: list[Any] = []

    if data_inicio is not None:
        clausulas.append("a.data_acao >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append("a.data_acao <= %s")
        params.append(data_fim)
    if tipo_acao:
        clausulas.append("a.tipo_acao = %s")
        params.append(tipo_acao)
    if status:
        clausulas.append("a.status = %s")
        params.append(status)
    if alvo_tipo:
        clausulas.append("a.alvo_tipo = %s")
        params.append(alvo_tipo)
    if alvo_status:
        clausulas.append("a.alvo_status = %s")
        params.append(alvo_status)
    if alvo:
        clausulas.append("a.alvo_nome LIKE %s")
        params.append(_like(alvo))
    if responsavel:
        # `col_nome` vem da whitelist _VIEWS_ACOES, nunca de input.
        clausulas.append(f"{col_nome} LIKE %s")
        params.append(_like(responsavel))
    if uf:
        clausulas.append("a.uf = %s")
        params.append(uf)
    if cidade:
        clausulas.append("a.cidade LIKE %s")
        params.append(_like(cidade))

    # WHERE vazio quebraria a query; 1=1 mantém a montagem uniforme.
    return clausulas or ["1 = 1"], params


# Tamanho máximo da observação devolvida. É texto livre digitado no CRM e vai
# inteiro para o contexto do modelo — cortar evita resposta inchada.
_MAX_OBSERVACAO = 500


def acoes(
    origem: str = "sdr",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    alvo_tipo: Optional[str] = None,
    alvo_status: Optional[str] = None,
    alvo: Optional[str] = None,
    responsavel: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Ações do CRM da NDC, uma a uma (prospecção do SDR ou do vendedor).

    `origem`: 'sdr' (vw_acoes_sdr) ou 'vendedor' (vw_acoes_vendedor).
    tipo_acao observados: ligacao, visita, whatsapp, degustacao, triagem, outro.
    status: REALIZADA, PENDENTE, CANCELADA. alvo_tipo: LEAD ou CLIENTE.
    """
    view, col_cod, col_nome, extras = _config_acoes(origem)
    clausulas, params = _where_acoes(
        col_nome, data_inicio, data_fim, tipo_acao, status,
        alvo_tipo, alvo_status, alvo, responsavel, uf, cidade,
    )
    params.extend([limite, offset])

    sql = f"""
        SELECT
            a.acao_id, a.data_acao, a.hora_acao, a.semana_ini,
            a.tipo_acao, a.status,
            a.alvo_tipo, a.alvo_nome, a.alvo_status,
            a.lead_id, a.cliente_id,
            a.cidade, a.uf, a.segmento,
            {col_cod} AS cod_responsavel,
            {col_nome} AS nom_responsavel,
            {extras},
            a.criado_por, a.perfil_criador, a.registrado_em,
            LEFT(a.observacao, {_MAX_OBSERVACAO}) AS observacao
        FROM {view} a
        WHERE {' AND '.join(clausulas)}
        ORDER BY a.data_acao DESC, a.acao_id DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de ações (expressões literais fixas).
# 'responsavel' é resolvido em tempo de execução para a coluna certa da view.
_GRUPOS_ACOES: dict[str, str] = {
    "mes": "CONCAT(a.ano,'-',LPAD(a.mes,2,'0'))",
    "ano": "a.ano",
    "semana": "a.semana_ini",
    "dia": "a.data_acao",
    "tipo_acao": "a.tipo_acao",
    "status": "a.status",
    "alvo_tipo": "a.alvo_tipo",
    "alvo_status": "a.alvo_status",
    "uf": "a.uf",
    "cidade": "a.cidade",
    "segmento": "a.segmento",
    "responsavel": "",  # preenchido com col_nome da view escolhida
}


def resumo_acoes(
    origem: str = "sdr",
    agrupar_por: str = "tipo_acao",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    alvo_tipo: Optional[str] = None,
    alvo_status: Optional[str] = None,
    alvo: Optional[str] = None,
    responsavel: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Ações do CRM da NDC agregadas: total e quebra por status, por grupo.

    Devolve por grupo: total, realizadas, pendentes, canceladas e
    alvos_distintos (leads/clientes tocados) — a métrica de produtividade da
    prospecção.
    """
    view, _col_cod, col_nome, _extras = _config_acoes(origem)
    if agrupar_por not in _GRUPOS_ACOES:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_ACOES)}"
        )
    col_grupo = _GRUPOS_ACOES[agrupar_por] or col_nome

    clausulas, params = _where_acoes(
        col_nome, data_inicio, data_fim, tipo_acao, status,
        alvo_tipo, alvo_status, alvo, responsavel, uf, cidade,
    )
    ordem = "grupo ASC" if agrupar_por in _GRUPOS_TEMPORAIS else "total DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo}                     AS grupo,
            COUNT(*)                                    AS total,
            CAST(SUM(a.status = 'REALIZADA') AS SIGNED)  AS realizadas,
            CAST(SUM(a.status = 'PENDENTE') AS SIGNED)   AS pendentes,
            CAST(SUM(a.status = 'CANCELADA') AS SIGNED)  AS canceladas,
            COUNT(DISTINCT a.alvo_nome)     AS alvos_distintos,
            MIN(a.data_acao)                AS primeira_acao,
            MAX(a.data_acao)                AS ultima_acao
        FROM {view} a
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()

# --- Repasse de leads (SDR -> vendedor) --------------------------------------

# Funil de handoff: lead prospectado pelo SDR, repassado a um vendedor e o que
# aconteceu depois (etapa no kanban e pedidos gerados). Uma linha por lead
# repassado — é a view que liga prospecção a receita.
_VIEW_REPASSES = f"{SCHEMA_CRM}.vw_repasse_sdr_vendedor"


def _where_repasses(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    sdr: Optional[str],
    vendedor: Optional[str],
    etapa: Optional[str],
    segmento: Optional[str],
    potencial: Optional[str],
    origem: Optional[str],
    uf: Optional[str],
    cidade: Optional[str],
    convertidos: Optional[bool],
) -> tuple[list[str], list[Any]]:
    """Monta as cláusulas WHERE do repasse (período por data_repasse)."""
    clausulas: list[str] = []
    params: list[Any] = []

    if data_inicio is not None:
        clausulas.append("r.data_repasse >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append("r.data_repasse <= %s")
        params.append(data_fim)
    if sdr:
        clausulas.append("r.nom_sdr LIKE %s")
        params.append(_like(sdr))
    if vendedor:
        clausulas.append("r.nom_vendedor LIKE %s")
        params.append(_like(vendedor))
    if etapa:
        clausulas.append("r.etapa_kanban = %s")
        params.append(etapa)
    if segmento:
        clausulas.append("r.segmento LIKE %s")
        params.append(_like(segmento))
    if potencial:
        clausulas.append("r.potencial = %s")
        params.append(potencial)
    if origem:
        clausulas.append("r.origem LIKE %s")
        params.append(_like(origem))
    if uf:
        clausulas.append("r.uf = %s")
        params.append(uf)
    if cidade:
        clausulas.append("r.cidade LIKE %s")
        params.append(_like(cidade))
    if convertidos is True:
        clausulas.append("r.qtd_pedidos > 0")
    elif convertidos is False:
        clausulas.append("(r.qtd_pedidos = 0 OR r.qtd_pedidos IS NULL)")

    return clausulas or ["1 = 1"], params


def repasses(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sdr: Optional[str] = None,
    vendedor: Optional[str] = None,
    etapa: Optional[str] = None,
    segmento: Optional[str] = None,
    potencial: Optional[str] = None,
    origem: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    convertidos: Optional[bool] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Leads repassados pelo SDR ao vendedor, lead a lead, com o desfecho.

    Cada linha é um lead qualificado que virou cliente do vendedor: traz
    `dias_ate_repasse` (velocidade do SDR), `acoes_no_lead` (esforço antes do
    repasse), `etapa_kanban` (onde parou) e `qtd_pedidos`/`total_pedidos`
    (se converteu em receita). `convertidos=True` traz só quem já comprou;
    `False`, só quem foi repassado e ainda não comprou (fila de follow-up).
    Etapas observadas: prospeccao, em_contato, proposta.
    """
    clausulas, params = _where_repasses(
        data_inicio, data_fim, sdr, vendedor, etapa, segmento,
        potencial, origem, uf, cidade, convertidos,
    )
    params.extend([limite, offset])

    sql = f"""
        SELECT
            r.lead_id, r.lead_empresa, r.lead_criado_em,
            r.cidade, r.uf, r.segmento, r.origem, r.potencial,
            r.cod_sdr, r.nom_sdr,
            r.data_repasse, r.semana_ini, r.dias_ate_repasse, r.acoes_no_lead,
            r.cod_vendedor, r.nom_vendedor,
            r.cliente_id, r.cliente_nome, r.cliente_status, r.tipo_cliente,
            r.etapa_kanban,
            r.qtd_pedidos, r.total_pedidos, r.primeiro_pedido_em
        FROM {_VIEW_REPASSES} r
        WHERE {' AND '.join(clausulas)}
        ORDER BY r.data_repasse DESC, r.lead_id DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de repasses (expressões literais fixas).
_GRUPOS_REPASSES: dict[str, str] = {
    "vendedor": "r.nom_vendedor",
    "sdr": "r.nom_sdr",
    "mes": "CONCAT(r.ano,'-',LPAD(r.mes,2,'0'))",
    "ano": "r.ano",
    "semana": "r.semana_ini",
    "dia": "r.data_repasse",
    "etapa": "r.etapa_kanban",
    "segmento": "r.segmento",
    "potencial": "r.potencial",
    "origem": "r.origem",
    "uf": "r.uf",
    "cidade": "r.cidade",
    "cliente_status": "r.cliente_status",
}


def resumo_repasses(
    agrupar_por: str = "vendedor",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sdr: Optional[str] = None,
    vendedor: Optional[str] = None,
    etapa: Optional[str] = None,
    segmento: Optional[str] = None,
    potencial: Optional[str] = None,
    origem: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    convertidos: Optional[bool] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Repasses SDR -> vendedor agregados: conversão e receita por grupo.

    Devolve por grupo: repasses, convertidos (leads com pedido), sem_pedido,
    taxa_conversao (%), dias_medio_ate_repasse, acoes_medias_no_lead, pedidos e
    receita. É o funil de prospecção da NDC ponta a ponta.
    """
    if agrupar_por not in _GRUPOS_REPASSES:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_REPASSES)}"
        )
    col_grupo = _GRUPOS_REPASSES[agrupar_por]

    clausulas, params = _where_repasses(
        data_inicio, data_fim, sdr, vendedor, etapa, segmento,
        potencial, origem, uf, cidade, convertidos,
    )
    ordem = "grupo ASC" if agrupar_por in _GRUPOS_TEMPORAIS else "repasses DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo}                                     AS grupo,
            COUNT(*)                                        AS repasses,
            CAST(SUM(r.qtd_pedidos > 0) AS SIGNED)          AS convertidos,
            CAST(SUM(COALESCE(r.qtd_pedidos, 0) = 0) AS SIGNED) AS sem_pedido,
            ROUND(100.0 * SUM(r.qtd_pedidos > 0) / COUNT(*), 1) AS taxa_conversao,
            ROUND(AVG(r.dias_ate_repasse), 1)               AS dias_medio_ate_repasse,
            ROUND(AVG(r.acoes_no_lead), 1)                  AS acoes_medias_no_lead,
            CAST(SUM(COALESCE(r.qtd_pedidos, 0)) AS SIGNED) AS pedidos,
            ROUND(SUM(COALESCE(r.total_pedidos, 0)), 2)     AS receita,
            MIN(r.data_repasse)                             AS primeiro_repasse,
            MAX(r.data_repasse)                             AS ultimo_repasse
        FROM {_VIEW_REPASSES} r
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()
