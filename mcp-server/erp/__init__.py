"""Pacote de acesso à camada gold ERP (MySQL Hostgator)."""

from .conexao import obter_cursor, testar_conexao
from .repositorio import (
    buscar_cliente_por_nome,
    buscar_vendedor_por_nome,
    cotacoes_abertas,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
    pedidos_periodo,
    resumo_faturamento,
)

__all__ = [
    "obter_cursor",
    "testar_conexao",
    # consultas base
    "listar_pedidos",
    "listar_cotacoes",
    "listar_faturamento",
    "buscar_cliente_por_nome",
    "buscar_vendedor_por_nome",
    # tools especializadas
    "cotacoes_abertas",
    "pedidos_periodo",
    "resumo_faturamento",
]
