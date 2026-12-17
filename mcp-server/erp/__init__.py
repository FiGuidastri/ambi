"""Pacote de acesso à camada gold ERP (MySQL Hostgator)."""

from .conexao import obter_cursor, testar_conexao
from .repositorio import (
    FILIAL_PROPACK,
    FILIAL_PROSPER,
    FILIAL_RC_GENETICA,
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
from .rc_genetica import SITUACOES as SITUACOES_RC, rc_pedidos, rc_resumo_pedidos
from .compras import (
    compras_entradas,
    compras_prazo_pagamento,
    compras_resumo,
    compras_resumo_niveis,
    ordens_compra,
    totais_entradas,
    totais_ordens_compra,
)
from .despesas import (
    AVISO_PESSOAL,
    AVISO_SEM_PESSOAL,
    PACOTE_PESSOAL,
    despesas_lancamentos,
    despesas_resumo,
    despesas_resumo_niveis,
    totais_lancamentos,
)
from .producao import producao_familia, producao_ordens, producao_resumo
from .crm import (
    SEM_DEFINICAO,
    TIPOS_COBRANCA,
    crm_funil_cards,
    crm_funil_movimentos,
    crm_funil_resumo,
    crm_painel,
    crm_planos_acao,
)
from .pessoal import AVISO_QUADRO, MIN_FUNCIONARIOS_MASSA, quadro_pessoal
from .fitec import (
    fitec_fichas,
    fitec_formulacao,
    fitec_revisoes,
    totais_fichas,
    totais_formulacao,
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
    # CRM do BAG lido nas tabelas do app: funil, painel de cobranças, planos
    "crm_funil_resumo",
    "crm_funil_cards",
    "crm_funil_movimentos",
    "crm_painel",
    "crm_planos_acao",
    "TIPOS_COBRANCA",
    "SEM_DEFINICAO",
    # escopo por filial (PROPACK) e ordens de produção
    "FILIAL_PROPACK",
    # PROSPER (62_1): laticínio Nata do Campo + leite a granel; consultas do repositório
    "FILIAL_PROSPER",
    # RC Genética (66_1): pedidos com a situação pelas notas; faturamento pelo repositório
    "FILIAL_RC_GENETICA",
    "rc_pedidos",
    "rc_resumo_pedidos",
    "SITUACOES_RC",
    "ordens_producao",
    "resumo_producao",
    # compras (entradas, OCs pendentes, prazo) e despesas da indústria
    "compras_entradas",
    "compras_resumo",
    "compras_prazo_pagamento",
    "ordens_compra",
    "totais_ordens_compra",
    "compras_resumo_niveis",
    "totais_entradas",
    "despesas_resumo",
    "despesas_resumo_niveis",
    "despesas_lancamentos",
    "totais_lancamentos",
    "AVISO_PESSOAL",
    "AVISO_SEM_PESSOAL",
    "PACOTE_PESSOAL",
    # fichas técnicas dos bags (planilhas FITEC)
    "fitec_fichas",
    "fitec_formulacao",
    "fitec_revisoes",
    "totais_fichas",
    "totais_formulacao",
    # OPs das fábricas de bag (origem + derivadas; a PROPACK fica nas propack_*)
    "producao_ordens",
    "producao_resumo",
    "producao_familia",
    # quadro de pessoal agregado (headcount + massa salarial; o custo da folha está nas despesas)
    "quadro_pessoal",
    "AVISO_QUADRO",
    "MIN_FUNCIONARIOS_MASSA",
]
