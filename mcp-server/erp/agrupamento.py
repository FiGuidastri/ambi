"""Agrupamento em vários níveis (até 3) para os resumos de compras e despesas.

Pedido de 16/12/2026: o detalhe linha a linha não cabe na conversa (a
manutenção de 2026 tem ~3.600 lançamentos), então o modelo somava tudo. A
abertura em níveis (fornecedor × conta × mês, material × fornecedor...) dá o
meio-termo: uma tabela aberta que cabe na resposta.

Segurança: como nos resumos de um nível, só as CHAVES vêm do chamador e são
validadas contra a whitelist do módulo dono; as expressões SQL são literais.
"""

from typing import Any, Optional, Sequence, Union

MAX_NIVEIS = 3


def normalizar_niveis(
    agrupar_por: Union[str, Sequence[str]], opcoes: dict[str, str]
) -> list[str]:
    """Valida `agrupar_por` (uma chave ou lista de 1 a MAX_NIVEIS chaves distintas)."""
    niveis = [agrupar_por] if isinstance(agrupar_por, str) else list(agrupar_por)
    if not 1 <= len(niveis) <= MAX_NIVEIS:
        raise ValueError(
            f"agrupar_por aceita de 1 a {MAX_NIVEIS} níveis; vieram {len(niveis)}."
        )
    if len(set(niveis)) != len(niveis):
        raise ValueError(f"agrupar_por com nível repetido: {niveis}.")
    invalidos = [n for n in niveis if n not in opcoes]
    if invalidos:
        raise ValueError(
            f"agrupar_por inválido: {invalidos}. Opções: {sorted(opcoes)}"
        )
    return niveis


def sql_niveis(
    niveis: list[str],
    opcoes: dict[str, str],
    agregados: str,
    origem: str,
    metrica: str,
    temporais: set[str],
    ordem_fixa: Optional[dict[str, str]] = None,
) -> str:
    """SELECT agrupado por vários níveis, em ordem de relatório.

    Os níveis saem como g1..gN (aliases que não colidem com coluna nenhuma —
    a fato_despesas_industria tem `mes` e `ano`, e no GROUP BY o MySQL
    prefere a coluna ao alias). Ordem hierárquica: cada nível não temporal
    pelo subtotal da `metrica` no seu ramo (maior primeiro), o temporal em
    ordem cronológica — fornecedor × mês lista o maior fornecedor com os seus
    meses em ordem, depois o segundo. `grupos_no_filtro` = combinações
    existentes, antes do LIMIT (o último %s). `origem` = FROM ... WHERE ...
    `ordem_fixa`: nível -> expressão AGREGADA que dá a sua ordem natural (a
    etapa do funil pela posição no quadro, não pelo volume); sai como o1..oN
    e é descartada por renomear_niveis.
    """
    ordem_fixa = ordem_fixa or {}
    selecao = ", ".join(
        [f"{opcoes[n]} AS g{i}" for i, n in enumerate(niveis, 1)]
        + [f"{ordem_fixa[n]} AS o{i}" for i, n in enumerate(niveis, 1) if n in ordem_fixa]
    )
    grupos = ", ".join(f"g{i}" for i in range(1, len(niveis) + 1))
    ordem: list[str] = []
    for i, nivel in enumerate(niveis, 1):
        if nivel in ordem_fixa:
            ordem.append(f"t.o{i} ASC")
            ordem.append(f"t.g{i} ASC")
            continue
        if nivel in temporais:
            ordem.append(f"t.g{i} ASC")
            continue
        particao = ", ".join(f"t.g{j}" for j in range(1, i + 1))
        ordem.append(f"SUM(t.{metrica}) OVER (PARTITION BY {particao}) DESC")
        ordem.append(f"t.g{i} ASC")
    return f"""
        SELECT t.*, COUNT(*) OVER () AS grupos_no_filtro
        FROM (
            SELECT {selecao}, {agregados}
            {origem}
            GROUP BY {grupos}
        ) t
        ORDER BY {', '.join(ordem)}
        LIMIT %s
    """


def renomear_niveis(
    linhas: list[dict], niveis: list[str]
) -> tuple[list[dict], int]:
    """Troca g1..gN pelos nomes dos níveis (na frente), descarta o1..oN e separa `grupos_no_filtro`."""
    total = int(linhas[0]["grupos_no_filtro"]) if linhas else 0
    saida: list[dict] = []
    for linha in linhas:
        nova: dict[str, Any] = {n: linha[f"g{i}"] for i, n in enumerate(niveis, 1)}
        for chave, valor in linha.items():
            if chave != "grupos_no_filtro" and not (
                chave[:1] in ("g", "o") and chave[1:].isdigit()
            ):
                nova[chave] = valor
        saida.append(nova)
    return saida, total
