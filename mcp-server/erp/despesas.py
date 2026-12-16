"""Despesas da indústria (custo fixo) — fato_despesas_industria (ETL de7050f).

Fonte: VW_QV_OMA_MATRIZ_MENSAL, título 600 (CUSTO FIXO), desde 2023, todas as
filiais do grupo, com as regras de classificação do Qlik (`filial_gerencial`
e a área `dpto_criado`). Job noturno (etl_custos.py): regrava os 3 meses mais
recentes e troca a tabela inteira. Uma linha por lançamento; linhas idênticas
são lançamentos legítimos e ficam.

FOLHA INCLUÍDA desde 11/12/2026, a pedido da diretoria (de 04/12 a 11/12 o
pacote PESSOAL ficou fora). O pacote PESSOAL (cod_pacote 1 — salários,
encargos, férias, 13º, rescisões, pró-labore, autônomos; ~53% do custo fixo)
entra no realizado e na meta. `excluir_pessoal=True` devolve o custo fixo sem
a folha (o comportamento antigo). A folha vem aberta até seção × conta × mês
e o conector não identifica quem consulta (bearer único, sem OAuth), então
fica UMA proteção: dentro do pacote PESSOAL o favorecido (cod/nom_pessoa) e
a nota NÃO saem — 267 linhas de 2026 trazem nome de pessoa física
(autônomos, empreita, indenização trabalhista, pró-labore). Por isso:
  - nos lançamentos, `_FAVORECIDO`/`_NOTA` anulam esses campos na folha;
  - no agrupamento por fornecedor, a folha cai no grupo nulo;
  - o filtro `fornecedor` não alcança a folha (senão um nome buscado
    revelaria o valor pago àquela pessoa).
Tudo passa por _where_despesas e pelas expressões abaixo; consulta nova
deve reaproveitá-las. O smoke test guarda a máscara e o filtro.
Ainda visível, por decisão: seção × conta da folha (uma seção com uma pessoa
só mostra o salário dela) e a conta RETIRADA PRO LABORE (diretoria).

Pegadinhas (confirmadas contra os dados em 04/12/2026):
  - META e REALIZADO vêm em LINHAS SEPARADAS: o lançamento (realizado, com
    nota e fornecedor) e a linha de meta da conta no mês (sem nota nem
    fornecedor; dat_lancamento = 1º dia do mês). A meta não se repete (0
    grupos filial × conta × mês × depto × seção com 2 linhas de meta):
    somar é correto — o smoke test guarda isso.
  - Por isso, filtrar ou agrupar por FORNECEDOR tira a meta: ela não tem
    fornecedor (no agrupamento, cai no grupo nulo).
  - `variacao` = realizado − meta (positivo = gastou ACIMA da meta). O
    `vlr_diferenca` da view é o sinal oposto e NÃO é exposto.
  - O realizado tem estornos (valores negativos, ~16 mil linhas): as somas
    são líquidas.
  - Meses recentes incompletos: o mês corrente e o anterior ainda recebem
    lançamentos (em 04/12/2026: nov com R$ 3,6 mi contra ~R$ 5,7 mi de média;
    dez só com a meta). Comparar com a meta nesses meses parece economia.
  - Empresa 71 (PROPACK PARAGUAI) lança em guarani; a gold já entrega em
    real (PTAX de venda do dia). O original fica em `vlr_realizado_original`.
  - `filial_gerencial` é a filial como o Qlik agrupa (até 2024, parte de
    60_1 era '60-3- CORPORATIVO'); é nula em 60_4 e 71_1. O filtro `filial`
    é pelo sk_filial.
  - Granularidade do período: MÊS (dat_referencia = 1º dia do mês).
  - O GRUPO_NEGOCIO não se aplica. A `divisao` (AMBBAG/TEXTIL/PECUARIA) é a
    divisão orçamentária, não a classificação de produto.
"""

import logging
from datetime import date
from typing import Any, Optional, Sequence

from .agrupamento import normalizar_niveis, renomear_niveis, sql_niveis
from .conexao import obter_cursor
from .repositorio import JOIN_FILIAL, LIMITE_PADRAO, _like, _validar_filial

logger = logging.getLogger("erp.despesas")

# Pacote orçamentário da folha (PESSOAL). Excluído de TODAS as consultas.
PACOTE_PESSOAL = 1

AVISO_PESSOAL = (
    "Inclui a folha: o pacote PESSOAL (salários, encargos, férias, 13º, "
    "rescisões, pró-labore, autônomos) é cerca de metade do custo fixo. Para o "
    "custo fixo sem pessoal, use excluir_pessoal=True. Na folha, o favorecido "
    "e a nota não são mostrados (privacidade). Headcount e massa salarial "
    "estão na tool quadro_pessoal."
)
AVISO_SEM_PESSOAL = (
    "SEM a folha (excluir_pessoal=True): os totais são do custo fixo sem o "
    "pacote PESSOAL — não os apresente como custo fixo total."
)

# Favorecido e nota anulados dentro da folha (ver o docstring do módulo).
# PACOTE_PESSOAL é constante inteira do módulo, não input.
_FAVORECIDO = f"CASE WHEN f.cod_pacote = {PACOTE_PESSOAL} THEN NULL ELSE f.nom_pessoa END"
_COD_FAVORECIDO = f"CASE WHEN f.cod_pacote = {PACOTE_PESSOAL} THEN NULL ELSE f.cod_pessoa END"
_NOTA = f"CASE WHEN f.cod_pacote = {PACOTE_PESSOAL} THEN NULL ELSE f.nro_nota END"

_ORDENS_LANCAMENTOS: dict[str, str] = {
    "data": "f.dat_lancamento DESC, f.vlr_realizado DESC",
    "valor": "f.vlr_realizado DESC, f.dat_lancamento DESC",
}


def _where_despesas(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    filial: Optional[str],
    area: Optional[str],
    divisao: Optional[str],
    departamento: Optional[str],
    pacote: Optional[str],
    conta: Optional[str],
    fornecedor: Optional[str],
    excluir_pessoal: bool = False,
) -> tuple[list[str], list[Any]]:
    """Cláusulas WHERE comuns ao resumo e aos lançamentos de despesas.

    O período é MENSAL: o início vira o 1º dia do mês (senão um início no meio
    do mês descartaria o próprio mês, cuja dat_referencia é o dia 1). A folha
    (PACOTE_PESSOAL) entra, salvo `excluir_pessoal`; o filtro `fornecedor`
    nunca a alcança — ver o docstring do módulo.
    """
    clausulas: list[str] = ["1 = 1"]
    params: list[Any] = []
    if excluir_pessoal:
        clausulas.append("f.cod_pacote <> %s")
        params.append(PACOTE_PESSOAL)
    if data_inicio is not None:
        clausulas.append("f.dat_referencia >= %s")
        params.append(data_inicio.replace(day=1))
    if data_fim is not None:
        clausulas.append("f.dat_referencia <= %s")
        params.append(data_fim)
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(_validar_filial(filial))
    if area:
        clausulas.append("f.dpto_criado = %s")
        params.append(area)
    if divisao:
        clausulas.append("f.des_divisao LIKE %s")
        params.append(_like(divisao))
    if departamento:
        clausulas.append("f.des_depto LIKE %s")
        params.append(_like(departamento))
    if pacote:
        clausulas.append("(f.des_pacote LIKE %s OR f.des_subpacote LIKE %s)")
        params.extend([_like(pacote), _like(pacote)])
    if conta:
        clausulas.append("f.des_conta LIKE %s")
        params.append(_like(conta))
    if fornecedor:
        # Na folha o favorecido é mascarado; o filtro também não a alcança.
        clausulas.append("(f.nom_pessoa LIKE %s AND f.cod_pacote <> %s)")
        params.extend([_like(fornecedor), PACOTE_PESSOAL])
    return clausulas, params


# Whitelist de agrupamentos: só a CHAVE é validada; expressões são literais.
_GRUPOS_DESPESAS: dict[str, str] = {
    "filial": "CONCAT(f.sk_filial, ' ', COALESCE(df.nome_filial, ''))",
    "filial_gerencial": "f.filial_gerencial",
    "area": "f.dpto_criado",
    "divisao": "f.des_divisao",
    "departamento": "f.des_depto",
    "secao": "f.des_secao",
    "pacote": "f.des_pacote",
    "subpacote": "f.des_subpacote",
    "conta": "f.des_conta",
    "fornecedor": _FAVORECIDO,  # a folha cai no grupo nulo
    "mes": "DATE_FORMAT(f.dat_referencia, '%%Y-%%m')",
    "ano": "f.ano",
}

_TEMPORAIS_DESPESAS = {"mes", "ano"}

# Agregados de realizado × meta: os mesmos no resumo (1 ou vários níveis) e nos
# totais dos lançamentos. Literal fixo, sem input.
_AGREGADOS_DESPESAS = """
            ROUND(SUM(f.vlr_realizado), 2)                         AS realizado,
            ROUND(SUM(f.vlr_meta), 2)                              AS meta,
            ROUND(SUM(f.vlr_realizado) - SUM(f.vlr_meta), 2)       AS variacao,
            ROUND(SUM(f.vlr_realizado) / NULLIF(SUM(f.vlr_meta), 0), 4)
                                                                   AS pct_realizado_meta,
            CAST(SUM(f.vlr_realizado <> 0) AS SIGNED)              AS lancamentos,
            MIN(f.dat_referencia)                                  AS primeiro_mes,
            MAX(f.dat_referencia)                                  AS ultimo_mes"""


def despesas_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "area",
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    excluir_pessoal: bool = False,
) -> list[dict]:
    """Despesas (custo fixo) agregadas: realizado × meta por grupo, num período mensal.

    Devolve por grupo: realizado, meta, `variacao` (realizado − meta),
    `pct_realizado_meta` (realizado ÷ meta, FRAÇÃO), lançamentos (linhas com
    realizado ≠ 0) e o 1º/último mês. Maior realizado primeiro; 'mes' e 'ano'
    em ordem cronológica.
    """
    if agrupar_por not in _GRUPOS_DESPESAS:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_DESPESAS)}"
        )
    col_grupo = _GRUPOS_DESPESAS[agrupar_por]
    clausulas, params = _where_despesas(
        data_inicio, data_fim, filial, area, divisao, departamento, pacote,
        conta, fornecedor, excluir_pessoal,
    )
    ordem = "grupo ASC" if agrupar_por in _TEMPORAIS_DESPESAS else "realizado DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo} AS grupo,
            {_AGREGADOS_DESPESAS}
        FROM fato_despesas_industria f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def despesas_resumo_niveis(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Sequence[str],
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    excluir_pessoal: bool = False,
) -> tuple[list[dict], int]:
    """Realizado × meta em 1 a 3 níveis (ex.: fornecedor × conta × mes).

    Mesmos agregados, filtros e máscara da folha de despesas_resumo; cada
    linha traz um campo por nível, com o nome do nível. Ordem de relatório
    (ver agrupamento.sql_niveis, métrica realizado). Devolve (linhas,
    combinações existentes antes do limite).
    """
    niveis = normalizar_niveis(agrupar_por, _GRUPOS_DESPESAS)
    clausulas, params = _where_despesas(
        data_inicio, data_fim, filial, area, divisao, departamento, pacote,
        conta, fornecedor, excluir_pessoal,
    )
    params.append(limite)
    origem_sql = f"""
            FROM fato_despesas_industria f
            {JOIN_FILIAL}
            WHERE {' AND '.join(clausulas)}"""
    sql = sql_niveis(
        niveis, _GRUPOS_DESPESAS, _AGREGADOS_DESPESAS, origem_sql,
        metrica="realizado", temporais=_TEMPORAIS_DESPESAS,
    )
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        linhas = cursor.fetchall()
    return renomear_niveis(linhas, niveis)


def totais_lancamentos(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    excluir_pessoal: bool = False,
) -> dict:
    """Totais de TODO o filtro de despesas_lancamentos (não só da página).

    Realizado, meta e variação do filtro inteiro (as linhas de meta entram na
    soma mesmo quando o detalhe não as lista), `lancamentos` = linhas de
    realizado (o que o detalhe pagina por padrão) e `linhas` = todas, com as
    de meta (o que ele pagina com incluir_meta=True).
    """
    clausulas, params = _where_despesas(
        data_inicio, data_fim, filial, area, divisao, departamento, pacote,
        conta, fornecedor, excluir_pessoal,
    )
    sql = f"""
        SELECT {_AGREGADOS_DESPESAS},
            COUNT(*) AS linhas
        FROM fato_despesas_industria f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone() or {}


def despesas_lancamentos(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    incluir_meta: bool = False,
    ordenar_por: str = "data",
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
    excluir_pessoal: bool = False,
) -> list[dict]:
    """Lançamentos de despesa um a um (nota, fornecedor, conta, valor).

    Por padrão só os lançamentos de REALIZADO (vlr_realizado ≠ 0);
    `incluir_meta=True` traz também as linhas de meta. `ordenar_por`: 'data'
    (mais recentes primeiro) ou 'valor' (maiores realizados primeiro).
    `offset` pagina.
    """
    if ordenar_por not in _ORDENS_LANCAMENTOS:
        raise ValueError(
            f"ordenar_por inválido: {ordenar_por!r}. Opções: {sorted(_ORDENS_LANCAMENTOS)}"
        )
    clausulas, params = _where_despesas(
        data_inicio, data_fim, filial, area, divisao, departamento, pacote,
        conta, fornecedor, excluir_pessoal,
    )
    if not incluir_meta:
        clausulas.append("f.vlr_realizado <> 0")
    params.extend([limite, max(0, int(offset))])

    sql = f"""
        SELECT
            f.dat_lancamento,
            f.sk_filial,
            df.nome_filial,
            f.filial_gerencial,
            f.dpto_criado          AS area,
            f.des_divisao          AS divisao,
            f.des_depto            AS departamento,
            f.des_secao            AS secao,
            f.des_pacote           AS pacote,
            f.des_subpacote        AS subpacote,
            f.nro_seq_cta,
            f.des_conta            AS conta,
            {_NOTA}                AS nro_nota,
            {_COD_FAVORECIDO}      AS cod_fornecedor,
            {_FAVORECIDO}          AS fornecedor,
            f.vlr_realizado,
            f.vlr_meta,
            f.moeda_original,
            f.vlr_realizado_original,
            f.cotacao_brl
        FROM fato_despesas_industria f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        ORDER BY {_ORDENS_LANCAMENTOS[ordenar_por]}
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()
