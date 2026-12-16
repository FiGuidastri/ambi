"""Ordens de produção das FÁBRICAS DE BAG — fato_ordens_producao, filiais ≠ 63_1.

Mesma tabela das tools propack_* (ETLLakehouseOP, quase em tempo real,
compartilhada com o app de corte; janela desde 01/01/2025), mas com o escopo
oposto: tudo MENOS a PROPACK (63_1), que tem tools próprias — assim as duas
famílias nunca se sobrepõem. Filiais: 60_1 CAFELANDIA e 60_2 CLI (o grosso),
69_1 GW, 61_1 STE, e residuais (62_1, 60_4, 8_1).

Hierarquia (confirmada contra os dados em 04/12/2026):
  - ORIGEM = OP do produto final (o bag CFN-, liner, saco, ou um intermediário
    avulso). Nunca tem op_origem; op_raiz = num_op.
  - FILHA ("derivada") = OP de um componente cortado/impresso para a origem
    (INT CORPO, INT ALCA, INT CADARCO, INT VALVULA, INT IMPRESSAO...). Sempre
    tem op_origem = a OP-pai. Até 3 níveis abaixo da origem: a INT IMPRESSAO
    gera o corte do corpo/lateral (nível 2). `op_raiz` NÃO é a raiz verdadeira
    nesses casos (= op_origem); a família é montada por CTE recursiva.
  - A família pode atravessar filiais (bag da GW 69_1 com componentes cortados
    em 60_1; origem da 60_4 com derivadas na 63_1): a árvore
    (producao_familia) ignora o escopo de filial; a lista e o resumo não.
  - Derivadas sem origem alcançável: 320 — pai fora da base (248: antes da
    janela ou id inválido), 17 que apontam para SI MESMAS (op_origem =
    num_op) e um ciclo de duas OPs. A CTE guarda o caminho visitado
    (FIND_IN_SET) para não entrar em loop; o smoke test guarda a profundidade.
  - STATUS NÃO É "EM PRODUÇÃO": muitas OPs nunca são encerradas no ERP
    (60_2: 1.143 das 1.444 origens ativas têm mais de 90 dias; a STE quase
    não encerra; 5.646 das 8.699 derivadas ativas têm mais de 90 dias), e o
    status da derivada é independente do da origem (1.194 derivadas ativas
    com a origem já encerrada).
  - `qtd_produzir` = quantidade PROGRAMADA, sem unidade: na origem, peças do
    produto (bags); na derivada, peças do COMPONENTE (4.000 bags → 16.000
    alças). Nunca somar origem com derivada.
  - `cod_material` == dim_produtos.sk_produto (100% das origens). As
    derivadas são quase todas linha 'INT' com grupo_negocio OUTROS no
    cadastro — por isso o GRUPO_NEGOCIO (BAG) do agente NÃO se aplica aqui
    (escopar pelo produto apagaria as derivadas). `negocio` é filtro do modelo.
  - Bag (CFN-) ↔ ficha técnica: cod_material == fitec.cod_sistema em 100% das
    OPs CFN — `num_fitec` sai na linha.
  - "Origem com negocio BAG" NÃO é só bag: por linha_produto, CFN- (bag de
    linha, 3.814 OPs), AM- (amostra, 413), GW- (182) e INT (293 componentes
    avulsos, 534 mil peças — inflaria a contagem de bags em ~6%). Por isso o
    filtro `linha` (p.linha_produto, exato): bags = linha 'CFN-'.
  - `des_geral` vem com quebra de linha no fim em ~10% das OPs: _DESC limpa.
  - `status_op`: A/P ativas, C/F encerradas, há nulos (mesma regra das
    propack_*; o significado exato de P e C não está documentado na origem).
  - `dat_producao` (data programada) é DATETIME sem hora.
"""

import logging
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor
from .repositorio import (
    _STATUS_OP,
    FILIAL_PROPACK,
    JOIN_FILIAL,
    JOIN_PRODUTO_OP,
    LIMITE_PADRAO,
    _aplicar_periodo,
    _like,
    _validar_filial,
)

logger = logging.getLogger("erp.producao")

_TIPOS_OP: dict[str, str] = {"origem": "ORIGEM", "derivada": "FILHA"}
_NEGOCIOS = {"BAG", "LINER", "SACARIA", "TEXTIL", "OUTROS"}

# Descrição sem a quebra de linha que o ERP deixa no fim (TRIM só tira espaço).
_DESC = "TRIM(REPLACE(REPLACE(f.des_geral, CHAR(13), ''), CHAR(10), ''))"
_TIPO = "CASE f.tipo_op WHEN 'ORIGEM' THEN 'origem' ELSE 'derivada' END"
# Ficha técnica do bag (cod_sistema é varchar numérico e único na fitec).
JOIN_FICHA_OP = (
    "LEFT JOIN fitec fi ON CAST(TRIM(fi.cod_sistema) AS UNSIGNED) = f.cod_material"
)
# Derivadas DIRETAS da OP (usa o índice de op_origem).
_DERIVADAS = (
    "(SELECT COUNT(*) FROM fato_ordens_producao d "
    "WHERE d.op_origem = f.num_op AND d.num_op <> f.num_op)"
)

# Limite de profundidade das CTEs (a base tem no máximo 3 níveis).
_MAX_NIVEL = 10


def _where_producao(
    data_inicio: Optional[date],
    data_fim: Optional[date],
    filial: Optional[str],
    tipo: Optional[str],
    situacao: Optional[str],
    negocio: Optional[str],
    sk_produto: Optional[int],
    material: Optional[str],
    num_fitec: Optional[str],
    linha: Optional[str] = None,
) -> tuple[list[str], list[Any]]:
    """Cláusulas comuns à lista e ao resumo. A PROPACK fica sempre fora."""
    if tipo is not None and tipo not in _TIPOS_OP:
        raise ValueError(f"tipo inválido: {tipo!r}. Opções: {sorted(_TIPOS_OP)}")
    if situacao is not None and situacao not in _STATUS_OP:
        raise ValueError(f"situacao inválida: {situacao!r}. Opções: {sorted(_STATUS_OP)}")
    clausulas: list[str] = ["f.sk_filial <> %s"]
    params: list[Any] = [FILIAL_PROPACK]
    if filial is not None:
        sk_filial = _validar_filial(filial)
        if sk_filial == FILIAL_PROPACK:
            raise ValueError(
                "A PROPACK (63_1) tem tools próprias: use propack_ordens_producao / "
                "propack_resumo_producao."
            )
        clausulas.append("f.sk_filial = %s")
        params.append(sk_filial)
    _aplicar_periodo("dat_producao", data_inicio, data_fim, clausulas, params)
    if tipo is not None:
        clausulas.append("f.tipo_op = %s")
        params.append(_TIPOS_OP[tipo])
    if situacao is not None:
        status = _STATUS_OP[situacao]
        clausulas.append(f"f.status_op IN ({', '.join(['%s'] * len(status))})")
        params.extend(status)
    if negocio:
        neg = negocio.strip().upper()
        if neg not in _NEGOCIOS:
            raise ValueError(f"negocio inválido: {negocio!r}. Opções: {sorted(_NEGOCIOS)}")
        clausulas.append("p.grupo_negocio = %s")
        params.append(neg)
    if linha:
        clausulas.append("p.linha_produto = %s")
        params.append(linha.strip().upper())
    if sk_produto is not None:
        clausulas.append("f.cod_material = %s")
        params.append(int(sk_produto))
    if material:
        clausulas.append("f.des_geral LIKE %s")
        params.append(_like(material))
    if num_fitec:
        from .fitec import _num_fitec  # import tardio: evita ciclo fitec <-> producao

        clausulas.append(
            "f.cod_material = (SELECT CAST(TRIM(x.cod_sistema) AS UNSIGNED) "
            "FROM fitec x WHERE x.num_fitec = %s)"
        )
        params.append(_num_fitec(num_fitec))
    return clausulas, params


def producao_ordens(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    filial: Optional[str] = None,
    tipo: Optional[str] = None,
    situacao: Optional[str] = None,
    negocio: Optional[str] = None,
    sk_produto: Optional[int] = None,
    material: Optional[str] = None,
    num_fitec: Optional[str] = None,
    linha: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    offset: int = 0,
) -> list[dict]:
    """OPs das fábricas de bag, uma a uma, da data programada mais recente para a mais antiga.

    `tipo`: 'origem' | 'derivada' | None (as duas). `derivadas` = nº de OPs
    filhas diretas; `op_pai` = OP de origem (nas derivadas).
    """
    clausulas, params = _where_producao(
        data_inicio, data_fim, filial, tipo, situacao, negocio, sk_produto,
        material, num_fitec, linha,
    )
    params.extend([limite, max(0, int(offset))])
    sql = f"""
        SELECT
            f.num_op,
            {_TIPO}                            AS tipo,
            CAST(f.op_origem AS UNSIGNED)      AS op_pai,
            f.sk_filial,
            df.nome_filial,
            DATE(f.dat_producao)               AS dat_producao,
            f.status_op,
            f.cod_material                     AS sk_produto,
            {_DESC}                            AS material,
            p.linha_produto,
            p.grupo_negocio,
            fi.num_fitec,
            f.qtd_produzir,
            {_DERIVADAS}                       AS derivadas,
            f.dat_carga
        FROM fato_ordens_producao f
        {JOIN_FILIAL}
        {JOIN_PRODUTO_OP}
        {JOIN_FICHA_OP}
        WHERE {' AND '.join(clausulas)}
        ORDER BY f.dat_producao DESC, f.num_op DESC
        LIMIT %s OFFSET %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


# Whitelist de agrupamentos: só a CHAVE é validada; as expressões são literais.
_GRUPOS_PRODUCAO_BAG: dict[str, str] = {
    "filial": "CONCAT(f.sk_filial, ' ', COALESCE(df.nome_filial, ''))",
    "material": _DESC,
    "componente": f"SUBSTRING_INDEX({_DESC}, ' ', 2)",
    "linha": "p.linha_produto",
    "negocio": "p.grupo_negocio",
    "status": "f.status_op",
    "tipo": _TIPO,
    "mes": "DATE_FORMAT(f.dat_producao, '%%Y-%%m')",
}


def producao_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: str = "filial",
    tipo: Optional[str] = "origem",
    filial: Optional[str] = None,
    situacao: Optional[str] = None,
    negocio: Optional[str] = None,
    sk_produto: Optional[int] = None,
    material: Optional[str] = None,
    num_fitec: Optional[str] = None,
    linha: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
) -> list[dict]:
    """OPs das fábricas de bag agregadas num período (data programada).

    Padrão `tipo='origem'` (uma linha por produto final — somar com as
    derivadas contaria o mesmo bag duas vezes). Por grupo: `qtd_ops`,
    `ativas`, `encerradas`, `qtd_programada`, `materiais_distintos`,
    1ª/última data. Mais OPs primeiro; 'mes' em ordem cronológica.
    """
    if agrupar_por not in _GRUPOS_PRODUCAO_BAG:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_PRODUCAO_BAG)}"
        )
    col_grupo = _GRUPOS_PRODUCAO_BAG[agrupar_por]
    clausulas, params = _where_producao(
        data_inicio, data_fim, filial, tipo, situacao, negocio, sk_produto,
        material, num_fitec, linha,
    )
    ordem = "grupo ASC" if agrupar_por == "mes" else "qtd_ops DESC"
    params.append(limite)
    sql = f"""
        SELECT
            {col_grupo}                                        AS grupo,
            COUNT(*)                                           AS qtd_ops,
            CAST(SUM(f.status_op IN ('A', 'P')) AS SIGNED)     AS ativas,
            CAST(SUM(f.status_op IN ('C', 'F')) AS SIGNED)     AS encerradas,
            ROUND(SUM(f.qtd_produzir), 2)                      AS qtd_programada,
            COUNT(DISTINCT f.cod_material)                     AS materiais_distintos,
            DATE(MIN(f.dat_producao))                          AS primeira_data,
            DATE(MAX(f.dat_producao))                          AS ultima_data
        FROM fato_ordens_producao f
        {JOIN_FILIAL}
        {JOIN_PRODUTO_OP}
        WHERE {' AND '.join(clausulas)}
        GROUP BY grupo
        ORDER BY {ordem}
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def producao_familia(num_op: int, limite: int = LIMITE_PADRAO) -> list[dict]:
    """A família inteira de uma OP: sobe até a origem e desce por todas as derivadas.

    Aceita qualquer OP da família (origem ou derivada de qualquer nível).
    Uma linha por OP com `nivel` (0 = raiz), em ordem de nível. Não aplica
    escopo de filial (a família pode atravessar filiais, inclusive a 63_1).
    Se o pai da raiz não estiver na base (derivada órfã), a raiz devolvida
    é uma derivada com `op_pai` preenchido.
    """
    # `caminho` guarda as OPs já visitadas: a base tem derivadas que apontam
    # para si mesmas (17) e um ciclo de duas OPs — sem ele a CTE repetiria a
    # família até o teto de nível.
    sql = f"""
        WITH RECURSIVE sobe AS (
            SELECT num_op, CAST(op_origem AS UNSIGNED) AS pai, 0 AS passo,
                   CAST(num_op AS CHAR(1000)) AS caminho
              FROM fato_ordens_producao WHERE num_op = %s
            UNION ALL
            SELECT o.num_op, CAST(o.op_origem AS UNSIGNED), s.passo + 1,
                   CONCAT(s.caminho, ',', o.num_op)
              FROM fato_ordens_producao o JOIN sobe s ON o.num_op = s.pai
             WHERE FIND_IN_SET(o.num_op, s.caminho) = 0 AND s.passo < {_MAX_NIVEL}
        ),
        raiz AS (SELECT num_op FROM sobe ORDER BY passo DESC LIMIT 1),
        desce AS (
            SELECT num_op, 0 AS nivel, CAST(num_op AS CHAR(1000)) AS caminho FROM raiz
            UNION ALL
            SELECT o.num_op, a.nivel + 1, CONCAT(a.caminho, ',', o.num_op)
              FROM fato_ordens_producao o JOIN desce a ON o.op_origem = a.num_op
             WHERE FIND_IN_SET(o.num_op, a.caminho) = 0 AND a.nivel < {_MAX_NIVEL}
        )
        SELECT
            a.nivel,
            f.num_op,
            {_TIPO}                            AS tipo,
            CAST(f.op_origem AS UNSIGNED)      AS op_pai,
            f.sk_filial,
            df.nome_filial,
            DATE(f.dat_producao)               AS dat_producao,
            f.status_op,
            f.cod_material                     AS sk_produto,
            {_DESC}                            AS material,
            p.linha_produto,
            p.grupo_negocio,
            fi.num_fitec,
            f.qtd_produzir
        FROM desce a
        JOIN fato_ordens_producao f ON f.num_op = a.num_op
        {JOIN_FILIAL}
        {JOIN_PRODUTO_OP}
        {JOIN_FICHA_OP}
        ORDER BY a.nivel, f.op_origem, f.num_op
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, [int(num_op), limite])
        linhas = cursor.fetchall()
    # Peças do componente por peça da raiz (4 alças por bag, etc.).
    if linhas:
        qtd_raiz = float(linhas[0]["qtd_produzir"] or 0)
        for linha in linhas:
            qtd = linha["qtd_produzir"]
            linha["pecas_por_unidade_raiz"] = (
                round(float(qtd) / qtd_raiz, 4)
                if linha["nivel"] > 0 and qtd is not None and qtd_raiz > 0
                else None
            )
    return linhas
