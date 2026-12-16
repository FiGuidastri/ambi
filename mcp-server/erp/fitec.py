"""Fichas técnicas dos bags (FITEC) — tabelas fitec* do schema gold.

Origem: as planilhas de ficha técnica (uma por cliente, ex.: 'FITEC - KARINA
PLÁSTICOS.xlsx'), carregadas por um serviço que monitora a pasta e regrava a
ficha a cada alteração salva: dado quase em tempo real. NÃO vem do ETL do
lakehouse.

Só a parte TÉCNICA é exposta (decisão de 04/12/2026). O custo
(fitec_custo_*, vw_fitec_custo*) fica fora: a base atual cobre ~80% do peso,
com uma única data-base, e a ideia é recalculá-lo a partir das compras de
matéria-prima (fato_compras_entrada).

Tabelas: fitec (uma linha por ficha, na revisão vigente), fitec_formulacao
(componentes = lista de materiais), fitec_revisao (histórico de revisões),
fitec_materia_prima (cadastro de MP: grupo e unidade).

Pegadinhas (confirmadas contra os dados em 04/12/2026):
  - Todas as fichas são de BAG. `num_fitec` = 'CFN-' + número com pelo menos
    3 dígitos (CFN-009, CFN-053, CFN-1165); _num_fitec normaliza o que o
    modelo mandar ('53', 'cfn53'). O smoke test confere o padrão.
  - `cod_sistema` (varchar, sempre numérico, sem repetição) == sk_produto do
    ERP em ~91% das fichas; as demais não têm produto na dim_produtos. É o elo
    com pedidos/faturamento/cotações (a descrição do produto no ERP começa
    com o num_fitec).
  - `cod_cliente` da planilha NÃO é o sk_cliente (vazio em 75%, formato
    '023.0017') e não é exposto; `cliente` é o texto da planilha.
  - Pesos: peso_bag_vazio_kg = soma dos componentes sem embalagem (fecha em
    98% das fichas); peso_total_pc_kg inclui a embalagem rateada por peça.
    peso_kg do componente = quantidade × largura × altura × gramatura, com a
    gramatura em kg/m² (0,180 = 180 g/m²). As fórmulas da planilha
    (formula_peso/formula_altura, referências de célula) não saem.
  - fitec_revisao: data, número da revisão e solicitante vêm vazios em ~1/3
    das linhas (preenchimento manual); o filtro de período ignora as sem data.
  - GRUPO_NEGOCIO: não há fato para escopar; como tudo é BAG, não há conflito.
"""

import logging
import re
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor
from .repositorio import LIMITE_PADRAO, _like

logger = logging.getLogger("erp.fitec")

# sk_produto da ficha (cod_sistema é varchar na planilha, sempre numérico).
_SK_PRODUTO = "CAST(TRIM(fi.cod_sistema) AS UNSIGNED)"
JOIN_PRODUTO_FITEC = f"LEFT JOIN dim_produtos p ON p.sk_produto = {_SK_PRODUTO}"

# Ordem natural do número da ficha (texto ordenaria CFN-1000 antes de CFN-200).
_ORDEM_FICHA = "CAST(SUBSTRING(fi.num_fitec, 5) AS UNSIGNED)"

# Texto livre das revisões (até ~490 chars hoje) — corta para não inchar.
_MAX_ITENS_REVISADOS = 500


def _num_fitec(valor: str) -> str:
    """Normaliza o número da ficha: '53', 'cfn53', 'CFN-053' -> 'CFN-053'."""
    achado = re.search(r"\d+", str(valor))
    if not achado:
        raise ValueError(
            f"num_fitec inválido: {valor!r}. Use o número da ficha, ex.: 'CFN-053' ou '53'."
        )
    return f"CFN-{int(achado.group()):03d}"


def _executar(sql: str, params: list[Any]) -> list[dict]:
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _where(clausulas: list[str]) -> str:
    return f"WHERE {' AND '.join(clausulas)}" if clausulas else ""


# --- Fichas (cabeçalho) ------------------------------------------------------
def _where_fichas(
    num_fitec: Optional[str],
    produto: Optional[str],
    cliente: Optional[str],
    segmento: Optional[str],
    modelo: Optional[str],
    capacidade: Optional[str],
    sk_produto: Optional[int],
) -> tuple[list[str], list[Any]]:
    """Cláusulas comuns à lista de fichas e à contagem (alias fi + p)."""
    clausulas: list[str] = []
    params: list[Any] = []
    if num_fitec:
        clausulas.append("fi.num_fitec = %s")
        params.append(_num_fitec(num_fitec))
    if sk_produto is not None:
        clausulas.append(f"{_SK_PRODUTO} = %s")
        params.append(int(sk_produto))
    if produto:
        clausulas.append("(fi.produto LIKE %s OR p.descricao LIKE %s)")
        params.extend([_like(produto), _like(produto)])
    if cliente:
        clausulas.append("fi.cliente LIKE %s")
        params.append(_like(cliente))
    if segmento:
        clausulas.append("fi.segmento LIKE %s")
        params.append(_like(segmento))
    if modelo:
        clausulas.append("fi.modelo LIKE %s")
        params.append(_like(modelo))
    if capacidade:
        clausulas.append("fi.capacidade LIKE %s")
        params.append(_like(capacidade))
    return clausulas, params


def fitec_fichas(
    num_fitec: Optional[str] = None,
    produto: Optional[str] = None,
    cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    modelo: Optional[str] = None,
    capacidade: Optional[str] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Fichas técnicas (cabeçalho, revisão vigente), em ordem de número.

    Filtros opcionais e combináveis: `num_fitec` (exato, normalizado),
    `sk_produto` (produto do ERP), e por trecho: `produto` (descrição da
    ficha ou do ERP), `cliente`, `segmento`, `modelo` ('AMB-06'...),
    `capacidade` ('1.000 kg'). `offset` pagina.
    """
    clausulas, params = _where_fichas(
        num_fitec, produto, cliente, segmento, modelo, capacidade, sk_produto
    )
    params.extend([limite, max(0, int(offset))])
    sql = f"""
        SELECT
            fi.num_fitec,
            fi.revisao,
            fi.data_revisao,
            fi.cliente,
            fi.produto,
            {_SK_PRODUTO}          AS sk_produto,
            p.descricao            AS produto_erp,
            fi.segmento,
            fi.modelo,
            fi.medidas,
            fi.capacidade,
            fi.fator_seguranca,
            fi.cor,
            fi.peso_bag_vazio_kg,
            fi.peso_total_pc_kg,
            (SELECT COUNT(*) FROM fitec_formulacao fo
              WHERE fo.num_fitec = fi.num_fitec)  AS componentes,
            (SELECT COUNT(*) FROM fitec_revisao r
              WHERE r.num_fitec = fi.num_fitec)   AS revisoes_registradas,
            fi.arquivo_origem      AS planilha,
            fi.atualizado_em
        FROM fitec fi
        {JOIN_PRODUTO_FITEC}
        {_where(clausulas)}
        ORDER BY {_ORDEM_FICHA}
        LIMIT %s OFFSET %s
    """
    return _executar(sql, params)


def totais_fichas(
    num_fitec: Optional[str] = None,
    produto: Optional[str] = None,
    cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    modelo: Optional[str] = None,
    capacidade: Optional[str] = None,
    sk_produto: Optional[int] = None,
) -> dict:
    """Contagem do filtro inteiro de fitec_fichas (não só da página).

    `fichas`, quantas têm produto no ERP, clientes distintos (texto da
    planilha) e a última atualização vinda das planilhas.
    """
    clausulas, params = _where_fichas(
        num_fitec, produto, cliente, segmento, modelo, capacidade, sk_produto
    )
    sql = f"""
        SELECT
            COUNT(*)                                   AS fichas,
            CAST(SUM(p.sk_produto IS NOT NULL) AS SIGNED) AS fichas_com_produto_erp,
            COUNT(DISTINCT fi.cliente)                 AS clientes,
            MAX(fi.atualizado_em)                      AS ultima_atualizacao
        FROM fitec fi
        {JOIN_PRODUTO_FITEC}
        {_where(clausulas)}
    """
    linhas = _executar(sql, params)
    return linhas[0] if linhas else {}


# --- Formulação (lista de materiais) -----------------------------------------
def _where_formulacao(
    num_fitec: Optional[str],
    sk_produto: Optional[int],
    materia_prima: Optional[str],
    cod_mp: Optional[int],
    componente: Optional[str],
    cliente: Optional[str],
    incluir_embalagem: bool,
) -> tuple[list[str], list[Any]]:
    """Cláusulas comuns à formulação e à contagem (alias fo + fi).

    Exige um filtro que restrinja as fichas ou a matéria-prima: sem ele a
    resposta seria a base inteira (~17 mil componentes).
    """
    if not any([num_fitec, sk_produto is not None, materia_prima, cod_mp is not None, cliente]):
        raise ValueError(
            "Informe num_fitec, sk_produto, materia_prima, cod_mp ou cliente — "
            "sem filtro a formulação seria a base inteira."
        )
    clausulas: list[str] = []
    params: list[Any] = []
    if num_fitec:
        clausulas.append("fo.num_fitec = %s")
        params.append(_num_fitec(num_fitec))
    if sk_produto is not None:
        clausulas.append(f"{_SK_PRODUTO} = %s")
        params.append(int(sk_produto))
    if materia_prima:
        clausulas.append("fo.descricao_mp LIKE %s")
        params.append(_like(materia_prima))
    if cod_mp is not None:
        clausulas.append("fo.cod_mp = %s")
        params.append(int(cod_mp))
    if componente:
        clausulas.append("fo.componente LIKE %s")
        params.append(_like(componente))
    if cliente:
        clausulas.append("fi.cliente LIKE %s")
        params.append(_like(cliente))
    if not incluir_embalagem:
        clausulas.append("fo.is_embalagem = 0")
    return clausulas, params


def fitec_formulacao(
    num_fitec: Optional[str] = None,
    sk_produto: Optional[int] = None,
    materia_prima: Optional[str] = None,
    cod_mp: Optional[int] = None,
    componente: Optional[str] = None,
    cliente: Optional[str] = None,
    incluir_embalagem: bool = True,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Componentes (lista de materiais) das fichas, ficha a ficha e na ordem da planilha.

    Dois usos: a formulação de UMA ficha (`num_fitec` ou `sk_produto`) ou a
    busca inversa — quais fichas usam uma matéria-prima (`materia_prima` por
    trecho, ou `cod_mp`). `componente` filtra por trecho ('ALÇA', 'CORPO').
    """
    clausulas, params = _where_formulacao(
        num_fitec, sk_produto, materia_prima, cod_mp, componente, cliente,
        incluir_embalagem,
    )
    params.extend([limite, max(0, int(offset))])
    sql = f"""
        SELECT
            fo.num_fitec,
            fi.cliente,
            fi.produto,
            {_SK_PRODUTO}          AS sk_produto,
            fo.ordem,
            fo.componente,
            fo.cod_mp,
            fo.descricao_mp        AS materia_prima,
            m.grupo                AS grupo_mp,
            m.unidade              AS unidade_mp,
            fo.quantidade,
            fo.largura_m,
            fo.altura_m,
            fo.gramatura,
            fo.peso_kg,
            fo.is_embalagem
        FROM fitec_formulacao fo
        JOIN fitec fi ON fi.num_fitec = fo.num_fitec
        LEFT JOIN fitec_materia_prima m ON m.cod_mp = fo.cod_mp
        {_where(clausulas)}
        ORDER BY {_ORDEM_FICHA}, fo.ordem
        LIMIT %s OFFSET %s
    """
    return _executar(sql, params)


def totais_formulacao(
    num_fitec: Optional[str] = None,
    sk_produto: Optional[int] = None,
    materia_prima: Optional[str] = None,
    cod_mp: Optional[int] = None,
    componente: Optional[str] = None,
    cliente: Optional[str] = None,
    incluir_embalagem: bool = True,
) -> dict:
    """Contagem do filtro inteiro de fitec_formulacao: componentes, fichas e MPs distintas."""
    clausulas, params = _where_formulacao(
        num_fitec, sk_produto, materia_prima, cod_mp, componente, cliente,
        incluir_embalagem,
    )
    sql = f"""
        SELECT
            COUNT(*)                     AS componentes,
            COUNT(DISTINCT fo.num_fitec) AS fichas,
            COUNT(DISTINCT fo.cod_mp)    AS materias_primas
        FROM fitec_formulacao fo
        JOIN fitec fi ON fi.num_fitec = fo.num_fitec
        {_where(clausulas)}
    """
    linhas = _executar(sql, params)
    return linhas[0] if linhas else {}


# --- Revisões ----------------------------------------------------------------
def fitec_revisoes(
    num_fitec: Optional[str] = None,
    cliente: Optional[str] = None,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    texto: Optional[str] = None,
    solicitante: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Histórico de revisões das fichas (o que mudou, quando e a pedido de quem).

    Com `num_fitec`: da revisão mais recente para a mais antiga (pela
    sequência, que é cronológica mesmo quando a data está vazia). Sem ele:
    mais recentes primeiro, as sem data por último. Período (`data_inicio`/
    `data_fim`) sobre a data da revisão — exclui as sem data. `texto` busca
    nos itens revisados; `cliente` e `solicitante` por trecho.
    """
    clausulas: list[str] = []
    params: list[Any] = []
    if num_fitec:
        clausulas.append("r.num_fitec = %s")
        params.append(_num_fitec(num_fitec))
    if cliente:
        clausulas.append("fi.cliente LIKE %s")
        params.append(_like(cliente))
    if data_inicio is not None:
        clausulas.append("r.data >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append("r.data <= %s")
        params.append(data_fim)
    if texto:
        clausulas.append("r.itens_revisados LIKE %s")
        params.append(_like(texto))
    if solicitante:
        clausulas.append("r.solicitante LIKE %s")
        params.append(_like(solicitante))
    ordem = (
        "r.seq DESC" if num_fitec
        else f"r.data IS NULL, r.data DESC, {_ORDEM_FICHA}, r.seq DESC"
    )
    params.extend([limite, max(0, int(offset))])
    sql = f"""
        SELECT
            r.num_fitec,
            fi.cliente,
            fi.produto,
            r.seq,
            r.data,
            r.revisao,
            LEFT(r.itens_revisados, {_MAX_ITENS_REVISADOS}) AS itens_revisados,
            r.solicitante
        FROM fitec_revisao r
        JOIN fitec fi ON fi.num_fitec = r.num_fitec
        {_where(clausulas)}
        ORDER BY {ordem}
        LIMIT %s OFFSET %s
    """
    return _executar(sql, params)
