"""Smoke test do repositório ERP — valida conexão e cada consulta base.

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m erp.smoke_test
"""

import logging

from erp import (
    buscar_cliente_por_nome,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
    testar_conexao,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def main() -> None:
    """Roda um teste de fumaça em cada função do repositório."""
    print("1. Testando conexão...")
    assert testar_conexao(), "Conexão falhou — verifique o .env"
    print("   OK\n")

    print("2. Últimos 3 pedidos:")
    for p in listar_pedidos(limite=3):
        print(f"   #{p['sk_pedido']} | {p['data_emissao']} | "
              f"{p['nome_cliente']} | R$ {p['vlr_total_pedido']}")

    print("\n3. Últimas 3 cotações:")
    for c in listar_cotacoes(limite=3):
        print(f"   #{c['sk_cotacao']} | {c['data_inclusao']} | "
              f"{c['nome_cliente']} | {c['status_cotacao']}")

    print("\n4. Últimos 3 faturamentos:")
    for f in listar_faturamento(limite=3):
        print(f"   NF {f['numero_nota']} | {f['data_faturamento']} | "
              f"{f['nome_cliente']} | R$ {f['vlr_faturado']}")

    print("\n5. Busca de cliente (termo 'a'):")
    for cli in buscar_cliente_por_nome("a", limite=3):
        print(f"   sk={cli['sk_cliente']} | {cli['nome_cliente']} | {cli['uf']}")

    print("\nSmoke test concluído com sucesso.")


if __name__ == "__main__":
    main()
