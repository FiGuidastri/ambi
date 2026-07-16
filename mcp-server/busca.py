"""Busca semantica no acervo de conhecimento (ChromaDB) para o MCP server.

Embute a consulta com o bge-m3 (Ollama) e devolve os trechos mais proximos da
colecao `ambi_conhecimento` — a MESMA que o pipeline de ingestao (Fase 2.1)
alimenta com WhatsApp/e-mail/arquivos. Somente leitura.

Pontos criticos:
- O modelo de embedding e FIXO (bge-m3, dim 1024) e DEVE ser o mesmo da
  ingestao; senao os vetores nao sao comparaveis (a metrica cosseno pressupoe o
  mesmo espaco). A dimensao e validada a cada consulta.
- `.env` lido com caminho explicito (sob NSSM o CWD do servico nao e mcp-server/,
  igual ao erp.conexao). Clientes ChromaDB/Ollama criados sob demanda (lazy), pra
  o import nao falhar nem custar no boot.
"""

import logging
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

import chromadb  # noqa: E402  (apos load_dotenv proposital)
import ollama  # noqa: E402

logger = logging.getLogger("busca")

CHROMADB_HOST = os.environ.get("CHROMADB_HOST", "localhost").strip()
CHROMADB_PORT = int(os.environ.get("CHROMADB_PORT", "8012"))
COLECAO = os.environ.get("CHROMADB_COLECAO", "ambi_conhecimento").strip()
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434").strip()
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "bge-m3").strip()
EMBEDDING_DIM = 1024

# Vocabulario controlado de fontes (igual ao pipeline). Filtro opcional.
FONTES_VALIDAS = ("arquivo", "email", "whatsapp")

_chroma: Optional["chromadb.api.ClientAPI"] = None
_ollama: Optional[ollama.Client] = None


def _cliente_chroma():
    global _chroma
    if _chroma is None:
        _chroma = chromadb.HttpClient(host=CHROMADB_HOST, port=CHROMADB_PORT)
    return _chroma


def _cliente_ollama() -> ollama.Client:
    global _ollama
    if _ollama is None:
        _ollama = ollama.Client(host=OLLAMA_HOST)
    return _ollama


def _obter_colecao():
    # get_or_create para nao quebrar se a colecao ainda nao existir (acervo vazio).
    return _cliente_chroma().get_or_create_collection(
        name=COLECAO, metadata={"hnsw:space": "cosine"}
    )


def busca_semantica(
    consulta: str, fonte: Optional[str] = None, limite: int = 5
) -> list[dict]:
    """Devolve os `limite` trechos mais similares a `consulta`.

    `fonte` (opcional) restringe a origem (arquivo|email|whatsapp). Cada item traz
    texto, fonte, origem (nome do grupo/arquivo/e-mail), data e similaridade
    (0..1; 1 = identico). Lista vazia se o acervo estiver vazio ou sem match.
    """
    consulta = (consulta or "").strip()
    if not consulta:
        return []

    colecao = _obter_colecao()
    if colecao.count() == 0:
        return []

    resposta = _cliente_ollama().embed(model=EMBEDDING_MODEL, input=[consulta])
    vetores = resposta.get("embeddings") or []
    if not vetores or len(vetores[0]) != EMBEDDING_DIM:
        raise RuntimeError(
            f"Embedding com dimensao inesperada (modelo {EMBEDDING_MODEL}); "
            f"esperado {EMBEDDING_DIM}."
        )

    where = {"fonte": fonte} if fonte in FONTES_VALIDAS else None
    resultado = colecao.query(
        query_embeddings=vetores,
        n_results=limite,
        where=where,
        include=["documents", "metadatas", "distances"],
    )

    docs = resultado["documents"][0]
    metas = resultado["metadatas"][0]
    dists = resultado["distances"][0]

    saida: list[dict] = []
    for doc, meta, dist in zip(docs, metas, dists):
        saida.append(
            {
                "texto": doc,
                "fonte": meta.get("fonte"),
                "origem": meta.get("chat_nome") or meta.get("origem_id"),
                "data": meta.get("data_ingestao"),
                # ChromaDB cosseno: distancia ~ 1 - similaridade.
                "similaridade": round(1 - float(dist), 3),
            }
        )
    return saida
