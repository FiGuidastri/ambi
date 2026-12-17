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
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional, Union

import pydantic_core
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
    """Decorator de TODAS as tools: loga a invocação e devolve o resultado em JSON compacto.

    O FastMCP converte o dict devolvido com `pydantic_core.to_json(...,
    indent=2)`: a indentação inflava as respostas (500 itens de compra eram
    547 mil caracteres, ~150 mil tokens) e o claude.ai acabava resumindo em
    vez de mostrar o detalhe. Aqui o resultado sai pelo MESMO serializador,
    sem indentação — conteúdo idêntico (datas ISO, Decimal como string). Só
    funciona porque nenhuma tool tem schema de saída (retorno `dict` puro): o
    FastMCP repassa a string como texto, sem validar.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            args_str = json.dumps(kwargs, default=str, ensure_ascii=False)
        except Exception:  # noqa: BLE001 - log nunca pode derrubar a tool
            args_str = str(kwargs)
        audit.info("TOOL %s args=%s", func.__name__, args_str)
        resultado = func(*args, **kwargs)
        if isinstance(resultado, (dict, list)):
            return pydantic_core.to_json(resultado, fallback=str).decode()
        return resultado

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


def _celula(valor: Any) -> Any:
    """Valor das respostas em tabela: número como número, data sem a hora zerada."""
    if isinstance(valor, Decimal):
        return int(valor) if valor == valor.to_integral_value() else float(valor)
    if isinstance(valor, datetime):
        return valor.date().isoformat() if valor.time() == time.min else valor.isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    return valor


def _tabela(linhas: list[dict], colunas: list[str]) -> list[list]:
    """Linhas em formato de tabela (uma lista por linha, na ordem de `colunas`).

    Os nomes das colunas vão uma vez só, em vez de repetir em cada linha: o
    detalhe de compras e despesas cabe ~3x mais linhas na mesma resposta.
    """
    return [[_celula(linha.get(c)) for c in colunas] for linha in linhas]


def _celulas(linha: dict) -> dict:
    """Um dict (ex.: `totais`) com os valores no formato das tabelas."""
    return {chave: _celula(valor) for chave, valor in linha.items()}


def _proximo_offset(offset: int, na_pagina: int, no_filtro: int) -> Optional[int]:
    """Offset da próxima página, ou None quando a página chegou ao fim do filtro."""
    proximo = offset + na_pagina
    return proximo if na_pagina and proximo < no_filtro else None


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
        "produto", "linha", "uf", "mes", "tipo_cliente",
    ] = "vendedor",
    sk_cliente: Optional[int] = None,
    sk_vendedor: Optional[int] = None,
    sk_produto: Optional[int] = None,
    segmento: Optional[str] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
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
    CLIENTES: 'terceiros' (padrão: clientes de fora do grupo), 'grupo'
    (faturamento INTERNO: notas às empresas do grupo — AMBBAG, GW BAG,
    PROPACK Brasil, Vera Food) ou 'todos' (as duas; `agrupar_por=
    'tipo_cliente'` separa). No escopo BAG destas tools o interno é quase
    nulo — a venda ao grupo é tecido/alça da PROPACK (use
    propack_resumo_faturamento). Margem do interno só onde há custo (CPV):
    quase sempre NULA, cai em `faturado_sem_margem`.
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
        clientes=clientes,
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "clientes": clientes,
        "resumo": _serializar(linhas),
    }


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
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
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
    `clientes`: 'terceiros' (padrão), 'grupo' (faturamento INTERNO, notas às
    empresas do grupo) ou 'todos'; cada nota traz `tipo_cliente` e
    `sk_filial` (quem emitiu). Margem das notas internas só com CPV.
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
        clientes=clientes,
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "clientes": clientes,
        "faturamentos": _serializar(linhas),
    }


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
        "uf", "cidade", "nota", "motivo", "mes", "ano", "semana", "dia",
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
    motivo: Optional[str] = None,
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
    email|reuniao|reuniao_online|outro. status: REALIZADA|PENDENTE.
    origem_cliente: ERP|PROSPECT. status_cliente: ATIVO|RISCO|NOVO. `segmento`
    é o segmento DO CLIENTE (busca parcial). `sk_cliente`/`sk_vendedor` aceitam
    as chaves de buscar_cliente/buscar_vendedor.
    MOTIVO da ação (campo novo, preenchido desde 03/11/2026; antes é nulo):
    prospeccao|relacionamento|pos_venda|homologacao|envio_proposta|
    followup_proposta|fechamento|followup_entrega — filtro `motivo` e
    agrupar_por='motivo' (o grupo nulo = ações sem motivo informado).
    O escopo 'sdr' segue o perfil ATUAL de quem registrou: quem mudou de
    perfil leva as ações antigas junto (em dez/2026 a Camila passou a
    'vendedor' e as ações dela saíram do 'sdr').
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
        motivo=motivo,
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
    motivo: Optional[str] = None,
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
    truncada em 500 caracteres), o `motivo` (desde 03/11/2026) e o
    `plano_id` (ação criada por um plano de ação — ver crm_planos_acao).
    `offset` pagina (some com `limite`). Mesmo `escopo` e mesmos filtros de
    crm_resumo_acoes (inclusive `motivo`).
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
        motivo=motivo,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "escopo": escopo,
        "acoes": _serializar(linhas),
    }


# --- CRM do BAG: funil, painel de cobranças e planos de ação ------------------
# Lidos nas TABELAS do app de CRM (erp/crm.py; não há view gold para eles).
# Mesmo universo das ações acima: clientes do ERP (sk_cliente) e prospects.
QuadroFunil = Literal["vendedor", "sdr"]
GrupoFunil = Literal["etapa", "responsavel", "status_cliente", "segmento", "uf", "origem"]
GrupoPainel = Literal["tipo", "pessoa"]
TipoCobranca = Literal[
    "acao_vencida", "ativo_sem_ativ", "cot_abandonada", "cot_sem_followup",
    "prospect_parado", "prospect_visitado", "sem_dono",
]

_COLUNAS_CARDS = [
    "card_id", "etapa", "etapa_id", "responsavel", "sk_vendedor", "sk_cliente",
    "prospect_id", "nom_cliente", "status_cliente", "segmento", "cidade", "uf",
    "na_etapa_desde", "dias_na_etapa", "movimentos", "criado_em", "observacao",
]
_COLUNAS_MOVIMENTOS = [
    "data", "quadro", "card_id", "sk_cliente", "prospect_id", "nom_cliente",
    "de_etapa", "para_etapa", "movido_por",
]
_COLUNAS_COBRANCAS = [
    "tipo", "pessoa", "alvo", "sk_cliente", "prospect_id", "acao_id",
    "sk_cotacao", "tipo_acao", "data_referencia", "valor",
]

_DOC_ETAPAS = """ETAPAS (rótulo; o id entre parênteses quando difere):
    quadro 'vendedor': Prospecção, Em Contato, Cotação Aberta, Negociação,
    Negócio Fechado (recuperado), Sem Interesse, Negócio Perdido.
    quadro 'sdr' (pré-vendas): Prospecção (identificado), Tentativa de
    Contato, Prioridades (em_dialogo), Reunião / Visita (em_qualificacao),
    Cotação Solicitada (entregue), Amostras (descartado), Homologação,
    Negócio Fechado, Negócio Perdido, Stand by."""


def _com_etapas(func):
    """Põe a lista de etapas na docstring ANTES do registro (o FastMCP a lê ao registrar)."""
    func.__doc__ = (func.__doc__ or "").replace("{etapas}", _DOC_ETAPAS)
    return func


@mcp.tool()
@auditar
@_com_etapas
def crm_funil(
    quadro: QuadroFunil = "vendedor",
    agrupar_por: Union[GrupoFunil, list[GrupoFunil]] = "etapa",
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    etapa: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    origem: Optional[Literal["erp", "prospect"]] = None,
    status_cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    parado_ha_dias: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Funil comercial do CRM do BAG (kanban): quantos clientes/prospects em cada etapa, HOJE.

    Use para "como está o funil", "quantos em negociação", "funil por
    vendedor", "o que está parado". É a FOTO atual dos quadros do CRM; para
    o que mudou de etapa num período use crm_funil_movimentos, e para os
    cards um a um crm_funil_cards.
    `quadro`: 'vendedor' (funil de vendas, um card por cliente × vendedor) ou
    'sdr' (pré-vendas, ~84% prospects; não tem vendedor nem status do
    cliente). `responsavel` = vendedor dono do card (ou o SDR, no quadro sdr).
    `agrupar_por`: etapa (na ordem do quadro), responsavel, status_cliente
    (ATIVO|RISCO|NOVO|INATIVO), segmento (do cliente, grafias
    inconsistentes), uf, origem (ERP|PROSPECT) — ou LISTA de até 3 níveis,
    ex. ['responsavel', 'etapa'].
    Por grupo: cards, clientes_erp, prospects, parados_30d (na mesma etapa há
    mais de 30 dias), dias_na_etapa_medio, movidos_30d (mudaram de etapa nos
    últimos 30 dias), ultima_movimentacao. `totais` = filtro inteiro.
    "Na etapa desde" = última mudança de etapa; o histórico só começa em
    06/08/2026 — antes disso conta da criação do card (é um teto).
    {etapas}
    Filtro `etapa` aceita o rótulo ou o id. `parado_ha_dias` = no mínimo N
    dias na etapa atual. Resposta em TABELA: `colunas` + `resumo`.
    """
    linhas, grupos, totais = erp.crm_funil_resumo(
        quadro=quadro,
        agrupar_por=agrupar_por,
        responsavel=responsavel,
        sk_vendedor=sk_vendedor,
        etapa=etapa,
        cliente=cliente,
        sk_cliente=sk_cliente,
        origem=origem,
        status_cliente=status_cliente,
        segmento=segmento,
        uf=uf,
        parado_ha_dias=parado_ha_dias,
        limite=_capar(limite),
    )
    niveis = [agrupar_por] if isinstance(agrupar_por, str) else list(agrupar_por)
    return {"quadro": quadro, "totais": _celulas(totais), **_resposta_niveis(linhas, niveis, grupos)}


@mcp.tool()
@auditar
@_com_etapas
def crm_funil_cards(
    quadro: QuadroFunil = "vendedor",
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    etapa: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    origem: Optional[Literal["erp", "prospect"]] = None,
    status_cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    uf: Optional[str] = None,
    parado_ha_dias: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Cards do funil do CRM do BAG um a um: em que etapa está cada cliente/prospect.

    Use para "quem está em negociação", "clientes da Jessica em cotação
    aberta", "em que etapa está o cliente X", "o que está parado há mais de
    60 dias". Mesmos filtros de crm_funil. Ordem: etapa do quadro, depois os
    mais parados. Cada card: etapa (rótulo e id), responsavel, sk_cliente
    (ou prospect_id), cliente, status_cliente, segmento, cidade/uf,
    na_etapa_desde, dias_na_etapa, movimentos (mudanças de etapa
    registradas) e a observação do card (truncada).
    Resposta em TABELA: `colunas` + `cards`; `cards_no_filtro` e
    `proximo_offset` para paginar.
    {etapas}
    """
    offset = max(0, offset)
    linhas, no_filtro = erp.crm_funil_cards(
        quadro=quadro,
        responsavel=responsavel,
        sk_vendedor=sk_vendedor,
        etapa=etapa,
        cliente=cliente,
        sk_cliente=sk_cliente,
        origem=origem,
        status_cliente=status_cliente,
        segmento=segmento,
        uf=uf,
        parado_ha_dias=parado_ha_dias,
        limite=_capar(limite),
        offset=offset,
    )
    return {
        "quadro": quadro,
        "cards_no_filtro": no_filtro,
        "offset": offset,
        "total": len(linhas),
        "proximo_offset": _proximo_offset(offset, len(linhas), no_filtro),
        "colunas": _COLUNAS_CARDS,
        "cards": _tabela(linhas, _COLUNAS_CARDS),
    }


@mcp.tool()
@auditar
@_com_etapas
def crm_funil_movimentos(
    quadro: Optional[QuadroFunil] = None,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    de_etapa: Optional[str] = None,
    para_etapa: Optional[str] = None,
    movido_por: Optional[str] = None,
    cliente: Optional[str] = None,
    sk_cliente: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Mudanças de etapa no funil do CRM do BAG (histórico desde 06/08/2026).

    Use para "quem avançou no funil este mês", "quantos foram para Negócio
    Fechado", "o que a Alanna moveu", "quantos saíram de Cotação Aberta".
    `quadro` 'vendedor'|'sdr' (omita para os dois). `de_etapa`/`para_etapa`
    aceitam rótulo ou id. Destino '(saiu do quadro)' = o card foi retirado
    (ex.: prospect que o SDR passou adiante). `transicoes` = contagem de cada
    de -> para no filtro inteiro (até 100); `movimentos` = os eventos, do
    mais recente, em TABELA (`colunas` + `movimentos`), com
    `movimentos_no_filtro` e `proximo_offset`.
    {etapas}
    """
    offset = max(0, offset)
    linhas, no_filtro, transicoes = erp.crm_funil_movimentos(
        quadro=quadro,
        data_inicio=data_inicio,
        data_fim=data_fim,
        de_etapa=de_etapa,
        para_etapa=para_etapa,
        movido_por=movido_por,
        cliente=cliente,
        sk_cliente=sk_cliente,
        limite=_capar(limite),
        offset=offset,
    )
    return {
        "movimentos_no_filtro": no_filtro,
        "transicoes": [_celulas(t) for t in transicoes],
        "offset": offset,
        "total": len(linhas),
        "proximo_offset": _proximo_offset(offset, len(linhas), no_filtro),
        "colunas": _COLUNAS_MOVIMENTOS,
        "movimentos": _tabela(linhas, _COLUNAS_MOVIMENTOS),
    }


@mcp.tool()
@auditar
def crm_painel(
    data: Optional[date] = None,
    agrupar_por: Union[GrupoPainel, list[GrupoPainel]] = "tipo",
    tipo: Optional[TipoCobranca] = None,
    pessoa: Optional[str] = None,
    listar: bool = False,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Painel de cobranças do CRM do BAG: pendências de cada pessoa e o placar do dia.

    Use para "o que está pendente com cada vendedor", "cotações abandonadas",
    "clientes sem dono", "quanto está em risco", "cobranças do Marcel". É
    uma FOTO diária gerada pelo app de CRM (desde 15/12/2026): `data` pega a
    foto daquele dia ou a anterior mais próxima; omita para a mais recente.
    `datas` mostra as fotos existentes.
    TIPOS (`tipo`): acao_vencida (ação PENDENTE com data passada),
    ativo_sem_ativ (cliente ativo sem atividade no CRM), cot_abandonada e
    cot_sem_followup (cotações em aberto sem andamento), prospect_parado,
    prospect_visitado (prospect visitado pendente de seguimento), sem_dono
    (cliente sem vendedor; a pessoa é 'GESTOR'). Os prazos de cada regra
    estão no app, não na base.
    `valor` = R$ em jogo: total da cotação nas cot_*, valor do cliente
    calculado pelo app nas demais, 0 nos prospects. Não some valor de tipos
    diferentes: o mesmo cliente pode aparecer em vários.
    `placar` = KPIs do dia, cada um com `descricao`; os marcados "não
    confirmado" não devem ser interpretados nem citados como métrica.
    Resumo em TABELA por `agrupar_por` ('tipo', 'pessoa' ou
    ['pessoa', 'tipo']). `listar=True` traz os itens (maior valor primeiro)
    com o alvo: cliente/prospect, sk_cliente, acao_id ou sk_cotacao, e a
    data da ação/cotação — `itens_no_filtro` e `proximo_offset` paginam.
    """
    offset = max(0, offset)
    painel = erp.crm_painel(
        data=data,
        agrupar_por=agrupar_por,
        tipo=tipo,
        pessoa=pessoa,
        listar=listar,
        limite=_capar(limite),
        offset=offset,
    )
    niveis = [agrupar_por] if isinstance(agrupar_por, str) else list(agrupar_por)
    resposta: dict[str, Any] = {
        "data": _celula(painel["data"]),
        "datas": _celulas(painel["datas"]) if painel["datas"] else None,
        "placar": [_celulas(k) for k in painel["placar"]],
        **_resposta_niveis(painel["linhas"], niveis, painel["grupos"]),
    }
    if painel["data"] is None:
        resposta["aviso"] = "Não há foto do painel até essa data."
    if listar:
        itens = painel["itens"]
        resposta.update(
            itens_no_filtro=painel["itens_no_filtro"],
            offset=offset,
            proximo_offset=_proximo_offset(offset, len(itens), painel["itens_no_filtro"]),
            colunas_itens=_COLUNAS_COBRANCAS,
            itens=_tabela(itens, _COLUNAS_COBRANCAS),
        )
    return resposta


@mcp.tool()
@auditar
def crm_planos_acao(
    responsavel: Optional[str] = None,
    sk_vendedor: Optional[int] = None,
    status: Optional[str] = None,
    incluir_excluidos: bool = False,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    cliente: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Planos de ação do CRM do BAG: o que o gestor pediu a cada vendedor e o andamento.

    Use para "quais planos de ação estão em andamento", "o plano da Camila",
    "os itens do plano foram feitos?". Cada plano: vendedor, região,
    período (mensal|semanal) e vigência, objetivo, status (ACEITO,
    EXCLUIDO...), quem criou, quando foi aceito, e os `itens` (cliente,
    tipo de ação, data prevista, prioridade, meta, aceito) com o andamento
    da ação gerada no CRM (`status_acao` REALIZADA|PENDENTE, `atrasada`).
    Contagens por plano: itens_total, itens_aceitos, itens_com_acao,
    acoes_realizadas, acoes_pendentes, acoes_atrasadas. Item com acao_id e
    status_acao nulo = a ação foi apagada no CRM.
    Planos EXCLUIDO ficam fora (incluir_excluidos=True os traz). Período =
    planos cuja vigência cruza data_inicio..data_fim. `responsavel` =
    vendedor do plano (trecho do nome); `cliente` = planos com item desse
    cliente. Volume pequeno: começou em 28/10/2026.
    """
    planos = erp.crm_planos_acao(
        responsavel=responsavel,
        sk_vendedor=sk_vendedor,
        status=status,
        incluir_excluidos=incluir_excluidos,
        data_inicio=data_inicio,
        data_fim=data_fim,
        cliente=cliente,
        limite=_capar(limite),
    )
    saida = []
    for plano in planos:
        itens = [_celulas(i) for i in plano.pop("itens")]
        saida.append({**_celulas(plano), "itens": itens})
    return {"total": len(saida), "planos": saida}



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

_AVISO_SO_TERCEIROS_PROPACK = (
    "Só vendas a TERCEIROS. As vendas às empresas do grupo (AMBBAG etc.), a "
    "maior parte do faturamento da PROPACK, estão em clientes='grupo'; o total "
    "é clientes='todos'."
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

    Use para pedidos da PROPACK, inclusive à AMBBAG (sk 1280). ATENÇÃO: o ETL
    tira dos pedidos a AMBBAG sk 377 e a PROPACK Brasil (sk 6) — o
    fornecimento a elas só aparece no faturamento interno
    (propack_faturamento_detalhe com clientes='grupo'). `apenas_pendentes=True` traz só status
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

    Use para carteira, pendências e evolução de pedidos da PROPACK. Para
    "quanto a PROPACK faturou/forneceu ao grupo" use propack_resumo_faturamento
    com clientes='grupo' ou 'todos' — é mais completo: o ETL tira dos pedidos
    a AMBBAG sk 377 e a PROPACK Brasil (sk 6), que estão no faturamento
    interno (em 2026 a sk 377 faturou mais que a sk 1280). Aqui a AMBBAG é só a
    sk 1280. `pct_atendimento` = qtd faturada ÷ qtd pedida (FRAÇÃO).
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
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROPACK (filial 63_1): notas fiscais num período (datas ISO), nota a nota.

    `clientes`: 'terceiros' (padrão: só clientes de fora do grupo), 'grupo'
    (faturamento INTERNO: notas às empresas do grupo — AMBBAG sk 377 e 1280,
    GW BAG... — a MAIOR parte do faturamento da PROPACK) ou 'todos'. Cada
    nota traz `tipo_cliente`. Filtros opcionais por cliente/produto;
    `sk_pedido` traz as notas de um pedido (`sk_pedido_origem`). `offset`
    pagina. Campos iguais aos de faturamento_detalhe: receita líquida é
    `vlr_receita_liquida` (NÃO `vlr_faturado`, que é bruto − IPI); margem do
    pedido de origem proporcional à quantidade da nota — só nas notas com
    custo (`vlr_total_cpv`, hoje só BAG/CFN-); nas demais, e em quase todo o
    interno, vem NULA.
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
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "offset": max(0, offset),
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_PROPACK,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_PROPACK
    resposta["faturamentos"] = _serializar(linhas)
    return resposta


@mcp.tool()
@auditar
def propack_resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "negocio", "cliente", "vendedor", "uf", "mes",
        "tipo_cliente",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROPACK (filial 63_1): faturamento agregado num período (datas ISO).

    `clientes`: 'terceiros' (padrão: só clientes de fora do grupo), 'grupo'
    (faturamento INTERNO: notas às empresas do grupo — AMBBAG sk 377 e 1280,
    GW BAG, PROPACK Brasil...) ou 'todos'. O interno é a MAIOR parte do
    negócio da PROPACK (~86% do faturado de 2026). Para "quanto a PROPACK
    faturou" use clientes='todos' — é como o Qlik soma — e
    agrupar_por='tipo_cliente' para separar terceiros de grupo.
    `agrupar_por`: produto, linha, negocio (TEXTIL/OUTROS/BAG/LINER), cliente,
    vendedor, uf, mes ou tipo_cliente. Campos iguais aos de
    resumo_faturamento: receita líquida é `total_receita_liquida`; tributos e
    margem do faturado; `pct_margem*` PONDERADOS em FRAÇÃO sobre as notas com
    margem; `faturado_sem_margem` = R$ das notas sem margem. Margem só nas
    notas com custo (CPV) — hoje só o BAG (CFN-) de terceiros; o interno
    (tecido, alça) vem sem margem. Na PROPACK `faturado_sem_margem` é a maior
    parte: diga isso ao citar margem.
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_PROPACK,
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_PROPACK,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_PROPACK
    resposta["resumo"] = _serializar(linhas)
    return resposta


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


# --- RC Genética (filial 66_1) -----------------------------------------------
# Pecuária do grupo, na mesma gold do ERP; escopo de filial como as propack_*
# (erp.FILIAL_RC_GENETICA, nunca input do modelo). Pedidos com a situação pelas
# notas (erp/rc_genetica.py: o ERP não baixa os pedidos da RC); faturamento
# pelas consultas do repositório. Sem custo na RC: os campos de margem e
# comissão (todos nulos ou zero) saem da resposta.
_AVISO_ESCOPO_RC = (
    "Escopo: TODA a filial RC Genética (66_1) — pecuária: gado bovino em "
    "CABEÇAS, esterco em kg e leite a granel em litros (só para a Vera Food, no "
    "interno). Nada aqui entra nas tools sem prefixo (escopo BAG). Sem custo no "
    "ERP: não há margem — não estime. Custos fixos da RC: despesas_resumo com "
    "filial='66_1'; funcionários: quadro_pessoal."
)

_AVISO_SO_TERCEIROS_RC = (
    "Só vendas a TERCEIROS. As vendas à Vera Food (empresa do grupo: leite "
    "desde abr/2026 e o lote de 249 cabeças de dez/2023, R$ 3,4 mi) estão em "
    "clientes='grupo'; o total é clientes='todos'."
)

_SEM_CUSTO_RC = {
    "vlr_total_cpv", "vlr_total_margem", "vlr_total_margem_liquida",
    "custo_operacional", "vlr_comissao_unit", "percentual_comissao",
    "total_cpv", "total_margem", "total_margem_liquida", "total_comissao",
    "pct_margem", "pct_margem_liquida", "faturado_sem_margem",
}


def _sem_custo_rc(linhas: list[dict]) -> list[dict]:
    """Tira das linhas os campos de custo/margem/comissão, vazios na RC."""
    return [{k: v for k, v in linha.items() if k not in _SEM_CUSTO_RC} for linha in linhas]


@mcp.tool()
@auditar
def rcgenetica_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    situacao: Optional[Literal["faturado", "parcial", "sem_nota"]] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """RC Genética (filial 66_1, pecuária): pedidos linha a linha, mais recentes primeiro.

    Período por data de emissão (datas ISO; sem datas = histórico inteiro,
    desde jul/2021 — são ~120 linhas). ATENÇÃO: o ERP NÃO baixa os pedidos da
    RC (ficam PENDENTE com qtd faturada 0 mesmo depois de faturados), então a
    `situacao` vem das NOTAS do pedido: 'faturado' (notas cobrem o pedido),
    'parcial' ou 'sem_nota'. 'sem_nota' não quer dizer pedido em aberto: há
    pedidos antigos sem nota que podem ter sido cancelados sem baixa — diga
    isso ao citar. Cada linha traz `qtd_pedido` (cabeças no gado), valor,
    `qtd_faturada_nf`/`vlr_faturado_nf`/`notas`/`ultima_nota` e
    `vlr_sem_nota`. `sk_cliente`/`sk_produto` filtram (resolva com
    buscar_cliente/buscar_produto); `sk_pedido` traz um pedido; as notas dele
    em rcgenetica_faturamento_detalhe com o mesmo `sk_pedido`. `offset`
    pagina. Sem margem (o ERP não tem custo da RC).
    """
    linhas, no_filtro = erp.rc_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        situacao=situacao,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {
        "pedidos_no_filtro": no_filtro,
        "offset": max(0, offset),
        "total": len(linhas),
        "proximo_offset": _proximo_offset(max(0, offset), len(linhas), no_filtro),
        "escopo": _AVISO_ESCOPO_RC,
        "pedidos": _serializar(linhas),
    }


@mcp.tool()
@auditar
def rcgenetica_resumo_pedidos(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupar_por: Literal[
        "ano", "mes", "cliente", "produto", "linha", "uf", "situacao",
    ] = "ano",
    situacao: Optional[Literal["faturado", "parcial", "sem_nota"]] = None,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """RC Genética (filial 66_1, pecuária): pedidos agregados, com o já faturado pelas notas.

    Período por data de emissão (datas ISO; sem datas = histórico inteiro).
    O ERP não baixa os pedidos da RC: a situação e o faturado vêm das NOTAS
    de cada pedido (ver rcgenetica_pedidos). `agrupar_por`: ano, mes,
    cliente, produto, linha (GADO, BOVI, ESTE...), uf ou situacao. Por grupo:
    `pedidos` (distintos), `linhas`, `qtd_pedida`, `total_pedido`,
    `qtd_faturada_nf`, `total_faturado_nf` (R$ das notas), `total_sem_nota`
    (parte do pedido sem nota), `linhas_sem_nota` e `pct_faturado` (FRAÇÃO do
    valor pedido que já tem nota). `totais` = o filtro inteiro. Quantidades
    misturam cabeças, kg e litros: só são volume agrupando por produto. Sem
    margem. Para o faturamento em si (inclusive notas sem pedido na base),
    use rcgenetica_resumo_faturamento.
    """
    linhas, totais = erp.rc_resumo_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        situacao=situacao,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
    )
    return {
        "agrupado_por": agrupar_por,
        "total": len(linhas),
        "totais": _celulas(totais),
        "escopo": _AVISO_ESCOPO_RC,
        "resumo": _serializar(linhas),
    }


@mcp.tool()
@auditar
def rcgenetica_faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """RC Genética (filial 66_1, pecuária): notas fiscais num período (datas ISO), nota a nota.

    `clientes`: 'terceiros' (padrão: pecuaristas e demais clientes de fora do
    grupo), 'grupo' (faturamento INTERNO: Vera Food — leite a granel desde
    abr/2026 e gado) ou 'todos'. Cada nota traz `tipo_cliente`, produto,
    `quantidade` (cabeças no gado, kg no esterco, litros no leite) e valores:
    receita líquida é `vlr_receita_liquida` (NÃO `vlr_faturado`, que é bruto
    − IPI). `sk_pedido` traz as notas de um pedido (`sk_pedido_origem`);
    filtros por cliente/produto; `offset` pagina. Sem margem.
    """
    linhas = erp.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
        filial=erp.FILIAL_RC_GENETICA,
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "offset": max(0, offset),
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_RC,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_RC
    resposta["faturamentos"] = _serializar(_sem_custo_rc(linhas))
    return resposta


@mcp.tool()
@auditar
def rcgenetica_resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "cliente", "uf", "mes", "tipo_cliente",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
) -> dict:
    """RC Genética (filial 66_1, pecuária): faturamento agregado num período (datas ISO).

    Use para "quanto a RC faturou/vendeu de gado". `clientes`: 'terceiros'
    (padrão), 'grupo' (INTERNO: Vera Food — leite desde abr/2026 e o lote de
    gado de dez/2023) ou 'todos'; agrupar_por='tipo_cliente' separa os dois.
    `agrupar_por`: produto, linha (GADO, BOVI, ESTE, LEIT...), cliente, uf, mes
    ou tipo_cliente. Por grupo: `qtd_notas`, `quantidade`, `total_faturado`
    (bruto − IPI), `total_bruto`, `total_receita_liquida`, tributos e frete.
    `quantidade` mistura cabeças, kg e litros: só é volume (ex.: cabeças de
    gado) agrupando por produto. Sem margem (o ERP não tem custo da RC).
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_RC_GENETICA,
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_RC,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_RC
    resposta["resumo"] = _serializar(_sem_custo_rc(linhas))
    return resposta


# --- PROSPER (filial 62_1) ---------------------------------------------------
# Fatura o laticínio Nata do Campo e vendeu leite fluido a granel a laticínios
# em 2025 — o granel o coletor do NDC exclui (`NOT LIKE '%GRANEL%'`), e por ser
# OUTROS some no escopo BAG: só aparece aqui. Escopo de filial como as
# propack_* (erp.FILIAL_PROSPER, nunca input do modelo), consultas do
# repositório; a regra de margem do escopo de filial (`_margem`) anula a margem
# onde não há CPV (granel, vendas avulsas).
_AVISO_ESCOPO_PROSPER = (
    "Escopo: TODA a filial PROSPER (62_1): o laticínio Nata do Campo (leite "
    "pasteurizado, iogurte, queijo; desde ago/2025), o LEITE FLUIDO A GRANEL "
    "vendido a laticínios (fev–out/2025: Laticínios Tirolez e Promissão, em "
    "litros) e vendas avulsas (gado, esterco, telhas, equipamentos). O "
    "laticínio é o MESMO das tools ndc_* (outra fonte dos mesmos pedidos e "
    "notas): nunca some as duas famílias. O leite a granel SÓ aparece aqui (o "
    "NDC o exclui). Nada daqui entra nas tools sem prefixo (BAG). Margem só "
    "onde o ERP tem custo (CPV, parte do laticínio): granel e avulsas vêm com "
    "margem NULA — não estime. Quantidade mistura litros, kg, cabeças e "
    "unidades: só é volume agrupando por produto."
)

_AVISO_SO_TERCEIROS_PROSPER = (
    "Só vendas a TERCEIROS. As vendas ao grupo (AMBBAG) são irrisórias (~R$ 2 "
    "mil) e estão em clientes='grupo'; o total é clientes='todos'."
)


@mcp.tool()
@auditar
def prosper_pedidos(
    data_inicio: date,
    data_fim: date,
    apenas_pendentes: bool = False,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROSPER (filial 62_1): pedidos emitidos num período (datas ISO), linha a linha.

    Use para pedidos da PROSPER: laticínio Nata do Campo (desde ago/2025, com
    o histórico de atendidos) e vendas avulsas (gado, telhas, esterco). A
    ndc_pedidos lê os mesmos pedidos de outra fonte, com outro recorte: não
    some nem confronte linha a linha. O LEITE A GRANEL NÃO tem pedido na base
    (as notas apontam para pedidos que o ETL não traz): para Tirolez/Promissão
    use prosper_faturamento_detalhe. Os pedidos de gado de 2024 (ATENDIDOS,
    R$ 5,8 mi) não têm nota na base. `apenas_pendentes=True` traz só status
    PENDENTE. `sk_cliente`/`sk_produto` filtram (resolva antes com
    buscar_cliente/buscar_produto); `sk_pedido` traz um pedido. `offset`
    pagina. Para totais use prosper_resumo_pedidos.
    Campos e unidades iguais aos de pedidos_periodo: `qtd_faturada`,
    `qtd_pendente`, `pct_atendimento` (FRAÇÃO), margens sobre a qtd PEDIDA,
    `percentual_icms` em ponto percentual. Margem NULA onde não há custo.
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
        filial=erp.FILIAL_PROSPER,
    )
    return {
        "total": len(linhas),
        "offset": max(0, offset),
        "escopo": _AVISO_ESCOPO_PROSPER,
        "pedidos": _serializar(linhas),
    }


@mcp.tool()
@auditar
def prosper_resumo_pedidos(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "negocio", "cliente", "vendedor", "status", "uf", "mes",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROSPER (filial 62_1): pedidos agregados num período (datas ISO).

    Use para carteira, pendências e evolução de pedidos da PROSPER (laticínio
    Nata do Campo e vendas avulsas). Não some com ndc_resumo_pedidos: são os
    mesmos pedidos vistos por outra fonte. O leite a granel não tem pedido na
    base — para ele use prosper_resumo_faturamento.
    `agrupar_por`: produto, linha (LEIT, IOGU, QUEI...), negocio, cliente,
    vendedor, status, uf ou mes. Devolve por grupo: qtd de linhas, qtd total,
    valor do pedido, valor pendente, margens (sobre a qtd PEDIDA), CPV e
    comissão. `pct_atendimento` = qtd faturada ÷ qtd pedida (FRAÇÃO).
    Percentuais PONDERADOS em FRAÇÃO — recalcule a partir dos totais, nunca
    faça média. Margem só nas linhas com custo (CPV); grupos sem custo vêm com
    margem NULA. `qtd_total` só é volume agrupando por produto.
    """
    linhas = erp.resumo_pedidos(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_PROSPER,
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "escopo": _AVISO_ESCOPO_PROSPER,
        "resumo": _serializar(linhas),
    }


@mcp.tool()
@auditar
def prosper_faturamento_detalhe(
    data_inicio: date,
    data_fim: date,
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    sk_pedido: Optional[int] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """PROSPER (filial 62_1): notas fiscais num período (datas ISO), nota a nota.

    Use para as notas da PROSPER, inclusive o LEITE FLUIDO A GRANEL DE USO
    INDUSTRIAL vendido à Laticínios Tirolez e à Promissão Alimentos de fev a
    out/2025 (litros; não está nas ndc_*). Resolva cliente/produto com
    buscar_cliente/buscar_produto ('TIROLEZ', 'GRANEL'). O laticínio Nata do
    Campo (desde ago/2025) são as mesmas notas da ndc_faturamento_detalhe:
    não some. `clientes`: 'terceiros' (padrão), 'grupo' (INTERNO, irrisório)
    ou 'todos'. `sk_pedido` traz as notas de um pedido. `offset` pagina.
    Campos iguais aos de faturamento_detalhe: receita líquida é
    `vlr_receita_liquida` (NÃO `vlr_faturado`, que é bruto − IPI); margem do
    pedido de origem proporcional à quantidade — só nas notas com custo
    (CPV); granel e vendas avulsas vêm com margem NULA.
    """
    linhas = erp.faturamento_detalhe(
        data_inicio=data_inicio,
        data_fim=data_fim,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        sk_pedido=sk_pedido,
        limite=_capar(limite),
        offset=max(0, offset),
        filial=erp.FILIAL_PROSPER,
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "offset": max(0, offset),
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_PROSPER,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_PROSPER
    resposta["faturamentos"] = _serializar(linhas)
    return resposta


@mcp.tool()
@auditar
def prosper_resumo_faturamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "produto", "linha", "negocio", "cliente", "vendedor", "uf", "mes",
        "tipo_cliente",
    ] = "produto",
    sk_cliente: Optional[int] = None,
    sk_produto: Optional[int] = None,
    clientes: Literal["terceiros", "grupo", "todos"] = "terceiros",
    limite: int = LIMITE_TOOL,
) -> dict:
    """PROSPER (filial 62_1): faturamento agregado num período (datas ISO).

    Use para "quanto a PROSPER faturou", "quanto vendeu de leite a granel",
    "quanto a Tirolez comprou" (granel, fev–jul/2025; a Promissão, mar–out).
    O leite a granel só aparece aqui; o laticínio Nata do Campo são as mesmas
    notas do ndc_resumo_faturamento: não some as duas famílias.
    `agrupar_por`: produto, linha, negocio, cliente, vendedor, uf, mes ou
    tipo_cliente. Por grupo: `qtd_notas`, `quantidade`, `total_faturado`
    (bruto − IPI), `total_receita_liquida`, tributos, frete e margem do
    faturado (`pct_margem*` PONDERADOS em FRAÇÃO, só sobre as notas com custo;
    `faturado_sem_margem` = R$ sem custo — o granel inteiro). `quantidade`
    mistura litros, kg e unidades: só é volume (ex.: litros de granel)
    agrupando por produto. `clientes`: 'terceiros' (padrão), 'grupo' ou 'todos'.
    """
    linhas = erp.resumo_faturamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        sk_cliente=sk_cliente,
        sk_produto=sk_produto,
        limite=_capar(limite),
        filial=erp.FILIAL_PROSPER,
        clientes=clientes,
    )
    resposta: dict = {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "clientes": clientes,
        "escopo": _AVISO_ESCOPO_PROSPER,
    }
    if clientes == "terceiros":
        resposta["aviso"] = _AVISO_SO_TERCEIROS_PROSPER
    resposta["resumo"] = _serializar(linhas)
    return resposta


# --- Compras (grupo todo; o filtro BAG não se aplica) -------------------------
# Fatos de compras da gold (ETL de7050f). `filial` aqui é FILTRO vindo do
# modelo (validado em erp.repositorio._validar_filial) — essas tabelas não têm
# escopo de negócio a proteger, diferente do `filial` das tools propack_*.
GrupoCompras = Literal[
    "fornecedor", "material", "subgrupo", "grupo", "origem", "filial",
    "comprador", "uf", "tipo_tecido", "tipo_resina", "mes",
]

# Detalhe compacto das entradas (padrão de compras_entradas): o essencial para
# ler a nota. `completo=True` devolve todas as colunas do repositório.
_COLUNAS_ENTRADAS = [
    "dat_entrada", "filial", "num_nota_entrada", "fornecedor", "grupo_economico",
    "cod_material", "material", "des_subgrupo", "qtd_entrada",
    "vlr_unitario_entrada", "vlr_unit_liq", "vlr_total_entrada", "vlr_total_liq",
    "vlr_icms_fiscal", "vlr_ipi", "vlr_pis", "vlr_cofins", "vlr_rateio_frete",
    "cod_ordem_compra", "nome_comprador",
]


def _niveis(agrupar_por: Union[str, list[str]]) -> Union[str, list[str]]:
    """Lista de um nível só vira a chave simples (resposta no formato de sempre)."""
    if isinstance(agrupar_por, list) and len(agrupar_por) == 1:
        return agrupar_por[0]
    return agrupar_por


def _resposta_niveis(linhas: list[dict], niveis: list[str], grupos: int) -> dict:
    """Resposta do resumo em vários níveis: tabela + combinações existentes."""
    colunas = list(linhas[0]) if linhas else list(niveis)
    return {
        "agrupado_por": niveis,
        "grupos_no_filtro": grupos,
        "total": len(linhas),
        "colunas": colunas,
        "resumo": _tabela(linhas, colunas),
    }


@mcp.tool()
@auditar
def compras_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Union[GrupoCompras, list[GrupoCompras]] = "fornecedor",
    filial: Optional[str] = None,
    origem: Optional[Literal["externo", "grupo"]] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Compras (NFs de entrada de matéria-prima e insumos) agregadas num período (datas ISO).

    Use para "quanto compramos", "maiores fornecedores", "preço médio da
    resina", evolução mensal. Grupo todo (empresas 60 e 63, desde 2024): o
    filtro BAG das tools de venda NÃO se aplica. `agrupar_por`: fornecedor,
    material, subgrupo (TECIDO, RESINAS, LINER, ALCA, FIO DE COSTURA...),
    grupo (MATERIA PRIMA / INSUMOS DE PRODUCAO), origem (EXTERNO x AMBBAG =
    fornecedor do grupo), filial, comprador, uf (do fornecedor), tipo_tecido,
    tipo_resina (PP/PE) ou mes. Filtros: `filial` (sk_filial: '60_1'
    CAFELANDIA, '60_2'/'60_4' CLI, '63_1' PROPACK), `origem` ('externo' |
    'grupo'), `cod_material`, e por TRECHO do nome: `fornecedor`, `material`,
    `subgrupo`, `comprador`.
    VALORES: `total_entrada` = valor da mercadoria nas notas (com ICMS, PIS e
    COFINS embutidos; IPI à parte, em `total_ipi`); `total_liquido` = custo
    SEM os impostos recuperáveis (ICMS, PIS, COFINS) — é o custo de compra.
    `quantidade` e `preco_medio_*` só são volume/preço com
    `materiais_distintos` = 1 (cada material tem sua unidade).
    FORNECEDORES DO GRUPO (origem 'grupo': PROPACK vendendo tecido à AMBBAG
    etc.) são ~30% do valor e são o ESPELHO do faturamento interno — não some
    os dois. Para compras de fora do grupo use origem='externo'.
    ABERTURA EM NÍVEIS (detalhe sem ir nota a nota): `agrupar_por` aceita uma
    LISTA de 2 ou 3 níveis, ex. ['fornecedor', 'material'], ['subgrupo',
    'fornecedor', 'mes'], ['material', 'mes']. A resposta vira TABELA:
    `colunas` (os níveis, depois os valores) + `resumo` (uma lista por
    combinação, na ordem de `colunas`), em ordem de relatório — em cada
    nível o maior total_entrada primeiro, o mês em ordem cronológica.
    `grupos_no_filtro` = combinações existentes; se for maior que `total`, a
    tabela foi cortada: aumente `limite` (até 500) ou filtre. Prefira isto a
    paginar compras_entradas quando pedirem "detalhado/aberto por X e Y".
    """
    filtros = dict(
        data_inicio=data_inicio,
        data_fim=data_fim,
        filial=filial,
        origem=origem,
        fornecedor=fornecedor,
        material=material,
        cod_material=cod_material,
        subgrupo=subgrupo,
        comprador=comprador,
        limite=_capar(limite),
    )
    agrupar_por = _niveis(agrupar_por)
    if isinstance(agrupar_por, list):
        linhas, grupos = erp.compras_resumo_niveis(agrupar_por=agrupar_por, **filtros)
        return _resposta_niveis(linhas, agrupar_por, grupos)
    linhas = erp.compras_resumo(agrupar_por=agrupar_por, **filtros)
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


@mcp.tool()
@auditar
def compras_entradas(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    origem: Optional[Literal["externo", "grupo"]] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    subgrupo: Optional[str] = None,
    comprador: Optional[str] = None,
    num_nota: Optional[int] = None,
    ordem_compra: Optional[int] = None,
    completo: bool = False,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Compras ITEM A ITEM: itens de NF de entrada num período (datas ISO), mais recentes primeiro.

    Use para ver as notas em si (fornecedor, material, quantidade, preço,
    impostos, OC de origem, comprador). Para totais e rankings use
    compras_resumo; para uma tabela "aberta" (fornecedor × material × mês)
    sem ir item a item, compras_resumo com `agrupar_por` em lista. Filtros
    iguais aos de compras_resumo, mais `num_nota` (número da NF de entrada —
    repete entre fornecedores, combine com `fornecedor`) e `ordem_compra`
    (código da OC).
    RESPOSTA EM TABELA: `colunas` (nomes) + `itens` (uma lista por item, na
    ordem de `colunas`). `totais` soma TODO o filtro, não só a página (itens,
    notas, fornecedores, total_entrada, total_liquido, impostos): use-o para
    valores e contagens em vez de paginar tudo. Paginação: `linhas_no_filtro`
    e `proximo_offset` (nulo = acabou). Por item: `vlr_total_entrada`
    (mercadoria, com ICMS/PIS/COFINS; IPI à parte em `vlr_ipi`),
    `vlr_total_liq` (custo sem impostos recuperáveis), `vlr_unitario_entrada`
    e `vlr_unit_liq` (R$/unidade do material), impostos em R$ (TOTAIS do
    item), `vlr_rateio_frete`, `cod_ordem_compra`. `grupo_economico` AMBBAG =
    fornecedor do grupo. `completo=True` traz também emissão, hora da
    entrada, tipo de nota, código/fantasia/cidade/UF do fornecedor, grupo,
    tipo de tecido/resina e `per_icms`/`per_ipi` (PONTO PERCENTUAL, 18 = 18%)
    — use só para poucas notas.
    """
    filtros = dict(
        data_inicio=data_inicio,
        data_fim=data_fim,
        filial=filial,
        origem=origem,
        fornecedor=fornecedor,
        material=material,
        cod_material=cod_material,
        subgrupo=subgrupo,
        comprador=comprador,
        num_nota=num_nota,
        ordem_compra=ordem_compra,
    )
    offset = max(0, offset)
    totais = erp.totais_entradas(**filtros)
    linhas = erp.compras_entradas(**filtros, limite=_capar(limite), offset=offset)
    if completo:
        colunas = list(linhas[0]) if linhas else list(_COLUNAS_ENTRADAS)
    else:
        colunas = _COLUNAS_ENTRADAS
        for linha in linhas:
            linha["filial"] = f"{linha['sk_filial']} {linha['nome_filial'] or ''}".strip()
            if isinstance(linha["dat_entrada"], datetime):
                linha["dat_entrada"] = linha["dat_entrada"].date()
    no_filtro = int(totais.get("itens") or 0)
    return {
        "totais": _celulas(totais),
        "linhas_no_filtro": no_filtro,
        "offset": offset,
        "total": len(linhas),
        "proximo_offset": _proximo_offset(offset, len(linhas), no_filtro),
        "colunas": colunas,
        "itens": _tabela(linhas, colunas),
    }


@mcp.tool()
@auditar
def compras_ordens_abertas(
    tipo_oc: Optional[Literal["MP", "FRETE"]] = None,
    apenas_atrasadas: bool = False,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    filial: Optional[str] = None,
    origem: Optional[Literal["externo", "grupo"]] = None,
    fornecedor: Optional[str] = None,
    material: Optional[str] = None,
    cod_material: Optional[int] = None,
    comprador: Optional[str] = None,
    ordem_compra: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Ordens de compra PENDENTES (saldo a receber), da chegada prevista mais próxima à mais distante.

    Use para "o que temos a receber", "OCs atrasadas", "quando chega a
    resina". É a FOTO ATUAL (sem histórico; `totais.foto_de` = hora da
    carga), uma linha por OC × material, empresas 60, 61, 63 e 69.
    `totais` soma TODAS as linhas do filtro, não só a página — use-o para
    valores e contagens. `tipo_oc`: 'MP' (matéria-prima) ou 'FRETE'.
    `apenas_atrasadas`: previsão de chegada já passou (`dias_atraso` > 0).
    Muitas OCs ficam com a previsão vencida no ERP: "atrasada" é pela data do
    ERP, não confirmação de que o material não chegou — diga isso. Período
    (datas ISO, opcional) sobre a PREVISÃO DE CHEGADA. Demais filtros como em
    compras_resumo. `vlr_saldo_liquido`: em MP é SEM os 9,25% de PIS/COFINS;
    em FRETE, o líquido da OC. `flg_aprovada` 'S' = aprovada. `origem`
    'grupo' = OC a empresa do grupo (PROPACK etc.).
    """
    filtros = dict(
        data_inicio=data_inicio,
        data_fim=data_fim,
        tipo_oc=tipo_oc,
        filial=filial,
        origem=origem,
        fornecedor=fornecedor,
        material=material,
        cod_material=cod_material,
        comprador=comprador,
        apenas_atrasadas=apenas_atrasadas,
        ordem_compra=ordem_compra,
    )
    totais = erp.totais_ordens_compra(**filtros)
    linhas = erp.ordens_compra(**filtros, limite=_capar(limite), offset=max(0, offset))
    return {
        "totais": _serializar([totais])[0] if totais else {},
        "total": len(linhas),
        "offset": max(0, offset),
        "ordens": _serializar(linhas),
    }


@mcp.tool()
@auditar
def compras_prazo_pagamento(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal["fornecedor", "subgrupo", "grupo", "filial", "mes"] = "fornecedor",
    filial: Optional[str] = None,
    fornecedor: Optional[str] = None,
    subgrupo: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Prazo de pagamento a fornecedores EXTERNOS (notas de entrada × vencimentos), agregado.

    Use para "qual o prazo médio que o fornecedor X nos dá", "prazo por
    filial/mês". Período (datas ISO) sobre a ENTRADA da nota; empresas 60 e
    63, desde 2024; só fornecedores de fora do grupo. Devolve por grupo:
    `notas`, `parcelas`, `parcelas_por_nota`, `prazo_medio_dias` (da entrada
    ao vencimento), `prazo_medio_emissao_dias` (da emissão ao vencimento),
    prazo mínimo/máximo e `parcelas_vencto_antes_entrada` (prazo negativo).
    O prazo médio é média SIMPLES por parcela, NÃO ponderada por valor (a
    base não tem o valor das parcelas) — diga isso se perguntarem prazo
    médio ponderado. Filtros: `filial` (sk_filial), `fornecedor` e
    `subgrupo` por trecho do nome.
    """
    linhas = erp.compras_prazo_pagamento(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        filial=filial,
        fornecedor=fornecedor,
        subgrupo=subgrupo,
        limite=_capar(limite),
    )
    return {"total": len(linhas), "agrupado_por": agrupar_por, "resumo": _serializar(linhas)}


# --- Despesas da indústria (custo fixo, COM a folha desde 11/12/2026) -------
def _aviso_meses_abertos(data_fim: date) -> Optional[str]:
    """Aviso quando o período alcança o mês corrente ou o anterior.

    Esses meses ainda recebem lançamentos (o job noturno regrava os 3 mais
    recentes): o realizado parece abaixo da meta só por estar incompleto.
    """
    inicio_mes = date.today().replace(day=1)
    mes_anterior = (inicio_mes - timedelta(days=1)).replace(day=1)
    if data_fim < mes_anterior:
        return None
    return (
        f"O período inclui meses ainda abertos (desde {mes_anterior:%m/%Y}): o "
        "realizado deles está INCOMPLETO. Não leia como economia frente à meta."
    )


GrupoDespesas = Literal[
    "area", "filial", "filial_gerencial", "divisao", "departamento",
    "secao", "pacote", "subpacote", "conta", "fornecedor", "mes", "ano",
]

# Detalhe compacto dos lançamentos (padrão de despesas_lancamentos). A meta e
# a moeda original só entram quando têm conteúdo (ver despesas_lancamentos).
_COLUNAS_LANCAMENTOS = [
    "dat_lancamento", "filial", "area", "departamento", "secao", "pacote",
    "subpacote", "conta", "nro_nota", "fornecedor", "vlr_realizado",
]
_COLUNAS_MOEDA = ["moeda_original", "vlr_realizado_original", "cotacao_brl"]


@mcp.tool()
@auditar
def despesas_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Union[GrupoDespesas, list[GrupoDespesas]] = "area",
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    excluir_pessoal: bool = False,
    limite: int = LIMITE_TOOL,
) -> dict:
    """Despesas da indústria (CUSTO FIXO, com a folha de pagamento): realizado × meta por grupo.

    É o OMA (matriz de orçamento × realizado, view VW_QV_OMA_MATRIZ_MENSAL
    do ERP) — SÓ o título 600, CUSTO FIXO; os demais títulos do OMA não
    estão na base.
    Use para "quanto gastamos", "estouramos o orçamento?", "como está o OMA",
    "maiores contas de despesa", "despesas/custo de pessoal", "quanto custa a
    folha". Grupo todo, desde 2023 (o filtro BAG não se aplica). Período
    (datas ISO) em MESES: o dia é ignorado. INCLUI a folha: o pacote PESSOAL
    (salários, encargos/INSS, FGTS, férias, 13º, horas extras, rescisões,
    pró-labore, autônomos — cerca de metade do custo fixo). Para o custo de
    pessoal use pacote='PESSOAL' (subpacotes CUSTO PESSOAL DIRETO,
    ADMINISTRATIVO, INDIRETO, COMERCIAL); para o custo fixo SEM pessoal,
    `excluir_pessoal=True`. Na folha o favorecido não é mostrado (cai no
    grupo nulo de 'fornecedor') e o filtro `fornecedor` não a alcança.
    `agrupar_por`: area (INDUSTRIA, MANUTENCAO, CORTE, RH, COMERCIAL,
    LOGISTICA, DIRETORIA, FAZENDA, LATICINIO...), filial, filial_gerencial
    (a filial como o Qlik agrupa, com o CORPORATIVO), divisao
    (AMBBAG/TEXTIL/PECUARIA), departamento, secao, pacote (TERCEIRIZAÇÃO,
    BENEFICIOS, APOIO, UTILIDADES, MANUTENCAO...), subpacote, conta,
    fornecedor, mes ou ano. Filtros: `filial` (sk_filial: '60_1' CAFELANDIA,
    '60_2' CLI, '60_3' CLI/corporativo, '61_1' STE, '62_1' PROSPER, '63_1'
    PROPACK, '69_1' GW, '71_1' PROPACK PARAGUAI), `area` (nome exato) e, por
    trecho do nome, `divisao`, `departamento`, `pacote` (ou subpacote),
    `conta`, `fornecedor`.
    Devolve: `realizado`, `meta`, `variacao` (= realizado − meta; POSITIVA =
    gastou ACIMA da meta), `pct_realizado_meta` (FRAÇÃO, 1.05 = 105% da
    meta), `lancamentos`. Estornos (negativos) já estão líquidos. A meta não
    tem fornecedor: filtrando ou agrupando por fornecedor, a meta some (fica
    no grupo nulo). Valores da PROPACK PARAGUAI já convertidos para real.
    ABERTURA EM NÍVEIS (detalhe sem ir lançamento a lançamento):
    `agrupar_por` aceita uma LISTA de 2 ou 3 níveis, ex. ['fornecedor',
    'conta'], ['conta', 'fornecedor', 'mes'], ['secao', 'conta']. A resposta
    vira TABELA: `colunas` (os níveis, depois os valores) + `resumo` (uma
    lista por combinação, na ordem de `colunas`), em ordem de relatório —
    em cada nível o maior realizado primeiro, mês/ano em ordem cronológica.
    `grupos_no_filtro` = combinações existentes; se for maior que `total`, a
    tabela foi cortada: aumente `limite` (até 500) ou filtre. Prefira isto a
    paginar despesas_lancamentos quando pedirem "detalhado/aberto por X e Y".
    """
    filtros = dict(
        data_inicio=data_inicio,
        data_fim=data_fim,
        filial=filial,
        area=area,
        divisao=divisao,
        departamento=departamento,
        pacote=pacote,
        conta=conta,
        fornecedor=fornecedor,
        limite=_capar(limite),
        excluir_pessoal=excluir_pessoal,
    )
    agrupar_por = _niveis(agrupar_por)
    if isinstance(agrupar_por, list):
        linhas, grupos = erp.despesas_resumo_niveis(agrupar_por=agrupar_por, **filtros)
        tabela = _resposta_niveis(linhas, agrupar_por, grupos)
    else:
        linhas = erp.despesas_resumo(agrupar_por=agrupar_por, **filtros)
        tabela = {
            "total": len(linhas),
            "agrupado_por": agrupar_por,
            "resumo": _serializar(linhas),
        }
    resposta: dict = {
        "aviso": erp.AVISO_SEM_PESSOAL if excluir_pessoal else erp.AVISO_PESSOAL,
    }
    aviso_periodo = _aviso_meses_abertos(data_fim)
    if aviso_periodo:
        resposta["aviso_periodo"] = aviso_periodo
    resposta.update(tabela)
    return resposta


@mcp.tool()
@auditar
def despesas_lancamentos(
    data_inicio: date,
    data_fim: date,
    filial: Optional[str] = None,
    area: Optional[str] = None,
    divisao: Optional[str] = None,
    departamento: Optional[str] = None,
    pacote: Optional[str] = None,
    conta: Optional[str] = None,
    fornecedor: Optional[str] = None,
    incluir_meta: bool = False,
    ordenar_por: Literal["data", "valor"] = "data",
    excluir_pessoal: bool = False,
    completo: bool = False,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """Despesas da indústria LANÇAMENTO A LANÇAMENTO (nota, fornecedor, conta, valor), com a folha.

    Os lançamentos do OMA (view VW_QV_OMA_MATRIZ_MENSAL do ERP), só o
    título 600, CUSTO FIXO; os demais títulos do OMA não estão na base.
    Use para "quais foram os maiores gastos de manutenção em outubro", "o que
    pagamos ao fornecedor X". Para uma tabela "aberta" (fornecedor × conta ×
    mês) sem ir lançamento a lançamento, use despesas_resumo com
    `agrupar_por` em lista. Período (datas ISO) em MESES. Filtros iguais aos
    de despesas_resumo. `ordenar_por`: 'data' (mais recentes) ou 'valor'
    (maiores realizados primeiro). Por padrão só lançamentos de realizado;
    `incluir_meta=True` traz também as linhas de meta (sem nota nem
    fornecedor) e a coluna `vlr_meta`.
    RESPOSTA EM TABELA: `colunas` (nomes) + `lancamentos` (uma lista por
    lançamento, na ordem de `colunas`). `totais` soma TODO o filtro, não só
    a página (realizado, meta, variacao, lancamentos): use-o para valores e
    contagens em vez de paginar tudo. Paginação: `linhas_no_filtro` e
    `proximo_offset` (nulo = acabou). Inclui a folha (pacote PESSOAL), mas
    nela `nro_nota` e `fornecedor` vêm nulos (privacidade: há nomes de
    pessoas físicas); `excluir_pessoal=True` tira a folha.
    `vlr_realizado` em R$; valores negativos são estornos. Na PROPACK
    PARAGUAI o valor é convertido do guarani: quando a página tem lançamento
    em outra moeda, entram as colunas `moeda_original`,
    `vlr_realizado_original` e `cotacao_brl`. `completo=True` traz também
    filial gerencial, divisão, código da conta e do fornecedor — use só para
    poucos lançamentos.
    """
    filtros = dict(
        data_inicio=data_inicio,
        data_fim=data_fim,
        filial=filial,
        area=area,
        divisao=divisao,
        departamento=departamento,
        pacote=pacote,
        conta=conta,
        fornecedor=fornecedor,
        excluir_pessoal=excluir_pessoal,
    )
    offset = max(0, offset)
    totais = erp.totais_lancamentos(**filtros)
    linhas = erp.despesas_lancamentos(
        **filtros,
        incluir_meta=incluir_meta,
        ordenar_por=ordenar_por,
        limite=_capar(limite),
        offset=offset,
    )
    if completo:
        colunas = list(linhas[0]) if linhas else list(_COLUNAS_LANCAMENTOS)
    else:
        colunas = list(_COLUNAS_LANCAMENTOS)
        if incluir_meta:
            colunas.append("vlr_meta")
        if any(linha["moeda_original"] not in (None, "BRL") for linha in linhas):
            colunas.extend(_COLUNAS_MOEDA)
        for linha in linhas:
            linha["filial"] = f"{linha['sk_filial']} {linha['nome_filial'] or ''}".strip()
    # Com a meta, o detalhe pagina todas as linhas; sem ela, só as de realizado.
    todas = int(totais.pop("linhas", 0) or 0)
    no_filtro = todas if incluir_meta else int(totais.get("lancamentos") or 0)
    return {
        "aviso": erp.AVISO_SEM_PESSOAL if excluir_pessoal else erp.AVISO_PESSOAL,
        "totais": _celulas(totais),
        "linhas_no_filtro": no_filtro,
        "offset": offset,
        "total": len(linhas),
        "proximo_offset": _proximo_offset(offset, len(linhas), no_filtro),
        "colunas": colunas,
        "lancamentos": _tabela(linhas, colunas),
    }


# --- Quadro de pessoal (agregado; exposto a pedido da diretoria, 11/12/2026) --
@mcp.tool()
@auditar
def quadro_pessoal(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupar_por: Literal["total", "filial"] = "total",
    filial: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """RH — QUADRO DE PESSOAL por mês: funcionários/colaboradores, headcount, admissões, saídas e massa salarial.

    É a fonte de RH do AMBI (cadastro de funcionários do ERP, agregado).
    Use para "quantos funcionários/colaboradores temos (por filial ou
    unidade)", "headcount da CLI", "efetivo", "quantos entraram e saíram",
    "contratações e desligamentos", "evolução do quadro", "massa salarial",
    "salário médio". Grupo todo (o filtro BAG não se aplica), desde 12/2025 (só há 13
    meses). Período (datas ISO) em MESES; sem período, devolve tudo. Uma
    linha por MÊS × grupo, em ordem cronológica; com `limite` menor que o
    total, ficam os meses mais recentes. `agrupar_por`: 'total' (o grupo
    inteiro) ou 'filial'. `filial` (sk_filial): '60_1' CAFELANDIA, '60_2'
    CLI, '60_3' CLI/corporativo, '61_1' STE, '62_1' PROSPER, '63_1' PROPACK,
    '66_1' RC GENETICA (GW e PROPACK PARAGUAI não têm cadastro aqui).
    Colunas: `funcionarios` (no cadastro do mês, não afastados),
    `headcount` (desses, sem rescisão até o mês — use este como "quadro"),
    `admissoes`, `saidas` (estava no mês anterior e não está neste:
    rescisão ou afastamento; nula no 1º mês da série), `massa_salarial` e
    `salario_medio` (= massa ÷ funcionarios). A massa é o SALÁRIO-BASE
    cadastrado — sem encargos, horas extras, benefícios, férias e 13º: NÃO
    é o custo da folha (este está em despesas_resumo, pacote='PESSOAL'). Headcount é foto do
    mês: nunca some meses (para um período, cite o último mês ou a média).
    Massa e salário médio vêm nulos em grupos com menos de 5 funcionários
    (privacidade). Não há dado individual (nome, cargo, salário de alguém).
    """
    linhas = erp.quadro_pessoal(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        filial=filial,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "aviso": erp.AVISO_QUADRO,
        "quadro": _serializar(linhas),
    }


# --- FITEC (fichas técnicas dos bags; só a parte técnica, sem custo) ---------
@mcp.tool()
@auditar
def fitec_fichas(
    num_fitec: Optional[str] = None,
    produto: Optional[str] = None,
    cliente: Optional[str] = None,
    segmento: Optional[str] = None,
    modelo: Optional[str] = None,
    capacidade: Optional[str] = None,
    sk_produto: Optional[int] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """FICHAS TÉCNICAS (FITEC) dos bags: especificação de cada produto, na revisão vigente.

    Use para "qual a ficha do bag X", "especificação/medidas/capacidade do
    produto", "quais bags fazemos para o cliente Y", "fichas do modelo
    AMB-06". Fonte: as planilhas de ficha técnica da engenharia, atualizadas
    a cada alteração salva (não é o ERP). Uma linha por ficha.
    Filtros combináveis: `num_fitec` ('CFN-053' ou só '53'), `sk_produto`
    (produto do ERP, via buscar_produto), e por trecho: `produto` (descrição
    da ficha ou do ERP), `cliente` (nome como escrito na planilha — NÃO é o
    sk_cliente do ERP), `segmento` (SEMENTES, FERTILIZANTES, INDÚSTRIA,
    AÇÚCAR...), `modelo` ('AMB-06' = válvula de enchimento e de descarga,
    'AMB-04', 'AMB-02'...), `capacidade` ('1.000 kg').
    Por ficha: revisão vigente e data, cliente, produto, `sk_produto` e
    `produto_erp` (nulos em ~9% das fichas, sem produto no ERP), modelo,
    medidas (L×C×A em cm), capacidade, fator de segurança (5:1 One Way...),
    cor, `peso_bag_vazio_kg` (soma dos componentes) e `peso_total_pc_kg`
    (com a embalagem rateada por peça), nº de componentes e de revisões.
    Com o `sk_produto`, cruze com pedidos_periodo/faturamento_detalhe para
    saber quem compra e quanto. Sem custo (o custo da ficha ainda não está
    disponível). `totais` conta o filtro inteiro, não só a página.
    """
    filtros = dict(
        num_fitec=num_fitec,
        produto=produto,
        cliente=cliente,
        segmento=segmento,
        modelo=modelo,
        capacidade=capacidade,
        sk_produto=sk_produto,
    )
    totais = erp.totais_fichas(**filtros)
    linhas = erp.fitec_fichas(**filtros, limite=_capar(limite), offset=max(0, offset))
    return {
        "totais": _serializar([totais])[0] if totais else {},
        "total": len(linhas),
        "offset": max(0, offset),
        "fichas": _serializar(linhas),
    }


@mcp.tool()
@auditar
def fitec_formulacao(
    num_fitec: Optional[str] = None,
    sk_produto: Optional[int] = None,
    materia_prima: Optional[str] = None,
    cod_mp: Optional[int] = None,
    componente: Optional[str] = None,
    cliente: Optional[str] = None,
    incluir_embalagem: bool = True,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """FORMULAÇÃO dos bags (lista de materiais da ficha técnica), componente a componente.

    Dois usos: (1) de que é feito um bag — passe `num_fitec` ('CFN-053' ou
    '53') ou `sk_produto`; (2) busca inversa, "quais bags usam o tecido /
    a alça / o liner X" — passe `materia_prima` (trecho da descrição, ex.
    'TC TB 360', 'ALCA 1.50', 'LINER') ou `cod_mp`. Exige ao menos um
    desses filtros ou `cliente`. `componente` filtra por trecho (CORPO,
    FUNDO, ALÇA, SAIA, VÁLVULA, CADARÇO, REFORÇO, TRAVA, LINER...).
    Por componente: matéria-prima (`cod_mp`, descrição, grupo e unidade),
    `quantidade` (peças por bag), `largura_m`/`altura_m` (corte, em
    metros), `gramatura` em kg/m² (0.180 = 180 g/m²) e `peso_kg` por bag
    (= quantidade × largura × altura × gramatura). LINHA, IMPRESSÃO e
    INFORMATIVO são estimativas padrão da planilha. A EMBALAGEM
    (`is_embalagem`=1) é o fardo/pallet rateado por peça —
    `incluir_embalagem=False` a tira. Sem custo. `totais` conta o filtro
    inteiro (componentes, fichas e matérias-primas distintas).
    """
    filtros = dict(
        num_fitec=num_fitec,
        sk_produto=sk_produto,
        materia_prima=materia_prima,
        cod_mp=cod_mp,
        componente=componente,
        cliente=cliente,
        incluir_embalagem=incluir_embalagem,
    )
    totais = erp.totais_formulacao(**filtros)
    linhas = erp.fitec_formulacao(**filtros, limite=_capar(limite), offset=max(0, offset))
    return {
        "totais": _serializar([totais])[0] if totais else {},
        "total": len(linhas),
        "offset": max(0, offset),
        "componentes": _serializar(linhas),
    }


@mcp.tool()
@auditar
def fitec_revisoes(
    num_fitec: Optional[str] = None,
    cliente: Optional[str] = None,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    texto: Optional[str] = None,
    solicitante: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """HISTÓRICO DE REVISÕES das fichas técnicas: o que mudou, quando e a pedido de quem.

    Use para "o que mudou na ficha CFN-053", "quais fichas foram revisadas
    em novembro", "revisões que mexeram na válvula". Com `num_fitec`
    ('CFN-053' ou '53'): da mais recente para a mais antiga. Sem ele: mais
    recentes primeiro. `texto` busca por trecho na descrição da revisão;
    `cliente` e `solicitante` por trecho do nome. Período (datas ISO,
    opcional) sobre a data da revisão. A planilha é preenchida à mão: data,
    número da revisão e solicitante vêm VAZIOS em cerca de 1/3 das revisões
    — o filtro de período deixa essas de fora; diga isso ao contar revisões
    num período. O histórico também pode estar INCOMPLETO (ex.: ficha na
    REV17 com só 2 revisões registradas): não deduza o número de revisões
    pela contagem. A revisão vigente de cada ficha está em fitec_fichas.
    """
    linhas = erp.fitec_revisoes(
        num_fitec=num_fitec,
        cliente=cliente,
        data_inicio=data_inicio,
        data_fim=data_fim,
        texto=texto,
        solicitante=solicitante,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    return {"total": len(linhas), "offset": max(0, offset), "revisoes": _serializar(linhas)}


# --- Ordens de produção das fábricas de bag (origem + derivadas) -------------
# Mesma fato_ordens_producao das propack_*, com o escopo oposto: tudo MENOS a
# 63_1 (nunca se sobrepõem). O GRUPO_NEGOCIO não se aplica: as derivadas
# (componentes INT) são OUTROS no cadastro e sumiriam. Ver erp/producao.py.
_AVISO_STATUS_OP = (
    "Status 'ativa' é o do ERP, não confirmação de que está em produção: muitas "
    "OPs nunca são encerradas (a maioria das ativas da CLI e da STE tem mais de "
    "90 dias) e a derivada tem status próprio, independente da origem."
)


@mcp.tool()
@auditar
def producao_ordens(
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    tipo: Optional[Literal["origem", "derivada"]] = None,
    filial: Optional[str] = None,
    situacao: Optional[Literal["ativas", "encerradas"]] = None,
    negocio: Optional[Literal["BAG", "LINER", "SACARIA", "TEXTIL", "OUTROS"]] = None,
    sk_produto: Optional[int] = None,
    material: Optional[str] = None,
    num_fitec: Optional[str] = None,
    linha: Optional[str] = None,
    limite: int = LIMITE_TOOL,
    offset: int = 0,
) -> dict:
    """ORDENS DE PRODUÇÃO (OPs) das fábricas de bag, uma a uma, da data programada mais recente.

    Use para "OPs abertas na Cafelândia", "OPs do bag CFN-662", "o que foi
    programado ontem", "OPs de corte de alça". Fábricas: 60_1 CAFELANDIA,
    60_2 CLI, 69_1 GW, 61_1 STE (a PROPACK 63_1 está em
    propack_ordens_producao — nunca some as duas). Dado quase em tempo real,
    histórico desde 01/01/2025. Período (datas ISO) sobre a data PROGRAMADA.
    `tipo`: 'origem' = OP do produto final (o bag, liner, saco) ou
    'derivada' = OP de um componente cortado/impresso para a origem (INT
    CORPO, INT ALCA, INT CADARCO, INT VALVULA, INT IMPRESSAO...); sem filtro
    traz as duas. Filtros: `filial` (sk_filial), `situacao` (ativas = A/P,
    encerradas = C/F), `linha` do produto (exata: 'CFN-' = bag de linha,
    'AM-' = amostra, 'GW-', 'LINE' = liner, 'SC-' = sacaria, 'INT' =
    componente) — para BAGS use tipo='origem' + linha='CFN-' (negocio BAG
    inclui amostras e componentes avulsos), `negocio` do produto
    (BAG/LINER/SACARIA/TEXTIL/OUTROS; as derivadas são quase todas OUTROS),
    `sk_produto` (buscar_produto), `material` (trecho da descrição) e
    `num_fitec` (ficha técnica do bag, 'CFN-662' ou '662').
    Por OP: `tipo`, `op_pai` (origem da derivada), filial, data programada,
    status, material, linha, negocio, `num_fitec` (nos bags),
    `qtd_produzir` (quantidade PROGRAMADA, sem unidade: na origem são peças
    do produto; na derivada, peças do COMPONENTE — 4.000 bags = 16.000
    alças) e `derivadas` (nº de OPs filhas diretas). Para ver a árvore
    completa de uma OP use producao_familia. `offset` pagina.
    """
    linhas = erp.producao_ordens(
        data_inicio=data_inicio,
        data_fim=data_fim,
        filial=filial,
        tipo=tipo,
        situacao=situacao,
        negocio=negocio,
        sk_produto=sk_produto,
        material=material,
        num_fitec=num_fitec,
        linha=linha,
        limite=_capar(limite),
        offset=max(0, offset),
    )
    resposta: dict = {"total": len(linhas), "offset": max(0, offset)}
    if situacao == "ativas":
        resposta["aviso"] = _AVISO_STATUS_OP
    resposta["ordens"] = _serializar(linhas)
    return resposta


@mcp.tool()
@auditar
def producao_resumo(
    data_inicio: date,
    data_fim: date,
    agrupar_por: Literal[
        "filial", "material", "componente", "linha", "negocio", "status", "tipo", "mes",
    ] = "filial",
    tipo: Optional[Literal["origem", "derivada"]] = "origem",
    filial: Optional[str] = None,
    situacao: Optional[Literal["ativas", "encerradas"]] = None,
    negocio: Optional[Literal["BAG", "LINER", "SACARIA", "TEXTIL", "OUTROS"]] = None,
    sk_produto: Optional[int] = None,
    material: Optional[str] = None,
    num_fitec: Optional[str] = None,
    linha: Optional[str] = None,
    limite: int = LIMITE_TOOL,
) -> dict:
    """ORDENS DE PRODUÇÃO das fábricas de bag agregadas num período (data programada, ISO).

    Use para "quantos bags foram programados em novembro por fábrica",
    "quantas OPs abertas por filial", "OPs de corte por componente". Padrão
    `tipo='origem'` (uma OP por produto final). `tipo='derivada'` agrega os
    componentes; tipo=None mistura os dois e a quantidade NÃO pode ser
    somada (o mesmo bag contaria duas vezes) — cite só contagens.
    `agrupar_por`: filial, material, componente (INT CORPO, INT ALCA, INT
    CADARCO... — use com tipo='derivada'), linha, negocio, status, tipo ou
    mes. Filtros como em producao_ordens. Por grupo: `qtd_ops`, `ativas`,
    `encerradas`, `qtd_programada` (Σ quantidade PROGRAMADA, sem unidade),
    `materiais_distintos`, 1ª/última data. Para "quantos BAGS": tipo='origem'
    + linha='CFN-' (em peças de bag; negocio='BAG' sozinho inclui amostras
    AM-, GW- e componentes INT avulsos). Fora disso, com
    `materiais_distintos` > 1 a soma mistura unidades — cite contagem de
    OPs. Sem a PROPACK (propack_resumo_producao).
    """
    linhas = erp.producao_resumo(
        data_inicio=data_inicio,
        data_fim=data_fim,
        agrupar_por=agrupar_por,
        tipo=tipo,
        filial=filial,
        situacao=situacao,
        negocio=negocio,
        sk_produto=sk_produto,
        material=material,
        num_fitec=num_fitec,
        linha=linha,
        limite=_capar(limite),
    )
    return {
        "total": len(linhas),
        "agrupado_por": agrupar_por,
        "tipo": tipo,
        "aviso": _AVISO_STATUS_OP,
        "resumo": _serializar(linhas),
    }


@mcp.tool()
@auditar
def producao_familia(num_op: int) -> dict:
    """FAMÍLIA de uma OP: a origem e TODAS as derivadas (componentes), em árvore.

    Use para "quais OPs derivam da OP 69566", "de qual OP saiu a OP 69577",
    "o que está sendo cortado para esse bag". Aceita qualquer OP da família
    (origem ou derivada de qualquer nível): sobe até a origem e desce por
    todas as derivadas. Inclui OPs de outras filiais da mesma família
    (componentes de bag da GW são cortados na Cafelândia; pode aparecer a
    63_1). Por OP: `nivel` (0 = raiz; até 3 — a INT IMPRESSAO gera o corte
    do corpo/lateral), `op_pai`, filial, status, material, `qtd_produzir`
    e `pecas_por_unidade_raiz` (qtd da OP ÷ qtd da raiz: 4.0 = 4 alças por
    bag). O mesmo componente pode ter várias derivadas (reprogramação ou
    complemento de corte, com quantidades parciais) — some as do mesmo
    material antes de falar em peças por bag. Se a raiz for uma derivada
    (`raiz_completa`=false), o pai dela não está na base.
    """
    linhas = erp.producao_familia(num_op=num_op, limite=LIMITE_MAX)
    if not linhas:
        return {"num_op": num_op, "encontrada": False, "total": 0, "ordens": []}
    raiz = linhas[0]
    return {
        "num_op": num_op,
        "encontrada": True,
        "raiz": raiz["num_op"],
        "raiz_completa": raiz["tipo"] == "origem",
        "total": len(linhas),
        "derivadas": len(linhas) - 1,
        "aviso": _AVISO_STATUS_OP,
        "ordens": _serializar(linhas),
    }


# --- App / inicialização -----------------------------------------------------
app = mcp.streamable_http_app()
app.add_middleware(BearerAuthMiddleware, token=TOKEN)


if __name__ == "__main__":
    import uvicorn

    logger.info("Iniciando MCP server em 0.0.0.0:%s (transport streamable-http)", PORTA)
    uvicorn.run(app, host="0.0.0.0", port=PORTA, log_level=os.environ.get("LOG_LEVEL", "info").lower())
