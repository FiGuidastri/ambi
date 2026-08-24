"""Pacote de acesso aos dados da Nata do Campo (laticínio do Grupo AMB).

Mesmo servidor MySQL do ERP, schemas `dw_amb` (faturamento/pedidos) e
`crm_natadocampo` (ações de prospecção e repasse de leads). Ver
`ndc.repositorio` para as pegadinhas do modelo — em especial a coluna
`registo` corrompida no faturamento e a mistura de unidades em `quant`.
"""

from .conexao import SCHEMA_CRM, SCHEMA_DW, obter_cursor
from .repositorio import (
    acoes,
    faturamento_detalhe,
    pedidos,
    repasses,
    resumo_acoes,
    resumo_faturamento,
    resumo_pedidos,
    resumo_repasses,
)

__all__ = [
    "obter_cursor",
    "SCHEMA_DW",
    "SCHEMA_CRM",
    # faturamento (venda / troca)
    "faturamento_detalhe",
    "resumo_faturamento",
    # pedidos
    "pedidos",
    "resumo_pedidos",
    # ações de CRM (SDR / vendedor)
    "acoes",
    "resumo_acoes",
    # repasse de leads SDR -> vendedor (funil de prospecção)
    "repasses",
    "resumo_repasses",
]
