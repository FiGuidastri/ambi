"""Pacote de acesso à camada gold ERP (MySQL Hostgator)."""

from .conexao import obter_cursor, testar_conexao
from .repositorio import (
    FILIAL_PROPACK,
    amostras_faturadas,
    amostras_pedidos,
    buscar_cliente_por_nome,
    buscar_produto_por_nome,
    buscar_vendedor_por_nome,
    carteira_clientes,
    carteira_resumo,
    cotacoes_abertas,
    cotacoes_periodo,
    crm_acoes,
    crm_resumo_acoes,
    faturamento_detalhe,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
    ordens_producao,
    pedidos_periodo,
    resumo_cotacoes,
    resumo_faturamento,
    resumo_pedidos,
    resumo_producao,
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
    "buscar_produto_por_nome",
    # tools especializadas
    "cotacoes_abertas",
    "cotacoes_periodo",
    "pedidos_periodo",
    "faturamento_detalhe",
    "resumo_faturamento",
    "resumo_pedidos",
    "resumo_cotacoes",
    "amostras_faturadas",
    "amostras_pedidos",
    # relatórios de carteira
    "carteira_resumo",
    "carteira_clientes",
    # CRM de ações comerciais (vw_crm_acoes / _sdr / _vendedor)
    "crm_acoes",
    "crm_resumo_acoes",
    # escopo por filial (PROPACK) e ordens de produção
    "FILIAL_PROPACK",
    "ordens_producao",
    "resumo_producao",
]
