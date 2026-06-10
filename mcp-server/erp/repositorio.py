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

import logging
import os
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor

GRUPO_NEGOCIO = os.environ.get("GRUPO_NEGOCIO", "").strip()

logger = logging.getLogger("erp.repositorio")

# Limite padrão de linhas devolvidas, para evitar respostas gigantes ao MCP.
LIMITE_PADRAO = 200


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
    status: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Consulta base de pedidos (fato_pedidos) com dimensões resolvidas.

    Filtros são todos opcionais e combináveis. Período usa data_emissao.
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
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def listar_cotacoes(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    status: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Consulta base de cotações (fato_cotacoes) com dimensões resolvidas.

    Período usa data_inclusao.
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
    if status is not None:
        clausulas.append("f.status_cotacao = %s")
        params.append(status)
    if GRUPO_NEGOCIO:
        # fato_cotacoes tem coluna `negocio` própria (classificação comercial);
        # filtramos nela, não em dim_produtos. Ver nota no docstring do módulo.
        clausulas.append("f.negocio = %s")
        params.append(GRUPO_NEGOCIO)

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)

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
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def listar_faturamento(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sk_cliente: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Consulta base de faturamento (fato_faturamento) com dimensões resolvidas.

    Período usa data_faturamento.
    """
    clausulas: list[str] = []
    params: list[Any] = []

    _aplicar_periodo("data_faturamento", data_inicio, data_fim, clausulas, params)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if GRUPO_NEGOCIO:
        # fato_faturamento NÃO tem coluna `negocio`; só dá para escopar pela
        # classificação do produto. Ver nota no docstring do módulo.
        clausulas.append("p.grupo_negocio = %s")
        params.append(GRUPO_NEGOCIO)

    where = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(limite)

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
        LIMIT %s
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


# ---------------------------------------------------------------------------
# Tools especializadas (construídas sobre as consultas base acima).
# São estas que o MCP server expõe como tools nomeadas ao Claude Cowork.
# ---------------------------------------------------------------------------

def cotacoes_abertas(
    sk_vendedor: Optional[int] = None,
    temperatura: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Cotações em aberto (situacao = 'ABERTO'), priorizadas por temperatura.

    'Aberta' = aguardando fechamento. Ordena QUENTE > MORNO > FRIO > NULO e,
    dentro de cada nível, da mais recente para a mais antiga — para o diretor
    ver primeiro o que está quente e pendente. Respeita o escopo GRUPO_NEGOCIO
    via fato_cotacoes.negocio (coluna comercial própria da fato).
    """
    clausulas: list[str] = ["f.situacao = %s"]
    params: list[Any] = ["ABERTO"]

    if sk_vendedor is not None:
        clausulas.append("f.sk_vendedor = %s")
        params.append(sk_vendedor)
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
    sk_vendedor: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Pedidos emitidos num período (data_emissao). Wrapper sobre listar_pedidos.

    O período é obrigatório (é o propósito da tool). `apenas_pendentes=True`
    filtra status_pedido = 'PENDENTE' — útil para "o que ainda não foi
    atendido". Herda o escopo GRUPO_NEGOCIO de listar_pedidos.
    """
    return listar_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_vendedor=sk_vendedor,
        status="PENDENTE" if apenas_pendentes else None,
        limite=limite,
    )


# Whitelist de agrupamentos do resumo de faturamento. As expressões são
# literais fixas (NUNCA input do usuário) — só a CHAVE é validada contra este
# dict, então não há risco de injeção ao montar o GROUP BY dinamicamente.
# DATE_FORMAT usa %% porque a query é parametrizada (pymysql escapa % literal).
_GRUPOS_FATURAMENTO: dict[str, tuple[str, str]] = {
    "vendedor": ("v.nome_vendedor",
                 "LEFT JOIN dim_vendedores v ON v.sk_vendedor = f.sk_vendedor"),
    "cliente": ("c.nome_cliente",
                "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "segmento": ("c.segmento",
                 "LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente"),
    "mes": ("DATE_FORMAT(f.data_faturamento, '%%Y-%%m')", ""),
}


def resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "vendedor",
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Faturamento agregado num período, somando vlr_faturado por dimensão.

    `agrupar_por`: 'vendedor' | 'cliente' | 'segmento' | 'mes'. Devolve, por
    grupo, qtd de notas, total faturado e total bruto, ordenado do maior total
    para o menor. Respeita GRUPO_NEGOCIO via dim_produtos.grupo_negocio (a fato
    de faturamento não tem coluna `negocio` própria — ver nota do módulo).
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
            {col_grupo}                  AS grupo,
            COUNT(*)                     AS qtd_notas,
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
