"""Quadro de pessoal: headcount, admissões, saídas e massa salarial — fato_quadro_pessoal.

Fonte: VW_QV_CADASTRO_FUNC (só não afastados), job noturno etl_custos.py
(ETL de7050f). A gold já chega AGREGADA: uma linha por mês × empresa × filial
× área, sem nome, código, cargo nem salário individual (o dado individual só
existe na Bronze, que a limpeza de 5 dias apaga).

Exposto em 11/12/2026, COM a massa salarial, a pedido da diretoria (em
04/12/2026 a tabela tinha ficado fora). O CUSTO da folha é outra coisa: o
pacote PESSOAL da fato_despesas_industria, que entrou nas tools de despesas
no mesmo dia (erp/despesas.py), aberto até seção × conta.

Proteção (MIN_FUNCIONARIOS_MASSA): a massa salarial e o salário médio só saem
em grupos de mês × grupo com pelo menos esse número de funcionários; abaixo,
vêm nulos. Hoje nenhuma linha fica abaixo (a menor é a PROSPER, com 6), mas a
área (`dpto_criado`) vem 'OUTROS' em 100% das linhas por uma regra do ETL que
não pegou. Quando o ETL corrigir, haverá grupos como DIRETORIA com 2 ou 3
pessoas, cuja massa seria o salário delas — por isso o agrupamento por área
ainda NÃO existe aqui e, quando entrar, já cai sob o piso. O grão da resposta
é sempre mês × grupo: headcount é estoque e não soma entre meses.

Pegadinhas (confirmadas contra os dados em 11/12/2026):
  - `funcionarios` = distintos no cadastro do mês; `headcount` = desses, os
    sem rescisão até o mês. A massa é a soma do salário de TODOS os
    funcionários do mês, então o salário médio é massa ÷ funcionarios.
  - A massa é o SALÁRIO-BASE cadastrado (VLR_SALARIO): sem encargos, horas
    extras, adicionais, benefícios, férias nem 13º. NÃO é o custo da folha
    (~R$ 1,5 mi/mês de massa contra ~R$ 3 mi/mês do pacote PESSOAL no OMA).
  - `rescisoes_mes` NÃO sai: a data de rescisão quase nunca vem preenchida
    (14 de ~590 saídas em 2026). Saídas = `saidas_mes`: estava na folha do mês
    anterior e não está na deste (rescisão ou afastamento), contada na filial
    do mês anterior; nula no 1º mês extraído (não há mês anterior).
  - Janela curta: a view só tem 13 meses (desde dez/2025). O mês corrente é a
    foto da última carga noturna (admissões/saídas parciais).
  - Cobertura: 7 filiais (60_1, 60_2, 60_3, 61_1, 62_1, 63_1, 66_1); GW
    (69_1) e PROPACK PARAGUAI (71_1) não têm linhas.
  - O GRUPO_NEGOCIO não se aplica.
"""

import logging
from datetime import date
from typing import Any, Optional

from .conexao import obter_cursor
from .repositorio import JOIN_FILIAL, LIMITE_PADRAO, _validar_filial

logger = logging.getLogger("erp.pessoal")

# Piso de funcionários por mês × grupo para a massa salarial sair. Não pode ser
# reduzido por parâmetro (quadro_pessoal só aceita valores maiores).
MIN_FUNCIONARIOS_MASSA = 5

AVISO_QUADRO = (
    "massa_salarial = soma do SALÁRIO-BASE cadastrado: sem encargos, horas "
    "extras, benefícios, férias e 13º — não é o custo da folha. Headcount é "
    "foto do mês: não some entre meses. Histórico só desde 12/2025; o mês "
    "corrente é parcial (admissões/saídas até a última carga)."
)

# Whitelist de agrupamentos: só a CHAVE é validada; expressões são literais.
# Sem 'area' de propósito — ver o docstring do módulo.
_GRUPOS_QUADRO: dict[str, str] = {
    "total": "'GRUPO AMB'",
    "filial": "CONCAT(f.sk_filial, ' ', COALESCE(df.nome_filial, ''))",
}


def quadro_pessoal(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupar_por: str = "total",
    filial: Optional[str] = None,
    limite: int = LIMITE_PADRAO,
    *,
    minimo_massa: int = MIN_FUNCIONARIOS_MASSA,
) -> list[dict]:
    """Quadro de pessoal por mês × grupo, em ordem cronológica.

    Devolve por linha: mes ('AAAA-MM'), grupo, funcionarios, headcount,
    admissoes, saidas, massa_salarial e salario_medio (estes dois nulos abaixo
    do piso de funcionários). O período é MENSAL (o início vira o dia 1). Com
    `limite` menor que o total, ficam os meses MAIS RECENTES.
    """
    if agrupar_por not in _GRUPOS_QUADRO:
        raise ValueError(
            f"agrupar_por inválido: {agrupar_por!r}. Opções: {sorted(_GRUPOS_QUADRO)}"
        )
    piso = max(int(minimo_massa), MIN_FUNCIONARIOS_MASSA)
    clausulas: list[str] = ["1 = 1"]
    params: list[Any] = [piso, piso]
    if data_inicio is not None:
        clausulas.append("f.dat_referencia >= %s")
        params.append(data_inicio.replace(day=1))
    if data_fim is not None:
        clausulas.append("f.dat_referencia <= %s")
        params.append(data_fim)
    if filial is not None:
        clausulas.append("f.sk_filial = %s")
        params.append(_validar_filial(filial))
    params.append(limite)

    # GROUP BY pela coluna, não pelo alias: a tabela tem uma coluna `mes`
    # (número do mês) e, no GROUP BY, o MySQL prefere a coluna ao alias —
    # dez/2025 e dez/2026 virariam um grupo só.
    sql = f"""
        SELECT
            DATE_FORMAT(f.dat_referencia, '%%Y-%%m')          AS mes,
            {_GRUPOS_QUADRO[agrupar_por]}                     AS grupo,
            CAST(SUM(f.funcionarios) AS SIGNED)               AS funcionarios,
            CAST(SUM(f.headcount) AS SIGNED)                  AS headcount,
            CAST(SUM(f.admissoes_mes) AS SIGNED)              AS admissoes,
            CAST(SUM(f.saidas_mes) AS SIGNED)                 AS saidas,
            CASE WHEN SUM(f.funcionarios) >= %s
                 THEN ROUND(SUM(f.massa_salarial), 2) END     AS massa_salarial,
            CASE WHEN SUM(f.funcionarios) >= %s
                 THEN ROUND(SUM(f.massa_salarial) / SUM(f.funcionarios), 2)
            END                                               AS salario_medio
        FROM fato_quadro_pessoal f
        {JOIN_FILIAL}
        WHERE {' AND '.join(clausulas)}
        GROUP BY f.dat_referencia, grupo
        ORDER BY f.dat_referencia DESC, funcionarios DESC
        LIMIT %s
    """
    with obter_cursor() as cursor:
        cursor.execute(sql, params)
        linhas = cursor.fetchall()
    # O LIMIT corta os meses mais antigos; a resposta sai em ordem cronológica.
    return sorted(linhas, key=lambda r: (r["mes"], -(r["funcionarios"] or 0)))
