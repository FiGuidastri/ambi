"""Pacote de acesso à camada gold ERP (MySQL Hostgator)."""

from .conexao import obter_cursor, testar_conexao
from .repositorio import (
    buscar_cliente_por_nome,
    buscar_vendedor_por_nome,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
)

__all__ = [
    "obter_cursor",
    "testar_conexao",
    "listar_pedidos",
    "listar_cotacoes",
    "listar_faturamento",
    "buscar_cliente_por_nome",
    "buscar_vendedor_por_nome",
]
