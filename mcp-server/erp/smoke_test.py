"""Smoke test do repositório ERP — valida conexão, consultas base e tools.

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m erp.smoke_test
"""

import logging
from datetime import date

from erp import (
    buscar_cliente_por_nome,
    cotacoes_abertas,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
    pedidos_periodo,
    resumo_faturamento,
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

    print("\n6. Cotações abertas (top 3 por temperatura):")
    for c in cotacoes_abertas(limite=3):
        print(f"   #{c['sk_cotacao']} | {c['temperatura']} | "
              f"{c['nome_cliente']} | R$ {c['vlr_total_cotacao']}")

    print("\n7. Pedidos pendentes em 2026 (top 3):")
    for p in pedidos_periodo(date(2026, 1, 1), date(2026, 12, 31),
                             apenas_pendentes=True, limite=3):
        print(f"   #{p['sk_pedido']} | {p['status_pedido']} | "
              f"{p['nome_cliente']} | pend R$ {p['vlr_total_pendente']}")

    print("\n8. Resumo de faturamento 2026 por vendedor (top 3):")
    for r in resumo_faturamento(date(2026, 1, 1), date(2026, 12, 31),
                                agrupar_por="vendedor", limite=3):
        print(f"   {r['grupo']} | {r['qtd_notas']} notas | "
              f"R$ {r['total_faturado']}")

    print("\nSmoke test concluído com sucesso.")


if __name__ == "__main__":
    main()
