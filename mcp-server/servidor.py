"""MCP server do AMBI — expõe a camada erp/ como tools para o Claude Cowork.

Transport: streamable-http (o que o Claude Cowork consome). Porta e token vêm
do .env do mcp-server. O servidor NÃO fala com nenhum modelo de IA nem usa
chave da Anthropic: ele só publica ferramentas e executa consultas ao ERP.

Proteção: todo endpoint exige `Authorization: Bearer <MCP_BEARER_TOKEN>`,
exceto GET /health (para monitoração/NSSM). O servidor se recusa a subir se o
token não estiver definido — não há modo "sem autenticação".

Rodar (dev):
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe servidor.py
Endpoints:
    GET  /health           -> {"status":"ok","service":"mcp-server"}  (sem auth)
    POST /mcp              -> protocolo MCP (streamable-http)          (com auth)
"""

import functools
import json
import logging
import os
import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv

# .env explícito (mesmo motivo do erp.conexao: CWD do serviço NSSM difere).
load_dotenv(Path(__file__).resolve().parent / ".env")

from mcp.server.fastmcp import FastMCP  # noqa: E402  (após load_dotenv proposital)
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse, Response  # noqa: E402

import erp  # noqa: E402
import ndc  # noqa: E402  (Nata do Campo — laticínio, schemas dw_amb/crm_natadocampo)
import busca  # noqa: E402  (busca semantica no ChromaDB — Fase 2.5)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("mcp-server")

# Logger de auditoria: registra cada chamada de tool (nome + argumentos). O
# "quem" (identidade por usuário) virá com OAuth; por ora capturamos o quê/quando,
# que é o que dá rastreabilidade no piloto. Vai para o mesmo log do serviço.
audit = logging.getLogger("mcp-server.audit")


def auditar(func):
    """Decorator que loga a invocação de uma tool antes de executá-la."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            args_str = json.dumps(kwargs, default=str, ensure_ascii=False)
        except Exception:  # noqa: BLE001 - log nunca pode derrubar a tool
            args_str = str(kwargs)
        audit.info("TOOL %s args=%s", func.__name__, args_str)
        return func(*args, **kwargs)

    return wrapper

# --- Configuração e validação de boot ---------------------------------------
TOKEN = os.environ.get("MCP_BEARER_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError(
        "MCP_BEARER_TOKEN ausente ou vazio no .env — o MCP server não sobe sem "
        "token. Defina um valor forte antes de iniciar o serviço."
    )
PORTA = int(os.environ.get("MCP_PORT", "8011"))

# Host público pelo qual o MCP é acessado (via proxy do VPS). A proteção
# anti-DNS-rebinding do SDK valida o header Host; sem listar o host público
# aqui, requisições vindas do proxy levam 421 "Invalid Host header".
HOST_PUBLICO = os.environ.get("MCP_HOST_PUBLICO", "").strip()

# Limite padrão de linhas por tool (menor que o do repositório, para respostas
# enxutas ao modelo). O chamador pode aumentar via parâmetro `limite`.
LIMITE_TOOL = 50

# Teto rígido de linhas por chamada. `limite` vem de input não confiável (o
# modelo); sem teto, um valor enorme permitiria exfiltrar toda a base ou estourar
# memória numa única chamada.
LIMITE_MAX = 500


def _capar(limite: int) -> int:
    """Restringe o limite a [1, LIMITE_MAX]; cai no padrão se vier inválido."""
    try:
        return max(1, min(int(limite), LIMITE_MAX))
    except (TypeError, ValueError):
        return LIMITE_TOOL


# Teto menor para a busca semântica: cada resultado é um trecho de texto que vai
# para o contexto do modelo; muitos trechos incham a resposta sem ganho.
LIMITE_BUSCA_PADRAO = 5
LIMITE_BUSCA_MAX = 20


def _capar_busca(limite: int) -> int:
    """Restringe o limite de resultados de busca a [1, LIMITE_BUSCA_MAX]."""
    try:
        return max(1, min(int(limite), LIMITE_BUSCA_MAX))
    except (TypeError, ValueError):
        return LIMITE_BUSCA_PADRAO

_hosts_permitidos = [f"localhost:{PORTA}", f"127.0.0.1:{PORTA}"]
_origens_permitidas = [f"http://localhost:{PORTA}", f"http://127.0.0.1:{PORTA}"]
if HOST_PUBLICO:
    _hosts_permitidos.append(HOST_PUBLICO)
    _origens_permitidas.append(f"https://{HOST_PUBLICO}")

mcp = FastMCP(
    "ambi-mcp",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_hosts_permitidos,
        allowed_origins=_origens_permitidas,
    ),
)


# --- Serialização ------------------------------------------------------------
def _serializar(linhas: list[dict]) -> list[dict]:
    """Converte tipos não-JSON (datas) das linhas do MySQL para strings ISO."""
    saida: list[dict] = []
    for linha in linhas:
        convertida = {
            chave: (valor.isoformat() if isinstance(valor, (date, datetime)) else valor)
            for chave, valor in linha.items()
        }
        saida.append(convertida)
    return saida


# --- Autenticação ------------------------------------------------------------
class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Exige Authorization: Bearer <token> em tudo, exceto GET /health."""

    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._esperado = f"Bearer {token}"

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        if request.url.path.rstrip("/") != "/mcp":
            # Sondas de OAuth do conector do Claude (/.well-known/*, /register,
            # /404.shtml do Apache): 404 limpo. Responder 401 faz o cliente
            # insistir no fluxo OAuth e falhar com "erro no serviço de login".
            logger.info("Rota inexistente: %s", request.url.path)
            return JSONResponse({"detail": "não encontrado"}, status_code=404)
        recebido = request.headers.get("authorization", "")
        # compare_digest evita timing attack na comparação do token.
        if not secrets.compare_digest(recebido, self._esperado):
            logger.warning("Acesso negado a %s (token ausente/inválido)", request.url.path)
            return JSONResponse({"detail": "não autorizado"}, status_code=401)
        return await call_next(request)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    """Health check sem autenticação, no padrão do projeto."""
    return JSONResponse({"status": "ok", "service": "mcp-server"})


# --- Tools (expõem o pacote erp ao Claude Cowork) ----------------------------
@mcp.tool()
@auditar
def cotacoes_abertas(
    sk_vendedor: Optional[int] = None,
    temperatura: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Cotações em aberto (aguardando fechamento), priorizadas por temperatura.

    Use para perguntas sobre cotações pendentes/abertas, oportunidades quentes
    ou follow-up comercial. Ordena QUENTE > MORNO > FRIO > NULO.
    `temperatura` filtra um nível ('QUENTE'|'MORNO'|'FRIO'|'NULO'). `sk_vendedor`,
    `sk_cliente` e `sk_produto` filtram — resolva os nomes antes com
    buscar_vendedor/buscar_cliente/buscar_produto.
    Margem por linha: `vlr_mc_total` (R$), `vlr_unit_mc`/`vlr_unit_mc_liquido`
    (R$/unid.) e `pct_mc` em FRAÇÃO (0.17 = 17%); pode ser negativa (cotação
    abaixo do custo). Traz também `condicao_pagamento`, `vlr_custo` e
    `custo_operacional`.
    """
    linhas = erp.cotacoes_abertas(
        sk_vendedor=sk_vendedor,
        temperatura=temperatura,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "cotacoes": _serializar(linhas)}


@mcp.tool()
@auditar
def pedidos_periodo(
    data_inicio: date,
    data_fim: date,
    apenas_pendentes: bool = False,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Pedidos emitidos num período (datas ISO, ex.: 2026-01-01).

    Use para "pedidos do mês/trimestre", "o que está pendente". Com
    `apenas_pendentes=True` traz só status PENDENTE (ainda não atendidos).
    `sk_cliente`, `sk_vendedor` e `sk_produto` filtram — resolva os nomes antes
    com buscar_cliente/buscar_vendedor/buscar_produto. `segmento` filtra pelo
    segmento DO PRODUTO. `sk_pedido` traz as linhas de UM pedido (use um
    período largo cobrindo a emissão); cruza com as notas de
    faturamento_detalhe por `sk_pedido` = `sk_pedido_origem` e `sk_produto`.
    Um produto pode aparecer em várias linhas do mesmo pedido (parcelas de
    entrega, com os mesmos valores unitários). `offset` pagina (some com
    `limite` para varrer além do teto de uma chamada: offset=0, depois
    offset=limite, etc.).
    Margem e comissão por linha: `vlr_total_margem`, `vlr_total_margem_liquida`
    e `vlr_total_cpv` são sobre a quantidade PEDIDA (incluem o já faturado);
    a margem só do saldo a faturar está em `vlr_total_margem_pendente` e
    `vlr_total_margem_liquida_pendente`. `pct_atendimento`, `pct_margem_liquida`
    e `percentual_comissao` vêm em FRAÇÃO (0.17 = 17%); `percentual_icms` vem em
    PONTO PERCENTUAL (12 = 12%). Comissão em R$ = qtd_pedido × vlr_comissao_unit.
    """
    linhas = erp.pedidos_periodo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        apenas_pendentes=apenas_pendentes,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "pedidos": _serializar(linhas)}


@mcp.tool()
@auditar
def resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "vendedor", "cliente", "segmento", "segmento_cliente",
        "produto", "linha", "uf", "mes",
    ] = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Faturamento agregado num período (datas ISO), somando quantidade e R$.

    Use para "quanto faturamos" (em R$ E em volume), rankings e totais.
    `agrupar_por` define a dimensão: vendedor, cliente, segmento (DO PRODUTO),
    segmento_cliente, produto, linha (de produto), uf ou mes. Devolve, por grupo,
    qtd de notas, **quantidade (volume)**, total faturado, total bruto, receita
    líquida, tributos (total e cada parcela) e frete (maior total faturado
    primeiro). Filtros opcionais por cliente/vendedor/produto e `segmento`
    (do produto) — resolva os nomes antes com as tools buscar_*.
    RECEITA LÍQUIDA é `total_receita_liquida` — NÃO `total_faturado`, que é só
    bruto − IPI. `total_tributos` = ICMS + ICMS-ST + IPI + PIS + COFINS (as
    parcelas `total_icms`, `total_icms_st`, `total_ipi`, `total_pis`,
    `total_cofins` fecham com ele).
    MARGEM DO FATURADO (CPV/margem do pedido de origem, proporcionais à
    quantidade faturada): `total_cpv`, `total_margem` (contribuição),
    `total_margem_liquida`, `total_comissao` (R$). `pct_margem` e
    `pct_margem_liquida` são PONDERADOS e em FRAÇÃO (0.17 = 17%), calculados
    sobre o faturado das notas COM margem; podem ser negativos.
    `faturado_sem_margem` é o R$ das notas sem margem (pedido fora da base ou
    sem custo) — se for relevante frente ao `total_faturado`, diga isso ao
    citar a margem.
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


@mcp.tool()
@auditar
def buscar_cliente(termo: str, limite: int = 20) -> dict:
    """Busca clientes por parte do nome, devolvendo sk_cliente para usar em filtros.

    Resolva aqui o nome falado pelo usuário antes de filtrar pedidos/faturamento
    por cliente.
    """
    linhas = erp.buscar_cliente_por_nome(termo, limite=_capar(limite))
    return {"total": len(linhas), "clientes": _serializar(linhas)}


@mcp.tool()
@auditar
def buscar_vendedor(termo: str, limite: int = 20) -> dict:
    """Busca vendedores por parte do nome, devolvendo sk_vendedor para usar em filtros."""
    linhas = erp.buscar_vendedor_por_nome(termo, limite=_capar(limite))
    return {"total": len(linhas), "vendedores": _serializar(linhas)}


@mcp.tool()
@auditar
def buscar_produto(termo: str, limite: int = 20) -> dict:
    """Busca produtos por parte da descrição, devolvendo sk_produto para filtros.

    Resolva aqui o produto falado pelo usuário antes de filtrar pedidos,
    cotações, faturamento ou amostras por produto. Devolve também linha_produto
    e grupo_negocio (taxonomia do produto: BAG/LINER/OUTROS/SACARIA/TEXTIL).
    """
    linhas = erp.buscar_produto_por_nome(termo, limite=_capar(limite))
    return {"total": len(linhas), "produtos": _serializar(linhas)}


@mcp.tool()
@auditar
def cotacoes_periodo(
    data_inicio: date,
    data_fim: date,
    status: Optional[str] = None,
    situacao: Optional[str] = None,
    temperatura: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    resultado: Optional[str] = None,
    motivo: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Cotações incluídas num período (datas ISO) — TODAS, não só as abertas.

    Use para histórico e recortes: cotações fechadas/ganhas/perdidas, por
    período. Para SÓ as abertas priorizadas por temperatura, prefira
    cotacoes_abertas. `situacao` (ex.: 'ABERTO'), `status` (status_cotacao) e
    `temperatura` ('QUENTE'|'MORNO'|'FRIO'|'NULO') são filtros opcionais.
    `resultado` filtra o resultado do encerramento: 'GANHO TOTAL', 'GANHO
    PARCIAL', 'PERDA' ou 'NÃO INFORMADO' (fechada sem motivo); vem nulo quando
    a cotação não está FECHADO. `motivo` filtra o motivo da perda (só existe
    nas perdas): PREÇO, ESPECULAÇÃO, COMERCIAL, QUALIDADE, ENTREGA, OUTROS,
    ANALISE DE CRÉDITO, METODOLOGIA. Cada linha traz `resultado_cotacao`,
    `motivo_encerramento` e `pendencia_resultado` ('FECHADA SEM RESULTADO' |
    'ABERTA COM RESULTADO'; nulo = ok). Uma linha é um ITEM (cotação × produto):
    a mesma cotação (`sk_cotacao`) se repete por produto, com o mesmo resultado.
    O ERP não registra data/usuário do encerramento, valor ganho no ganho
    parcial nem o pedido gerado pela cotação.
    `sk_cliente`/`sk_vendedor`/`sk_produto` filtram — resolva os nomes antes.
    `offset` pagina (use com `limite` para varrer além do teto de uma chamada).
    Margem por linha: `vlr_mc_total` (R$), `vlr_unit_mc`/`vlr_unit_mc_liquido`
    (R$/unid.) e `pct_mc` em FRAÇÃO (0.17 = 17%); pode ser negativa. Traz também
    `condicao_pagamento`, `vlr_custo` e `custo_operacional`.
    """
    linhas = erp.cotacoes_periodo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        status=status,
        situacao=situacao,
        temperatura=temperatura,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        resultado=resultado,
        motivo=motivo,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "cotacoes": _serializar(linhas)}


@mcp.tool()
@auditar
def faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Faturamento NOTA A NOTA num período (datas ISO) — notas individuais.

    Use quando o usuário quer ver as notas em si (número, cliente, produto,
    quantidade, valores), não o total. Para somatórios/rankings use
    resumo_faturamento. Filtros opcionais por cliente/vendedor/produto e
    `segmento` (do produto). `sk_pedido` traz as notas de UM pedido (use um
    período largo, da emissão do pedido até hoje). `offset` pagina (use com
    `limite` para varrer além do teto de uma chamada).
    VÍNCULO: `sk_pedido_origem` é o pedido que originou a nota; com
    `sk_produto` identifica o item do pedido (cruza com pedidos_periodo).
    Por nota: receita líquida é `vlr_receita_liquida` (NÃO `vlr_faturado`, que é
    só bruto − IPI); `vlr_total_tributos` = ICMS + ICMS-ST (`vlr_icms_subst`) +
    IPI + PIS + COFINS; `vlr_frete`. `percentual_comissao` vem em FRAÇÃO
    (0.03 = 3%) e é SEMPRE a do pedido de origem.
    Margem da nota (do pedido de origem, proporcional à quantidade da nota):
    `vlr_total_cpv`, `vlr_total_margem` (contribuição),
    `vlr_total_margem_liquida`; unitários do pedido `custo_operacional` e
    `vlr_comissao_unit` (R$/unid.). Nulos = pedido fora da base ou sem custo.
    """
    linhas = erp.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "faturamentos": _serializar(linhas)}


@mcp.tool()
@auditar
def resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "vendedor", "cliente", "segmento", "segmento_cliente",
        "produto", "linha", "status", "uf", "mes",
    ] = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Pedidos agregados num período (datas ISO), somando valor e quantidade.

    Use para "quanto pedimos/vendemos em pedidos", rankings e totais de pedidos.
    `agrupar_por`: vendedor, cliente, segmento (DO PRODUTO), segmento_cliente,
    produto, linha, status, uf ou mes. Devolve por grupo: qtd de linhas, qtd
    total, valor total do pedido, valor pendente, margens, CPV e comissão.
    Filtros opcionais por cliente/vendedor/produto e `segmento` (do produto).
    `total_margem`, `total_margem_liquida` e `total_cpv` são sobre a quantidade
    PEDIDA (incluem pedidos já atendidos; desde 05/11/2026 — antes eram só
    sobre o saldo). Margem só da carteira a faturar: `total_margem_pendente` e
    `total_margem_liquida_pendente`. `total_comissao` (R$) soma só as linhas
    que têm comissão cadastrada. `pct_margem_liquida` e `pct_atendimento` são
    PONDERADOS (soma ÷ soma) e vêm em FRAÇÃO (0.17 = 17%) — para recortes
    maiores, recalcule a partir dos totais, nunca faça média simples dos pct.
    `pct_atendimento` = qtd faturada ÷ qtd pedida (linha sem faturamento conta
    como 0).
    """
    linhas = erp.resumo_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


@mcp.tool()
@auditar
def resumo_cotacoes(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "vendedor", "cliente", "produto", "linha", "segmento",
        "negocio", "temperatura", "status", "situacao", "resultado",
        "motivo", "uf", "mes",
    ] = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Cotações agregadas num período (datas ISO), somando valor e margem.

    Use para "quanto cotamos", rankings, totais, taxa de conversão e motivos
    de perda. `agrupar_por`: vendedor, cliente, produto, linha, segmento,
    negocio, temperatura, status, situacao, resultado, motivo, uf ou mes.
    Devolve por grupo: `qtd_cotacoes` (conta ITENS cotação × produto — uma
    cotação com 10 produtos conta 10), `qtd_cotacoes_distintas` (conta
    COTAÇÕES — use esta para contar cotações e para conversão), qtd total,
    valor total cotado, margem de contribuição total e `pct_mc` (margem ÷
    valor cotado, PONDERADO, em FRAÇÃO: 0.17 = 17%; pode ser negativo).
    Filtros opcionais por cliente/vendedor/produto.

    `resultado`: GANHO TOTAL, GANHO PARCIAL, PERDA, NÃO INFORMADO (fechada sem
    motivo) e nulo (não fechada). TAXA DE CONVERSÃO = distintas de GANHO TOTAL
    + GANHO PARCIAL ÷ distintas de GANHO TOTAL + GANHO PARCIAL + PERDA; nulo e
    NÃO INFORMADO ficam fora. Para conversão de um vendedor/cliente, agrupe
    por resultado filtrando o sk. `motivo` = motivo da PERDA (PREÇO,
    ESPECULAÇÃO, COMERCIAL, QUALIDADE, ENTREGA, OUTROS, ANALISE DE CRÉDITO,
    METODOLOGIA); o grupo nulo junta ganhos, abertas e não informadas — não é
    um motivo. As distintas só somam entre grupos quando o agrupamento é
    atributo da cotação; por produto/linha uma cotação aparece em vários grupos.
    O ERP não registra data/usuário do encerramento, valor ganho no ganho
    parcial nem o pedido gerado pela cotação.
    """
    linhas = erp.resumo_cotacoes(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


@mcp.tool()
@auditar
def amostras(
    tipo: Literal["faturadas", "pedidos"],
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Amostras num período (datas ISO). `tipo`: 'faturadas' ou 'pedidos'.

    'faturadas' = amostras que viraram nota fiscal (fato_fat_amostras, por
    data_amostra). 'pedidos' = pedidos de amostra (fato_pedidos_amostras, por
    data_emissao). NÃO respeita o escopo GRUPO_NEGOCIO — traz todos os negócios;
    a coluna `negocio` vem em cada linha. Filtros opcionais por cliente/vendedor/
    produto (resolva os nomes antes com as tools buscar_*).
    """
    if tipo == "faturadas":
        linhas = erp.amostras_faturadas(
            data_inicio=data_inicio,
            data_fim=data_fim,
            sk_cliente=sk_cliente,
            sk_vendedor=sk_vendedor,
            sk_produto=sk_produto,
            limite=_capar(limite),
        )
    else:
        linhas = erp.amostras_pedidos(
            data_inicio=data_inicio,
            data_fim=data_fim,
            sk_cliente=sk_cliente,
            sk_vendedor=sk_vendedor,
            sk_produto=sk_produto,
            limite=_capar(limite),
        )
    return {"total": len(linhas), "tipo": tipo, "amostras": _serializar(linhas)}


@mcp.tool()
@auditar
def carteira_resumo(
    meses: int = 12,
    data_ref: Optional[date] = None,
    segmento: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Carteira por vendedor: ativos vs inativos, volume e R$ (relatório).

    Para cada vendedor devolve: carteira (nº de clientes atribuídos), ativos,
    inativos, volume (quantidade) e total R$ na janela. Ativo = comprou nos
    últimos `meses` a partir de `data_ref` (default hoje). `segmento` restringe
    ao segmento DO PRODUTO ('INDUSTRIA'|'SEMENTES'|'FERTILIZANTES'|'AÇUCAR'|
    'CAFÉ'). `sk_vendedor` limita a um vendedor (resolva o nome com
    buscar_vendedor). Considera TODAS as compras do cliente. É a base do
    relatório 'ativos × carteira por vendedor'.
    """
    linhas = erp.carteira_resumo(
        meses=meses,
        data_ref=data_ref,
        segmento=segmento,
        sk_vendedor=sk_vendedor,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "meses_recencia": meses, "carteira": _serializar(linhas)}


@mcp.tool()
@auditar
def carteira_clientes(
    sk_vendedor: Optional[int] = None,
    meses: int = 12,
    data_ref: Optional[date] = None,
    segmento: Optional[str] = None,
    status: Literal["todos", "ativo", "inativo"] = "todos",
    limite: int = LIMITE_TOOL,
) -> dict:
    """Clientes da carteira, cliente a cliente, com status e recência (relatório).

    Lista cada cliente com: última compra, dias sem comprar, volume (quantidade)
    e R$ na janela dos últimos `meses` (a partir de `data_ref`, default hoje).
    `status` filtra 'ativo'|'inativo'|'todos'. `segmento` restringe ao segmento
    DO PRODUTO. `sk_vendedor` limita a um vendedor (RECOMENDADO — a carteira
    inteira é grande; resolva o nome com buscar_vendedor). Use para "quais
    clientes do vendedor X estão inativos".
    """
    linhas = erp.carteira_clientes(
        sk_vendedor=sk_vendedor,
        meses=meses,
        data_ref=data_ref,
        segmento=segmento,
        status=status,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "status": status, "clientes": _serializar(linhas)}


# --- Tools do CRM de ações comerciais (esforço/produtividade) ----------------
# Views vw_crm_acoes / _sdr / _vendedor, do MESMO schema gold do ERP: registram
# o que a equipe FEZ (ligou, visitou, propôs) — complemento das tools de
# cotação/pedido/faturamento, que registram o que foi VENDIDO. Os recortes
# 'sdr' e 'vendedor' se sobrepõem; somar os dois conta ações em duplicidade.
@mcp.tool()
@auditar
def crm_resumo_acoes(
    escopo: Literal["todas", "sdr", "vendedor"] = "todas",
    agrupar_por: Literal[
        "tipo_acao", "status", "vendedor", "autor", "perfil_autor", "vinculo",
        "cliente", "origem_cliente", "status_cliente", "potencial", "segmento",
        "uf", "cidade", "nota", "mes", "ano", "semana", "dia",
    ] = "tipo_acao",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_atrasadas: bool = False,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    vendedor: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    autor: Optional[str] = None,
    perfil_autor: Optional[str] = None,
    origem_cliente: Optional[str] = None,
    status_cliente: Optional[str] = None,
    potencial: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    nota_minima: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Ações do CRM comercial agregadas: produtividade da equipe (esforço).

    Use para "quantas visitas/ligações o vendedor X fez", "ações por mês",
    "follow-ups atrasados", "efetividade das ações". É o ESFORÇO comercial —
    para o resultado (R$) use resumo_pedidos/resumo_faturamento.
    Por grupo devolve: total, realizadas, pendentes, atrasadas, agendadas (data
    futura), alvos_distintos (clientes/prospects tocados) e nota_media (0 a 5).
    `escopo`: 'todas' (padrão), 'sdr' (só o pré-vendas) ou 'vendedor' (só com
    vendedor atribuído). ATENÇÃO: 'sdr' e 'vendedor' se SOBREPÕEM — nunca some
    os dois; para o total use 'todas'.
    `autor` = quem registrou a ação; `vendedor` = a quem a ação é atribuída
    (podem ser pessoas diferentes). perfil_autor: sdr|vendedor|gerente|
    assistente|diretoria. tipo_acao: ligacao|whatsapp|visita|proposta|followup|
    email|reuniao|outro. status: REALIZADA|PENDENTE. origem_cliente:
    ERP|PROSPECT. status_cliente: ATIVO|RISCO|NOVO. `segmento` é o segmento DO
    CLIENTE (busca parcial). `sk_cliente`/`sk_vendedor` aceitam as chaves de
    buscar_cliente/buscar_vendedor.
    """
    linhas = erp.crm_resumo_acoes(
        escopo=escopo,
        agrupar_por=agrupar_por,
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo_acao=tipo_acao,
        status=status,
        apenas_atrasadas=apenas_atrasadas,
        cliente=cliente,
        sk_cliente=sk_cliente,
        vendedor=vendedor,
        sk_vendedor=sk_vendedor,
        autor=autor,
        perfil_autor=perfil_autor,
        origem_cliente=origem_cliente,
        status_cliente=status_cliente,
        potencial=potencial,
        segmento=segmento,
        uf=uf,
        cidade=cidade,
        nota_minima=nota_minima,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "escopo": escopo,
        "agrupado_por": agrupar_por,
        "acoes": _serializar(linhas),
    }


@mcp.tool()
@auditar
def crm_acoes(
    escopo: Literal["todas", "sdr", "vendedor"] = "todas",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_atrasadas: bool = False,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    vendedor: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    autor: Optional[str] = None,
    perfil_autor: Optional[str] = None,
    origem_cliente: Optional[str] = None,
    status_cliente: Optional[str] = None,
    potencial: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    nota_minima: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Ações do CRM comercial uma a uma, com a observação escrita pela equipe.

    Use quando a pergunta pedir as ações em si: "o que foi feito no cliente X",
    "quais follow-ups estão atrasados", "agenda de visitas da semana". Para
    contagens prefira crm_resumo_acoes.
    Sem período informado, inclui as ações AGENDADAS no futuro (PENDENTE com
    data à frente). `apenas_atrasadas=True` traz só as pendências vencidas.
    Cada linha traz o alvo (cliente do ERP ou prospect), o vendedor atribuído,
    o autor do registro, a nota de efetividade e a `observacao` (texto livre,
    truncada em 500 caracteres). `offset` pagina (some com `limite`).
    Mesmo `escopo` e mesmos filtros de crm_resumo_acoes.
    """
    linhas = erp.crm_acoes(
        escopo=escopo,
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo_acao=tipo_acao,
        status=status,
        apenas_atrasadas=apenas_atrasadas,
        cliente=cliente,
        sk_cliente=sk_cliente,
        vendedor=vendedor,
        sk_vendedor=sk_vendedor,
        autor=autor,
        perfil_autor=perfil_autor,
        origem_cliente=origem_cliente,
        status_cliente=status_cliente,
        potencial=potencial,
        segmento=segmento,
        uf=uf,
        cidade=cidade,
        nota_minima=nota_minima,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "escopo": escopo,
        "acoes": _serializar(linhas),
    }


@mcp.tool()
@auditar
def buscar_conhecimento(
    consulta: str,
    fonte: Optional[Literal["whatsapp", "email", "arquivo"]] = None,
    limite: int = LIMITE_BUSCA_PADRAO,
) -> dict:
    """Busca semântica em CONVERSAS e COMUNICAÇÕES (WhatsApp, e-mail, arquivos) — não no ERP.

    Devolve TRECHOS de texto (o que as pessoas escreveram), não dados estruturados.
    Busca por SIGNIFICADO, não palavra exata: descreva o assunto. `fonte` filtra a
    origem ('whatsapp'|'email'|'arquivo'); omita para buscar em tudo. Cada resultado
    traz o texto, a origem (ex.: nome do grupo), a data e a similaridade (0..1).

    USE para contexto/qualitativo:
    - "O que foi combinado com o cliente ABC sobre prazo de pagamento?"
    - "Teve alguma mensagem no WhatsApp sobre o problema de entrega?"
    - "O que conversaram no grupo de desenvolvimento?"

    NÃO use para números/dados estruturados do ERP — use as tools de ERP:
    - "Quantas cotações abertas temos?"  -> cotacoes_abertas
    - "Pedidos do cliente ABC no mês"     -> pedidos_periodo / buscar_cliente
    - "Quanto faturamos por vendedor?"    -> resumo_faturamento
    """
    try:
        resultados = busca.busca_semantica(
            consulta=consulta, fonte=fonte, limite=_capar_busca(limite)
        )
        return {"total": len(resultados), "consulta": consulta, "resultados": resultados}
    except Exception as erro:  # noqa: BLE001 - não vazar internals ao cliente
        # Detalhe completo (modelo/dim, ChromaDB/Ollama offline) fica no log do
        # serviço; ao Claude vai só uma mensagem limpa, sem stack nem arquitetura.
        logger.error("Falha em buscar_conhecimento: %s", erro)
        return {
            "total": 0,
            "consulta": consulta,
            "resultados": [],
            "erro": "busca de conhecimento indisponível no momento",
        }


# --- Tools NDC (Nata do Campo — laticínio) -----------------------------------
# Universo SEPARADO do ERP: outra empresa, outros schemas (dw_amb e
# crm_natadocampo), outros produtos (leite, iogurte, queijo). Nunca misturar
# com as tools de ERP acima — não há chave em comum entre os dois modelos.
@mcp.tool()
@auditar
def ndc_resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "mes", "ano", "semana", "dia", "produto", "cliente",
        "agente", "uf", "municipio", "filial", "operacao", "tipo",
    ] = "mes",
    tipo: Literal["venda", "troca", "ambos"] = "venda",
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    agente: Optional[str] = None,
    uf: Optional[str] = None,
    municipio: Optional[str] = None,
    filial: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Faturamento da NATA DO CAMPO agregado: R$, volume e nº de notas.

    USE PARA QUALQUER PERGUNTA SOBRE LEITE, IOGURTE, QUEIJO OU "NATA DO CAMPO"
    (faturamento, vendas, volume, preço médio). É outra base, separada do ERP:
    não use as tools de faturamento do ERP para essas perguntas.
    `tipo`: 'venda' (padrão, operação FAT.TERCEIRO), 'troca' (FAT.REMESSA) ou
    'ambos' (os dois conjuntos são disjuntos, não há dupla contagem).
    Filtros por nome (`cliente`, `produto`, `agente`, `municipio`, `filial`) são
    busca parcial — não precisa resolver código antes. `uf` é exato ('SP').
    ATENÇÃO ao campo `unidades` da resposta: a base mistura LITRO, GRAMA e
    QUILOGRAMA — se vier mais de uma unidade no grupo, `quantidade` e
    `preco_medio` estão somando medidas diferentes e não devem ser reportados
    como volume/preço; agrupe por 'produto' para separar.
    """
    linhas = ndc.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        tipo=tipo,
        cliente=cliente,
        produto=produto,
        agente=agente,
        uf=uf,
        municipio=municipio,
        filial=filial,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "tipo": tipo,
        "faturamento": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    tipo: Literal["venda", "troca", "ambos"] = "venda",
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    agente: Optional[str] = None,
    uf: Optional[str] = None,
    municipio: Optional[str] = None,
    filial: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Faturamento da NATA DO CAMPO nota a nota (linha = item de nota fiscal).

    Use quando a pergunta pedir as notas em si ("quais notas", "detalhe do
    faturamento do cliente X"); para totais prefira ndc_resumo_faturamento.
    `tipo`: 'venda' (FAT.TERCEIRO), 'troca' (FAT.REMESSA) ou 'ambos'.
    O campo `data` é a data real da nota (reconstruída de ano/mês/dia — a
    coluna de data original da base é inválida e por isso não é devolvida).
    `offset` pagina (some com `limite` para varrer além do teto por chamada).
    """
    linhas = ndc.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo=tipo,
        cliente=cliente,
        produto=produto,
        agente=agente,
        uf=uf,
        municipio=municipio,
        filial=filial,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "tipo": tipo,
        "faturamento": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "mes", "ano", "dia", "status", "cliente", "produto",
        "vendedor", "uf", "cidade", "ramo", "tipo_nota",
    ] = "mes",
    status: Optional[str] = None,
    apenas_pendentes: bool = False,
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    vendedor: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Pedidos da NATA DO CAMPO agregados: valor, volume e pendência.

    Use para "pedidos de leite/iogurte", "quanto a NDC tem em carteira",
    "quanto está pendente de entrega". `apenas_pendentes=True` restringe ao
    status PENDENTE (pedido ainda não atendido). Status possíveis: PENDENTE,
    ATENDIDO, 'EM DIGITAÇÃO'.
    A base é de ITEM de pedido: `linhas` conta itens e `pedidos_distintos`
    conta pedidos — use `pedidos_distintos` ao falar em "quantos pedidos".
    """
    linhas = ndc.resumo_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        status=status,
        apenas_pendentes=apenas_pendentes,
        cliente=cliente,
        produto=produto,
        vendedor=vendedor,
        uf=uf,
        cidade=cidade,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "pedidos": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_pedidos(
    data_inicio: date,
    data_fim: date,
    status: Optional[str] = None,
    apenas_pendentes: bool = False,
    cliente: Optional[str] = None,
    produto: Optional[str] = None,
    vendedor: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Pedidos da NATA DO CAMPO item a item, emitidos no período.

    Use quando a pergunta pedir os pedidos em si ("quais pedidos estão
    pendentes", "o que o cliente X pediu"); para totais prefira
    ndc_resumo_pedidos. Cada linha é um ITEM: o mesmo `seq_pedido` pode
    aparecer várias vezes, uma por produto. `vol_pendente`/`vl_total_pendente`
    são o que falta faturar. `offset` pagina.
    """
    linhas = ndc.pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        status=status,
        apenas_pendentes=apenas_pendentes,
        cliente=cliente,
        produto=produto,
        vendedor=vendedor,
        uf=uf,
        cidade=cidade,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "pedidos": _serializar(linhas)}


@mcp.tool()
@auditar
def ndc_resumo_acoes(
    origem: Literal["sdr", "vendedor"] = "sdr",
    agrupar_por: Literal[
        "tipo_acao", "status", "responsavel", "mes", "ano", "semana", "dia",
        "alvo_tipo", "alvo_status", "uf", "cidade", "segmento",
    ] = "tipo_acao",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    alvo_tipo: Optional[str] = None,
    alvo_status: Optional[str] = None,
    alvo: Optional[str] = None,
    responsavel: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Ações de prospecção do CRM da NATA DO CAMPO, agregadas.

    Use para produtividade comercial da NDC: "quantas ligações o SDR fez",
    "visitas do vendedor no mês", "leads tocados". `origem`: 'sdr' (ações do
    pré-vendas) ou 'vendedor' (ações do vendedor/gerente) — são duas bases
    distintas, escolha pela pergunta; sem período, cobre a base inteira.
    Devolve por grupo: total, realizadas, pendentes, canceladas e
    `alvos_distintos` (leads/clientes diferentes tocados).
    tipo_acao: ligacao|visita|whatsapp|degustacao|triagem|outro.
    status: REALIZADA|PENDENTE|CANCELADA. alvo_tipo: LEAD|CLIENTE.
    """
    linhas = ndc.resumo_acoes(
        origem=origem,
        agrupar_por=agrupar_por,
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo_acao=tipo_acao,
        status=status,
        alvo_tipo=alvo_tipo,
        alvo_status=alvo_status,
        alvo=alvo,
        responsavel=responsavel,
        uf=uf,
        cidade=cidade,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "origem": origem,
        "agrupado_por": agrupar_por,
        "acoes": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_acoes(
    origem: Literal["sdr", "vendedor"] = "sdr",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo_acao: Optional[str] = None,
    status: Optional[str] = None,
    alvo_tipo: Optional[str] = None,
    alvo_status: Optional[str] = None,
    alvo: Optional[str] = None,
    responsavel: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Ações de prospecção do CRM da NATA DO CAMPO, uma a uma (com observação).

    Use quando a pergunta pedir as ações em si ("o que foi feito no lead X",
    "agenda de visitas pendentes"); para contagens prefira ndc_resumo_acoes.
    `origem`: 'sdr' ou 'vendedor'. `alvo` busca pelo nome do lead/cliente
    (parcial). A `observacao` é texto livre do CRM, truncada em 500 caracteres.
    Ações com status PENDENTE e data futura são compromissos agendados.
    """
    linhas = ndc.acoes(
        origem=origem,
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo_acao=tipo_acao,
        status=status,
        alvo_tipo=alvo_tipo,
        alvo_status=alvo_status,
        alvo=alvo,
        responsavel=responsavel,
        uf=uf,
        cidade=cidade,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "origem": origem,
        "acoes": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_resumo_repasses(
    agrupar_por: Literal[
        "vendedor", "sdr", "mes", "ano", "semana", "dia", "etapa",
        "segmento", "potencial", "origem", "uf", "cidade", "cliente_status",
    ] = "vendedor",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sdr: Optional[str] = None,
    vendedor: Optional[str] = None,
    etapa: Optional[str] = None,
    segmento: Optional[str] = None,
    potencial: Optional[str] = None,
    origem: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    convertidos: Optional[bool] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Funil de repasse SDR -> vendedor da NATA DO CAMPO, agregado.

    Use para "quantos leads o SDR repassou", "taxa de conversão do vendedor X",
    "quanto a prospecção gerou de receita", "quanto tempo até o repasse".
    Devolve por grupo: repasses, convertidos (leads que já compraram),
    sem_pedido, taxa_conversao (%), dias_medio_ate_repasse,
    acoes_medias_no_lead, pedidos e receita.
    ATENÇÃO: `receita`/`pedidos` vêm do CRM da NDC, não do faturamento fiscal —
    não confronte com ndc_resumo_faturamento nem some os dois.
    Etapas do kanban: prospeccao, em_contato, proposta.
    """
    linhas = ndc.resumo_repasses(
        agrupar_por=agrupar_por,
        data_inicio=data_inicio,
        data_fim=data_fim,
        sdr=sdr,
        vendedor=vendedor,
        etapa=etapa,
        segmento=segmento,
        potencial=potencial,
        origem=origem,
        uf=uf,
        cidade=cidade,
        convertidos=convertidos,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "repasses": _serializar(linhas),
    }


@mcp.tool()
@auditar
def ndc_repasses(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    sdr: Optional[str] = None,
    vendedor: Optional[str] = None,
    etapa: Optional[str] = None,
    segmento: Optional[str] = None,
    potencial: Optional[str] = None,
    origem: Optional[str] = None,
    uf: Optional[str] = None,
    cidade: Optional[str] = None,
    convertidos: Optional[bool] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Leads repassados pelo SDR ao vendedor na NATA DO CAMPO, lead a lead.

    Use quando a pergunta pedir os leads em si ("quais leads o SDR passou pro
    Jean", "quem foi repassado e ainda não comprou"); para totais e taxa de
    conversão prefira ndc_resumo_repasses.
    `convertidos=True` traz só quem já gerou pedido; `convertidos=False` traz a
    fila de follow-up (repassado, sem pedido até agora).
    Cada linha traz `dias_ate_repasse` (velocidade do SDR), `acoes_no_lead`
    (esforço antes do repasse), `etapa_kanban` (onde parou) e
    `qtd_pedidos`/`total_pedidos` (conversão, medida pelo CRM).
    """
    linhas = ndc.repasses(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sdr=sdr,
        vendedor=vendedor,
        etapa=etapa,
        segmento=segmento,
        potencial=potencial,
        origem=origem,
        uf=uf,
        cidade=cidade,
        convertidos=convertidos,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "repasses": _serializar(linhas)}


# --- PROPACK (filial 63_1) ---------------------------------------------------
# Mesma gold do ERP, escopo trocado: a filial inteira em vez do GRUPO_NEGOCIO.
# A filial é constante do servidor (erp.FILIAL_PROPACK), nunca input do modelo.
_AVISO_ESCOPO_PROPACK = (
    "Escopo: TODA a filial PROPACK (63_1), todas as linhas de produto (tecido "
    "TC/TL, alça, cadarço, PPH, masterbatch, CFN...) — o filtro BAG das tools "
    "sem prefixo NÃO se aplica aqui. Não some com as tools sem prefixo: o BAG "
    "(CFN-) da PROPACK aparece nas duas. Margem só onde o ERP tem custo (CPV): "
    "tecido, alça e demais itens sem CPV vêm com margem NULA — não estime."
)


@mcp.tool()
@auditar
def propack_pedidos(
    data_inicio: date,
    data_fim: date,
    apenas_pendentes: bool = False,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROPACK (filial 63_1): pedidos emitidos num período (datas ISO), linha a linha.

    Use para pedidos da PROPACK — inclusive o fornecimento às empresas do
    grupo (a AMBBAG é a maior cliente). `apenas_pendentes=True` traz só status
    PENDENTE. `sk_cliente`/`sk_produto` filtram (resolva antes com
    buscar_cliente/buscar_produto); `sk_pedido` traz um pedido. `offset`
    pagina. Para totais use propack_resumo_pedidos.
    Campos e unidades iguais aos de pedidos_periodo: `qtd_faturada`,
    `qtd_pendente`, `pct_atendimento` (FRAÇÃO), margens sobre a qtd PEDIDA,
    `percentual_icms` em ponto percentual.
    MARGEM: só nas linhas com custo (`vlr_total_cpv` preenchido — hoje só o
    BAG/CFN-). Tecido, alça etc. vêm com margem NULA: o ERP não tem o custo
    deles e a margem que grava é o preço inteiro. Não estime margem.
    """
    linhas = erp.pedidos_periodo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        apenas_pendentes=apenas_pendentes,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
        filial=erp.FILIAL_PROPACK,
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "escopo": _AVISO_ESCOPO_PROPACK,
        "pedidos": _serializar(linhas),
    }


@mcp.tool()
@auditar
def propack_resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "negocio", "cliente", "vendedor", "status", "uf", "mes",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROPACK (filial 63_1): pedidos agregados num período (datas ISO).

    Use para "quanto a PROPACK vendeu/forneceu", rankings e evolução mensal.
    É a ÚNICA visão do fornecimento ao grupo (AMBBAG etc.): esses clientes não
    estão no faturamento (ver propack_resumo_faturamento). Para "quanto já foi
    entregue/faturado" desse fornecimento use `pct_atendimento` (qtd faturada
    ÷ qtd pedida, FRAÇÃO) e `total_pendente`, e diga que é visão de pedido.
    `agrupar_por`: produto, linha (de produto: TC, TL, ALCA, CADA, PPH-...),
    negocio (TEXTIL/OUTROS/BAG/LINER), cliente, vendedor, status, uf ou mes.
    Devolve por grupo: qtd de linhas, qtd total, valor do pedido, valor
    pendente, margens (sobre a qtd PEDIDA), CPV e comissão. Percentuais
    PONDERADOS em FRAÇÃO — recalcule a partir dos totais, nunca faça média.
    MARGEM: só sobre as linhas com custo (CPV) — hoje só o BAG (CFN-); grupos
    de tecido/alça vêm com margem NULA (o ERP não tem o custo; não estime).
    `pct_margem_liquida` é sobre o valor das linhas COM margem, não do grupo.
    `qtd_total` soma unidades de produtos diferentes: só é volume físico
    agrupando por produto.
    """
    linhas = erp.resumo_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_PROPACK,
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "escopo": _AVISO_ESCOPO_PROPACK,
        "resumo": _serializar(linhas),
    }


@mcp.tool()
@auditar
def propack_faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROPACK (filial 63_1): notas fiscais num período (datas ISO), nota a nota.

    ATENÇÃO: NÃO contém o faturamento para empresas do grupo (AMBBAG, GW BAG,
    PROPACK Brasil...) — o ETL exclui esses clientes do faturamento. Mostra só
    vendas a terceiros. Para o fornecimento ao grupo use propack_pedidos.
    Filtros opcionais por cliente/produto; `sk_pedido` traz as notas de um
    pedido (`sk_pedido_origem`). `offset` pagina. Campos iguais aos de
    faturamento_detalhe: receita líquida é `vlr_receita_liquida` (NÃO
    `vlr_faturado`, que é bruto − IPI); margem do pedido de origem
    proporcional à quantidade da nota — só nas notas com custo
    (`vlr_total_cpv`, hoje só BAG/CFN-); nas demais vem NULA.
    """
    linhas = erp.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
        filial=erp.FILIAL_PROPACK,
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "escopo": _AVISO_ESCOPO_PROPACK,
        "aviso": "Sem as vendas a empresas do grupo (excluídas no ETL).",
        "faturamentos": _serializar(linhas),
    }


@mcp.tool()
@auditar
def propack_resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "negocio", "cliente", "vendedor", "uf", "mes",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROPACK (filial 63_1): faturamento agregado num período (datas ISO).

    ATENÇÃO: só VENDAS A TERCEIROS. O faturamento para empresas do grupo
    (AMBBAG, GW BAG, PROPACK Brasil...) — a maior parte do negócio da
    PROPACK — NÃO está aqui: o ETL exclui esses clientes do faturamento. Ao
    responder "quanto a PROPACK faturou", diga isso e complemente com
    propack_resumo_pedidos (visão de pedido do fornecimento ao grupo).
    `agrupar_por`: produto, linha, negocio (TEXTIL/OUTROS/BAG/LINER), cliente,
    vendedor, uf ou mes. Campos iguais aos de resumo_faturamento: receita
    líquida é `total_receita_liquida`; tributos e margem do faturado;
    `pct_margem*` PONDERADOS em FRAÇÃO sobre as notas com margem;
    `faturado_sem_margem` = R$ das notas sem margem. Margem só nas notas com
    custo (CPV) — hoje só o BAG (CFN-); o resto cai em `faturado_sem_margem`,
    que na PROPACK é a maior parte: diga isso ao citar margem.
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_PROPACK,
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "escopo": _AVISO_ESCOPO_PROPACK,
        "aviso": "Sem as vendas a empresas do grupo (excluídas no ETL).",
        "resumo": _serializar(linhas),
    }


@mcp.tool()
@auditar
def propack_ordens_producao(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    situacao: Optional[Literal["ativas", "encerradas"]] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROPACK (filial 63_1): ordens de produção (OPs), uma a uma, mais recentes primeiro.

    Use para "o que está em produção", "OPs abertas", "o que foi programado de
    tal tecido". Período (datas ISO) sobre a data PROGRAMADA de produção;
    histórico só desde 01/01/2025. `situacao`: 'ativas' (status A/P) ou
    'encerradas' (C/F); sem filtro traz todas. `sk_produto` filtra o material
    (resolva com buscar_produto). `offset` pagina. Dado quase em tempo real.
    `qtd_produzir` é a quantidade PROGRAMADA (não o produzido apontado) e a
    base não traz a unidade de medida — não some OPs de materiais diferentes.
    """
    linhas = erp.ordens_producao(
        filial=erp.FILIAL_PROPACK,
        data_inicio=data_inicio,
        data_fim=data_fim,
        situacao=situacao,
        sk_produto=sk_produto,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "ordens": _serializar(linhas)}


@mcp.tool()
@auditar
def propack_resumo_producao(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal["material", "linha", "negocio", "status", "mes"] = "material",
    situacao: Optional[Literal["ativas", "encerradas"]] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROPACK (filial 63_1): ordens de produção agregadas num período (datas ISO).

    Use para "quanto foi programado por tecido/mês", "quantas OPs abertas".
    `agrupar_por`: material, linha (TC, TL, ALCA, CADA...), negocio, status
    ou mes. Devolve por grupo: `qtd_ops`, `ativas` (A/P), `encerradas` (C/F),
    `qtd_programada` (Σ quantidade PROGRAMADA, não produzida),
    `materiais_distintos` e 1ª/última data programada. Sem unidade de medida
    na base: com `materiais_distintos` > 1 a `qtd_programada` soma unidades
    diferentes e NÃO é volume — cite contagem de OPs nesse caso.
    Histórico só desde 01/01/2025.
    """
    linhas = erp.resumo_producao(
        filial=erp.FILIAL_PROPACK,
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        situacao=situacao,
        sk_produto=sk_produto,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


# --- App / inicialização -----------------------------------------------------
app = mcp.streamable_http_app()
app.add_middleware(BearerAuthMiddleware, token=TOKEN)


if __name__ == "__main__":
    import uvicorn

    logger.info("Iniciando MCP server em 0.0.0.0:%s (transport streamable-http)", PORTA)
    uvicorn.run(app, host="0.0.0.0", port=PORTA, log_level=os.environ.get("LOG_LEVEL", "info").lower())
