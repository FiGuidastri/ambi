"""Smoke test do repositório ERP — valida conexão, consultas base e tools.

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m erp.smoke_test
"""

import logging
from datetime import date

from erp import (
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
    obter_cursor,
    pedidos_periodo,
    resumo_cotacoes,
    resumo_faturamento,
    resumo_pedidos,
    testar_conexao,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

ANO_INI = date(2026, 1, 1)
ANO_FIM = date(2026, 12, 31)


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
    for p in pedidos_periodo(ANO_INI, ANO_FIM, apenas_pendentes=True, limite=3):
        print(f"   #{p['sk_pedido']} | {p['status_pedido']} | "
              f"{p['nome_cliente']} | pend R$ {p['vlr_total_pendente']}")

    print("\n8. Resumo de faturamento 2026 por vendedor (top 3):")
    for r in resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="vendedor", limite=3):
        print(f"   {r['grupo']} | {r['qtd_notas']} notas | R$ {r['total_faturado']}")

    # --- Cobertura das funções novas ---------------------------------------
    print("\n9. Busca de produto (termo 'a', top 3) + filtro por produto:")
    produtos = buscar_produto_por_nome("a", limite=3)
    for pr in produtos:
        print(f"   sk={pr['sk_produto']} | {pr['descricao']} | "
              f"linha={pr['linha_produto']} | grupo={pr['grupo_negocio']}")
    sk_prod = produtos[0]["sk_produto"] if produtos else None
    if sk_prod is not None:
        n = len(pedidos_periodo(ANO_INI, ANO_FIM, sk_produto=sk_prod, limite=5))
        print(f"   -> pedidos 2026 do produto sk={sk_prod}: {n} linha(s)")

    print("\n10. Cotações do período 2026 (todas, top 3):")
    for c in cotacoes_periodo(ANO_INI, ANO_FIM, limite=3):
        print(f"   #{c['sk_cotacao']} | {c['situacao']} | {c['status_cotacao']} | "
              f"{c['nome_cliente']}")

    print("\n11. Faturamento nota a nota 2026 (top 3):")
    for f in faturamento_detalhe(ANO_INI, ANO_FIM, limite=3):
        print(f"   NF {f['numero_nota']} | {f['data_faturamento']} | "
              f"{f['nome_cliente']} | {f['produto']} | R$ {f['vlr_faturado']}")

    print("\n12. Resumo de pedidos 2026 por produto (top 3):")
    for r in resumo_pedidos(ANO_INI, ANO_FIM, agrupar_por="produto", limite=3):
        print(f"   {r['grupo']} | {r['qtd_linhas']} linhas | R$ {r['total_pedido']}")

    print("\n13. Resumo de cotações 2026 por temperatura (top 5):")
    for r in resumo_cotacoes(ANO_INI, ANO_FIM, agrupar_por="temperatura", limite=5):
        print(f"   {r['grupo']} | {r['qtd_cotacoes']} cot. | R$ {r['total_cotado']}")

    print("\n14. Amostras faturadas 2026 (top 3, sem escopo de negócio):")
    for a in amostras_faturadas(ANO_INI, ANO_FIM, limite=3):
        print(f"   NF {a['numero_nota']} | {a['data_amostra']} | "
              f"negocio={a['negocio']} | {a['nome_cliente']} | {a['produto']}")

    print("\n15. Amostras pedidos 2026 (top 3, sem escopo de negócio):")
    for a in amostras_pedidos(ANO_INI, ANO_FIM, limite=3):
        print(f"   #{a['sk_pedido']} | {a['data_emissao']} | "
              f"negocio={a['negocio']} | {a['nome_cliente']} | {a['produto']}")

    print("\n16. Resumo de faturamento por segmento DE PRODUTO (top 5):")
    for r in resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="segmento", limite=5):
        print(f"   {r['grupo']} | {r['qtd_notas']} notas | R$ {r['total_faturado']}")

    print("\n17. Carteira por vendedor — ativos/inativos, janela 12m (top 5):")
    for r in carteira_resumo(meses=12, limite=5):
        print(f"   {str(r['nome_vendedor'])[:24]:<24} carteira={r['carteira']} "
              f"ativos={r['ativos']} inativos={r['inativos']} vol={r['volume']}")

    print("\n18. Clientes INATIVOS (12m) do maior vendedor (top 3):")
    topo = carteira_resumo(meses=12, limite=1)
    if topo:
        sk_v = topo[0]["sk_vendedor"]
        print(f"   vendedor sk={sk_v} ({topo[0]['nome_vendedor']}):")
        for c in carteira_clientes(sk_vendedor=sk_v, meses=12, status="inativo", limite=3):
            print(f"     {str(c['nome_cliente'])[:30]:<30} ult={c['ultima_compra']} "
                  f"dias={c['dias_sem_comprar']} status={c['status']}")

    print("\n19. Carteira SEMENTES por vendedor (segmento de produto, top 3):")
    for r in carteira_resumo(meses=12, segmento="SEMENTES", limite=3):
        print(f"   {str(r['nome_vendedor'])[:24]:<24} carteira={r['carteira']} "
              f"ativos={r['ativos']} vol_sementes={r['volume']}")

    print("\n20. resumo_faturamento SEMENTES (filtro segmento + quantidade/volume):")
    for r in resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="vendedor",
                                segmento="SEMENTES", limite=3):
        print(f"   {str(r['grupo'])[:22]:<22} vol={r['quantidade']} | R$ {r['total_faturado']}")

    print("\n21. Paginação em pedidos_periodo (offset): pág1 vs pág2 não repetem:")
    p1 = listar_pedidos(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3, offset=0)
    p2 = listar_pedidos(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3, offset=3)
    ids1 = [p["sk_pedido"] for p in p1]
    ids2 = [p["sk_pedido"] for p in p2]
    print(f"   pág1={ids1}  pág2={ids2}  sobreposição={set(ids1) & set(ids2)}")

    print("\n22. faturamento_detalhe filtrado por segmento SEMENTES (top 2):")
    for f in faturamento_detalhe(ANO_INI, ANO_FIM, segmento="SEMENTES", limite=2):
        print(f"   NF {f['numero_nota']} | {f['produto']} | qtd {f['quantidade']} | "
              f"R$ {f['vlr_faturado']}")

    # --- CRM de ações comerciais (vw_crm_acoes / _sdr / _vendedor) ----------
    print("\n23. CRM — ações por tipo, escopo 'todas' (top 5):")
    for r in crm_resumo_acoes(escopo="todas", agrupar_por="tipo_acao", limite=5):
        print(f"   {str(r['grupo'])[:14]:<14} total={r['total']} real={r['realizadas']} "
              f"pend={r['pendentes']} atras={r['atrasadas']} alvos={r['alvos_distintos']}")

    print("\n24. CRM — sdr + vendedor SE SOBREPÕEM (não somar; use 'todas'):")
    tot = {e: sum(r["total"] for r in crm_resumo_acoes(escopo=e, agrupar_por="ano", limite=20))
           for e in ("todas", "sdr", "vendedor")}
    print(f"   todas={tot['todas']}  sdr={tot['sdr']}  vendedor={tot['vendedor']}  "
          f"(sdr+vendedor={tot['sdr'] + tot['vendedor']} > todas)")
    assert tot["todas"] >= max(tot["sdr"], tot["vendedor"]), "escopo 'todas' deveria ser o maior"

    print("\n25. CRM — ações por vendedor, escopo 'vendedor' (top 5):")
    for r in crm_resumo_acoes(escopo="vendedor", agrupar_por="vendedor", limite=5):
        print(f"   {str(r['grupo'])[:26]:<26} total={r['total']} "
              f"alvos={r['alvos_distintos']} nota_media={r['nota_media']}")

    print("\n26. CRM — ações atrasadas, uma a uma (top 3):")
    for a in crm_acoes(apenas_atrasadas=True, limite=3):
        print(f"   #{a['acao_id']} | {a['data_acao']} | {a['tipo_acao']} | "
              f"{str(a['nom_cliente'])[:26]} | vend={str(a['nom_vendedor'])[:18]}")

    print("\n27. CRM — filtro por sk_vendedor (chave bate com dim_vendedores):")
    topo_crm = crm_resumo_acoes(escopo="vendedor", agrupar_por="vendedor", limite=1)
    if topo_crm:
        vends = buscar_vendedor_por_nome(str(topo_crm[0]["grupo"])[:18], limite=1)
        if vends:
            sk_v = vends[0]["sk_vendedor"]
            n = len(crm_acoes(sk_vendedor=sk_v, limite=5))
            print(f"   {vends[0]['nome_vendedor']} (sk={sk_v}) -> {n} ação(ões) na amostra")

    print("\n28. CRM — paginação (offset) não repete ações:")
    a1 = [a["acao_id"] for a in crm_acoes(limite=3, offset=0)]
    a2 = [a["acao_id"] for a in crm_acoes(limite=3, offset=3)]
    print(f"   pág1={a1}  pág2={a2}  sobreposição={set(a1) & set(a2)}")

    _secao_margem()

    print("\nSmoke test concluído com sucesso.")


def _faltando(linha: dict, chaves: set[str]) -> set[str]:
    """Chaves esperadas que não vieram na linha."""
    return chaves - set(linha)


def _ponderado_ok(valor: object) -> bool:
    """Percentual ponderado (fração): nulo ou numérico com |valor| <= 10.

    Não exige >= 0: há margem negativa (cotação abaixo do custo), e
    pct_atendimento pode passar de 1 (faturado acima do pedido).
    """
    return valor is None or abs(float(valor)) <= 10  # type: ignore[arg-type]


def _secao_margem() -> None:
    """29. Campos de margem/comissão/tributos (roteiro de 05/11/2026)."""
    print("\n29. Margem, comissão e tributos (gold de 05/11/2026):")

    novos_pedido = {
        "tipo_frete", "qtd_faturada", "pct_atendimento", "vlr_unitario",
        "vlr_liquido_unit", "vlr_unit_mc", "vlr_total_margem",
        "vlr_total_margem_liquida", "pct_margem_liquida",
        "vlr_total_margem_pendente", "vlr_total_margem_liquida_pendente",
        "vlr_total_cpv", "custo_frete_unit", "vlr_comissao_unit",
        "percentual_comissao", "custo_operacional", "percentual_icms",
    }
    novos_cotacao = {
        "condicao_pagamento", "vlr_liquido_unit", "vlr_unit_mc",
        "vlr_unit_mc_liquido", "pct_mc", "vlr_custo", "custo_operacional",
    }
    novos_fat = {
        "vlr_receita_liquida", "vlr_total_tributos", "vlr_icms", "vlr_icms_subst",
        "vlr_ipi", "vlr_pis", "vlr_cofins", "vlr_frete", "percentual_comissao",
    }

    detalhes = {
        "listar_pedidos": (listar_pedidos(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3), novos_pedido),
        "listar_cotacoes": (listar_cotacoes(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3), novos_cotacao),
        "cotacoes_abertas": (cotacoes_abertas(limite=3), novos_cotacao),
        "listar_faturamento": (listar_faturamento(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3), novos_fat),
    }
    for nome, (linhas, chaves) in detalhes.items():
        assert linhas, f"{nome} não devolveu linhas em 2026"
        falta = _faltando(linhas[0], chaves)
        assert not falta, f"{nome} sem as colunas {sorted(falta)}"
        assert "faixa_comissao" not in linhas[0], f"{nome} expõe faixa_comissao (vazia na origem)"
        print(f"   {nome:<20} ok ({len(chaves)} campos novos)")

    rp = resumo_pedidos(data_inicio=ANO_INI, data_fim=ANO_FIM, agrupar_por="vendedor", limite=5)
    rf = resumo_faturamento(data_inicio=ANO_INI, data_fim=ANO_FIM, agrupar_por="vendedor", limite=5)
    rc = resumo_cotacoes(data_inicio=ANO_INI, data_fim=ANO_FIM, agrupar_por="vendedor", limite=5)
    resumos = {
        "resumo_pedidos": (rp, {
            "total_margem", "total_margem_liquida", "total_cpv", "total_comissao",
            "total_margem_pendente", "total_margem_liquida_pendente",
            "pct_margem_liquida", "pct_atendimento",
        }, ("pct_margem_liquida", "pct_atendimento")),
        "resumo_faturamento": (rf, {
            "total_receita_liquida", "total_tributos", "total_icms", "total_icms_st",
            "total_ipi", "total_pis", "total_cofins", "total_frete",
        }, ()),
        "resumo_cotacoes": (rc, {"pct_mc"}, ("pct_mc",)),
    }
    for nome, (linhas, chaves, pcts) in resumos.items():
        assert linhas, f"{nome} não devolveu grupos em 2026"
        falta = _faltando(linhas[0], chaves)
        assert not falta, f"{nome} sem as colunas {sorted(falta)}"
        for r in linhas:
            for p in pcts:
                assert _ponderado_ok(r[p]), f"{nome}.{p} fora da faixa: {r[p]} ({r['grupo']})"
        print(f"   {nome:<20} ok")

    for r in rp[:3]:
        print(f"   {str(r['grupo'])[:24]:<24} margem={r['total_margem']} "
              f"margem_pend={r['total_margem_pendente']} "
              f"pct_ml={r['pct_margem_liquida']} atend={r['pct_atendimento']}")
    for r in rf[:3]:
        parcelas = sum(float(r[k] or 0) for k in
                       ("total_icms", "total_icms_st", "total_ipi", "total_pis", "total_cofins"))
        print(f"   {str(r['grupo'])[:24]:<24} rec_liq={r['total_receita_liquida']} "
              f"bruto={r['total_bruto']} tributos={r['total_tributos']} "
              f"soma_parcelas={parcelas:.2f}")

    # Prova de que a carga com a regra nova chegou: até 05/11/2026 todo pedido
    # atendido (pendente = 0) tinha margem 0, porque ela era sobre o saldo.
    with obter_cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS n FROM fato_pedidos "
            "WHERE vlr_total_pendente = 0 AND vlr_total_margem <> 0"
        )
        n = cur.fetchone()["n"]
        # Premissa do pct_atendimento (COALESCE 0): qtd_faturada nula
        # significa "nada faturado", nunca faturamento parcial desconhecido.
        cur.execute(
            "SELECT COUNT(*) AS n FROM fato_pedidos "
            "WHERE qtd_faturada IS NULL AND qtd_pendente <> qtd_pedido"
        )
        n_parcial = cur.fetchone()["n"]
    assert n > 0, "nenhum pedido atendido com margem: a gold ainda está na regra antiga"
    print(f"   regra nova na gold: {n} pedidos atendidos com margem <> 0")
    assert n_parcial == 0, (
        f"{n_parcial} linhas com qtd_faturada nula e faturamento parcial: "
        "rever o COALESCE(qtd_faturada, 0) do pct_atendimento"
    )
    print("   qtd_faturada nula = nada faturado (premissa do pct_atendimento) ok")


if __name__ == "__main__":
    main()
