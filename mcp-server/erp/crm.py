"""CRM comercial do BAG: funil (kanban), painel de cobranças e planos de ação.

Pedido de 16/12/2026: a equipe atualizou o CRM do BAG e os dados novos
precisavam chegar ao conector. As AÇÕES já chegavam (vw_crm_acoes, em
repositorio.py, agora com o `motivo`); o que segue não tem view gold e é lido
nas TABELAS do app de CRM, no mesmo schema (o `ambi_ro` tem SELECT nelas).
Colunas sempre explícitas: a `usuarios` tem `password_hash` — nunca
`SELECT *` nem coluna dela além do nome.

Fontes e pegadinhas (confirmadas contra os dados em 16/12/2026):

Funil (kanban) — dois quadros, com tabelas e colunas diferentes:
  crm_kanban         quadro do VENDEDOR: um card por cliente × vendedor
                     (cod_vendedor == dim_vendedores.sk_vendedor em 100%; 3
                     clientes têm 2 cards, de vendedores diferentes); ~37 cards
                     de prospect (prospect_id, sem cod_cliente).
  crm_kanban_sdr     quadro do SDR (pré-vendas): dono = sdr_user_id ->
                     usuarios.nome_completo; ~84% são prospects. Não tem
                     vendedor nem status do cliente.
  crm_kanban_etapas  rótulo e posição de cada etapa, por quadro. O ID NÃO é o
                     rótulo: no SDR 'descartado' = "Amostras", 'entregue' =
                     "Cotação Solicitada", 'em_dialogo' = "Prioridades"; no
                     vendedor 'recuperado' = "Negócio Fechado". Sai o rótulo
                     (e o id); o filtro aceita os dois.
  crm_kanban_movimentos  mudanças de etapa (desde 06/08/2026). Destino nulo =
                     o card saiu do quadro. O último movimento de cada card
                     bate com a etapa atual em 100% dos cards, então "na etapa
                     desde" = último movimento ou, sem movimento, a criação do
                     card (antes de 06/08 não há histórico: é um teto). ~44
                     movimentos são de cards que já não existem.
  Fora de propósito: `dias_desde_ultimo` do card (não bate com os dias desde
  o último pedido da agenda_comercial: 27 x 6, 31 x 15...) e
  `score_prioridade` (escalas misturadas, de 0,03 a 234).

Painel de cobranças (desde 15/12/2026) — FOTO diária gerada pelo app:
  crm_painel_cobrancas  data × chave: uma pendência atribuída a uma `pessoa`.
                     A chave aponta para a origem (casam 100%): acao:<acao_id>,
                     ativo:/semdono:<sk_cliente>, cot:<sk_cotacao>,
                     prosp:<id do prospect em crm_clientes_sdr>. `valor` = R$
                     em jogo: o total da cotação nas cot_*, um valor do
                     cliente calculado pelo app nas demais (≈ faturamento 24
                     meses), 0 nos prospects. 'Gestor' = clientes sem dono.
                     O nome da pessoa vem em caixas diferentes conforme a
                     origem (a collation ignora caixa no agrupamento).
  crm_painel_placar  data × chave: os KPIs do dia. Conferidos contra as
                     cobranças: ver _PLACAR (o smoke test guarda as somas).
  crm_painel_decisoes / crm_painel_destino: vazias em 16/12/2026, não expostas.

Planos de ação (desde 28/10/2026): crm_planos_acao (plano do gestor para um
  vendedor, num período, com objetivo) + crm_planos_acao_itens (cliente, tipo
  de ação, prioridade, meta; `acao_id` liga à ação criada no CRM). Planos
  EXCLUIDO ficam fora por padrão.

GRUPO_NEGOCIO não se aplica (o CRM é do BAG, sem coluna de negócio).
"""

import logging
from datetime import date, timedelta
from typing import Any, Optional, Sequence, Union

from .agrupamento import normalizar_niveis, renomear_niveis, sql_niveis
from .conexao import obter_cursor
from .repositorio import LIMITE_PADRAO, _like

logger = logging.getLogger("erp.crm")

# Texto livre do CRM: corta para não inchar a resposta.
_MAX_TEXTO = 300

# --- Funil (kanban) -----------------------------------------------------------

# Quadro (vocabulário da tool) -> `board` nas tabelas do CRM.
_QUADROS: dict[str, str] = {"vendedor": "crm", "sdr": "sdr"}

# Cada quadro com as MESMAS colunas (literais fixos, escolhidos pela chave).
_BASE_QUADRO: dict[str, str] = {
    "vendedor": """
        SELECT k.id, k.cod_cliente, k.prospect_id, k.nom_cliente, k.etapa,
               k.observacao, k.status_cliente, k.segmento, k.cidade, k.uf,
               k.criado_em,
               CAST(k.cod_vendedor AS SIGNED) AS sk_vendedor,
               v.nome_vendedor                AS responsavel
        FROM crm_kanban k
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = CAST(k.cod_vendedor AS SIGNED)
    """,
    "sdr": """
        SELECT s.id, s.cod_cliente, s.prospect_id, s.nom_cliente, s.etapa,
               s.observacao, NULL AS status_cliente, s.segmento, s.cidade,
               s.uf, s.criado_em,
               NULL                           AS sk_vendedor,
               u.nome_completo                AS responsavel
        FROM crm_kanban_sdr s
        LEFT JOIN usuarios u ON u.id = s.sdr_user_id
    """,
}

# Desde quando o card está na etapa atual (ver a nota do módulo).
_DESDE = "COALESCE(m.ultima_mov, k.criado_em)"
_DIAS_NA_ETAPA = f"DATEDIFF(CURDATE(), {_DESDE})"

_GRUPOS_FUNIL: dict[str, str] = {
    "etapa": "COALESCE(e.label, k.etapa)",
    "responsavel": "k.responsavel",
    "status_cliente": "k.status_cliente",
    "segmento": "k.segmento",
    "uf": "k.uf",
    "origem": "IF(k.cod_cliente IS NULL, 'PROSPECT', 'ERP')",
}

# A etapa sai na ordem do quadro, não pelo volume.
_ORDEM_FUNIL: dict[str, str] = {"etapa": "MIN(COALESCE(e.posicao, 99))"}

_AGREGADOS_FUNIL = f"""
    COUNT(*)                                                   AS cards,
    CAST(SUM(k.cod_cliente IS NOT NULL) AS SIGNED)             AS clientes_erp,
    CAST(SUM(k.cod_cliente IS NULL) AS SIGNED)                 AS prospects,
    CAST(SUM({_DIAS_NA_ETAPA} > 30) AS SIGNED)                 AS parados_30d,
    ROUND(AVG({_DIAS_NA_ETAPA}), 0)                            AS dias_na_etapa_medio,
    CAST(COALESCE(SUM(m.ultima_mov >= CURDATE() - INTERVAL 30 DAY), 0)
         AS SIGNED)                                            AS movidos_30d,
    MAX(m.ultima_mov)                                          AS ultima_movimentacao
"""


def _quadro(quadro: str) -> str:
    """Valida o quadro ('vendedor'|'sdr') e devolve o `board` das tabelas."""
    if quadro not in _QUADROS:
        raise ValueError(f"quadro inválido: {quadro!r}. Opções: {sorted(_QUADROS)}")
    return _QUADROS[quadro]


def _origem_funil(
    quadro: str,
    responsavel: Optional[str],
    sk_vendedor: Optional[int],
    etapa: Optional[str],
    cliente: Optional[str],
    sk_cliente: Optional[int],
    origem: Optional[str],
    status_cliente: Optional[str],
    segmento: Optional[str],
    uf: Optional[str],
    parado_ha_dias: Optional[int],
) -> tuple[str, list[Any]]:
    """FROM ... WHERE ... dos cards de um quadro, com etapa e último movimento."""
    board = _quadro(quadro)
    if quadro == "sdr" and (sk_vendedor is not None or status_cliente):
        raise ValueError(
            "o quadro do SDR não tem vendedor nem status do cliente; "
            "filtre o SDR por `responsavel`."
        )
    params: list[Any] = [board, board]
    clausulas: list[str] = []
    if responsavel:
        clausulas.append("k.responsavel LIKE %s")
        params.append(_like(responsavel))
    if sk_vendedor is not None:
        clausulas.append("k.sk_vendedor = %s")
        params.append(int(sk_vendedor))
    if etapa:
        # id ('cotacao_aberta') ou rótulo ('Cotação Aberta'); a collation
        # ignora acento e caixa no rótulo.
        clausulas.append("(k.etapa = %s OR e.label = %s)")
        params.extend([etapa, etapa])
    if cliente:
        clausulas.append("k.nom_cliente LIKE %s")
        params.append(_like(cliente))
    if sk_cliente is not None:
        clausulas.append("k.cod_cliente = %s")
        params.append(int(sk_cliente))
    if origem:
        if origem not in ("erp", "prospect"):
            raise ValueError("origem inválida: use 'erp' ou 'prospect'.")
        clausulas.append(
            "k.cod_cliente IS NOT NULL" if origem == "erp" else "k.cod_cliente IS NULL"
        )
    if status_cliente:
        clausulas.append("k.status_cliente = %s")
        params.append(status_cliente)
    if segmento:
        # Grafias inconsistentes ('industria', 'Fertillizantes') -> LIKE.
        clausulas.append("k.segmento LIKE %s")
        params.append(_like(segmento))
    if uf:
        clausulas.append("k.uf = %s")
        params.append(uf)
    if parado_ha_dias is not None:
        clausulas.append(f"{_DIAS_NA_ETAPA} >= %s")
        params.append(int(parado_ha_dias))

    where = " AND ".join(clausulas) or "1 = 1"
    origem_sql = f"""
        FROM ({_BASE_QUADRO[quadro]}) k
        LEFT JOIN crm_kanban_etapas e ON e.board = %s AND e.id = k.etapa
        LEFT JOIN (
            SELECT card_id, MAX(criado_em) AS ultima_mov, COUNT(*) AS movimentos
            FROM crm_kanban_movimentos
            WHERE board = %s
            GROUP BY card_id
        ) m ON m.card_id = k.id
        WHERE {where}
    """
    return origem_sql, params


def crm_funil_resumo(
    quadro: str = "vendedor",
    agrupar_por: Union[str, Sequence[str]] = "etapa",
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    etapa: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    origem: Optional[str] = None,
    status_cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    parado_ha_dias: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> tuple[list[dict], int, dict]:
    """Cards do funil agregados em 1 a 3 níveis (etapa na ordem do quadro).

    Devolve (linhas, combinações no filtro, totais do filtro inteiro).
    """
    niveis = normalizar_niveis(agrupar_por, _GRUPOS_FUNIL)
    origem_sql, params = _origem_funil(
        quadro, responsavel, sk_vendedor, etapa, cliente, sk_cliente, origem,
        status_cliente, segmento, uf, parado_ha_dias,
    )
    sql = sql_niveis(
        niveis, _GRUPOS_FUNIL, _AGREGADOS_FUNIL, origem_sql,
        metrica="cards", temporais=set(), ordem_fixa=_ORDEM_FUNIL,
    )
    with obter_cursor() as cursor:
        cursor.execute(sql, [*params, limite])
        linhas = cursor.fetchall()
        cursor.execute(f"SELECT {_AGREGADOS_FUNIL} {origem_sql}", params)
        totais = cursor.fetchone() or {}
    linhas, grupos = renomear_niveis(linhas, niveis)
    return linhas, grupos, totais


def crm_funil_cards(
    quadro: str = "vendedor",
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    etapa: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    origem: Optional[str] = None,
    status_cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    parado_ha_dias: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """Cards do funil um a um, na ordem do quadro (mais parados primeiro).

    Devolve (cards, cards no filtro).
    """
    origem_sql, params = _origem_funil(
        quadro, responsavel, sk_vendedor, etapa, cliente, sk_cliente, origem,
        status_cliente, segmento, uf, parado_ha_dias,
    )
    sql = f"""
        SELECT
            k.id                              AS card_id,
            COALESCE(e.label, k.etapa)        AS etapa,
            k.etapa                           AS etapa_id,
            k.responsavel,
            k.sk_vendedor,
            k.cod_cliente                     AS sk_cliente,
            k.prospect_id,
            k.nom_cliente,
            k.status_cliente,
            k.segmento,
            k.cidade,
            k.uf,
            {_DESDE}                          AS na_etapa_desde,
            {_DIAS_NA_ETAPA}                  AS dias_na_etapa,
            COALESCE(m.movimentos, 0)         AS movimentos,
            k.criado_em,
            LEFT(k.observacao, {_MAX_TEXTO})  AS observacao,
            COUNT(*) OVER ()                  AS no_filtro
        {origem_sql}
        ORDER BY COALESCE(e.posicao, 99), dias_na_etapa DESC, k.id
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [*params, limite, max(0, int(offset))])
        linhas = cursor.fetchall()
    total = int(linhas[0]["no_filtro"]) if linhas else 0
    for linha in linhas:
        linha.pop("no_filtro", None)
    return linhas, total


def crm_funil_movimentos(
    quadro: Optional[str] = None,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    de_etapa: Optional[str] = None,
    para_etapa: Optional[str] = None,
    movido_por: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> tuple[list[dict], int, list[dict]]:
    """Mudanças de etapa no funil (histórico desde 06/08/2026).

    Devolve (movimentos, movimentos no filtro, transições de -> para no
    filtro inteiro). Destino nulo vira '(saiu do quadro)'.
    """
    clausulas: list[str] = []
    params: list[Any] = []
    if quadro is not None:
        clausulas.append("m.board = %s")
        params.append(_quadro(quadro))
    if data_inicio is not None:
        clausulas.append("m.criado_em >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        # criado_em tem hora: o fim é exclusivo no dia seguinte.
        clausulas.append("m.criado_em < %s")
        params.append(data_fim + timedelta(days=1))
    if de_etapa:
        clausulas.append("(m.etapa_origem = %s OR eo.label = %s)")
        params.extend([de_etapa, de_etapa])
    if para_etapa:
        clausulas.append("(m.etapa_destino = %s OR ed.label = %s)")
        params.extend([para_etapa, para_etapa])
    if movido_por:
        clausulas.append("m.usuario_nome LIKE %s")
        params.append(_like(movido_por))
    if cliente:
        clausulas.append("m.nom_cliente LIKE %s")
        params.append(_like(cliente))
    if sk_cliente is not None:
        clausulas.append("m.cod_cliente = %s")
        params.append(int(sk_cliente))
    where = " AND ".join(clausulas) or "1 = 1"

    origem_sql = f"""
        FROM crm_kanban_movimentos m
        LEFT JOIN crm_kanban_etapas eo ON eo.board = m.board AND eo.id = m.etapa_origem
        LEFT JOIN crm_kanban_etapas ed ON ed.board = m.board AND ed.id = m.etapa_destino
        WHERE {where}
    """
    quadro_sql = "IF(m.board = 'crm', 'vendedor', 'sdr')"
    de_sql = "COALESCE(eo.label, m.etapa_origem)"
    para_sql = "COALESCE(ed.label, m.etapa_destino, '(saiu do quadro)')"
    sql = f"""
        SELECT
            m.criado_em                       AS data,
            {quadro_sql}                      AS quadro,
            m.card_id,
            m.cod_cliente                     AS sk_cliente,
            m.prospect_id,
            m.nom_cliente,
            {de_sql}                          AS de_etapa,
            {para_sql}                        AS para_etapa,
            m.usuario_nome                    AS movido_por,
            COUNT(*) OVER ()                  AS no_filtro
        {origem_sql}
        ORDER BY m.criado_em DESC, m.id DESC
        LIMIT %s OFFSET %s
    """
    sql_transicoes = f"""
        SELECT {quadro_sql} AS quadro, {de_sql} AS de_etapa, {para_sql} AS para_etapa,
               COUNT(*) AS movimentos, MAX(m.criado_em) AS ultimo
        {origem_sql}
        GROUP BY quadro, de_etapa, para_etapa
        ORDER BY movimentos DESC, quadro, de_etapa
        LIMIT 100
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [*params, limite, max(0, int(offset))])
        linhas = cursor.fetchall()
        cursor.execute(sql_transicoes, params)
        transicoes = cursor.fetchall()
    total = int(linhas[0]["no_filtro"]) if linhas else 0
    for linha in linhas:
        linha.pop("no_filtro", None)
    return linhas, total, transicoes


# --- Painel de cobranças ------------------------------------------------------

# Tipos de cobrança (valores de crm_painel_cobrancas.tipo em 16/12/2026). Os
# prazos que definem cada um estão no app de CRM, não na base.
TIPOS_COBRANCA: dict[str, str] = {
    "acao_vencida": "ação PENDENTE com data já passada (a pessoa é quem deve fazê-la)",
    "ativo_sem_ativ": "cliente ativo da carteira sem atividade no CRM",
    "cot_abandonada": "cotação em aberto abandonada",
    "cot_sem_followup": "cotação em aberto sem follow-up",
    "prospect_parado": "prospect parado (sem avanço)",
    "prospect_visitado": "prospect já visitado, pendente de seguimento",
    "sem_dono": "cliente sem vendedor responsável (cobrado do 'Gestor')",
}

# KPIs do placar. Os com descrição foram conferidos contra as cobranças do
# mesmo dia (o smoke test guarda as somas); os outros não têm definição
# confirmada e saem marcados.
_PLACAR: dict[str, str] = {
    "cob_abertas": "cobranças abertas no dia (= itens do painel)",
    "cot_aband_n": "cotações abandonadas (quantidade)",
    "cot_aband_rs": "cotações abandonadas (R$)",
    "cot_sem_fu_n": "cotações sem follow-up (quantidade)",
    "cot_sem_fu_rs": "cotações sem follow-up (R$)",
    "sem_dono_n": "clientes sem dono (quantidade)",
    "sem_dono_rs": "clientes sem dono (R$)",
    "rs_risco": "R$ em risco = cotações abandonadas + sem follow-up + ativos sem atividade",
}
SEM_DEFINICAO = "significado não confirmado com a equipe do CRM — não interpretar"

# O nome vem em caixas diferentes conforme a origem: sai sempre em maiúsculas.
_GRUPOS_PAINEL: dict[str, str] = {"tipo": "p.tipo", "pessoa": "UPPER(p.pessoa)"}
_AGREGADOS_PAINEL = "COUNT(*) AS itens, ROUND(SUM(p.valor), 2) AS valor"


def _data_painel(data: Optional[date]) -> Optional[date]:
    """Última foto do painel até `data` (ou a mais recente)."""
    with obter_cursor() as cursor:
        cursor.execute(
            "SELECT MAX(data) AS data FROM crm_painel_cobrancas"
            + (" WHERE data <= %s" if data is not None else ""),
            [data] if data is not None else [],
        )
        linha = cursor.fetchone() or {}
    return linha.get("data")


def crm_painel(
    data: Optional[date] = None,
    agrupar_por: Union[str, Sequence[str]] = "tipo",
    tipo: Optional[str] = None,
    pessoa: Optional[str] = None,
    listar: bool = False,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> dict:
    """Painel de cobranças do CRM numa data (padrão: a foto mais recente).

    Devolve dict com `data`, `datas` (fotos existentes), `placar`, o resumo
    em níveis (`linhas`, `grupos`) e, com `listar`, os itens enriquecidos com
    o alvo (cliente/prospect/cotação) e `itens_no_filtro`.
    """
    niveis = normalizar_niveis(agrupar_por, _GRUPOS_PAINEL)
    if tipo is not None and tipo not in TIPOS_COBRANCA:
        raise ValueError(f"tipo inválido: {tipo!r}. Opções: {sorted(TIPOS_COBRANCA)}")
    data_efetiva = _data_painel(data)
    saida: dict[str, Any] = {"data": data_efetiva}
    if data_efetiva is None:
        saida.update(datas=None, placar=[], linhas=[], grupos=0, itens=[], itens_no_filtro=0)
        return saida

    clausulas = ["p.data = %s"]
    params: list[Any] = [data_efetiva]
    if tipo:
        clausulas.append("p.tipo = %s")
        params.append(tipo)
    if pessoa:
        clausulas.append("p.pessoa LIKE %s")
        params.append(_like(pessoa))
    origem_sql = f"FROM crm_painel_cobrancas p WHERE {' AND '.join(clausulas)}"
    sql_resumo = sql_niveis(
        niveis, _GRUPOS_PAINEL, _AGREGADOS_PAINEL, origem_sql,
        metrica="itens", temporais=set(),
    )

    with obter_cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(DISTINCT data) AS fotos, MIN(data) AS primeira, "
            "MAX(data) AS ultima FROM crm_painel_cobrancas"
        )
        saida["datas"] = cursor.fetchone()
        cursor.execute(
            "SELECT chave, valor FROM crm_painel_placar WHERE data = %s ORDER BY chave",
            [data_efetiva],
        )
        saida["placar"] = [
            {**linha, "descricao": _PLACAR.get(linha["chave"], SEM_DEFINICAO)}
            for linha in cursor.fetchall()
        ]
        cursor.execute(sql_resumo, [*params, limite])
        linhas = cursor.fetchall()

        itens: list[dict] = []
        if listar:
            cursor.execute(
                f"""
                SELECT
                    p.tipo,
                    UPPER(p.pessoa)                              AS pessoa,
                    CASE p.pref
                        WHEN 'acao'  THEN a.nom_cliente
                        WHEN 'cot'   THEN ct.cliente
                        WHEN 'prosp' THEN s.nom_cliente
                        ELSE c.nome_cliente
                    END                                          AS alvo,
                    CASE p.pref
                        WHEN 'acao'  THEN a.cod_cliente
                        WHEN 'cot'   THEN ct.sk_cliente
                        WHEN 'prosp' THEN s.cod_cliente_erp
                        ELSE p.ref
                    END                                          AS sk_cliente,
                    IF(p.pref = 'prosp', p.ref, NULL)            AS prospect_id,
                    IF(p.pref = 'acao', p.ref, NULL)             AS acao_id,
                    IF(p.pref = 'cot', p.ref, NULL)              AS sk_cotacao,
                    a.tipo_acao,
                    CASE p.pref
                        WHEN 'acao' THEN a.data_acao
                        WHEN 'cot'  THEN ct.data_cotacao
                    END                                          AS data_referencia,
                    p.valor,
                    COUNT(*) OVER ()                             AS no_filtro
                FROM (
                    SELECT p.*,
                           SUBSTRING_INDEX(p.chave, ':', 1)                       AS pref,
                           CAST(SUBSTRING_INDEX(p.chave, ':', -1) AS UNSIGNED)    AS ref
                    {origem_sql}
                ) p
                LEFT JOIN crm_acoes a       ON p.pref = 'acao' AND a.id = p.ref
                LEFT JOIN dim_clientes c    ON p.pref IN ('ativo', 'semdono')
                                           AND c.sk_cliente = p.ref
                LEFT JOIN crm_clientes_sdr s ON p.pref = 'prosp' AND s.id = p.ref
                LEFT JOIN (
                    SELECT f.sk_cotacao, MAX(f.sk_cliente) AS sk_cliente,
                           MAX(cl.nome_cliente) AS cliente,
                           DATE(MIN(f.data_inclusao)) AS data_cotacao
                    FROM fato_cotacoes f
                    LEFT JOIN dim_clientes cl ON cl.sk_cliente = f.sk_cliente
                    WHERE f.sk_cotacao IN (
                        SELECT CAST(SUBSTRING_INDEX(chave, ':', -1) AS UNSIGNED)
                        FROM crm_painel_cobrancas
                        WHERE data = %s AND chave LIKE 'cot:%%'
                    )
                    GROUP BY f.sk_cotacao
                ) ct ON p.pref = 'cot' AND ct.sk_cotacao = p.ref
                ORDER BY p.valor DESC, p.tipo, p.chave
                LIMIT %s OFFSET %s
                """,
                [*params, data_efetiva, limite, max(0, int(offset))],
            )
            itens = cursor.fetchall()

    linhas, grupos = renomear_niveis(linhas, niveis)
    total_itens = int(itens[0]["no_filtro"]) if itens else 0
    for item in itens:
        item.pop("no_filtro", None)
    saida.update(linhas=linhas, grupos=grupos, itens=itens, itens_no_filtro=total_itens)
    return saida


# --- Planos de ação -----------------------------------------------------------

def crm_planos_acao(
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    status: Optional[str] = None,
    incluir_excluidos: bool = False,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    cliente: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Planos de ação do gestor para os vendedores, com os itens aninhados.

    Período = planos cuja vigência (data_inicio..data_fim) cruza o
    informado. Cada item traz o andamento da ação que gerou no CRM
    (`status_acao`, `atrasada`); o plano traz a contagem dos itens.
    """
    clausulas: list[str] = []
    params: list[Any] = []
    if responsavel:
        clausulas.append("p.nom_vendedor LIKE %s")
        params.append(_like(responsavel))
    if sk_vendedor is not None:
        clausulas.append("p.cod_vendedor = %s")
        params.append(str(int(sk_vendedor)))
    if status:
        clausulas.append("p.status = %s")
        params.append(status)
    elif not incluir_excluidos:
        clausulas.append("p.status <> 'EXCLUIDO'")
    if data_inicio is not None:
        clausulas.append("p.data_fim >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append("p.data_inicio <= %s")
        params.append(data_fim)
    if cliente:
        clausulas.append(
            "EXISTS (SELECT 1 FROM crm_planos_acao_itens i "
            "WHERE i.plano_id = p.id AND i.nom_cliente LIKE %s)"
        )
        params.append(_like(cliente))
    where = " AND ".join(clausulas) or "1 = 1"

    with obter_cursor() as cursor:
        cursor.execute(
            f"""
            SELECT
                p.id                              AS plano_id,
                CAST(p.cod_vendedor AS SIGNED)    AS sk_vendedor,
                p.nom_vendedor,
                p.regiao,
                p.periodo,
                p.data_inicio,
                p.data_fim,
                LEFT(p.objetivo, {_MAX_TEXTO})    AS objetivo,
                LEFT(p.observacoes, {_MAX_TEXTO}) AS observacoes,
                p.status,
                LEFT(p.comentario_vendedor, {_MAX_TEXTO}) AS comentario_vendedor,
                p.criado_por_nome,
                p.criado_em,
                p.aceito_em
            FROM crm_planos_acao p
            WHERE {where}
            ORDER BY p.data_inicio DESC, p.id DESC
            LIMIT %s
            """,
            [*params, limite],
        )
        planos = cursor.fetchall()
        itens: list[dict] = []
        if planos:
            marcadores = ", ".join(["%s"] * len(planos))
            cursor.execute(
                f"""
                SELECT
                    i.plano_id,
                    i.id                              AS item_id,
                    i.cod_cliente                     AS sk_cliente,
                    i.nom_cliente,
                    i.tipo_acao,
                    i.data_acao,
                    i.prioridade,
                    LEFT(i.meta, {_MAX_TEXTO})        AS meta,
                    i.aceito,
                    LEFT(i.comentario_vendedor, {_MAX_TEXTO}) AS comentario_vendedor,
                    i.motivo,
                    i.acao_id,
                    a.status                          AS status_acao,
                    a.data_acao                       AS data_acao_crm,
                    (a.status = 'PENDENTE' AND a.data_acao < CURDATE()) AS atrasada,
                    a.nota_efetividade
                FROM crm_planos_acao_itens i
                LEFT JOIN crm_acoes a ON a.id = i.acao_id
                WHERE i.plano_id IN ({marcadores})
                ORDER BY i.plano_id, i.data_acao, i.id
                """,
                [p["plano_id"] for p in planos],
            )
            itens = cursor.fetchall()

    por_plano: dict[int, list[dict]] = {}
    for item in itens:
        por_plano.setdefault(item.pop("plano_id"), []).append(item)
    for plano in planos:
        lista = por_plano.get(plano["plano_id"], [])
        plano["itens_total"] = len(lista)
        plano["itens_aceitos"] = sum(1 for i in lista if i["aceito"])
        plano["itens_com_acao"] = sum(1 for i in lista if i["acao_id"] is not None)
        plano["acoes_realizadas"] = sum(1 for i in lista if i["status_acao"] == "REALIZADA")
        plano["acoes_pendentes"] = sum(1 for i in lista if i["status_acao"] == "PENDENTE")
        plano["acoes_atrasadas"] = sum(1 for i in lista if i["atrasada"])
        plano["itens"] = lista
    return planos
