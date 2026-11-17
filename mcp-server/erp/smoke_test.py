"""Smoke test do repositório ERP — valida conexão, consultas base e tools.

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m erp.smoke_test
"""

import logging
from datetime import date

from erp import (
    FILIAL_PROPACK,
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
    ordens_producao,
    pedidos_periodo,
    resumo_cotacoes,
    resumo_faturamento,
    resumo_pedidos,
    resumo_producao,
    testar_conexao,
)
from erp.repositorio import GRUPO_NEGOCIO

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
    _secao_vinculo()
    _secao_resultado()
    _secao_propack()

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


def _secao_vinculo() -> None:
    """30. Vínculo nota → pedido e margem do faturado (pedido de 06/11/2026)."""
    print("\n30. Vínculo nota → pedido e margem do faturado:")
    desde_sempre = date(2000, 1, 1)

    novos = {
        "sk_pedido_origem", "sk_produto", "vlr_total_cpv", "vlr_total_margem",
        "vlr_total_margem_liquida", "custo_operacional", "vlr_comissao_unit",
    }
    notas = listar_faturamento(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=50)
    assert notas, "listar_faturamento não devolveu notas em 2026"
    falta = _faltando(notas[0], novos)
    assert not falta, f"listar_faturamento sem as colunas {sorted(falta)}"
    assert "sk_produto" in listar_pedidos(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=1)[0]
    print(f"   listar_faturamento ok ({len(novos)} campos novos); listar_pedidos traz sk_produto")

    # Filtro sk_pedido: as notas e as linhas de UM pedido, nos dois lados.
    com_margem = [n for n in notas if n["vlr_total_margem"] is not None]
    assert com_margem, "nenhuma nota de 2026 com margem do pedido de origem"
    ped = int(com_margem[0]["sk_pedido_origem"])
    do_pedido = faturamento_detalhe(data_inicio=desde_sempre, data_fim=ANO_FIM, sk_pedido=ped)
    linhas_ped = pedidos_periodo(data_inicio=desde_sempre, data_fim=ANO_FIM, sk_pedido=ped)
    assert do_pedido and all(int(n["sk_pedido_origem"]) == ped for n in do_pedido)
    assert linhas_ped and all(int(p["sk_pedido"]) == ped for p in linhas_ped)
    mc_notas = sum(float(n["vlr_total_margem"] or 0) for n in do_pedido)
    print(f"   pedido {ped}: {len(do_pedido)} nota(s), {len(linhas_ped)} linha(s) de pedido, "
          f"margem das notas={mc_notas:.2f}")

    rf = resumo_faturamento(data_inicio=ANO_INI, data_fim=ANO_FIM, agrupar_por="vendedor", limite=5)
    chaves = {"total_cpv", "total_margem", "total_margem_liquida", "total_comissao",
              "pct_margem", "pct_margem_liquida", "faturado_sem_margem"}
    falta = _faltando(rf[0], chaves)
    assert not falta, f"resumo_faturamento sem as colunas {sorted(falta)}"
    for r in rf:
        for p in ("pct_margem", "pct_margem_liquida"):
            assert _ponderado_ok(r[p]), f"resumo_faturamento.{p} fora da faixa: {r[p]} ({r['grupo']})"
    for r in rf[:3]:
        print(f"   {str(r['grupo'])[:24]:<24} faturado={r['total_faturado']} "
              f"margem={r['total_margem']} pct_mc={r['pct_margem']} "
              f"pct_ml={r['pct_margem_liquida']} sem_margem={r['faturado_sem_margem']}")

    with obter_cursor() as cur:
        # Premissa do "item = pedido + produto": as parcelas de entrega de um
        # mesmo produto no pedido têm os mesmos unitários.
        cur.execute(
            "SELECT COUNT(*) AS n FROM (SELECT sk_pedido, sk_produto FROM fato_pedidos "
            "GROUP BY sk_pedido, sk_produto HAVING COUNT(DISTINCT vlr_unit_mc) > 1 "
            "OR COUNT(DISTINCT custo_produto_cpv) > 1 "
            "OR COUNT(DISTINCT custo_operacional) > 1) x"
        )
        n_diverge = cur.fetchone()["n"]
        # Fechamento: nos itens totalmente faturados, a margem somada pelas
        # notas tem de bater com a do pedido.
        cur.execute(
            """
            SELECT SUM(n.mc) AS mc_notas, SUM(p.mc) AS mc_pedidos, COUNT(*) AS itens
            FROM (SELECT sk_pedido_origem AS ped, sk_produto AS prod,
                         SUM(vlr_total_margem) AS mc
                  FROM fato_faturamento GROUP BY 1, 2) n
            JOIN (SELECT sk_pedido AS ped, sk_produto AS prod,
                         SUM(vlr_total_margem) AS mc, SUM(qtd_pedido) AS qp,
                         SUM(COALESCE(qtd_faturada, 0)) AS qf
                  FROM fato_pedidos WHERE data_emissao >= %s GROUP BY 1, 2) p
              USING (ped, prod)
            WHERE ABS(p.qf - p.qp) <= 0.001 * p.qp
            """,
            [ANO_INI],
        )
        fecha = cur.fetchone()
    assert n_diverge == 0, (
        f"{n_diverge} pares pedido+produto com unitários divergentes: "
        "pedido + produto deixou de identificar o item"
    )
    print("   parcelas do mesmo item com unitários iguais (premissa do vínculo) ok")
    mc_n, mc_p = float(fecha["mc_notas"] or 0), float(fecha["mc_pedidos"] or 0)
    assert mc_p and abs(mc_n / mc_p - 1) < 0.02, (
        f"margem das notas ({mc_n:.0f}) não fecha com a dos pedidos ({mc_p:.0f})"
    )
    print(f"   fechamento: {fecha['itens']} itens 100% faturados, notas={mc_n:.0f} "
          f"pedidos={mc_p:.0f} ({100 * (mc_n / mc_p - 1):+.2f}%)")


def _secao_resultado() -> None:
    """31. Resultado e motivo de encerramento das cotações (pedido de 11/11/2026)."""
    print("\n31. Resultado e motivo de encerramento das cotações:")
    resultados = {"GANHO TOTAL", "GANHO PARCIAL", "PERDA", "NÃO INFORMADO", None}
    ganhos = {"GANHO TOTAL", "GANHO PARCIAL"}

    novos = {"resultado_cotacao", "motivo_encerramento", "pendencia_resultado"}
    linhas = listar_cotacoes(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=3)
    assert linhas, "listar_cotacoes não devolveu linhas em 2026"
    falta = _faltando(linhas[0], novos)
    assert not falta, f"listar_cotacoes sem as colunas {sorted(falta)}"
    print(f"   listar_cotacoes ok ({len(novos)} campos novos)")

    # Filtros combinados: só perdas por preço.
    perdas = cotacoes_periodo(ANO_INI, ANO_FIM, resultado="PERDA", motivo="PREÇO", limite=20)
    assert perdas, "nenhuma perda por PREÇO em 2026"
    assert all(c["resultado_cotacao"] == "PERDA" and c["motivo_encerramento"] == "PREÇO"
               for c in perdas), "filtro resultado/motivo devolveu linha fora do recorte"
    print(f"   cotacoes_periodo(resultado=PERDA, motivo=PREÇO) ok ({len(perdas)} linhas)")

    por_res = resumo_cotacoes(ANO_INI, ANO_FIM, agrupar_por="resultado", limite=20)
    por_mot = resumo_cotacoes(ANO_INI, ANO_FIM, agrupar_por="motivo", limite=20)
    grupos = {r["grupo"] for r in por_res}
    assert grupos <= resultados, f"resultado com valor inesperado: {grupos - resultados}"
    for r in por_res + por_mot:
        assert 0 < r["qtd_cotacoes_distintas"] <= r["qtd_cotacoes"], (
            f"distintas fora de (0, itens]: {r['grupo']} {r}"
        )
    dist = {r["grupo"]: int(r["qtd_cotacoes_distintas"]) for r in por_res}
    for g in sorted(dist, key=str):
        print(f"   {str(g):<14} cotações={dist[g]}")

    # Conferência do roteiro: os motivos (não nulos) somam as perdas, e o
    # grupo nulo do motivo = ganhos + abertas + não informadas.
    mot_nao_nulo = sum(int(r["qtd_cotacoes_distintas"]) for r in por_mot if r["grupo"] is not None)
    mot_nulo = sum(int(r["qtd_cotacoes_distintas"]) for r in por_mot if r["grupo"] is None)
    assert mot_nao_nulo == dist.get("PERDA", 0), (
        f"soma dos motivos ({mot_nao_nulo}) != perdas ({dist.get('PERDA', 0)})"
    )
    assert mot_nulo == sum(v for g, v in dist.items() if g != "PERDA"), (
        f"motivo nulo ({mot_nulo}) != ganhos + abertas + não informadas"
    )
    print(f"   motivos somam as perdas ({mot_nao_nulo}); motivo nulo = demais ({mot_nulo}) ok")

    g = sum(v for k, v in dist.items() if k in ganhos)
    t = g + dist.get("PERDA", 0)
    print(f"   conversão 2026 (escopo do agente): {g}/{t} = {g / t:.1%}" if t else
          "   conversão 2026: sem cotações com resultado")

    # Premissa de contar cotações distintas por resultado/motivo: os dois são
    # da cotação, iguais em todos os itens (grão cotação × produto).
    with obter_cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS n FROM (SELECT sk_cotacao FROM fato_cotacoes "
            "GROUP BY sk_cotacao "
            "HAVING COUNT(DISTINCT COALESCE(resultado_cotacao, '~')) > 1 "
            "OR COUNT(DISTINCT COALESCE(motivo_encerramento, '~')) > 1) x"
        )
        n_diverge = cur.fetchone()["n"]
    assert n_diverge == 0, (
        f"{n_diverge} cotações com resultado/motivo diferente entre itens: "
        "contagem por cotação distinta deixa de valer"
    )
    print("   resultado/motivo iguais em todos os itens da cotação (premissa) ok")


def _escalar(sql: str, params: tuple = ()) -> object:
    """Primeiro valor da primeira linha de uma consulta direta (conferência)."""
    with obter_cursor() as cur:
        cur.execute(sql, params)
        return next(iter(cur.fetchone().values()))


def _secao_propack() -> None:
    """32. Escopo por filial (PROPACK 63_1) e ordens de produção (17/11/2026)."""
    print("\n32. PROPACK (filial 63_1) e ordens de produção:")
    f = FILIAL_PROPACK

    # Escopo por filial: todas as linhas de produto, não só o GRUPO_NEGOCIO.
    por_negocio = resumo_pedidos(ANO_INI, ANO_FIM, agrupar_por="negocio", filial=f)
    negocios = {r["grupo"] for r in por_negocio}
    assert negocios - {"BAG"}, f"escopo da filial ainda filtra BAG: {negocios}"
    tot_tool = sum(float(r["total_pedido"] or 0) for r in por_negocio)
    tot_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_total_pedido), 0) FROM fato_pedidos "
        "WHERE sk_filial = %s AND data_emissao BETWEEN %s AND %s", (f, ANO_INI, ANO_FIM)))
    assert abs(tot_tool - tot_sql) < 1, f"pedidos PROPACK: tool={tot_tool} sql={tot_sql}"
    print(f"   pedidos 2026 por negócio {sorted(negocios, key=str)}: "
          f"R$ {tot_tool:,.0f} = SQL direto ok")

    # Regressão do refactor: sem `filial`, o escopo continua o GRUPO_NEGOCIO.
    if GRUPO_NEGOCIO:
        bag_tool = sum(float(r["total_pedido"] or 0)
                       for r in resumo_pedidos(ANO_INI, ANO_FIM, agrupar_por="mes"))
        bag_sql = float(_escalar(
            "SELECT COALESCE(SUM(f.vlr_total_pedido), 0) FROM fato_pedidos f "
            "JOIN dim_produtos p ON p.sk_produto = f.sk_produto "
            "WHERE p.grupo_negocio = %s AND f.data_emissao BETWEEN %s AND %s",
            (GRUPO_NEGOCIO, ANO_INI, ANO_FIM)))
        assert abs(bag_tool - bag_sql) < 1, f"escopo {GRUPO_NEGOCIO} mudou: {bag_tool} x {bag_sql}"
        print(f"   sem filial o escopo segue {GRUPO_NEGOCIO}: R$ {bag_tool:,.0f} = SQL direto ok")
        # A regra "margem só com CPV" é só do escopo de filial: sem filial a
        # margem continua a coluna crua — inclusive nas linhas BAG antigas sem
        # CPV (base inteira, não só 2026).
        desde = date(2020, 1, 1)
        mg_tool = sum(float(r["total_margem"] or 0)
                      for r in resumo_pedidos(desde, ANO_FIM, agrupar_por="mes", limite=500))
        mg_sql = float(_escalar(
            "SELECT COALESCE(SUM(f.vlr_total_margem), 0) FROM fato_pedidos f "
            "JOIN dim_produtos p ON p.sk_produto = f.sk_produto "
            "WHERE p.grupo_negocio = %s AND f.data_emissao BETWEEN %s AND %s",
            (GRUPO_NEGOCIO, desde, ANO_FIM)))
        assert abs(mg_tool - mg_sql) < 1, f"margem {GRUPO_NEGOCIO} mudou: {mg_tool} x {mg_sql}"
        print(f"   margem {GRUPO_NEGOCIO} desde 2020 inalterada (coluna crua): R$ {mg_tool:,.0f} ok")

    # No escopo de filial, margem só onde há CPV: sem custo, o ERP grava
    # margem = preço líquido, e isso não pode virar rentabilidade.
    for r in por_negocio:
        if r["total_cpv"] is None:
            assert r["total_margem"] is None and r["pct_margem_liquida"] is None, (
                f"grupo {r['grupo']} sem CPV com margem {r['total_margem']}"
            )
    print("   margem PROPACK só nos grupos com CPV: "
          f"{[(r['grupo'], r['total_margem']) for r in por_negocio]}")

    fat = resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="negocio", filial=f)
    assert fat, "faturamento PROPACK 2026 vazio"
    det = faturamento_detalhe(ANO_INI, ANO_FIM, filial=f, limite=3)
    assert det, "faturamento_detalhe PROPACK 2026 vazio"
    print(f"   faturamento 2026: {len(fat)} grupos de negócio, detalhe ok")

    # Premissa das docstrings propack_*: o ETL tira os clientes do grupo do
    # faturamento, mas não dos pedidos. Se mudar, as docstrings ficam erradas.
    grupo = (6, 377, 1280, 8, 7, 2886)
    marcadores = ", ".join(["%s"] * len(grupo))
    n_fat_grupo = _escalar(
        f"SELECT COUNT(*) FROM fato_faturamento WHERE sk_filial = %s "
        f"AND sk_cliente IN ({marcadores})", (f, *grupo))
    assert n_fat_grupo == 0, (
        f"{n_fat_grupo} notas da PROPACK para empresas do grupo: o ETL mudou — "
        "revise os avisos de propack_*_faturamento*"
    )
    n_ped_grupo = _escalar(
        f"SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s "
        f"AND sk_cliente IN ({marcadores})", (f, *grupo))
    print(f"   faturamento sem clientes do grupo (premissa) ok; "
          f"pedidos com clientes do grupo: {n_ped_grupo}")

    # Ordens de produção.
    ativas = ordens_producao(f, situacao="ativas", limite=500)
    assert all(o["status_op"] in ("A", "P") for o in ativas), "situacao='ativas' trouxe C/F"
    p1 = [o["num_op"] for o in ordens_producao(f, limite=3, offset=0)]
    p2 = [o["num_op"] for o in ordens_producao(f, limite=3, offset=3)]
    assert p1 and not set(p1) & set(p2), f"paginação de OPs repete: {p1} x {p2}"
    print(f"   OPs ativas: {len(ativas)}; paginação ok ({p1} | {p2})")

    ini_op = date(2025, 1, 1)
    por_status = resumo_producao(f, ini_op, ANO_FIM, agrupar_por="status")
    n_tool = sum(int(r["qtd_ops"]) for r in por_status)
    n_sql = int(_escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao "
        "WHERE sk_filial = %s AND dat_producao BETWEEN %s AND %s", (f, ini_op, ANO_FIM)))
    assert n_tool == n_sql, f"resumo_producao: tool={n_tool} sql={n_sql}"
    print(f"   resumo_producao por status: {n_tool} OPs = SQL direto ok "
          f"{[(r['grupo'], r['qtd_ops']) for r in por_status]}")

    # Premissa do filtro sk_produto nas OPs: cod_material == dim_produtos.sk_produto.
    sem_produto = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao o "
        "LEFT JOIN dim_produtos p ON p.sk_produto = o.cod_material "
        "WHERE o.sk_filial = %s AND p.sk_produto IS NULL", (f,))
    assert sem_produto == 0, f"{sem_produto} OPs com cod_material fora da dim_produtos"
    print("   cod_material casa com dim_produtos.sk_produto (premissa) ok")


if __name__ == "__main__":
    main()
