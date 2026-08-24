"""Smoke test do repositório NDC (Nata do Campo) — bate no MySQL REAL.

Valida acesso aos dois schemas (dw_amb e crm_natadocampo), cada função do
repositório e as invariantes que o modelo tem pegadinha (data reconstruída,
disjunção venda/troca, grão de item nos pedidos, whitelists de input).

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m ndc.smoke_test

Pré-requisitos: .env preenchido e GRANT SELECT de `ambi_ro` em dw_amb e
crm_natadocampo. Não escreve nada — todas as consultas são SELECT.
"""

import logging
from datetime import date

from ndc import (
    acoes,
    faturamento_detalhe,
    pedidos,
    repasses,
    resumo_acoes,
    resumo_faturamento,
    resumo_pedidos,
    resumo_repasses,
)
from ndc.conexao import obter_cursor

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# Janela ampla: a base do NDC começa em 08/2025.
INI = date(2025, 1, 1)
FIM = date(2026, 12, 31)


def main() -> None:
    """Roda um teste de fumaça em cada função do repositório NDC."""
    print("1. Acesso aos schemas do NDC...")
    with obter_cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) AS n FROM dw_amb.gold_faturamento_ndc_venda"
        )
        n_venda = cursor.fetchone()["n"]
        cursor.execute("SELECT COUNT(*) AS n FROM crm_natadocampo.vw_acoes_sdr")
        n_acoes = cursor.fetchone()["n"]
    assert n_venda > 0, "gold_faturamento_ndc_venda vazia — GRANT ou ETL?"
    assert n_acoes > 0, "vw_acoes_sdr vazia — GRANT ou CRM sem dados?"
    print(f"   OK — {n_venda} linhas de venda, {n_acoes} ações de SDR\n")

    print("2. resumo_faturamento por mês (venda):")
    meses = resumo_faturamento(INI, FIM, agrupar_por="mes", limite=5)
    for r in meses:
        print(f"   {r['grupo']} | {r['qtd_notas']} notas | R$ {r['total_faturado']} "
              f"| {r['quantidade']} [{r['unidades']}]")
    assert meses, "sem faturamento no período"

    print("\n3. resumo_faturamento por produto (venda + troca):")
    for r in resumo_faturamento(INI, FIM, agrupar_por="produto", tipo="ambos", limite=5):
        print(f"   {str(r['grupo'])[:45]:<45} R$ {r['total_faturado']} "
              f"| preço médio {r['preco_medio']}")

    print("\n4. Disjunção venda x troca (o 'ambos' não pode duplicar):")
    so_venda = resumo_faturamento(INI, FIM, agrupar_por="tipo", tipo="venda")
    so_troca = resumo_faturamento(INI, FIM, agrupar_por="tipo", tipo="troca")
    ambos = {r["grupo"]: r for r in resumo_faturamento(INI, FIM, agrupar_por="tipo", tipo="ambos")}
    assert ambos["venda"]["total_faturado"] == so_venda[0]["total_faturado"]
    assert ambos["troca"]["total_faturado"] == so_troca[0]["total_faturado"]
    print(f"   OK — venda R$ {ambos['venda']['total_faturado']} + "
          f"troca R$ {ambos['troca']['total_faturado']} conferem separados")

    print("\n5. faturamento_detalhe (leite, top 3) — data reconstruída:")
    notas = faturamento_detalhe(INI, FIM, produto="LEITE", limite=3)
    for f in notas:
        print(f"   NF {f['num_nota']} | {f['data']} | {str(f['cliente'])[:28]:<28} "
              f"| {f['quant']} {f['unidade']} | R$ {f['valor_total']}")
    assert notas, "nenhum faturamento de leite encontrado"
    assert "registo" not in notas[0], "coluna `registo` (corrompida) vazou na resposta"
    assert all(n["data"].year == n["ano"] for n in notas), "data divergente de ano/mes/dia"
    print("   OK — `registo` não vaza e `data` casa com ano/mes/dia")

    print("\n6. Paginação do detalhe (pág1 vs pág2 não repetem):")
    p1 = faturamento_detalhe(INI, FIM, limite=3, offset=0)
    p2 = faturamento_detalhe(INI, FIM, limite=3, offset=3)
    ch1 = {(f["num_nota"], f["cod_produto"]) for f in p1}
    ch2 = {(f["num_nota"], f["cod_produto"]) for f in p2}
    print(f"   sobreposição = {ch1 & ch2}")
    assert not (ch1 & ch2), "offset não paginou"

    print("\n7. resumo_pedidos por status (item x pedido):")
    for r in resumo_pedidos(INI, FIM, agrupar_por="status"):
        print(f"   {str(r['grupo']):<14} {r['linhas']} itens em {r['pedidos_distintos']} "
              f"pedidos | R$ {r['total_pedido']} (pendente R$ {r['total_pendente']})")

    print("\n8. pedidos pendentes (top 3):")
    pend = pedidos(INI, FIM, apenas_pendentes=True, limite=3)
    for p in pend:
        print(f"   #{p['seq_pedido']} | {p['dat_emissao']} | {str(p['nom_cliente'])[:26]:<26} "
              f"| {str(p['des_produto'])[:22]:<22} | pend {p['vol_pendente']}")
    assert all(p["des_status"] == "PENDENTE" for p in pend), "filtro de pendentes falhou"

    print("\n9. resumo_acoes do SDR por tipo:")
    for r in resumo_acoes(origem="sdr", agrupar_por="tipo_acao", limite=6):
        print(f"   {str(r['grupo']):<12} total={r['total']} realizadas={r['realizadas']} "
              f"pendentes={r['pendentes']} alvos={r['alvos_distintos']}")

    print("\n10. resumo_acoes do vendedor por responsável:")
    for r in resumo_acoes(origem="vendedor", agrupar_por="responsavel", limite=5):
        print(f"   {str(r['grupo'])[:22]:<22} total={r['total']} "
              f"realizadas={r['realizadas']} pendentes={r['pendentes']}")

    print("\n11. acoes detalhadas (SDR, últimas 3):")
    lista = acoes(origem="sdr", limite=3)
    for a in lista:
        print(f"   #{a['acao_id']} | {a['data_acao']} | {a['tipo_acao']}/{a['status']} "
              f"| {str(a['alvo_nome'])[:24]:<24} | {str(a['observacao'])[:30]}")
    assert lista, "nenhuma ação de SDR"
    assert all(len(a["observacao"] or "") <= 500 for a in lista), "observação não truncada"

    print("\n12. acoes do vendedor com filtro (PENDENTE = compromisso agendado):")
    for a in acoes(origem="vendedor", status="PENDENTE", limite=3):
        print(f"   #{a['acao_id']} | {a['data_acao']} {a['hora_acao'] or ''} | "
              f"{a['tipo_acao']} | {str(a['alvo_nome'])[:26]:<26} | {a['nom_responsavel']}")

    print("\n13. resumo_repasses por vendedor (funil SDR -> vendedor):")
    funil = resumo_repasses(agrupar_por="vendedor", limite=5)
    for r in funil:
        print(f"   {str(r['grupo'])[:22]:<22} repasses={r['repasses']} "
              f"convertidos={r['convertidos']} taxa={r['taxa_conversao']}% "
              f"dias={r['dias_medio_ate_repasse']} receita=R$ {r['receita']}")
    assert funil, "nenhum repasse encontrado"
    for r in funil:
        assert r["convertidos"] + r["sem_pedido"] == r["repasses"], \
            "convertidos + sem_pedido deveria fechar com repasses"
    print("   OK — convertidos + sem_pedido fecham com o total")

    print("\n14. repasses sem pedido (fila de follow-up do vendedor):")
    fila = repasses(convertidos=False, limite=3)
    for r in fila:
        print(f"   lead #{r['lead_id']} | {r['data_repasse']} | "
              f"{str(r['lead_empresa'])[:28]:<28} | {r['nom_vendedor']} | "
              f"etapa={r['etapa_kanban']}")
    assert all((r["qtd_pedidos"] or 0) == 0 for r in fila), "filtro de conversão falhou"

    print("\n15. repasses convertidos (leads que viraram pedido):")
    for r in repasses(convertidos=True, limite=3):
        print(f"   lead #{r['lead_id']} | {str(r['lead_empresa'])[:26]:<26} | "
              f"{r['qtd_pedidos']} pedidos | R$ {r['total_pedidos']} | "
              f"1o em {r['primeiro_pedido_em']}")

    print("\n16. Whitelists rejeitam input fora do vocabulário:")
    casos = [
        ("tipo", lambda: resumo_faturamento(INI, FIM, tipo="'; DROP--")),
        ("agrupar_por (faturamento)", lambda: resumo_faturamento(INI, FIM, agrupar_por="x")),
        ("agrupar_por (pedidos)", lambda: resumo_pedidos(INI, FIM, agrupar_por="x")),
        ("agrupar_por (ações)", lambda: resumo_acoes(agrupar_por="x")),
        ("agrupar_por (repasses)", lambda: resumo_repasses(agrupar_por="x")),
        ("origem", lambda: acoes(origem="x")),
    ]
    for nome, chamada in casos:
        try:
            chamada()
            raise AssertionError(f"{nome} aceitou valor inválido")
        except ValueError:
            print(f"   OK — {nome} rejeitado")

    print("\nSmoke test do NDC concluído com sucesso.")


if __name__ == "__main__":
    main()
