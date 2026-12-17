"""RC Genética (filial 66_1): pedidos de gado com a situação tirada das notas.

A RC Genética é a pecuária do grupo: gado bovino (genética), esterco e, desde
abr/2026, leite a granel vendido à Vera Food. Está na mesma gold do ERP, mas
todo produto dela é OUTROS no cadastro, então some nas tools do escopo BAG. As
tools `rcgenetica_*` trocam o escopo pela filial, como as `propack_*`: a
filial é constante do servidor (FILIAL_RC_GENETICA), nunca input do modelo.
O faturamento usa as consultas de sempre do repositório com `filial`; só os
pedidos têm consulta própria, por causa da primeira pegadinha.

Pegadinhas (confirmadas contra os dados em 16/12/2026):
- **O ERP não baixa os pedidos da RC.** Nas 102 linhas de pedido que têm nota,
  `qtd_faturada` é 0 e o status é PENDENTE, embora a nota cubra o pedido
  inteiro. `status_pedido`, `qtd_pendente`, `vlr_total_pendente` e
  `pct_atendimento` da fato_pedidos não servem aqui (a carteira "pendente"
  seria R$ 13,4 mi, quase tudo já faturado). A situação vem das notas, pelo
  vínculo `sk_pedido_origem` + `sk_produto`: 'faturado' (notas ≥ pedido),
  'parcial' ou 'sem_nota'. Sem nota NÃO quer dizer em aberto: há pedidos
  antigos que podem ter sido cancelados sem baixa (16 linhas, R$ 1,8 mi, quase
  todas de 2024-2025).
- **As notas vêm das duas fatos.** A Vera Food (sk 7) é do grupo: o pedido
  dela fica na fato_pedidos, mas a nota vai para a fato_faturamento_interno
  (o lote de 249 cabeças de dez/2023, R$ 3,4 mi).
- **Sem custo.** Nenhuma linha da RC tem CPV; a margem que o ERP grava é o
  preço. A margem não sai nos pedidos, e no faturamento a regra de filial do
  repositório (`_margem`) a anula.
- **Unidades misturadas:** gado em cabeças (UNIDADE), esterco em kg, leite em
  litros (só no interno). `qtd_*` só é volume dentro de um produto.
- Um vendedor só (VENDA DIRETA); os clientes são quase todos pessoas físicas.
- 44 notas (R$ 1,7 mi, 2022 em diante) apontam para pedidos que não estão na
  fato_pedidos: aparecem no faturamento, não nos pedidos.
O smoke test (seção 41) guarda as premissas do vínculo e do custo.
"""

import logging
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor
from .repositorio import FILIAL_RC_GENETICA, LIMITE_PADRAO

logger = logging.getLogger("erp.rc_genetica")

# Quantidade faturada e valor por item de pedido, somando terceiros e
# interno. Os dois conjuntos de clientes são disjuntos (o smoke test do
# faturamento interno guarda isso), então a soma não duplica nota.
_NOTAS = """
    SELECT t.sk_pedido_origem, t.sk_produto,
           SUM(t.quantidade)       AS qtd_nf,
           SUM(t.vlr_faturado)     AS vlr_nf,
           COUNT(*)                AS notas,
           MAX(t.data_faturamento) AS ultima_nota
    FROM (
        SELECT sk_pedido_origem, sk_produto, quantidade, vlr_faturado, data_faturamento
        FROM fato_faturamento
        WHERE sk_filial = %s AND sk_pedido_origem IS NOT NULL
        UNION ALL
        SELECT sk_pedido_origem, sk_produto, quantidade, vlr_faturado, data_faturamento
        FROM fato_faturamento_interno
        WHERE sk_filial = %s AND sk_pedido_origem IS NOT NULL
    ) t
    GROUP BY t.sk_pedido_origem, t.sk_produto
"""

_FROM = f"""
    FROM fato_pedidos f
    LEFT JOIN ({_NOTAS}) n
           ON n.sk_pedido_origem = f.sk_pedido AND n.sk_produto = f.sk_produto
    LEFT JOIN dim_clientes c ON c.sk_cliente = f.sk_cliente
    LEFT JOIN dim_produtos p ON p.sk_produto = f.sk_produto
"""

SITUACOES = ("faturado", "parcial", "sem_nota")

_SITUACAO = (
    "CASE WHEN n.qtd_nf IS NULL THEN 'sem_nota' "
    "WHEN n.qtd_nf >= f.qtd_pedido THEN 'faturado' ELSE 'parcial' END"
)

# Parte do pedido ainda sem nota (fração da quantidade), nunca negativa: há
# pedido com nota acima do pedido (esterco, 3x a quantidade).
_FRACAO_SEM_NOTA = "GREATEST(1 - COALESCE(n.qtd_nf, 0) / f.qtd_pedido, 0)"
_SEM_NOTA_RS = f"f.vlr_total_pedido * {_FRACAO_SEM_NOTA}"

# Whitelist de agrupamentos: só a CHAVE vem do chamador.
_GRUPOS_PEDIDOS: dict[str, str] = {
    "cliente": "c.nome_cliente",
    "produto": "p.descricao",
    "linha": "p.linha_produto",
    "uf": "f.uf",
    "mes": "DATE_FORMAT(f.data_emissao, '%%Y-%%m')",
    "ano": "YEAR(f.data_emissao)",
    "situacao": _SITUACAO,
}

_AGREGADOS = f"""
    COUNT(DISTINCT f.sk_pedido)                    AS pedidos,
    COUNT(*)                                       AS linhas,
    ROUND(SUM(f.qtd_pedido), 2)                    AS qtd_pedida,
    ROUND(SUM(f.vlr_total_pedido), 2)              AS total_pedido,
    ROUND(SUM(COALESCE(n.qtd_nf, 0)), 2)           AS qtd_faturada_nf,
    ROUND(SUM(COALESCE(n.vlr_nf, 0)), 2)           AS total_faturado_nf,
    ROUND(SUM({_SEM_NOTA_RS}), 2)                  AS total_sem_nota,
    SUM(n.qtd_nf IS NULL)                          AS linhas_sem_nota,
    ROUND(1 - SUM({_SEM_NOTA_RS})
              / NULLIF(SUM(f.vlr_total_pedido), 0), 4) AS pct_faturado
"""


def _where(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    situacao: Optional[str],
    sk_cliente: Optional[int],
    sk_produto: Optional[int],
    sk_pedido: Optional[int],
) -> tuple[str, list[Any]]:
    """WHERE dos pedidos da RC + params (já com os dois da subconsulta de notas)."""
    params: list[Any] = [FILIAL_RC_GENETICA, FILIAL_RC_GENETICA, FILIAL_RC_GENETICA]
    clausulas = ["f.sk_filial = %s"]
    if data_inicio is not None:
        clausulas.append("f.data_emissao >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        # data_emissao tem hora: o fim do período vai até o fim do dia.
        clausulas.append("f.data_emissao < DATE_ADD(%s, INTERVAL 1 DAY)")
        params.append(data_fim)
    if situacao is not None:
        if situacao not in SITUACOES:
            raise ValueError(f"situacao inválida: {situacao!r}. Opções: {list(SITUACOES)}")
        clausulas.append(f"{_SITUACAO} = %s")
        params.append(situacao)
    if sk_cliente is not None:
        clausulas.append("f.sk_cliente = %s")
        params.append(sk_cliente)
    if sk_produto is not None:
        clausulas.append("f.sk_produto = %s")
        params.append(sk_produto)
    if sk_pedido is not None:
        clausulas.append("f.sk_pedido = %s")
        params.append(sk_pedido)
    return "WHERE " + " AND ".join(clausulas), params


def rc_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    situacao: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """Pedidos da RC linha a linha, com a situação pelas notas. Devolve (linhas, no_filtro).

    `situacao`: 'faturado' | 'parcial' | 'sem_nota'. Cada linha traz a
    quantidade e o valor das notas do item (`qtd_faturada_nf`,
    `vlr_faturado_nf`, `notas`, `ultima_nota`) e `vlr_sem_nota` (parte do
    pedido sem nota, proporcional à quantidade). Mais recentes primeiro.
    """
    where, params = _where(data_inicio, data_fim, situacao, sk_cliente, sk_produto, sk_pedido)
    sql = f"""
        SELECT
            f.sk_pedido,
            f.data_emissao,
            f.data_prevista_entrega,
            {_SITUACAO}                     AS situacao,
            f.sk_cliente,
            c.nome_cliente,
            f.sk_produto,
            p.descricao                     AS produto,
            p.linha_produto                 AS linha,
            f.qtd_pedido,
            f.vlr_unitario,
            f.vlr_total_pedido,
            n.qtd_nf                        AS qtd_faturada_nf,
            n.vlr_nf                        AS vlr_faturado_nf,
            n.notas,
            n.ultima_nota,
            ROUND({_SEM_NOTA_RS}, 2)        AS vlr_sem_nota,
            f.tipo_operacao,
            f.cidade,
            f.uf,
            COUNT(*) OVER ()                AS no_filtro
        {_FROM}
        {where}
        ORDER BY f.data_emissao DESC, f.sk_pedido, f.sk_produto
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cur:
        cur.execute(sql, [*params, int(limite), max(0, int(offset))])
        linhas = cur.fetchall()
        if linhas:
            no_filtro = int(linhas[0]["no_filtro"])
        else:
            # Página além do fim: a window function não devolve nada; conta à parte.
            cur.execute(f"SELECT COUNT(*) AS n {_FROM} {where}", params)
            no_filtro = int(cur.fetchone()["n"])
    for linha in linhas:
        linha.pop("no_filtro", None)
    return linhas, no_filtro


def rc_resumo_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupar_por: str = "ano",
    situacao: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
) -> tuple[list[dict], dict]:
    """Pedidos da RC agregados, com o faturado pelas notas. Devolve (grupos, totais).

    `agrupar_por`: cliente | produto | linha | uf | mes | ano | situacao. Por
    grupo: pedidos distintos, linhas, qtd e valor pedidos, qtd e valor das
    notas, `total_sem_nota` (parte dos pedidos sem nota, proporcional à
    quantidade), `linhas_sem_nota` e `pct_faturado` (FRAÇÃO do VALOR pedido
    que já tem nota; por valor porque a quantidade mistura cabeças, kg e
    litros). `totais` = o filtro inteiro, independente do `limite`.
    """
    if agrupar_por not in _GRUPOS_PEDIDOS:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_PEDIDOS)}"
        )
    where, params = _where(data_inicio, data_fim, situacao, sk_cliente, sk_produto, None)
    ordem = "grupo" if agrupar_por in ("mes", "ano") else "total_pedido DESC"
    sql = f"""
        SELECT {_GRUPOS_PEDIDOS[agrupar_por]} AS grupo, {_AGREGADOS}
        {_FROM}
        {where}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cur:
        cur.execute(sql, [*params, int(limite)])
        linhas = cur.fetchall()
        cur.execute(f"SELECT {_AGREGADOS} {_FROM} {where}", params)
        totais = cur.fetchone()
    return linhas, totais
