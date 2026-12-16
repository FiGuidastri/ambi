"""Compras — consultas às três fatos de compras da gold (ETL de7050f, 04/12/2026).

Fontes (substituídas a cada ciclo de hora em hora; são consultas OPCIONAIS do
ETL — se a extração falha, a tabela fica como estava):
    fato_compras_entrada          itens de NF de entrada desde 2024 (empresas 60 e 63)
    fato_ordens_compra            FOTO ATUAL das OCs pendentes (empresas 60, 61, 63, 69)
    fato_compras_prazo_pagamento  nota × vencimento, só fornecedores externos

Pegadinhas (confirmadas contra os dados em 04/12/2026):
  - Escopo: o GRUPO_NEGOCIO NÃO se aplica (são materiais comprados, não
    produtos vendidos). `filial` aqui é FILTRO comum (sk_filial validado por
    _validar_filial), não o escopo de _aplicar_escopo.
  - Valores da entrada: `vlr_total_entrada` = qtd × unitário da nota, com
    ICMS, PIS e COFINS embutidos (o IPI fica à parte, em `vlr_ipi`).
    `vlr_total_liq` = qtd × valor líquido do ERP ≈ entrada − ICMS − PIS −
    COFINS (custo sem os impostos recuperáveis; 0,3% de diferença na base),
    com os ajustes manuais do Qlik em algumas notas e numa OC. Os impostos
    (`vlr_icms_fiscal`, `vlr_pis`, `vlr_cofins`, `vlr_ipi`) são TOTAIS do
    item, não unitários.
  - Fornecedores do próprio grupo: `grupo_economico` = 'AMBBAG' (PROPACK
    Brasil cod 6, AMBBAG 377/1280, PROPACK Paraguai 8413, VECES 2329) —
    ~30% do valor das entradas e ~60% das OCs. É o ESPELHO do faturamento
    interno (a PROPACK vende, a AMBBAG compra): não somar os dois. Filtro
    `origem`: 'externo' | 'grupo'.
  - Unidade de medida: a gold só traz o código (cod_unidade_movimento), e
    tecido, resina, alça... têm unidades diferentes. Quantidade e preço médio
    só são volume/preço com UM material — os resumos devolvem
    `materiais_distintos`.
  - `cod_material` NÃO serve como sk_produto (só ~65% casa com a
    dim_produtos, que é de produtos vendidos): filtra-se por código ou por
    descrição (LIKE em des_geral).
  - Nota distinta = (sk_filial, cod_pessoa_nota, num_nota_entrada): o número
    sozinho repete entre fornecedores.
  - OCs: a fato é a FOTO do momento (sem histórico), grão OC × material.
    Atrasada = previsão de chegada < hoje (310 de 495 em 04/12/2026: a
    previsão do ERP não é atualizada). MP: `vlr_saldo_liquido` SEM os 9,25%
    de PIS/COFINS; FRETE: o líquido da view. `flg_aprovada` S = aprovada.
  - Prazo de pagamento: a gold não tem o valor da parcela — o prazo médio é
    média SIMPLES por parcela (não ponderada por valor). Parcelas iguais na
    mesma nota e vencimento são mantidas (legítimas). Há parcelas com
    vencimento antes da entrada (prazo negativo; 31 em 04/12/2026).
"""

import logging
from datetime import date
from typing import Any, Optional, Sequence

from .agrupamento import normalizar_niveis, renomear_niveis, sql_niveis
from .conexao import obter_cursor
from .repositorio import JOIN_FILIAL, LIMITE_PADRAO, _like, _validar_filial

logger = logging.getLogger("erp.compras")

# Vocabulário do filtro `origem` -> valor de grupo_economico na gold.
_ORIGENS_COMPRA: dict[str, str] = {"externo": "EXTERNO", "grupo": "AMBBAG"}

_TIPOS_OC = {"MP", "FRETE"}

# Observação da OC é texto livre (até ~320 chars) — corta para não inchar.
_MAX_OBSERVACAO_OC = 300

# Identidade de uma nota de entrada (o número sozinho repete entre fornecedores).
_NOTA_DISTINTA = "f.sk_filial, f.cod_pessoa_nota, f.num_nota_entrada"

# Agregados das entradas: os mesmos no resumo (1 ou vários níveis) e nos
# totais do detalhe. Literal fixo, sem input.
_AGREGADOS_ENTRADA = f"""
            COUNT(*)                                             AS itens,
            COUNT(DISTINCT {_NOTA_DISTINTA})                     AS notas,
            COUNT(DISTINCT f.cod_pessoa_nota)                    AS fornecedores,
            COUNT(DISTINCT f.cod_material)                       AS materiais_distintos,
            ROUND(SUM(f.qtd_entrada), 2)                         AS quantidade,
            ROUND(SUM(f.vlr_total_entrada), 2)                   AS total_entrada,
            ROUND(SUM(f.vlr_total_liq), 2)                       AS total_liquido,
            ROUND(SUM(f.vlr_icms_fiscal), 2)                     AS total_icms,
            ROUND(SUM(f.vlr_ipi), 2)                             AS total_ipi,
            ROUND(SUM(f.vlr_pis), 2)                             AS total_pis,
            ROUND(SUM(f.vlr_cofins), 2)                          AS total_cofins,
            ROUND(SUM(f.vlr_total_entrada)
                  / NULLIF(SUM(f.qtd_entrada), 0), 4)            AS preco_medio_entrada,
            ROUND(SUM(f.vlr_total_liq)
                  / NULLIF(SUM(f.qtd_entrada), 0), 4)            AS preco_medio_liquido,
            MIN(f.dat_entrada)                                   AS primeira_entrada,
            MAX(f.dat_entrada)                                   AS ultima_entrada"""


def _aplicar_periodo_dia(
    coluna_data: str,
    data_inicio: Optional[date],
    data_fim: Optional[date],
    clausulas: list[str],
    params: list[Any],
) -> None:
    """Filtro de período em coluna DATETIME com hora (dat_entrada).

    `<= data_fim` perderia as entradas do último dia depois da meia-noite
    ('2026-07-06 17:06' > '2026-07-06'); o fim vira exclusivo no dia seguinte.
    """
    if data_inicio is not None:
        clausulas.append(f"f.{coluna_data} >= %s")
        params.append(data_inicio)
    if data_fim is not None:
        clausulas.append(f"f.{coluna_data} < DATE_ADD(%s, INTERVAL 1 DAY)")
        params.append(data_fim)


def _grupo_economico(origem: Optional[str]) -> Optional[str]:
    """Traduz `origem` ('externo'|'grupo') para o valor de grupo_economico."""
    if origem is None:
        return None
    if origem not in _ORIGENS_COMPRA:
        raise ValueError(
            f"origem inválida: {origem!r}. Opções: {sorted(_ORIGENS_COMPRA)}"
        )
    return _ORIGENS_COMPRA[origem]


def _where_entradas(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    filial: Optional[str],
    origem: Optional[str],
    fornecedor: Optional[str],
    material: Optional[str],
    cod_material: Optional[int],
    subgrupo: Optional[str],
    comprador: Optional[str],
    num_nota: Optional[int] = None,
    ordem_compra: Optional[int] = None,
) -> tuple[list[str], list[Any]]:
    """Cláusulas WHERE comuns ao detalhe e ao resumo das entradas de compra."""
    clausulas: list[str] = []
    params: list[Any] = []
    _aplicar_periodo_dia("dat_entrada", data_inicio, data_fim, clausulas, params)
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(_validar_filial(filial))
    grupo_eco = _grupo_economico(origem)
    if grupo_eco is not None:
        clausulas.append("f.grupo_economico = %s")
        params.append(grupo_eco)
    if fornecedor:
        clausulas.append("(f.nom_pessoa LIKE %s OR f.nom_fantasia LIKE %s)")
        params.extend([_like(fornecedor), _like(fornecedor)])
    if material:
        clausulas.append("f.des_geral LIKE %s")
        params.append(_like(material))
    if cod_material is not None:
        clausulas.append("f.cod_material = %s")
        params.append(int(cod_material))
    if subgrupo:
        clausulas.append("f.des_subgrupo LIKE %s")
        params.append(_like(subgrupo))
    if comprador:
        clausulas.append("f.nome_comprador LIKE %s")
        params.append(_like(comprador))
    if num_nota is not None:
        clausulas.append("f.num_nota_entrada = %s")
        params.append(int(num_nota))
    if ordem_compra is not None:
        clausulas.append("f.cod_ordem_compra = %s")
        params.append(int(ordem_compra))
    return clausulas or ["1 = 1"], params


def compras_entradas(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    num_nota: Optional[int] = None,
    ordem_compra: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """Itens de NF de entrada (compras) num período (dat_entrada), item a item.

    Filtros opcionais e combináveis: `filial` (sk_filial), `origem`
    ('externo'|'grupo'), `fornecedor` (LIKE na razão social ou fantasia),
    `material` (LIKE na descrição) ou `cod_material`, `subgrupo` (LIKE:
    TECIDO, RESINAS, ALCA...), `comprador` (LIKE), `num_nota`,
    `ordem_compra`. Mais recentes primeiro; `offset` pagina.
    """
    clausulas, params = _where_entradas(
        data_inicio, data_fim, filial, origem, fornecedor, material,
        cod_material, subgrupo, comprador, num_nota, ordem_compra,
    )
    params.extend([limite, max(0, int(offset))])

    sql = f"""
        SELECT
            f.sk_filial,
            df.nome_filial,
            f.num_nota_entrada,
            f.dat_emissao,
            f.dat_entrada,
            f.des_tipo_nota,
            f.cod_pessoa_nota      AS cod_fornecedor,
            f.nom_pessoa           AS fornecedor,
            f.nom_fantasia,
            f.des_cidade,
            f.des_uf,
            f.grupo_economico,
            f.cod_material,
            f.des_geral            AS material,
            f.des_grupo,
            f.des_subgrupo,
            f.tipo_tecido,
            f.tipo_resina,
            f.qtd_entrada,
            f.vlr_unitario_entrada,
            f.vlr_unit_liq,
            f.vlr_total_entrada,
            f.vlr_total_liq,
            f.vlr_icms_fiscal,
            f.per_icms,
            f.vlr_ipi,
            f.per_ipi,
            f.vlr_pis,
            f.vlr_cofins,
            f.vlr_rateio_frete,
            f.cod_ordem_compra,
            f.nome_comprador
        FROM fato_compras_entrada f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.dat_entrada DESC, f.num_nota_entrada DESC, f.cod_material
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos do resumo de compras: só a CHAVE é validada; as
# expressões são literais fixas (nunca input do chamador).
_GRUPOS_COMPRAS: dict[str, str] = {
    "fornecedor": "f.nom_pessoa",
    "material": "f.des_geral",
    "subgrupo": "f.des_subgrupo",
    "grupo": "f.des_grupo",
    "origem": "f.grupo_economico",
    "filial": "CONCAT(f.sk_filial, ' ', COALESCE(df.nome_filial, ''))",
    "comprador": "f.nome_comprador",
    "uf": "f.des_uf",
    "tipo_tecido": "f.tipo_tecido",
    "tipo_resina": "f.tipo_resina",
    "mes": "DATE_FORMAT(f.dat_entrada, '%%Y-%%m')",
}


def compras_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "fornecedor",
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Entradas de compra agregadas num período (dat_entrada).

    `agrupar_por`: ver _GRUPOS_COMPRAS. Devolve por grupo: itens, notas
    distintas, fornecedores e materiais distintos, quantidade, total da
    entrada, total líquido (sem impostos recuperáveis), ICMS, IPI, PIS,
    COFINS, preço médio (entrada e líquido; só é preço com 1 material) e a
    1ª/última entrada. Maior total primeiro; 'mes' em ordem cronológica.
    """
    if agrupar_por not in _GRUPOS_COMPRAS:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_COMPRAS)}"
        )
    col_grupo = _GRUPOS_COMPRAS[agrupar_por]
    clausulas, params = _where_entradas(
        data_inicio, data_fim, filial, origem, fornecedor, material,
        cod_material, subgrupo, comprador,
    )
    ordem = "grupo ASC" if agrupar_por == "mes" else "total_entrada DESC"
    params.append(limite)

    sql = f"""
        SELECT
            {col_grupo} AS grupo,
            {_AGREGADOS_ENTRADA}
        FROM fato_compras_entrada f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def compras_resumo_niveis(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Sequence[str],
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> tuple[list[dict], int]:
    """Entradas agregadas em 1 a 3 níveis (ex.: fornecedor × material × mes).

    Mesmos agregados e filtros de compras_resumo; cada linha traz um campo
    por nível, com o nome do nível. Ordem de relatório (ver
    agrupamento.sql_niveis, métrica total_entrada). Devolve (linhas,
    combinações existentes antes do limite).
    """
    niveis = normalizar_niveis(agrupar_por, _GRUPOS_COMPRAS)
    clausulas, params = _where_entradas(
        data_inicio, data_fim, filial, origem, fornecedor, material,
        cod_material, subgrupo, comprador,
    )
    params.append(limite)
    origem_sql = f"""
            FROM fato_compras_entrada f
            {JOIN_FILIAL}
            WHERE {' AND '.join(clausulas)}"""
    sql = sql_niveis(
        niveis, _GRUPOS_COMPRAS, _AGREGADOS_ENTRADA, origem_sql,
        metrica="total_entrada", temporais={"mes"},
    )
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        linhas = cursor.fetchall()
    return renomear_niveis(linhas, niveis)


def totais_entradas(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    num_nota: Optional[int] = None,
    ordem_compra: Optional[int] = None,
) -> dict:
    """Totais de TODO o filtro de compras_entradas (não só da página).

    Mesmos agregados do resumo; `itens` = linhas que o detalhe pagina.
    """
    clausulas, params = _where_entradas(
        data_inicio, data_fim, filial, origem, fornecedor, material,
        cod_material, subgrupo, comprador, num_nota, ordem_compra,
    )
    sql = f"""
        SELECT {_AGREGADOS_ENTRADA}
        FROM fato_compras_entrada f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone() or {}


# --- Ordens de compra pendentes (foto atual) ---------------------------------

def _where_ordens_compra(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    tipo_oc: Optional[str],
    filial: Optional[str],
    origem: Optional[str],
    fornecedor: Optional[str],
    material: Optional[str],
    cod_material: Optional[int],
    comprador: Optional[str],
    apenas_atrasadas: bool,
    ordem_compra: Optional[int],
) -> tuple[list[str], list[Any]]:
    """Cláusulas WHERE comuns à lista e aos totais das OCs pendentes."""
    clausulas: list[str] = []
    params: list[Any] = []
    _aplicar_periodo_dia("dat_previsao_chegada", data_inicio, data_fim, clausulas, params)
    if tipo_oc is not None:
        if tipo_oc not in _TIPOS_OC:
            raise ValueError(f"tipo_oc inválido: {tipo_oc!r}. Opções: {sorted(_TIPOS_OC)}")
        clausulas.append("f.tipo_oc = %s")
        params.append(tipo_oc)
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(_validar_filial(filial))
    grupo_eco = _grupo_economico(origem)
    if grupo_eco is not None:
        clausulas.append("f.grupo_economico = %s")
        params.append(grupo_eco)
    if fornecedor:
        clausulas.append("f.nom_pessoa LIKE %s")
        params.append(_like(fornecedor))
    if material:
        clausulas.append("f.des_material LIKE %s")
        params.append(_like(material))
    if cod_material is not None:
        clausulas.append("f.cod_material = %s")
        params.append(int(cod_material))
    if comprador:
        clausulas.append("f.nom_funcionario LIKE %s")
        params.append(_like(comprador))
    if apenas_atrasadas:
        clausulas.append("f.dat_previsao_chegada < CURDATE()")
    if ordem_compra is not None:
        clausulas.append("f.cod_ordem_compra = %s")
        params.append(int(ordem_compra))
    return clausulas or ["1 = 1"], params


def ordens_compra(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_oc: Optional[str] = None,
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    comprador: Optional[str] = None,
    apenas_atrasadas: bool = False,
    ordem_compra: Optional[int] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """OCs pendentes (foto atual), OC × material, da chegada mais próxima à mais distante.

    Período (opcional) sobre a PREVISÃO DE CHEGADA. `tipo_oc`: 'MP'|'FRETE'.
    `apenas_atrasadas`: previsão de chegada já passou. `dias_atraso` > 0 nas
    atrasadas. Demais filtros como nas entradas; `offset` pagina.
    """
    clausulas, params = _where_ordens_compra(
        data_inicio, data_fim, tipo_oc, filial, origem, fornecedor, material,
        cod_material, comprador, apenas_atrasadas, ordem_compra,
    )
    params.extend([limite, max(0, int(offset))])

    sql = f"""
        SELECT
            f.sk_filial,
            df.nome_filial,
            f.tipo_oc,
            f.cod_ordem_compra,
            f.cod_solicitacao,
            f.cod_material,
            f.des_material         AS material,
            f.des_grupo,
            f.des_subgrupo,
            f.dat_cotacao,
            f.dat_previsao_chegada,
            GREATEST(DATEDIFF(CURDATE(), f.dat_previsao_chegada), 0) AS dias_atraso,
            f.lead_time,
            f.cod_pessoa           AS cod_fornecedor,
            f.nom_pessoa           AS fornecedor,
            f.grupo_economico,
            f.nom_funcionario      AS comprador,
            f.situacao_item,
            f.situacao_entrega,
            f.flg_aprovada,
            f.saldo,
            f.vlr_saldo_bruto,
            f.vlr_saldo_liquido,
            f.vlr_unit_liquido,
            f.valor_liquido,
            f.tipo_frete,
            f.tipo_resina,
            f.mercado_resina,
            f.tipo_tecido,
            LEFT(f.des_observacao, {_MAX_OBSERVACAO_OC}) AS observacao,
            f.dat_carga
        FROM fato_ordens_compra f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.dat_previsao_chegada ASC, f.cod_ordem_compra, f.cod_material
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def totais_ordens_compra(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_oc: Optional[str] = None,
    filial: Optional[str] = None,
    origem: Optional[str] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    comprador: Optional[str] = None,
    apenas_atrasadas: bool = False,
    ordem_compra: Optional[int] = None,
) -> dict:
    """Totais das OCs pendentes com os MESMOS filtros de ordens_compra.

    Para o modelo não precisar somar a lista paginada: linhas, OCs distintas,
    fornecedores, saldo bruto e líquido, atrasadas e o momento da foto.
    """
    clausulas, params = _where_ordens_compra(
        data_inicio, data_fim, tipo_oc, filial, origem, fornecedor, material,
        cod_material, comprador, apenas_atrasadas, ordem_compra,
    )
    sql = f"""
        SELECT
            COUNT(*)                                                   AS linhas,
            COUNT(DISTINCT f.cod_ordem_compra)                         AS ocs,
            COUNT(DISTINCT f.cod_pessoa)                               AS fornecedores,
            ROUND(SUM(f.vlr_saldo_bruto), 2)                           AS saldo_bruto,
            ROUND(SUM(f.vlr_saldo_liquido), 2)                         AS saldo_liquido,
            CAST(SUM(f.dat_previsao_chegada < CURDATE()) AS SIGNED)    AS linhas_atrasadas,
            ROUND(SUM(CASE WHEN f.dat_previsao_chegada < CURDATE()
                           THEN f.vlr_saldo_liquido END), 2)           AS saldo_liquido_atrasado,
            MAX(f.dat_carga)                                           AS foto_de
        FROM fato_ordens_compra f
        WHERE {' AND '.join(clausulas)}
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone() or {}


# --- Prazo de pagamento a fornecedores ----------------------------------------

_GRUPOS_PRAZO: dict[str, str] = {
    "fornecedor": "f.nom_pessoa",
    "subgrupo": "f.des_subgrupo",
    "grupo": "f.des_grupo",
    "filial": "CONCAT(f.sk_filial, ' ', COALESCE(df.nome_filial, ''))",
    "mes": "DATE_FORMAT(f.dat_entrada, '%%Y-%%m')",
}

# Dias da entrada (ou emissão) da nota até o vencimento da parcela.
_DIAS_ENTRADA = "DATEDIFF(f.dat_vencto, f.dat_entrada)"
_DIAS_EMISSAO = "DATEDIFF(f.dat_vencto, f.dat_emissao)"


def compras_prazo_pagamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "fornecedor",
    filial: Optional[str] = None,
    fornecedor: Optional[str] = None,
    subgrupo: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """Prazo de pagamento das notas de entrada (fornecedores externos), agregado.

    Período sobre a data de ENTRADA da nota. Devolve por grupo: notas,
    parcelas, parcelas por nota, prazo médio em dias da entrada e da emissão
    ao vencimento (média SIMPLES por parcela — a gold não tem o valor da
    parcela), prazo mínimo/máximo e parcelas com vencimento antes da entrada.
    Maior número de notas primeiro; 'mes' em ordem cronológica.
    """
    if agrupar_por not in _GRUPOS_PRAZO:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_PRAZO)}"
        )
    col_grupo = _GRUPOS_PRAZO[agrupar_por]
    clausulas: list[str] = []
    params: list[Any] = []
    _aplicar_periodo_dia("dat_entrada", data_inicio, data_fim, clausulas, params)
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(_validar_filial(filial))
    if fornecedor:
        clausulas.append("f.nom_pessoa LIKE %s")
        params.append(_like(fornecedor))
    if subgrupo:
        clausulas.append("f.des_subgrupo LIKE %s")
        params.append(_like(subgrupo))
    ordem = "grupo ASC" if agrupar_por == "mes" else "notas DESC"
    params.append(limite)

    nota = "f.sk_filial, f.cod_pessoa_nota, f.nro_titulo"
    sql = f"""
        SELECT
            {col_grupo}                                           AS grupo,
            COUNT(DISTINCT {nota})                                AS notas,
            COUNT(*)                                              AS parcelas,
            ROUND(COUNT(*) / COUNT(DISTINCT {nota}), 2)           AS parcelas_por_nota,
            ROUND(AVG({_DIAS_ENTRADA}), 1)                        AS prazo_medio_dias,
            ROUND(AVG({_DIAS_EMISSAO}), 1)                        AS prazo_medio_emissao_dias,
            MIN({_DIAS_ENTRADA})                                  AS prazo_min_dias,
            MAX({_DIAS_ENTRADA})                                  AS prazo_max_dias,
            CAST(SUM(f.dat_vencto < DATE(f.dat_entrada)) AS SIGNED)
                                                                  AS parcelas_vencto_antes_entrada,
            MIN(f.dat_entrada)                                    AS primeira_entrada,
            MAX(f.dat_entrada)                                    AS ultima_entrada
        FROM fato_compras_prazo_pagamento f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()
