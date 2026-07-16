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

Estas são as consultas-BASE (genéricas, com filtros opcionais). As tools
especializadas do MCP (cotacoes_abertas, pedidos_periodo, resumo_faturamento)
serão construídas sobre estas em etapa seguinte.
"""

import calendar
import logging
import os
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor

GRUPO_NEGOCIO = os.environ.get("GRUPO_NEGOCIO", "").strip()

logger = logging.getLogger("erp.repositorio")

# Limite padrão de linhas devolvidas, para evitar respostas gigantes ao MCP.
LIMITE_PADRAO = 200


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
    """Acrescenta filtro de período (>=, <=) às cláusulas WHERE, se informado."""
    if data_inicio is not None:
        clausulas.append(f"f.{coluna_data} >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append(f"f.{coluna_data} <= %s")
        params.append(data_fim)


def listar_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    status: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Consulta base de pedidos (fato_pedidos) com dimensões resolvidas.

    Filtros são todos opcionais e combináveis. Período usa data_emissao.
    `segmento` filtra pelo segmento DO PRODUTO (dim_produtos.segmento). `offset`
    pagina (use com `limite` para varrer além do teto por chamada). Resolva
    nomes em sk_* antes com buscar_*_por_nome.
    """
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_emissao", data_inicio, data_fim, clausulas, params)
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
    if GRUPO_NEGOCIO:
        # fato_pedidos NÃO tem coluna `negocio`; só dá para escopar pela
        # classificação do produto. Ver nota no docstring do módulo.
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)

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
            p.descricao            AS produto,
            f.qtd_pedido,
            f.qtd_pendente,
            f.vlr_total_pedido,
            f.vlr_total_pendente,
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
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Consulta base de cotações (fato_cotacoes) com dimensões resolvidas.

    Período usa data_inclusao. Todos os filtros são opcionais e combináveis:
    `status` (status_cotacao), `situacao` (ex.: 'ABERTO'), `temperatura`
    ('QUENTE'|'MORNO'|'FRIO'|'NULO'). `offset` pagina. Resolva nomes em sk_* antes.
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
            f.temperatura,
            f.negocio,
            f.segmento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.qtd_cotacao,
            f.vlr_total_cotacao,
            f.vlr_mc_total,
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
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Consulta base de faturamento (fato_faturamento) com dimensões resolvidas.

    Período usa data_faturamento. Filtros opcionais e combináveis; `segmento`
    filtra pelo segmento DO PRODUTO (dim_produtos.segmento); `offset` pagina.
    Resolva nomes em sk_* antes com buscar_*_por_nome.
    """
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_faturamento", data_inicio, data_fim, clausulas, params)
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
    if GRUPO_NEGOCIO:
        # fato_faturamento NÃO tem coluna `negocio`; só dá para escopar pela
        # classificação do produto. Ver nota no docstring do módulo.
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)
    params.append(max(0, int(offset)))

    sql = f"""
        SELECT
            f.numero_nota,
            f.serie_nota,
            f.data_faturamento,
            c.nome_cliente,
            v.nome_vendedor,
            p.descricao            AS produto,
            f.quantidade,
            f.vlr_faturado,
            f.vlr_bruto,
            f.tipo_operacao,
            f.cidade,
            f.uf
        FROM fato_faturamento f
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
            f.qtd_cotacao,
            f.vlr_total_cotacao,
            f.vlr_mc_total,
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
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Pedidos emitidos num período (data_emissao). Wrapper sobre listar_pedidos.

    O período é obrigatório (é o propósito da tool). `apenas_pendentes=True`
    filtra status_pedido = 'PENDENTE' — útil para "o que ainda não foi
    atendido". Filtros de cliente/vendedor/produto/`segmento` (de produto) são
    opcionais; `offset` pagina. Herda o escopo GRUPO_NEGOCIO de listar_pedidos.
    """
    return listar_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        status="PENDENTE" if apenas_pendentes else None,
        limite=limite,
        offset=offset,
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
) -> list[dict]:
    """Faturamento agregado num período, somando quantidade e vlr_faturado.

    `agrupar_por`: 'vendedor'|'cliente'|'segmento'|'produto'|'linha'|'uf'|'mes'.
    Devolve, por grupo, qtd de notas, **quantidade (volume)**, total faturado e
    total bruto, ordenado do maior total para o menor. Filtros opcionais por
    cliente/vendedor/produto e `segmento` (do produto). Respeita GRUPO_NEGOCIO
    via dim_produtos.grupo_negocio (a fato de faturamento não tem coluna
    `negocio` própria — ver nota do módulo).
    """
    if agrupar_por not in _GRUPOS_FATURAMENTO:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. "
            f"Opções: {sorted(_GRUPOS_FATURAMENTO)}"
        )
    col_grupo, join_grupo = _GRUPOS_FATURAMENTO[agrupar_por]

    joins: list[str] = []
    if join_grupo:
        joins.append(join_grupo)

    clausulas = ["f.data_faturamento >= %s", "f.data_faturamento <= %s"]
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
        join_produto = "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"
        if join_produto not in joins:
            joins.append(join_produto)
        clausulas.append("p.segmento = %s")
        params.append(segmento)

    if GRUPO_NEGOCIO:
        join_produto = "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"
        if join_produto not in joins:
            joins.append(join_produto)
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)

    params.append(limite)
    joins_sql = "\n        ".join(joins)

    sql = f"""
        SELECT
            {col_grupo}                   AS grupo,
            COUNT(*)                      AS qtd_notas,
            ROUND(SUM(f.quantidade), 2)   AS quantidade,
            ROUND(SUM(f.vlr_faturado), 2) AS total_faturado,
            ROUND(SUM(f.vlr_bruto), 2)    AS total_bruto
        FROM fato_faturamento f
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
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Cotações incluídas num período (data_inclusao) — TODAS, não só as abertas.

    Wrapper sobre listar_cotacoes. Use para cotações fechadas/ganhas/perdidas,
    histórico e recortes por status/situação/temperatura/cliente/vendedor/
    produto; `offset` pagina. Herda o escopo GRUPO_NEGOCIO (fato_cotacoes.negocio).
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
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Faturamento NOTA A NOTA num período (data_faturamento).

    Wrapper sobre listar_faturamento — devolve as notas individuais (numero_nota,
    cliente, produto, quantidade, valores), não o agregado do resumo_faturamento.
    Filtros opcionais por cliente/vendedor/produto/`segmento` (de produto);
    `offset` pagina. Herda o escopo GRUPO_NEGOCIO (dim_produtos.grupo_negocio).
    """
    return listar_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        limite=limite,
        offset=offset,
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
) -> list[dict]:
    """Pedidos agregados num período (data_emissao), somando valor e quantidade.

    `agrupar_por`: 'vendedor'|'cliente'|'segmento'|'produto'|'linha'|'status'|
    'uf'|'mes'. Devolve por grupo: qtd de linhas de pedido, qtd total, valor
    total do pedido, valor pendente e margem total, do maior valor para o menor.
    Filtros opcionais por cliente/vendedor/produto e `segmento` (do produto).
    Escopo GRUPO_NEGOCIO via dim_produtos.grupo_negocio (fato_pedidos não tem
    `negocio` próprio).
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

    clausulas = ["f.data_emissao >= %s", "f.data_emissao <= %s"]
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
        join_produto = "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"
        if join_produto not in joins:
            joins.append(join_produto)
        clausulas.append("p.segmento = %s")
        params.append(segmento)

    if GRUPO_NEGOCIO:
        join_produto = "LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto"
        if join_produto not in joins:
            joins.append(join_produto)
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)

    params.append(limite)
    joins_sql = "\n        ".join(joins)

    sql = f"""
        SELECT
            {col_grupo}                          AS grupo,
            COUNT(*)                             AS qtd_linhas,
            ROUND(SUM(f.qtd_pedido), 2)          AS qtd_total,
            ROUND(SUM(f.vlr_total_pedido), 2)    AS total_pedido,
            ROUND(SUM(f.vlr_total_pendente), 2)  AS total_pendente,
            ROUND(SUM(f.vlr_total_margem), 2)    AS total_margem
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
    'temperatura'|'status'|'situacao'|'uf'|'mes'. Devolve por grupo: qtd de
    cotações, qtd total, valor total cotado e margem de contribuição total, do
    maior valor para o menor. Filtros opcionais por cliente/vendedor/produto.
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

    clausulas = ["f.data_inclusao >= %s", "f.data_inclusao <= %s"]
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
            ROUND(SUM(f.qtd_cotacao), 2)       AS qtd_total,
            ROUND(SUM(f.vlr_total_cotacao), 2) AS total_cotado,
            ROUND(SUM(f.vlr_mc_total), 2)      AS total_mc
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
    clausulas = ["f.data_amostra >= %s", "f.data_amostra <= %s"]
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
    clausulas = ["f.data_emissao >= %s", "f.data_emissao <= %s"]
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
