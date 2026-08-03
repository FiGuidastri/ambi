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
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Pedidos emitidos num período (datas ISO, ex.: 2026-01-01).

    Use para "pedidos do mês/trimestre", "o que está pendente". Com
    `apenas_pendentes=True` traz só status PENDENTE (ainda não atendidos).
    `sk_cliente`, `sk_vendedor` e `sk_produto` filtram — resolva os nomes antes
    com buscar_cliente/buscar_vendedor/buscar_produto. `segmento` filtra pelo
    segmento DO PRODUTO. `offset` pagina (some com `limite` para varrer além do
    teto de uma chamada: offset=0, depois offset=limite, etc.).
    """
    linhas = erp.pedidos_periodo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        apenas_pendentes=apenas_pendentes,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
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
    qtd de notas, **quantidade (volume)**, total faturado e total bruto (maior
    total primeiro). Filtros opcionais por cliente/vendedor/produto e `segmento`
    (do produto) — resolva os nomes antes com as tools buscar_*.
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
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Cotações incluídas num período (datas ISO) — TODAS, não só as abertas.

    Use para histórico e recortes: cotações fechadas/ganhas/perdidas, por
    período. Para SÓ as abertas priorizadas por temperatura, prefira
    cotacoes_abertas. `situacao` (ex.: 'ABERTO'), `status` (status_cotacao) e
    `temperatura` ('QUENTE'|'MORNO'|'FRIO'|'NULO') são filtros opcionais.
    `sk_cliente`/`sk_vendedor`/`sk_produto` filtram — resolva os nomes antes.
    `offset` pagina (use com `limite` para varrer além do teto de uma chamada).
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
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Faturamento NOTA A NOTA num período (datas ISO) — notas individuais.

    Use quando o usuário quer ver as notas em si (número, cliente, produto,
    quantidade, valores), não o total. Para somatórios/rankings use
    resumo_faturamento. Filtros opcionais por cliente/vendedor/produto e
    `segmento` (do produto). `offset` pagina (use com `limite` para varrer além
    do teto de uma chamada).
    """
    linhas = erp.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_vendedor=sk_vendedor,
        sk_produto=sk_produto,
        segmento=segmento,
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
    total, valor total do pedido, valor pendente e margem total. Filtros
    opcionais por cliente/vendedor/produto e `segmento` (do produto).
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
        "negocio", "temperatura", "status", "situacao", "uf", "mes",
    ] = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Cotações agregadas num período (datas ISO), somando valor e margem.

    Use para "quanto cotamos", rankings e totais de cotações. `agrupar_por`:
    vendedor, cliente, produto, linha, segmento, negocio, temperatura, status,
    situacao, uf ou mes. Devolve por grupo: qtd de cotações, qtd total, valor
    total cotado e margem de contribuição total. Filtros opcionais por cliente/
    vendedor/produto.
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


# --- App / inicialização -----------------------------------------------------
app = mcp.streamable_http_app()
app.add_middleware(BearerAuthMiddleware, token=TOKEN)


if __name__ == "__main__":
    import uvicorn

    logger.info("Iniciando MCP server em 0.0.0.0:%s (transport streamable-http)", PORTA)
    uvicorn.run(app, host="0.0.0.0", port=PORTA, log_level=os.environ.get("LOG_LEVEL", "info").lower())
