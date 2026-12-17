"""Repositório base de consultas à camada gold ERP (modelo dimensional).

Consultas parametrizadas que leem as tabelas fato_* e resolvem as surrogate
keys (sk_*) contra as dimensões dim_* para devolver nomes legíveis. Todas as
queries usam placeholders (%s) — nunca interpolação de string — conforme a
convenção de segurança do projeto.

Correspondência de chaves (confirmada contra o schema):
    fato.sk_cliente   -> dim_clientes.sk_cliente
    fato.sk_vendedor  -> dim_vendedores.sk_vendedor
    fato.sk_produto   -> dim_produtos.sk_produto
    fato.sk_filial    -> dim_filial.sk_filial_id   (nome difere na dimensão)

Filtro de linha de negócio (GRUPO_NEGOCIO) — ATENÇÃO à assimetria do modelo
(confirmada via information_schema):
    - fato_cotacoes, fato_fat_amostras, fato_pedidos_amostras TÊM coluna
      própria `negocio` (classificação COMERCIAL do negócio: BAG/OUTROS/
      SACARIA). É a fonte autoritativa e é nela que filtramos.
    - fato_pedidos e fato_faturamento NÃO têm `negocio`; só dá para escopar
      pela classificação do PRODUTO em dim_produtos.grupo_negocio (que usa
      outra taxonomia: BAG/LINER/OUTROS/SACARIA/TEXTIL).
    Consequência: "cotações BAG" (negócio comercial) e "pedidos BAG"
    (produto) são universos definidos por critérios diferentes — não são
    diretamente comparáveis 1:1. Isso é uma característica do data warehouse,
    não um bug deste repositório.
    Efeito colateral em pedidos/faturamento: com o filtro de produto ativo, a
    cláusula sobre dim_produtos descarta linhas cujo sk_produto não resolve na
    dimensão (o LEFT JOIN passa a se comportar como INNER JOIN no escopo).
    Aceitável: uma linha sem produto resolvido não pode ser atribuída a BAG.

Campos de margem/comissão/tributos (gold desde 05/11/2026, ETL c1c2eae):
    - `pct_*` e `percentual_comissao` vêm em FRAÇÃO (0.17 = 17%);
      `percentual_icms` vem em PONTO PERCENTUAL (12 = 12%).
    - fato_pedidos: `vlr_total_margem`, `vlr_total_margem_liquida` e
      `vlr_total_cpv` são sobre qtd_pedido (até 05/11/2026 eram sobre
      qtd_pendente, e pedido atendido ficava com margem 0). A margem só da
      carteira está nos `*_pendente`.
    - fato_faturamento: receita líquida = `vlr_receita_liquida`; `vlr_faturado`
      é só bruto − IPI. `vlr_total_tributos` = ICMS + ICMS-ST + IPI + PIS +
      COFINS. `faixa_comissao` NÃO é exposta: o ERP devolve sempre
      '0.000 / 0.000'. `percentual_comissao` da nota é SEMPRE o do pedido de
      origem (regra do ETL desde 06/11/2026); nulo se o pedido não estiver na
      gold.
    - Vínculo nota → pedido (desde 06/11/2026): `sk_pedido_origem` +
      `sk_produto` = o item do pedido (as parcelas de entrega de um mesmo
      produto têm os mesmos unitários). A nota traz `vlr_total_cpv`,
      `vlr_total_margem` e `vlr_total_margem_liquida` do pedido de origem
      PROPORCIONAIS à quantidade da nota, e os unitários `custo_operacional` e
      `vlr_comissao_unit`. Nulos = pedido fora da fato_pedidos (BAG ≈ 100%
      coberto; OUTROS/TEXTIL/LINER com lacunas) ou sem custo.
    - Percentuais dos resumos são PONDERADOS (soma ÷ soma) — média simples de
      pct_* por linha distorce. Nulo tem sentido diferente por campo: margem
      nula = custo desconhecido (a linha sai do denominador); `qtd_faturada`
      nula = nada faturado ainda (sempre com pendente = pedido; conta como 0).

Escopo por FILIAL (PROPACK, desde 17/11/2026): pedidos, faturamento e ordens
de produção aceitam `filial` (sk_filial, ex.: '63_1' = PROPACK). Com `filial`,
o escopo é a filial inteira — todas as linhas de produto — e o GRUPO_NEGOCIO
NÃO se aplica (a PROPACK é quase toda TEXTIL/OUTROS; com o filtro BAG ela
sumiria). Sem `filial`, o comportamento é o original (escopo GRUPO_NEGOCIO).
Pegadinha da PROPACK: o ETL tira do fato_faturamento os clientes do grupo
(COD_CLIENTE 6, 377, 1280, 8, 7, 2886: AMBBAG, GW BAG, PROPACK Brasil...), mas
o fato_pedidos só exclui 6 e 377 — então o fornecimento à AMBBAG (sk 1280, a
maior parte do valor da PROPACK) está nos pedidos e NÃO está no faturamento.

Faturamento INTERNO (desde 04/12/2026, ETL de7050f): as vendas a esses
clientes do grupo estão em fato_faturamento_interno, com as mesmas colunas da
fato_faturamento. As consultas de faturamento aceitam `clientes`
('terceiros'|'grupo'|'todos'; padrão 'terceiros' = comportamento original).
Ver _fonte_faturamento e _margem_faturamento.

Estas são as consultas-BASE (genéricas, com filtros opcionais). As tools
especializadas do MCP (cotacoes_abertas, pedidos_periodo, resumo_faturamento)
serão construídas sobre estas em etapa seguinte.
"""

import calendar
import logging
import os
import re
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor

GRUPO_NEGOCIO = os.environ.get("GRUPO_NEGOCIO", "").strip()

logger = logging.getLogger("erp.repositorio")

# Limite padrão de linhas devolvidas, para evitar respostas gigantes ao MCP.
LIMITE_PADRAO = 200

# sk_filial da PROPACK (COD_EMPRESA 63 + COD_FILIAL 1). Constante do servidor,
# nunca input do modelo — as tools propack_* a passam fixa em `filial`.
FILIAL_PROPACK = "63_1"

# sk_filial da RC Genética (pecuária, COD_EMPRESA 66). Mesma disciplina da
# PROPACK: as tools rcgenetica_* a passam fixa (ver erp/rc_genetica.py).
FILIAL_RC_GENETICA = "66_1"

# sk_filial da PROSPER (COD_EMPRESA 62): fatura o laticínio Nata do Campo e
# vendeu leite fluido a granel a laticínios em 2025 (que o NDC exclui). Mesma
# disciplina: as tools prosper_* a passam fixa.
FILIAL_PROSPER = "62_1"

# Fim de período inclusivo do dia inteiro, para colunas DATETIME com hora
# (ver _aplicar_periodo). Uso: f"f.coluna {ATE_FIM_DO_DIA}" + param data_fim.
ATE_FIM_DO_DIA = "< DATE_ADD(%s, INTERVAL 1 DAY)"

JOIN_PRODUTO = "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"

# Nome da filial nas fatos sem escopo de negócio (compras, despesas). Atenção:
# a chave da dimensão é sk_filial_id, não sk_filial.
JOIN_FILIAL = "LEFT JOIN dim_filial df ON df.sk_filial_id = f.sk_filial"

# sk_filial = COD_EMPRESA + '_' + COD_FILIAL (ex.: '63_1').
_RE_SK_FILIAL = re.compile(r"^\d{1,3}_\d{1,3}$")


def _validar_filial(filial: str) -> str:
    """Valida o formato de um sk_filial vindo do modelo ('63_1').

    Usado como FILTRO nas fatos de compras e despesas, que não têm escopo
    GRUPO_NEGOCIO a proteger — diferente do `filial` de _aplicar_escopo, que é
    constante do servidor. O valor entra parametrizado; a validação só devolve
    um erro legível ao modelo em vez de uma consulta vazia.
    """
    valor = str(filial).strip()
    if not _RE_SK_FILIAL.match(valor):
        raise ValueError(
            f"filial inválida: {filial!r}. Use o sk_filial 'EMPRESA_FILIAL', "
            "ex.: '60_1' (CAFELANDIA), '60_2' (CLI), '63_1' (PROPACK), '69_1' (GW), "
            "'66_1' (RC GENETICA), '62_1' (PROSPER)."
        )
    return valor


def _like(termo: str) -> str:
    """Envolve o termo em % para busca parcial (a collation ignora caixa e acento)."""
    return f"%{termo}%"


def _aplicar_escopo(
    filial: Optional[str],
    clausulas: list[str],
    params: list[Any],
) -> bool:
    """Escopo do agente nas fatos SEM coluna `negocio` (pedidos/faturamento).

    Com `filial`: filtra f.sk_filial e NÃO aplica GRUPO_NEGOCIO (a filial é o
    escopo inteiro). Sem `filial`: escopo original, GRUPO_NEGOCIO via
    dim_produtos.grupo_negocio. Devolve True se a cláusula usa o alias `p`,
    para o chamador garantir o JOIN com dim_produtos.
    """
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(filial)
        return False
    if GRUPO_NEGOCIO:
        # fato_pedidos/fato_faturamento NÃO têm coluna `negocio`; só dá para
        # escopar pela classificação do produto. Ver nota no docstring do módulo.
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)
        return True
    return False


def _margem(coluna: str, filial: Optional[str]) -> str:
    """Expressão SQL de um campo de margem, conforme o escopo.

    No escopo de filial, a margem só vale onde o ERP tem custo (CPV): nas
    linhas TEXTIL/OUTROS da PROPACK o `vlr_total_cpv` é nulo e o ERP grava
    margem = preço líquido (vlr_unit_mc == vlr_liquido_unit, ~80% do pedido)
    — reportar isso seria inventar rentabilidade. Sem filial (escopo
    GRUPO_NEGOCIO) a expressão é a coluna crua, como sempre foi: há linhas BAG
    antigas sem CPV cuja margem o ERP calculou, e elas não podem sumir.
    """
    if filial is None:
        return f"f.{coluna}"
    return f"CASE WHEN f.vlr_total_cpv IS NOT NULL THEN f.{coluna} END"


# --- Faturamento: clientes terceiros x empresas do grupo ----------------------
# Desde 04/12/2026 (ETL de7050f) as vendas às empresas do grupo (clientes 6,
# 377, 1280, 8, 7, 2886) estão em fato_faturamento_interno, com as MESMAS
# colunas, na mesma ordem, da fato_faturamento — que exclui esses clientes. Os
# dois conjuntos de clientes são disjuntos: somar não duplica nota. O smoke
# test guarda as duas premissas (o UNION com * depende da primeira).
# Paridade com o Qlik: ele soma ao faturamento de terceiros só o interno da
# PROPACK (63_1), não o das demais filiais.
_FONTES_FATURAMENTO: dict[str, str] = {
    "terceiros": "fato_faturamento",
    "grupo": "fato_faturamento_interno",
    "todos": (
        "(SELECT t.*, 'terceiros' AS tipo_cliente FROM fato_faturamento t "
        "UNION ALL "
        "SELECT i.*, 'grupo' AS tipo_cliente FROM fato_faturamento_interno i)"
    ),
}


def _fonte_faturamento(clientes: str) -> tuple[str, str]:
    """Valida `clientes` e devolve (fonte do FROM, expressão do tipo_cliente).

    'terceiros' = fato_faturamento (o original); 'grupo' =
    fato_faturamento_interno; 'todos' = UNION ALL das duas, com a coluna
    tipo_cliente marcando a origem de cada linha. Só a CHAVE vem do chamador:
    a fonte e o literal do tipo saem do whitelist, nunca do input.
    """
    if clientes not in _FONTES_FATURAMENTO:
        raise ValueError(
            f"clientes inválido: {clientes!r}. Opções: {sorted(_FONTES_FATURAMENTO)}"
        )
    tipo = "f.tipo_cliente" if clientes == "todos" else f"'{clientes}'"
    return _FONTES_FATURAMENTO[clientes], tipo


def _margem_faturamento(coluna: str, filial: Optional[str], clientes: str) -> str:
    """Expressão de margem do faturamento: a regra de _margem + o interno.

    No faturamento interno quase nenhuma nota tem CPV e o ERP grava margem =
    preço (~80% na PROPACK, 5.887 de 5.909 notas com margem em 04/12/2026).
    Por isso as linhas INTERNAS só têm margem onde há CPV, em qualquer escopo.
    As de terceiros seguem _margem (coluna crua sem filial; CPV com filial).
    """
    if clientes == "terceiros":
        return _margem(coluna, filial)
    if clientes == "todos" and filial is None:
        return (
            "CASE WHEN f.vlr_total_cpv IS NOT NULL "
            f"OR f.tipo_cliente = 'terceiros' THEN f.{coluna} END"
        )
    return f"CASE WHEN f.vlr_total_cpv IS NOT NULL THEN f.{coluna} END"


def _meses_atras(d: date, meses: int) -> date:
    """Data `meses` meses antes de `d`, ajustando o dia ao fim do mês se preciso.

    Usada nos relatórios de carteira para o corte de recência (janela fixa).
    """
    total = d.year * 12 + (d.month - 1) - int(meses)
    ano, mes0 = divmod(total, 12)
    mes = mes0 + 1
    dia = min(d.day, calendar.monthrange(ano, mes)[1])
    return date(ano, mes, dia)


def _aplicar_periodo(
    coluna_data: str,
    data_inicio: Optional[date],
    data_fim: Optional[date],
    clausulas: list[str],
    params: list[Any],
) -> None:
    """Acrescenta filtro de período às cláusulas WHERE, se informado.

    O fim é o dia inteiro (`< data_fim + 1 dia`), não `<= data_fim`: a
    data_emissao dos pedidos e a data_inclusao das cotações têm HORA, e
    `<= '2026-12-15'` perdia tudo do último dia depois da meia-noite (até
    17/12/2026, "pedidos de 15/12" voltava vazio). Nas colunas sem hora
    (faturamento, OPs) o resultado é o mesmo de antes.
    """
    if data_inicio is not None:
        clausulas.append(f"f.{coluna_data} >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append(f"f.{coluna_data} {ATE_FIM_DO_DIA}")
        params.append(data_fim)


def listar_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    status: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
    filial: Optional[str] = None,
) -> list[dict]:
    """Consulta base de pedidos (fato_pedidos) com dimensões resolvidas.

    Filtros são todos opcionais e combináveis. Período usa data_emissao.
    `segmento` filtra pelo segmento DO PRODUTO (dim_produtos.segmento);
    `sk_pedido` traz as linhas de um pedido. `offset` pagina (use com `limite`
    para varrer além do teto por chamada). Resolva nomes em sk_* antes com
    buscar_*_por_nome. `filial` troca o escopo GRUPO_NEGOCIO pela filial
    (ver _aplicar_escopo).
    """
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_emissao", data_inicio, data_fim, clausulas, params)
    if sk_pedido is not None:
        clausulas.append("f.sk_pedido = %s")
        params.append(sk_pedido)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if segmento is not None:
        clausulas.append("p.segmento = %s")
        params.append(segmento)
    if status is not None:
        clausulas.append("f.status_pedido = %s")
        params.append(status)
    _aplicar_escopo(filial, clausulas, params)  # JOIN com dim_produtos é fixo aqui

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)
    params.append(max(0, int(offset)))

    sql = f"""
        SELECT
            f.sk_pedido,
            f.data_emissao,
            f.data_prevista_entrega,
            f.status_pedido,
            c.nome_cliente,
            v.nome_vendedor,
            f.sk_produto,
            p.descricao            AS produto,
            f.tipo_frete,
            f.qtd_pedido,
            f.qtd_faturada,
            f.qtd_pendente,
            f.pct_atendimento,
            f.vlr_unitario,
            f.vlr_liquido_unit,
            f.vlr_total_pedido,
            f.vlr_total_pendente,
            {_margem("vlr_unit_mc", filial)} AS vlr_unit_mc,
            {_margem("vlr_total_margem", filial)} AS vlr_total_margem,
            {_margem("vlr_total_margem_liquida", filial)} AS vlr_total_margem_liquida,
            {_margem("pct_margem_liquida", filial)} AS pct_margem_liquida,
            {_margem("vlr_total_margem_pendente", filial)} AS vlr_total_margem_pendente,
            {_margem("vlr_total_margem_liquida_pendente", filial)}
                AS vlr_total_margem_liquida_pendente,
            f.vlr_total_cpv,
            f.custo_frete_unit,
            f.vlr_comissao_unit,
            f.percentual_comissao,
            f.custo_operacional,
            f.percentual_icms,
            f.cidade,
            f.uf
        FROM fato_pedidos f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        {where}
        ORDER BY f.data_emissao DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def listar_cotacoes(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    status: Optional[str] = None,
    situacao: Optional[str] = None,
    temperatura: Optional[str] = None,
    resultado: Optional[str] = None,
    motivo: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Consulta base de cotações (fato_cotacoes) com dimensões resolvidas.

    Período usa data_inclusao. Todos os filtros são opcionais e combináveis:
    `status` (status_cotacao), `situacao` (ex.: 'ABERTO'), `temperatura`
    ('QUENTE'|'MORNO'|'FRIO'|'NULO'), `resultado` (resultado_cotacao:
    'GANHO TOTAL'|'GANHO PARCIAL'|'PERDA'|'NÃO INFORMADO'; nulo = não fechada)
    e `motivo` (motivo_encerramento, só nas perdas). `offset` pagina. Resolva
    nomes em sk_* antes. Grão: cotação × produto — resultado/motivo se repetem
    em todos os itens da cotação.
    """
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_inclusao", data_inicio, data_fim, clausulas, params)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if status is not None:
        clausulas.append("f.status_cotacao = %s")
        params.append(status)
    if situacao is not None:
        clausulas.append("f.situacao = %s")
        params.append(situacao)
    if temperatura is not None:
        clausulas.append("f.temperatura = %s")
        params.append(temperatura)
    if resultado is not None:
        clausulas.append("f.resultado_cotacao = %s")
        params.append(resultado)
    if motivo is not None:
        clausulas.append("f.motivo_encerramento = %s")
        params.append(motivo)
    if GRUPO_NEGOCIO:
        # fato_cotacoes tem coluna `negocio` própria (classificação comercial);
        # filtramos nela, não em dim_produtos. Ver nota no docstring do módulo.
        clausulas.append("f.negocio = %s")
        params.append(GRUPO_NEGOCIO)

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)
    params.append(max(0, int(offset)))

    sql = f"""
        SELECT
            f.sk_cotacao,
            f.data_inclusao,
            f.data_aprovacao,
            f.status_cotacao,
            f.situacao,
            f.resultado_cotacao,
            f.motivo_encerramento,
            f.pendencia_resultado,
            f.temperatura,
            f.negocio,
            f.segmento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.condicao_pagamento,
            f.qtd_cotacao,
            f.vlr_liquido_unit,
            f.vlr_total_cotacao,
            f.vlr_unit_mc,
            f.vlr_unit_mc_liquido,
            f.vlr_mc_total,
            f.pct_mc,
            f.vlr_custo,
            f.custo_operacional,
            f.cidade,
            f.uf
        FROM fato_cotacoes f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        {where}
        ORDER BY f.data_inclusao DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def listar_faturamento(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
    filial: Optional[str] = None,
    clientes: str = "terceiros",
) -> list[dict]:
    """Consulta base de faturamento (fato_faturamento) com dimensões resolvidas.

    Período usa data_faturamento. Filtros opcionais e combináveis; `segmento`
    filtra pelo segmento DO PRODUTO (dim_produtos.segmento); `sk_pedido` traz
    as notas de um pedido (sk_pedido_origem, indexado); `offset` pagina.
    Resolva nomes em sk_* antes com buscar_*_por_nome. `filial` troca o
    escopo GRUPO_NEGOCIO pela filial (ver _aplicar_escopo). `clientes`:
    'terceiros' (padrão), 'grupo' (faturamento interno) ou 'todos' — ver
    _fonte_faturamento; cada nota traz `tipo_cliente`.
    """
    fonte, tipo_cliente = _fonte_faturamento(clientes)
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_faturamento", data_inicio, data_fim, clausulas, params)
    if sk_pedido is not None:
        clausulas.append("f.sk_pedido_origem = %s")
        params.append(sk_pedido)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if segmento is not None:
        clausulas.append("p.segmento = %s")
        params.append(segmento)
    _aplicar_escopo(filial, clausulas, params)  # JOIN com dim_produtos é fixo aqui

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)
    params.append(max(0, int(offset)))

    sql = f"""
        SELECT
            f.numero_nota,
            f.serie_nota,
            f.data_faturamento,
            f.sk_filial,
            {tipo_cliente}         AS tipo_cliente,
            f.sk_pedido_origem,
            c.nome_cliente,
            v.nome_vendedor,
            f.sk_produto,
            p.descricao            AS produto,
            f.quantidade,
            f.vlr_faturado,
            f.vlr_bruto,
            f.vlr_receita_liquida,
            f.vlr_total_tributos,
            f.vlr_icms,
            f.vlr_icms_subst,
            f.vlr_ipi,
            f.vlr_pis,
            f.vlr_cofins,
            f.vlr_frete,
            f.percentual_comissao,
            f.vlr_total_cpv,
            {_margem_faturamento("vlr_total_margem", filial, clientes)} AS vlr_total_margem,
            {_margem_faturamento("vlr_total_margem_liquida", filial, clientes)}
                AS vlr_total_margem_liquida,
            f.custo_operacional,
            f.vlr_comissao_unit,
            f.tipo_operacao,
            f.cidade,
            f.uf
        FROM {fonte} f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        {where}
        ORDER BY f.data_faturamento DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def buscar_cliente_por_nome(termo: str, limite: int = 20) -> list[dict]:
    """Busca clientes na dim_clientes por correspondência parcial de nome.

    Útil para resolver o nome falado pelo diretor em um sk_cliente antes de
    filtrar as consultas fato. Usa LIKE parametrizado (o termo entra como
    parâmetro, não interpolado).
    """
    sql = """
        SELECT sk_cliente, nome_cliente, cidade, uf, segmento
        FROM dim_clientes
        WHERE nome_cliente LIKE %s
        ORDER BY nome_cliente
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [f"%{termo}%", limite])
        return cursor.fetchall()


def buscar_vendedor_por_nome(termo: str, limite: int = 20) -> list[dict]:
    """Busca vendedores na dim_vendedores por correspondência parcial de nome."""
    sql = """
        SELECT sk_vendedor, nome_vendedor, equipe
        FROM dim_vendedores
        WHERE nome_vendedor LIKE %s
        ORDER BY nome_vendedor
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [f"%{termo}%", limite])
        return cursor.fetchall()


def buscar_produto_por_nome(termo: str, limite: int = 20) -> list[dict]:
    """Busca produtos na dim_produtos por correspondência parcial da descrição.

    Resolve o produto falado pelo usuário em um sk_produto antes de filtrar
    pedidos/cotações/faturamento/amostras por produto. Devolve também
    linha_produto e grupo_negocio (taxonomia do produto). É um resolver puro:
    NÃO aplica o escopo GRUPO_NEGOCIO — a taxonomia do produto vem no resultado
    para o modelo decidir. Usa LIKE parametrizado (termo entra como parâmetro).
    """
    sql = """
        SELECT sk_produto, descricao, linha_produto, grupo_negocio, segmento
        FROM dim_produtos
        WHERE descricao LIKE %s
        ORDER BY descricao
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [f"%{termo}%", limite])
        return cursor.fetchall()


# ---------------------------------------------------------------------------
# Tools especializadas (construídas sobre as consultas base acima).
# São estas que o MCP server expõe como tools nomeadas ao Claude Cowork.
# ---------------------------------------------------------------------------

def cotacoes_abertas(
    sk_vendedor: Optional[int] = None,
    temperatura: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Cotações em aberto (situacao = 'ABERTO'), priorizadas por temperatura.

    'Aberta' = aguardando fechamento. Ordena QUENTE > MORNO > FRIO > NULO e,
    dentro de cada nível, da mais recente para a mais antiga — para o diretor
    ver primeiro o que está quente e pendente. Filtros de cliente/produto são
    opcionais. Respeita o escopo GRUPO_NEGOCIO via fato_cotacoes.negocio
    (coluna comercial própria da fato).
    """
    clausulas: list[str] = ["f.situacao = %s"]
    params: list[Any] = ["ABERTO"]

    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if temperatura is not None:
        clausulas.append("f.temperatura = %s")
        params.append(temperatura)
    if GRUPO_NEGOCIO:
        clausulas.append("f.negocio = %s")
        params.append(GRUPO_NEGOCIO)

    params.append(limite)

    sql = f"""
        SELECT
            f.sk_cotacao,
            f.data_inclusao,
            f.temperatura,
            f.negocio,
            f.segmento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.condicao_pagamento,
            f.qtd_cotacao,
            f.vlr_liquido_unit,
            f.vlr_total_cotacao,
            f.vlr_unit_mc,
            f.vlr_unit_mc_liquido,
            f.vlr_mc_total,
            f.pct_mc,
            f.vlr_custo,
            f.custo_operacional,
            f.cidade,
            f.uf
        FROM fato_cotacoes f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        WHERE {' AND '.join(clausulas)}
        ORDER BY FIELD(f.temperatura, 'QUENTE', 'MORNO', 'FRIO', 'NULO'),
                 f.data_inclusao DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def pedidos_periodo(
    data_inicio: date,
    data_fim: date,
    apenas_pendentes: bool = False,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
    filial: Optional[str] = None,
) -> list[dict]:
    """Pedidos emitidos num período (data_emissao). Wrapper sobre listar_pedidos.

    O período é obrigatório (é o propósito da tool). `apenas_pendentes=True`
    filtra status_pedido = 'PENDENTE' — útil para "o que ainda não foi
    atendido". Filtros de cliente/vendedor/produto/`segmento` (de produto)/
    `sk_pedido` são opcionais; `offset` pagina. Herda de listar_pedidos o
    escopo: GRUPO_NEGOCIO, ou a `filial` quando informada.
    """
    return listar_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        status="PENDENTE" if apenas_pendentes else None,
        sk_pedido=sk_pedido,
        limite=limite,
        offset=offset,
        filial=filial,
    )


# Whitelist de agrupamentos do resumo de faturamento. As expressões são
# literais fixas (NUNCA input do usuário) — só a CHAVE é validada contra este
# dict, então não há risco de injeção ao montar o GROUP BY dinamicamente.
# DATE_FORMAT usa %% porque a query é parametrizada (pymysql escapa % literal).
# `segmento` = segmento DO PRODUTO (dim_produtos.segmento) — decisão do negócio.
# O segmento do cliente fica disponível como `segmento_cliente`.
_GRUPOS_FATURAMENTO: dict[str, tuple[str, str]] = {
    "vendedor": ("v.nome_vendedor",
                 "LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor"),
    "cliente": ("c.nome_cliente",
                "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "segmento": ("p.segmento",
                 "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "segmento_cliente": ("c.segmento",
                         "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "produto": ("p.descricao",
                "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "linha": ("p.linha_produto",
              "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "negocio": ("p.grupo_negocio", JOIN_PRODUTO),
    "uf": ("f.uf", ""),
    "mes": ("DATE_FORMAT(f.data_faturamento, '%%Y-%%m')", ""),
}


def resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    filial: Optional[str] = None,
    clientes: str = "terceiros",
) -> list[dict]:
    """Faturamento agregado num período, somando quantidade e vlr_faturado.

    `agrupar_por`: 'vendedor'|'cliente'|'segmento'|'produto'|'linha'|'uf'|'mes'
    |'tipo_cliente' (terceiros x grupo; só separa com clientes='todos').
    `clientes`: 'terceiros' (padrão), 'grupo' ou 'todos' (_fonte_faturamento);
    a margem das linhas internas só vale com CPV (_margem_faturamento).
    Devolve, por grupo, qtd de notas, **quantidade (volume)**, total faturado
    (bruto − IPI), total bruto, receita líquida, total de tributos e cada
    parcela (ICMS, ICMS-ST, IPI, PIS, COFINS) e frete, ordenado do maior total
    faturado para o menor. Margem do faturado (valores do pedido de origem
    proporcionais à quantidade): `total_cpv`, `total_margem`,
    `total_margem_liquida`, `total_comissao` (Σ quantidade × comissão unit.),
    `pct_margem`/`pct_margem_liquida` PONDERADOS sobre o faturado das notas
    COM margem (mesmo critério do pedido, cujo preço ≈ faturado ÷ quantidade)
    e `faturado_sem_margem` (R$ das notas sem pedido na gold ou sem custo).
    Filtros opcionais por
    cliente/vendedor/produto e `segmento` (do produto). Respeita GRUPO_NEGOCIO
    via dim_produtos.grupo_negocio (a fato de faturamento não tem coluna
    `negocio` própria — ver nota do módulo), ou a `filial` quando informada.
    """
    fonte, tipo_cliente = _fonte_faturamento(clientes)
    if agrupar_por == "tipo_cliente":
        # A expressão depende da fonte (literal ou coluna do UNION), por isso
        # fica fora do whitelist estático.
        col_grupo, join_grupo = tipo_cliente, ""
    elif agrupar_por in _GRUPOS_FATURAMENTO:
        col_grupo, join_grupo = _GRUPOS_FATURAMENTO[agrupar_por]
    else:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted([*_GRUPOS_FATURAMENTO, 'tipo_cliente'])}"
        )

    joins: list[str] = []
    if join_grupo:
        joins.append(join_grupo)

    clausulas = ["f.data_faturamento >= %s", f"f.data_faturamento {ATE_FIM_DO_DIA}"]
    params: list[Any] = [data_inicio, data_fim]

    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if segmento is not None:
        if JOIN_PRODUTO not in joins:
            joins.append(JOIN_PRODUTO)
        clausulas.append("p.segmento = %s")
        params.append(segmento)

    if _aplicar_escopo(filial, clausulas, params) and JOIN_PRODUTO not in joins:
        joins.append(JOIN_PRODUTO)

    params.append(limite)
    joins_sql = "\n        ".join(joins)
    m = _margem_faturamento("vlr_total_margem", filial, clientes)
    ml = _margem_faturamento("vlr_total_margem_liquida", filial, clientes)

    sql = f"""
        SELECT
            {col_grupo}                   AS grupo,
            COUNT(*)                      AS qtd_notas,
            ROUND(SUM(f.quantidade), 2)   AS quantidade,
            ROUND(SUM(f.vlr_faturado), 2) AS total_faturado,
            ROUND(SUM(f.vlr_bruto), 2)    AS total_bruto,
            ROUND(SUM(f.vlr_receita_liquida), 2) AS total_receita_liquida,
            ROUND(SUM(f.vlr_total_tributos), 2)  AS total_tributos,
            ROUND(SUM(f.vlr_icms), 2)            AS total_icms,
            ROUND(SUM(f.vlr_icms_subst), 2)      AS total_icms_st,
            ROUND(SUM(f.vlr_ipi), 2)             AS total_ipi,
            ROUND(SUM(f.vlr_pis), 2)             AS total_pis,
            ROUND(SUM(f.vlr_cofins), 2)          AS total_cofins,
            ROUND(SUM(f.vlr_frete), 2)           AS total_frete,
            ROUND(SUM(f.vlr_total_cpv), 2)            AS total_cpv,
            ROUND(SUM({m}), 2)         AS total_margem,
            ROUND(SUM({ml}), 2) AS total_margem_liquida,
            ROUND(SUM(f.quantidade * f.vlr_comissao_unit), 2) AS total_comissao,
            ROUND(SUM({m})
                  / NULLIF(SUM(CASE WHEN {m} IS NOT NULL
                                    THEN f.vlr_faturado END), 0), 4) AS pct_margem,
            ROUND(SUM({ml})
                  / NULLIF(SUM(CASE WHEN {ml} IS NOT NULL
                                    THEN f.vlr_faturado END), 0), 4) AS pct_margem_liquida,
            ROUND(COALESCE(SUM(CASE WHEN {m} IS NULL
                                    THEN f.vlr_faturado END), 0), 2) AS faturado_sem_margem
        FROM {fonte} f
        {joins_sql}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY total_faturado DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def cotacoes_periodo(
    data_inicio: date,
    data_fim: date,
    status: Optional[str] = None,
    situacao: Optional[str] = None,
    temperatura: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    resultado: Optional[str] = None,
    motivo: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Cotações incluídas num período (data_inclusao) — TODAS, não só as abertas.

    Wrapper sobre listar_cotacoes. Use para cotações fechadas/ganhas/perdidas,
    histórico e recortes por status/situação/temperatura/resultado/motivo de
    perda/cliente/vendedor/produto; `offset` pagina. Herda o escopo
    GRUPO_NEGOCIO (fato_cotacoes.negocio).
    """
    return listar_cotacoes(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        status=status,
        situacao=situacao,
        temperatura=temperatura,
        resultado=resultado,
        motivo=motivo,
        limite=limite,
        offset=offset,
    )


def faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
    filial: Optional[str] = None,
    clientes: str = "terceiros",
) -> list[dict]:
    """Faturamento NOTA A NOTA num período (data_faturamento).

    Wrapper sobre listar_faturamento — devolve as notas individuais (numero_nota,
    pedido de origem, cliente, produto, quantidade, valores e margem do pedido
    proporcional), não o agregado do resumo_faturamento. Filtros opcionais por
    cliente/vendedor/produto/`segmento` (de produto)/`sk_pedido` (notas de um
    pedido); `offset` pagina. Herda o escopo GRUPO_NEGOCIO
    (dim_produtos.grupo_negocio), ou a `filial` quando informada. `clientes`:
    'terceiros' (padrão), 'grupo' ou 'todos'.
    """
    return listar_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        sk_pedido=sk_pedido,
        limite=limite,
        offset=offset,
        filial=filial,
        clientes=clientes,
    )


# Whitelist de agrupamentos do resumo de pedidos. Mesma disciplina do
# _GRUPOS_FATURAMENTO: só a CHAVE é validada; as expressões são literais fixas.
_GRUPOS_PEDIDOS: dict[str, tuple[str, str]] = {
    "vendedor": ("v.nome_vendedor",
                 "LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor"),
    "cliente": ("c.nome_cliente",
                "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "segmento": ("p.segmento",
                 "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "segmento_cliente": ("c.segmento",
                         "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "produto": ("p.descricao",
                "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "linha": ("p.linha_produto",
              "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "negocio": ("p.grupo_negocio", JOIN_PRODUTO),
    "status": ("f.status_pedido", ""),
    "uf": ("f.uf", ""),
    "mes": ("DATE_FORMAT(f.data_emissao, '%%Y-%%m')", ""),
}


def resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    filial: Optional[str] = None,
) -> list[dict]:
    """Pedidos agregados num período (data_emissao), somando valor e quantidade.

    `agrupar_por`: 'vendedor'|'cliente'|'segmento'|'produto'|'linha'|'status'|
    'uf'|'mes'. Devolve por grupo: qtd de linhas de pedido, qtd total, valor
    total do pedido, valor pendente, margem total e líquida (sobre a qtd
    PEDIDA), CPV, comissão (só linhas com comissão), margem da carteira
    (`*_pendente`) e os ponderados `pct_margem_liquida` e `pct_atendimento`
    (fração), do maior valor para o menor.
    Filtros opcionais por cliente/vendedor/produto e `segmento` (do produto).
    Escopo GRUPO_NEGOCIO via dim_produtos.grupo_negocio (fato_pedidos não tem
    `negocio` próprio), ou a `filial` quando informada.
    """
    if agrupar_por not in _GRUPOS_PEDIDOS:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_PEDIDOS)}"
        )
    col_grupo, join_grupo = _GRUPOS_PEDIDOS[agrupar_por]

    joins: list[str] = []
    if join_grupo:
        joins.append(join_grupo)

    clausulas = ["f.data_emissao >= %s", f"f.data_emissao {ATE_FIM_DO_DIA}"]
    params: list[Any] = [data_inicio, data_fim]

    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if segmento is not None:
        if JOIN_PRODUTO not in joins:
            joins.append(JOIN_PRODUTO)
        clausulas.append("p.segmento = %s")
        params.append(segmento)

    if _aplicar_escopo(filial, clausulas, params) and JOIN_PRODUTO not in joins:
        joins.append(JOIN_PRODUTO)

    params.append(limite)
    joins_sql = "\n        ".join(joins)
    ml = _margem("vlr_total_margem_liquida", filial)

    sql = f"""
        SELECT
            {col_grupo}                          AS grupo,
            COUNT(*)                             AS qtd_linhas,
            ROUND(SUM(f.qtd_pedido), 2)          AS qtd_total,
            ROUND(SUM(f.vlr_total_pedido), 2)    AS total_pedido,
            ROUND(SUM(f.vlr_total_pendente), 2)  AS total_pendente,
            ROUND(SUM({_margem("vlr_total_margem", filial)}), 2)    AS total_margem,
            ROUND(SUM({ml}), 2)          AS total_margem_liquida,
            ROUND(SUM(f.vlr_total_cpv), 2)                     AS total_cpv,
            ROUND(SUM(f.qtd_pedido * f.vlr_comissao_unit), 2)  AS total_comissao,
            ROUND(SUM({_margem("vlr_total_margem_pendente", filial)}), 2)
                AS total_margem_pendente,
            ROUND(SUM({_margem("vlr_total_margem_liquida_pendente", filial)}), 2)
                AS total_margem_liquida_pendente,
            ROUND(SUM({ml})
                  / NULLIF(SUM(CASE WHEN {ml} IS NOT NULL
                                    THEN f.vlr_total_pedido END), 0), 4) AS pct_margem_liquida,
            ROUND(SUM(COALESCE(f.qtd_faturada, 0))
                  / NULLIF(SUM(f.qtd_pedido), 0), 4)                     AS pct_atendimento
        FROM fato_pedidos f
        {joins_sql}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY total_pedido DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de cotações. fato_cotacoes tem colunas
# próprias `segmento` e `negocio` (não precisam de join à dimensão).
_GRUPOS_COTACOES: dict[str, tuple[str, str]] = {
    "vendedor": ("v.nome_vendedor",
                 "LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor"),
    "cliente": ("c.nome_cliente",
                "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "produto": ("p.descricao",
                "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "linha": ("p.linha_produto",
              "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"),
    "segmento": ("f.segmento", ""),
    "negocio": ("f.negocio", ""),
    "temperatura": ("f.temperatura", ""),
    "status": ("f.status_cotacao", ""),
    "situacao": ("f.situacao", ""),
    "resultado": ("f.resultado_cotacao", ""),
    "motivo": ("f.motivo_encerramento", ""),
    "uf": ("f.uf", ""),
    "mes": ("DATE_FORMAT(f.data_inclusao, '%%Y-%%m')", ""),
}


def resumo_cotacoes(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Cotações agregadas num período (data_inclusao), somando valor e margem.

    `agrupar_por`: 'vendedor'|'cliente'|'produto'|'linha'|'segmento'|'negocio'|
    'temperatura'|'status'|'situacao'|'resultado'|'motivo'|'uf'|'mes'. Devolve
    por grupo: `qtd_cotacoes` (linhas = ITENS cotação × produto),
    `qtd_cotacoes_distintas` (cotações), qtd total, valor total cotado, margem
    de contribuição total e o ponderado `pct_mc` (margem ÷ valor cotado,
    fração), do maior valor para o menor. Filtros opcionais por cliente/
    vendedor/produto.

    Taxa de conversão = cotações distintas GANHO TOTAL + GANHO PARCIAL ÷
    GANHO TOTAL + GANHO PARCIAL + PERDA (grupo nulo = não fechada e
    'NÃO INFORMADO' ficam fora). 'motivo' só existe nas perdas: o grupo nulo
    junta ganhos, abertas e não informadas. As distintas só somam entre grupos
    quando o atributo é da cotação; por 'produto'/'linha' (e 'negocio') uma
    cotação aparece em mais de um grupo.
    Escopo GRUPO_NEGOCIO via fato_cotacoes.negocio (coluna comercial própria).
    """
    if agrupar_por not in _GRUPOS_COTACOES:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_COTACOES)}"
        )
    col_grupo, join_grupo = _GRUPOS_COTACOES[agrupar_por]

    joins: list[str] = []
    if join_grupo:
        joins.append(join_grupo)

    clausulas = ["f.data_inclusao >= %s", f"f.data_inclusao {ATE_FIM_DO_DIA}"]
    params: list[Any] = [data_inicio, data_fim]

    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)

    if GRUPO_NEGOCIO:
        clausulas.append("f.negocio = %s")
        params.append(GRUPO_NEGOCIO)

    params.append(limite)
    joins_sql = "\n        ".join(joins)

    sql = f"""
        SELECT
            {col_grupo}                        AS grupo,
            COUNT(*)                           AS qtd_cotacoes,
            COUNT(DISTINCT f.sk_cotacao)       AS qtd_cotacoes_distintas,
            ROUND(SUM(f.qtd_cotacao), 2)       AS qtd_total,
            ROUND(SUM(f.vlr_total_cotacao), 2) AS total_cotado,
            ROUND(SUM(f.vlr_mc_total), 2)      AS total_mc,
            ROUND(SUM(f.vlr_mc_total)
                  / NULLIF(SUM(CASE WHEN f.vlr_mc_total IS NOT NULL
                                    THEN f.vlr_total_cotacao END), 0), 4) AS pct_mc
        FROM fato_cotacoes f
        {joins_sql}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY total_cotado DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def amostras_faturadas(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Amostras FATURADAS num período (fato_fat_amostras, data_amostra).

    Amostras que viraram nota fiscal. NÃO aplica o escopo GRUPO_NEGOCIO (decisão:
    amostras são tratadas como cross-negócio) — a coluna `negocio` vem no
    resultado para o modelo distinguir. Filtros opcionais por cliente/vendedor/
    produto.
    """
    clausulas = ["f.data_amostra >= %s", f"f.data_amostra {ATE_FIM_DO_DIA}"]
    params: list[Any] = [data_inicio, data_fim]

    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)

    params.append(limite)

    sql = f"""
        SELECT
            f.numero_nota,
            f.serie_nota,
            f.data_amostra,
            f.negocio,
            f.segmento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.quantidade,
            f.vlr_faturado,
            f.vlr_bruto,
            f.cidade,
            f.uf
        FROM fato_fat_amostras f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.data_amostra DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def amostras_pedidos(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Amostras PEDIDAS num período (fato_pedidos_amostras, data_emissao).

    Pedidos de amostra (podem ainda não ter virado nota). NÃO aplica o escopo
    GRUPO_NEGOCIO (decisão) — a coluna `negocio` vem no resultado. Observação: no
    warehouse atual esta fato só contém negocio='OUTROS'. Filtros opcionais por
    cliente/vendedor/produto.
    """
    clausulas = ["f.data_emissao >= %s", f"f.data_emissao {ATE_FIM_DO_DIA}"]
    params: list[Any] = [data_inicio, data_fim]

    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)

    params.append(limite)

    sql = f"""
        SELECT
            f.sk_pedido,
            f.data_emissao,
            f.status_pedido,
            f.negocio,
            f.segmento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.qtd_pedido,
            f.qtd_pendente,
            f.vlr_total_pedido,
            f.vlr_total_pendente,
            f.cidade,
            f.uf
        FROM fato_pedidos_amostras f
        LEFT JOIN dim_clientes   c ON c.sk_cliente  = f.sk_cliente
        LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor
        LEFT JOIN dim_produtos   p ON p.sk_produto  = f.sk_produto
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.data_emissao DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# ---------------------------------------------------------------------------
# Relatórios de CARTEIRA (ativos/inativos por vendedor).
#
# Carteira = atribuição OFICIAL do cliente a um representante:
#   dim_clientes.cod_representante == dim_vendedores.sk_vendedor
# (confirmado: 0 nulos, valores batem 1:1). Não é derivada de transação — é o
# que permite falar de "inativo" (cliente atribuído que não compra).
#
# Definições do negócio (decididas com o usuário):
#   - Janela de recência FIXA: ativo = comprou nos últimos `meses` a partir de
#     `data_ref`; inativo = sem compra nessa janela (inclui quem nunca comprou).
#   - Volume = quantidade (SUM(fato_faturamento.quantidade)).
#   - Atribuição = TODAS as compras do cliente (qualquer vendedor vendeu).
#   - `segmento` = segmento DO PRODUTO (dim_produtos.segmento); quando informado,
#     só entram compras de produtos daquele segmento (recência inclusive).
#
# O sub-agregado por cliente (última compra em todo o histórico até data_ref +
# volume/R$ dentro da janela) é idêntico nos dois relatórios; a ordem dos
# placeholders %s segue a ordem TEXTUAL no SQL — cuidado ao alterar.
# ---------------------------------------------------------------------------

def carteira_resumo(
    meses: int = 12,
    data_ref: Optional[date] = None,
    segmento: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Carteira por vendedor: total atribuído, ativos, inativos, volume e R$.

    Um cliente é ativo se comprou nos últimos `meses` (a partir de `data_ref`,
    default hoje). `segmento` (de produto) restringe a análise. `sk_vendedor`
    limita a um vendedor. Volume = quantidade; considera todas as compras do
    cliente. Ordena pela maior carteira.
    """
    if data_ref is None:
        data_ref = date.today()
    corte = _meses_atras(data_ref, meses)

    join_prod = "JOIN dim_produtos p ON p.sk_produto = f.sk_produto" if segmento else ""
    seg_clause = "AND p.segmento = %s" if segmento else ""
    filtro_vend = "AND cl.cod_representante = %s" if sk_vendedor is not None else ""

    # Ordem TEXTUAL dos placeholders (não reordenar sem revisar o SQL).
    params: list[Any] = [corte, corte, corte, data_ref, corte, data_ref, data_ref]
    if segmento is not None:
        params.append(segmento)
    if sk_vendedor is not None:
        params.append(sk_vendedor)
    params.append(limite)

    sql = f"""
        SELECT
            v.nome_vendedor,
            CAST(cl.cod_representante AS SIGNED)             AS sk_vendedor,
            COUNT(DISTINCT cl.sk_cliente)                   AS carteira,
            COUNT(DISTINCT CASE WHEN fat.ultima_compra >= %s
                                THEN cl.sk_cliente END)     AS ativos,
            COUNT(DISTINCT CASE WHEN fat.ultima_compra IS NULL
                                  OR fat.ultima_compra < %s
                                THEN cl.sk_cliente END)     AS inativos,
            ROUND(COALESCE(SUM(fat.volume_janela), 0), 2)   AS volume,
            ROUND(COALESCE(SUM(fat.total_rs_janela), 0), 2) AS total_rs
        FROM dim_clientes cl
        JOIN dim_vendedores v ON v.sk_vendedor = cl.cod_representante
        LEFT JOIN (
            SELECT f.sk_cliente,
                   MAX(f.data_faturamento) AS ultima_compra,
                   SUM(CASE WHEN f.data_faturamento >= %s AND f.data_faturamento <= %s
                            THEN f.quantidade ELSE 0 END)   AS volume_janela,
                   SUM(CASE WHEN f.data_faturamento >= %s AND f.data_faturamento <= %s
                            THEN f.vlr_faturado ELSE 0 END) AS total_rs_janela
            FROM fato_faturamento f
            {join_prod}
            WHERE f.data_faturamento <= %s {seg_clause}
            GROUP BY f.sk_cliente
        ) fat ON fat.sk_cliente = cl.sk_cliente
        WHERE 1 = 1 {filtro_vend}
        GROUP BY v.nome_vendedor, cl.cod_representante
        ORDER BY carteira DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def carteira_clientes(
    sk_vendedor: Optional[int] = None,
    meses: int = 12,
    data_ref: Optional[date] = None,
    segmento: Optional[str] = None,
    status: str = "todos",
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Clientes da carteira com status ativo/inativo, recência e volume.

    Lista cliente a cliente: última compra, dias sem comprar, volume (quantidade)
    e R$ na janela dos últimos `meses` (a partir de `data_ref`, default hoje).
    `status`: 'ativo' | 'inativo' | 'todos'. `segmento` (de produto) restringe.
    `sk_vendedor` limita a um vendedor (recomendado — a carteira inteira é grande).
    """
    if data_ref is None:
        data_ref = date.today()
    corte = _meses_atras(data_ref, meses)
    status = (status or "todos").lower()
    if status not in ("ativo", "inativo", "todos"):
        raise ValueError(f"status inválido: {status!r}. Opções: ativo|inativo|todos")

    join_prod = "JOIN dim_produtos p ON p.sk_produto = f.sk_produto" if segmento else ""
    seg_clause = "AND p.segmento = %s" if segmento else ""
    filtro_vend = "AND cl.cod_representante = %s" if sk_vendedor is not None else ""
    if status == "ativo":
        filtro_status = "AND fat.ultima_compra >= %s"
    elif status == "inativo":
        filtro_status = "AND (fat.ultima_compra IS NULL OR fat.ultima_compra < %s)"
    else:
        filtro_status = ""

    # Ordem TEXTUAL dos placeholders (não reordenar sem revisar o SQL).
    params: list[Any] = [data_ref, corte, corte, data_ref, corte, data_ref, data_ref]
    if segmento is not None:
        params.append(segmento)
    if sk_vendedor is not None:
        params.append(sk_vendedor)
    if status in ("ativo", "inativo"):
        params.append(corte)
    params.append(limite)

    sql = f"""
        SELECT
            cl.sk_cliente,
            cl.nome_cliente,
            cl.uf,
            cl.segmento                                     AS segmento_cliente,
            CAST(cl.cod_representante AS SIGNED)            AS sk_vendedor,
            v.nome_vendedor,
            fat.ultima_compra,
            DATEDIFF(%s, fat.ultima_compra)                AS dias_sem_comprar,
            ROUND(COALESCE(fat.volume_janela, 0), 2)       AS volume,
            ROUND(COALESCE(fat.total_rs_janela, 0), 2)     AS total_rs,
            CASE WHEN fat.ultima_compra >= %s THEN 'ATIVO' ELSE 'INATIVO' END AS status
        FROM dim_clientes cl
        JOIN dim_vendedores v ON v.sk_vendedor = cl.cod_representante
        LEFT JOIN (
            SELECT f.sk_cliente,
                   MAX(f.data_faturamento) AS ultima_compra,
                   SUM(CASE WHEN f.data_faturamento >= %s AND f.data_faturamento <= %s
                            THEN f.quantidade ELSE 0 END)   AS volume_janela,
                   SUM(CASE WHEN f.data_faturamento >= %s AND f.data_faturamento <= %s
                            THEN f.vlr_faturado ELSE 0 END) AS total_rs_janela
            FROM fato_faturamento f
            {join_prod}
            WHERE f.data_faturamento <= %s {seg_clause}
            GROUP BY f.sk_cliente
        ) fat ON fat.sk_cliente = cl.sk_cliente
        WHERE 1 = 1 {filtro_vend} {filtro_status}
        ORDER BY volume DESC, fat.ultima_compra ASC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# ---------------------------------------------------------------------------
# CRM de ações comerciais (vw_crm_acoes / vw_crm_acoes_sdr / _vendedor)
#
# Três views do MESMO schema gold (wwgrup_lakehouse_gold), com o MESMO conjunto
# de colunas — a base e dois recortes dela. Grão: uma linha por ação
# (`acao_id` é único na base). Registram o esforço comercial (ligação, visita,
# WhatsApp, proposta...) sobre clientes do ERP e sobre prospects.
#
# Equivalência dos recortes (verificada: diferença simétrica = 0 linhas):
#     vw_crm_acoes_sdr       == vw_crm_acoes WHERE lancado_por_sdr = 1
#     vw_crm_acoes_vendedor  == vw_crm_acoes WHERE vinculo_vendedor IS NOT NULL
#
# PEGADINHA CENTRAL: os dois recortes se SOBREPÕEM (uma ação lançada pelo SDR
# sobre um cliente que tem vendedor está nas duas). Na base atual são 598 ações
# = 154 (sdr) + 490 (vendedor) - 53 (nas duas) + 7 (em nenhuma das duas).
# Nunca somar o total de 'sdr' com o de 'vendedor' — para totais use
# escopo='todas'.
#
# Outras características confirmadas contra os dados:
#   - `ano`/`mes` são consistentes com `data_acao` em 100% das linhas (ao
#     contrário da coluna `registo` do NDC): pode-se agrupar por eles.
#   - Há ações com `data_acao` NO FUTURO (agenda de compromissos): são as
#     PENDENTE com data à frente. Consulta sem período inclui o futuro.
#   - `atrasada` = 1 só ocorre com status PENDENTE (é a pendência vencida).
#   - AUTOR != VENDEDOR. `autor_*` é quem registrou a ação no CRM;
#     `nom_vendedor` é o vendedor a que a ação foi atribuída (via `acao`,
#     `prospect` ou `carteira` — ver `vinculo_vendedor`). Podem divergir, e o
#     autor pode ser nulo em ações antigas. Filtre pelo que a pergunta pedir.
#   - `segmento` aqui é o segmento DO CLIENTE (com grafias inconsistentes:
#     'SEMENTES'/'SEMENTE', 'Fertilizantes'), não o de dim_produtos — por isso
#     o filtro é LIKE, não igualdade.
#   - Chaves batem com as dimensões do ERP: `cod_cliente` == dim_clientes.
#     sk_cliente e `cod_vendedor` == dim_vendedores.sk_vendedor (os nomes
#     conferem em 100% dos pares). Logo buscar_cliente/buscar_vendedor
#     resolvem os filtros por sk_*.
#   - GRUPO_NEGOCIO NÃO se aplica: as views não têm coluna `negocio` nem
#     produto. As funções abaixo deliberadamente ignoram essa env.
#   - MOTIVO da ação (desde 03/11/2026: prospeccao, relacionamento, pos_venda,
#     homologacao, envio_proposta, followup_proposta, fechamento,
#     followup_entrega; nulo nas anteriores) só existe na TABELA crm_acoes —
#     as views são de 24/08 e não o trazem. Vem por JOIN em crm_acoes.id ==
#     acao_id (casa em 100% das ações; o smoke test confere).
#   - O recorte 'sdr' segue o PERFIL ATUAL de quem registrou (autor_perfil =
#     'sdr'). Em dez/2026 a Camila passou a perfil 'vendedor' (SDR como
#     função extra) e as 420 ações dela saíram do recorte: 154 -> 84.
# ---------------------------------------------------------------------------

# Whitelist de views por escopo. São identificadores SQL (não parametrizáveis),
# então só a CHAVE vem do chamador — o nome da view é literal fixo.
_VIEWS_CRM_ACOES: dict[str, str] = {
    "todas": "vw_crm_acoes",
    "sdr": "vw_crm_acoes_sdr",
    "vendedor": "vw_crm_acoes_vendedor",
}

# Grupos temporais: ordenam por grupo ASC (linha do tempo), não por volume.
_TEMPORAIS_CRM = {"mes", "ano", "semana", "dia"}

# Observação é texto livre digitado no CRM (até ~1300 chars na base) e vai
# inteira para o contexto do modelo — cortar evita resposta inchada.
_MAX_OBSERVACAO_CRM = 500


def _view_crm_acoes(escopo: str) -> str:
    """Valida `escopo` ('todas'|'sdr'|'vendedor') e devolve o nome da view."""
    if escopo not in _VIEWS_CRM_ACOES:
        raise ValueError(
            f"escopo inválido: {escopo!r}. Opções: {sorted(_VIEWS_CRM_ACOES)}"
        )
    return _VIEWS_CRM_ACOES[escopo]


def _like_crm(termo: str) -> str:
    """Envolve o termo em % para busca parcial (a collation é case-insensitive)."""
    return f"%{termo}%"


def _where_crm_acoes(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    tipo_acao: Optional[str],
    status: Optional[str],
    apenas_atrasadas: bool,
    cliente: Optional[str],
    sk_cliente: Optional[int],
    vendedor: Optional[str],
    sk_vendedor: Optional[int],
    autor: Optional[str],
    perfil_autor: Optional[str],
    origem_cliente: Optional[str],
    status_cliente: Optional[str],
    potencial: Optional[str],
    segmento: Optional[str],
    uf: Optional[str],
    cidade: Optional[str],
    nota_minima: Optional[int],
    motivo: Optional[str] = None,
) -> tuple[list[str], list[Any]]:
    """Monta as cláusulas WHERE das views de ação do CRM (período por data_acao).

    `motivo` filtra a tabela crm_acoes (alias `c`), que as consultas juntam.
    """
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
    if apenas_atrasadas:
        clausulas.append("a.atrasada = 1")
    if cliente:
        clausulas.append("a.nom_cliente LIKE %s")
        params.append(_like_crm(cliente))
    if sk_cliente is not None:
        clausulas.append("a.cod_cliente = %s")
        params.append(int(sk_cliente))
    if vendedor:
        clausulas.append("a.nom_vendedor LIKE %s")
        params.append(_like_crm(vendedor))
    if sk_vendedor is not None:
        # cod_vendedor é varchar na view (100% dos valores são numéricos);
        # comparar como string evita coerção implícita do MySQL.
        clausulas.append("a.cod_vendedor = %s")
        params.append(str(int(sk_vendedor)))
    if autor:
        clausulas.append("a.autor_nome LIKE %s")
        params.append(_like_crm(autor))
    if perfil_autor:
        clausulas.append("a.autor_perfil = %s")
        params.append(perfil_autor)
    if origem_cliente:
        clausulas.append("a.origem_cliente = %s")
        params.append(origem_cliente)
    if status_cliente:
        clausulas.append("a.status_cliente = %s")
        params.append(status_cliente)
    if potencial:
        clausulas.append("a.potencial_cliente LIKE %s")
        params.append(_like_crm(potencial))
    if segmento:
        # Segmento DO CLIENTE, com grafias inconsistentes na base -> LIKE.
        clausulas.append("a.segmento LIKE %s")
        params.append(_like_crm(segmento))
    if uf:
        clausulas.append("a.uf = %s")
        params.append(uf)
    if cidade:
        clausulas.append("a.cidade LIKE %s")
        params.append(_like_crm(cidade))
    if nota_minima is not None:
        clausulas.append("a.nota_efetividade >= %s")
        params.append(int(nota_minima))
    if motivo:
        clausulas.append("c.motivo = %s")
        params.append(motivo)

    # WHERE vazio quebraria a query; 1=1 mantém a montagem uniforme.
    return clausulas or ["1 = 1"], params


def crm_acoes(
    escopo: str = "todas",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_atrasadas: bool = False,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    vendedor: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    autor: Optional[str] = None,
    perfil_autor: Optional[str] = None,
    origem_cliente: Optional[str] = None,
    status_cliente: Optional[str] = None,
    potencial: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    nota_minima: Optional[int] = None,
    motivo: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Ações do CRM comercial, uma a uma (com a observação do vendedor/SDR).

    `escopo`: 'todas' (vw_crm_acoes), 'sdr' (lançadas pelo pré-vendas) ou
    'vendedor' (com vendedor atribuído). Os dois recortes se sobrepõem — ver
    a nota da seção. Período por `data_acao`; sem período, inclui as ações
    AGENDADAS no futuro. `apenas_atrasadas` traz só pendências vencidas.
    tipo_acao: ligacao|whatsapp|visita|proposta|followup|email|reuniao|
    reuniao_online|outro. status: REALIZADA|PENDENTE. `observacao` vem
    truncada. `motivo` e `plano_id` vêm da tabela crm_acoes (ver a seção).
    """
    view = _view_crm_acoes(escopo)
    clausulas, params = _where_crm_acoes(
        data_inicio, data_fim, tipo_acao, status, apenas_atrasadas,
        cliente, sk_cliente, vendedor, sk_vendedor, autor, perfil_autor,
        origem_cliente, status_cliente, potencial, segmento, uf, cidade,
        nota_minima, motivo,
    )
    params.extend([limite, max(0, int(offset))])

    sql = f"""
        SELECT
            a.acao_id,
            a.data_acao,
            a.semana_inicio,
            a.tipo_acao,
            a.tipo_acao_label,
            a.status,
            a.atrasada,
            a.nota_efetividade,
            a.nota_efetividade_label,
            a.origem_cliente,
            a.cod_cliente                   AS sk_cliente,
            a.prospect_id,
            a.nom_cliente,
            a.segmento                      AS segmento_cliente,
            a.cidade,
            a.uf,
            a.status_cliente,
            a.potencial_cliente,
            a.dias_desde_ultimo,
            a.faturamento_24m,
            a.prospect_status,
            a.vinculo_vendedor,
            -- varchar na view, sempre numérico: devolve inteiro para
            -- casar com o sk_vendedor das demais tools do ERP.
            CAST(a.cod_vendedor AS SIGNED)  AS sk_vendedor,
            a.nom_vendedor,
            a.nom_vendedor_carteira,
            a.autor_nome,
            a.autor_perfil,
            a.lancado_por_sdr,
            a.criado_em,
            c.motivo,
            a.plano_id,
            LEFT(a.observacao, {_MAX_OBSERVACAO_CRM}) AS observacao
        FROM {view} a
        LEFT JOIN crm_acoes c ON c.id = a.acao_id
        WHERE {' AND '.join(clausulas)}
        ORDER BY a.data_acao DESC, a.acao_id DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de ações do CRM. As expressões são
# literais fixas (NUNCA input do chamador) — só a CHAVE é validada.
_GRUPOS_CRM_ACOES: dict[str, str] = {
    "mes": "CONCAT(a.ano,'-',LPAD(a.mes,2,'0'))",
    "ano": "a.ano",
    "semana": "a.semana_inicio",
    "dia": "a.data_acao",
    "tipo_acao": "a.tipo_acao_label",
    "status": "a.status",
    "vendedor": "a.nom_vendedor",
    "autor": "a.autor_nome",
    "perfil_autor": "a.autor_perfil",
    "vinculo": "a.vinculo_vendedor",
    "cliente": "a.nom_cliente",
    "origem_cliente": "a.origem_cliente",
    "status_cliente": "a.status_cliente",
    "potencial": "a.potencial_cliente",
    "segmento": "a.segmento",
    "uf": "a.uf",
    "cidade": "a.cidade",
    "nota": "a.nota_efetividade_label",
    "motivo": "c.motivo",
}


def crm_resumo_acoes(
    escopo: str = "todas",
    agrupar_por: str = "tipo_acao",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_atrasadas: bool = False,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    vendedor: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    autor: Optional[str] = None,
    perfil_autor: Optional[str] = None,
    origem_cliente: Optional[str] = None,
    status_cliente: Optional[str] = None,
    potencial: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    nota_minima: Optional[int] = None,
    motivo: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Ações do CRM comercial agregadas: produtividade e quebra por status.

    Devolve por grupo: total, realizadas, pendentes, atrasadas, agendadas (data
    futura), `alvos_distintos` (clientes/prospects diferentes tocados), nota
    média de efetividade e a primeira/última ação do grupo. `escopo` e demais
    filtros são idênticos aos de `crm_acoes`.
    """
    view = _view_crm_acoes(escopo)
    if agrupar_por not in _GRUPOS_CRM_ACOES:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_CRM_ACOES)}"
        )
    col_grupo = _GRUPOS_CRM_ACOES[agrupar_por]

    clausulas, params = _where_crm_acoes(
        data_inicio, data_fim, tipo_acao, status, apenas_atrasadas,
        cliente, sk_cliente, vendedor, sk_vendedor, autor, perfil_autor,
        origem_cliente, status_cliente, potencial, segmento, uf, cidade,
        nota_minima, motivo,
    )
    ordem = "grupo ASC" if agrupar_por in _TEMPORAIS_CRM else "total DESC"
    params.append(limite)

    # O "alvo" da ação é um cliente do ERP OU um prospect: a identidade
    # distinta combina a origem com a chave correspondente.
    sql = f"""
        SELECT
            {col_grupo}                                       AS grupo,
            COUNT(*)                                          AS total,
            CAST(SUM(a.status = 'REALIZADA') AS SIGNED)       AS realizadas,
            CAST(SUM(a.status = 'PENDENTE') AS SIGNED)        AS pendentes,
            CAST(SUM(a.atrasada = 1) AS SIGNED)               AS atrasadas,
            CAST(SUM(a.data_acao > CURDATE()) AS SIGNED)      AS agendadas,
            COUNT(DISTINCT CONCAT(a.origem_cliente, ':',
                  COALESCE(a.cod_cliente, a.prospect_id)))    AS alvos_distintos,
            CAST(COUNT(a.nota_efetividade) AS SIGNED)         AS com_nota,
            ROUND(AVG(a.nota_efetividade), 2)                 AS nota_media,
            MIN(a.data_acao)                                  AS primeira_acao,
            MAX(a.data_acao)                                  AS ultima_acao
        FROM {view} a
        LEFT JOIN crm_acoes c ON c.id = a.acao_id
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# --- Ordens de produção (fato_ordens_producao) --------------------------------
#
# Tabela escrita pelo ETLLakehouseOP (C:\ETL\lakehouse_tracking\etl_op.py,
# ciclo de segundos) e COMPARTILHADA com o app de corte. Grão: uma OP (num_op é
# PK). Janela do ETL: dat_producao >= 2025-01-01 — não há histórico anterior.
# Pegadinhas (confirmadas contra os dados em 17/11/2026, filial 63_1):
#   - `qtd_produzir` é a quantidade PROGRAMADA da OP, não o produzido apontado,
#     e a base NÃO traz unidade de medida: somar entre materiais diferentes
#     (tecido, alça, cadarço, bobina) mistura unidades. Por isso o resumo
#     devolve `materiais_distintos` — com mais de 1, a soma não é volume físico.
#   - `status_op`: A e P = ativas (critério do app de corte); C e F =
#     encerradas; há nulos. O significado exato de P e C não está documentado
#     na origem — por isso o filtro é por situação (ativas|encerradas).
#   - `cod_material` == dim_produtos.sk_produto (100% das OPs da 63_1 casam):
#     o filtro por produto usa o mesmo sk_produto de buscar_produto_por_nome.
#   - `dat_producao` é a data programada; `dat_carga` é a da última carga ETL.

_STATUS_OP: dict[str, tuple[str, ...]] = {
    "ativas": ("A", "P"),
    "encerradas": ("C", "F"),
}

JOIN_PRODUTO_OP = "LEFT JOIN dim_produtos p ON p.sk_produto = f.cod_material"


def _where_ordens_producao(
    filial: str,
    data_inicio: Optional[date],
    data_fim: Optional[date],
    situacao: Optional[str],
    sk_produto: Optional[int],
) -> tuple[list[str], list[Any]]:
    """Cláusulas WHERE comuns ao detalhe e ao resumo de ordens de produção."""
    if situacao is not None and situacao not in _STATUS_OP:
        raise ValueError(
            f"situacao inválida: {situacao!r}. Opções: {sorted(_STATUS_OP)}"
        )
    clausulas: list[str] = ["f.sk_filial = %s"]
    params: list[Any] = [filial]
    _aplicar_periodo("dat_producao", data_inicio, data_fim, clausulas, params)
    if situacao is not None:
        status = _STATUS_OP[situacao]
        clausulas.append(f"f.status_op IN ({', '.join(['%s'] * len(status))})")
        params.extend(status)
    if sk_produto is not None:
        clausulas.append("f.cod_material = %s")
        params.append(sk_produto)
    return clausulas, params


def ordens_producao(
    filial: str,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    situacao: Optional[str] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Ordens de produção de uma filial, OP a OP (mais recentes primeiro).

    Período sobre dat_producao (data programada). `situacao`: 'ativas' (A/P)
    ou 'encerradas' (C/F); None traz todas, inclusive status nulo.
    `sk_produto` filtra o material (== cod_material). `offset` pagina.
    """
    clausulas, params = _where_ordens_producao(
        filial, data_inicio, data_fim, situacao, sk_produto
    )
    params.append(limite)
    params.append(max(0, int(offset)))

    sql = f"""
        SELECT
            f.num_op,
            f.dat_producao,
            f.status_op,
            f.cod_material         AS sk_produto,
            f.des_geral            AS material,
            p.linha_produto,
            p.grupo_negocio,
            f.qtd_produzir,
            f.tipo_op,
            f.op_origem,
            f.item_op_origem,
            f.dat_carga
        FROM fato_ordens_producao f
        {JOIN_PRODUTO_OP}
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.dat_producao DESC, f.num_op DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de produção (mesma disciplina das outras:
# só a CHAVE é validada; as expressões são literais fixas).
_GRUPOS_PRODUCAO: dict[str, str] = {
    "material": "f.des_geral",
    "linha": "p.linha_produto",
    "negocio": "p.grupo_negocio",
    "status": "f.status_op",
    "mes": "DATE_FORMAT(f.dat_producao, '%%Y-%%m')",
}


def resumo_producao(
    filial: str,
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "material",
    situacao: Optional[str] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Ordens de produção de uma filial agregadas num período (dat_producao).

    `agrupar_por`: 'material'|'linha'|'negocio'|'status'|'mes'. Devolve por
    grupo: qtd de OPs, ativas (A/P), encerradas (C/F), `qtd_programada`
    (Σ qtd_produzir), `materiais_distintos` e a 1ª/última data programada,
    da maior quantidade para a menor. Com `materiais_distintos` > 1 a
    quantidade soma unidades diferentes — não é volume físico.
    """
    if agrupar_por not in _GRUPOS_PRODUCAO:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_PRODUCAO)}"
        )
    col_grupo = _GRUPOS_PRODUCAO[agrupar_por]
    clausulas, params = _where_ordens_producao(
        filial, data_inicio, data_fim, situacao, sk_produto
    )
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo}                                        AS grupo,
            COUNT(*)                                           AS qtd_ops,
            CAST(SUM(f.status_op IN ('A', 'P')) AS SIGNED)     AS ativas,
            CAST(SUM(f.status_op IN ('C', 'F')) AS SIGNED)     AS encerradas,
            ROUND(SUM(f.qtd_produzir), 2)                      AS qtd_programada,
            COUNT(DISTINCT f.cod_material)                     AS materiais_distintos,
            MIN(f.dat_producao)                                AS primeira_data,
            MAX(f.dat_producao)                                AS ultima_data
        FROM fato_ordens_producao f
        {JOIN_PRODUTO_OP}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY qtd_programada DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()
