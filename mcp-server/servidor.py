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
    limite: int = LIMITE_TOOL,
) -> dict:
    """Cotações em aberto (aguardando fechamento), priorizadas por temperatura.

    Use para perguntas sobre cotações pendentes/abertas, oportunidades quentes
    ou follow-up comercial. Ordena QUENTE > MORNO > FRIO > NULO.
    `temperatura` filtra um nível ('QUENTE'|'MORNO'|'FRIO'|'NULO'). `sk_vendedor`
    filtra um vendedor — resolva o nome antes com a tool buscar_vendedor.
    """
    linhas = erp.cotacoes_abertas(sk_vendedor=sk_vendedor, temperatura=temperatura, limite=_capar(limite))
    return {"total": len(linhas), "cotacoes": _serializar(linhas)}


@mcp.tool()
@auditar
def pedidos_periodo(
    data_inicio: date,
    data_fim: date,
    apenas_pendentes: bool = False,
    sk_vendedor: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Pedidos emitidos num período (datas ISO, ex.: 2026-01-01).

    Use para "pedidos do mês/trimestre", "o que está pendente". Com
    `apenas_pendentes=True` traz só status PENDENTE (ainda não atendidos).
    `sk_vendedor` filtra um vendedor (resolva o nome com buscar_vendedor).
    """
    linhas = erp.pedidos_periodo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        apenas_pendentes=apenas_pendentes,
        sk_vendedor=sk_vendedor,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "pedidos": _serializar(linhas)}


@mcp.tool()
@auditar
def resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal["vendedor", "cliente", "segmento", "mes"] = "vendedor",
    limite: int = LIMITE_TOOL,
) -> dict:
    """Faturamento agregado num período (datas ISO), somando o valor faturado.

    Use para "quanto faturamos", rankings e totais. `agrupar_por` define a
    dimensão: vendedor, cliente, segmento (do cliente) ou mes. Devolve, por
    grupo, qtd de notas, total faturado e total bruto (maior total primeiro).
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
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


# --- App / inicialização -----------------------------------------------------
app = mcp.streamable_http_app()
app.add_middleware(BearerAuthMiddleware, token=TOKEN)


if __name__ == "__main__":
    import uvicorn

    logger.info("Iniciando MCP server em 0.0.0.0:%s (transport streamable-http)", PORTA)
    uvicorn.run(app, host="0.0.0.0", port=PORTA, log_level=os.environ.get("LOG_LEVEL", "info").lower())
