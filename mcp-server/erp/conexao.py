"""Gerencia a conexão com o MySQL da camada gold ERP (Hostgator).

Expõe um context manager que entrega cursores prontos, lendo as credenciais
do .env. Não mantém pool persistente: abre conexão por operação, o que é
adequado ao volume baixo (maior tabela ~14k linhas) e evita conexões ociosas
derrubadas pelo timeout do servidor compartilhado Hostgator.
"""

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pymysql
from dotenv import load_dotenv

# Caminho explícito do .env (mcp-server/.env), independente do CWD. Necessário
# porque sob NSSM o diretório de trabalho do serviço não é mcp-server, e um
# load_dotenv() sem caminho não acharia o arquivo. Se o .env não existir, as
# variáveis ainda podem vir do ambiente do serviço (NSSM AppEnvironmentExtra).
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)

logger = logging.getLogger("erp.conexao")


def _config() -> dict:
    """Lê as credenciais do .env e devolve kwargs para pymysql.connect."""
    try:
        return {
            "host": os.environ["MYSQL_HOST"],
            "port": int(os.environ.get("MYSQL_PORT", "3306")),
            "user": os.environ["MYSQL_USER"],
            "password": os.environ["MYSQL_PASSWORD"],
            "database": os.environ["MYSQL_DATABASE"],
            "connect_timeout": 10,
            "read_timeout": 30,
            "cursorclass": pymysql.cursors.DictCursor,
            "charset": "utf8mb4",
        }
    except KeyError as erro:
        raise RuntimeError(
            f"Variável de ambiente ausente no .env: {erro}"
        ) from erro


@contextmanager
def obter_cursor() -> Iterator[pymysql.cursors.DictCursor]:
    """Context manager que abre conexão, entrega cursor e fecha tudo no fim.

    Uso:
        with obter_cursor() as cursor:
            cursor.execute("SELECT 1")
            resultado = cursor.fetchall()
    """
    conexao = None
    try:
        conexao = pymysql.connect(**_config())
        with conexao.cursor() as cursor:
            yield cursor
    except pymysql.MySQLError as erro:
        logger.error("Erro de banco: %s", erro)
        raise
    finally:
        if conexao is not None:
            conexao.close()


def testar_conexao() -> bool:
    """Valida a conexão de ponta a ponta. Retorna True se OK."""
    try:
        with obter_cursor() as cursor:
            cursor.execute("SELECT 1 AS ok")
            return cursor.fetchone()["ok"] == 1
    except Exception as erro:  # noqa: BLE001 - diagnóstico amplo proposital
        logger.error("Teste de conexão falhou: %s", erro)
        return False
