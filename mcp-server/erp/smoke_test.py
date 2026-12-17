"""Smoke test do repositório ERP — valida conexão, consultas base e tools.

Execute a partir da pasta mcp-server:
    & C:\\ambi\\mcp-server\\.venv\\Scripts\\python.exe -m erp.smoke_test
"""

import logging
from datetime import date, timedelta

from erp import (
    FILIAL_PROPACK,
    FILIAL_PROSPER,
    FILIAL_RC_GENETICA,
    SITUACOES_RC,
    PACOTE_PESSOAL,
    amostras_faturadas,
    amostras_pedidos,
    buscar_cliente_por_nome,
    buscar_produto_por_nome,
    buscar_vendedor_por_nome,
    carteira_clientes,
    carteira_resumo,
    compras_entradas,
    compras_prazo_pagamento,
    compras_resumo,
    compras_resumo_niveis,
    cotacoes_abertas,
    cotacoes_periodo,
    crm_acoes,
    crm_funil_cards,
    crm_funil_movimentos,
    crm_funil_resumo,
    crm_painel,
    crm_planos_acao,
    crm_resumo_acoes,
    despesas_lancamentos,
    despesas_resumo,
    despesas_resumo_niveis,
    faturamento_detalhe,
    fitec_fichas,
    fitec_formulacao,
    fitec_revisoes,
    listar_cotacoes,
    listar_faturamento,
    listar_pedidos,
    obter_cursor,
    ordens_compra,
    ordens_producao,
    pedidos_periodo,
    producao_familia,
    producao_ordens,
    producao_resumo,
    quadro_pessoal,
    rc_pedidos,
    rc_resumo_pedidos,
    resumo_cotacoes,
    resumo_faturamento,
    resumo_pedidos,
    resumo_producao,
    testar_conexao,
    totais_entradas,
    totais_fichas,
    totais_formulacao,
    totais_lancamentos,
    totais_ordens_compra,
)
from erp.crm import TIPOS_COBRANCA
from erp.pessoal import MIN_FUNCIONARIOS_MASSA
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
    _secao_faturamento_interno()
    _secao_compras()
    _secao_despesas()
    _secao_fitec()
    _secao_producao_bag()
    _secao_quadro_pessoal()
    _secao_niveis_e_totais()
    _secao_crm_bag()
    _secao_rc_genetica()
    _secao_prosper()
    _secao_fim_do_dia()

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


def _colunas(tabela: str) -> list[str]:
    """Colunas de uma tabela da gold, na ordem do schema."""
    with obter_cursor() as cur:
        cur.execute(
            "SELECT column_name AS c FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = %s "
            "ORDER BY ordinal_position", (tabela,))
        return [r["c"] for r in cur.fetchall()]


def _soma(linhas: list[dict], campo: str) -> float:
    """Soma um campo numérico das linhas de uma tool (nulo = 0)."""
    return sum(float(r[campo] or 0) for r in linhas)


def _secao_faturamento_interno() -> None:
    """33. Faturamento interno (vendas ao grupo; ETL de7050f, 04/12/2026)."""
    print("\n33. Faturamento interno (clientes='terceiros'|'grupo'|'todos'):")
    f = FILIAL_PROPACK

    # Premissa do UNION ALL com *: mesmas colunas, na mesma ordem.
    col_fat, col_int = _colunas("fato_faturamento"), _colunas("fato_faturamento_interno")
    assert col_fat == col_int, (
        "fato_faturamento e fato_faturamento_interno divergiram — o UNION de "
        f"clientes='todos' quebra. Só no fat: {set(col_fat) - set(col_int)}; "
        f"só no interno: {set(col_int) - set(col_fat)}"
    )
    print(f"   mesmas {len(col_fat)} colunas, mesma ordem (premissa do UNION) ok")

    # Premissa de somar sem duplicar: nenhum cliente nas duas fatos.
    comuns = _escalar(
        "SELECT COUNT(DISTINCT t.sk_cliente) FROM fato_faturamento t "
        "WHERE t.sk_cliente IN (SELECT DISTINCT sk_cliente FROM fato_faturamento_interno)")
    assert comuns == 0, f"{comuns} cliente(s) nas duas fatos: 'todos' duplicaria notas"
    print("   clientes de terceiros e do grupo disjuntos (premissa) ok")

    # todos = terceiros + grupo, e 'grupo' = SQL direto.
    ter = resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="negocio", filial=f)
    gru = resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="negocio", filial=f, clientes="grupo")
    tod = resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="tipo_cliente", filial=f,
                             clientes="todos")
    v_ter, v_gru = _soma(ter, "total_faturado"), _soma(gru, "total_faturado")
    v_tod = _soma(tod, "total_faturado")
    assert abs(v_tod - (v_ter + v_gru)) < 1, f"todos={v_tod} != terceiros+grupo={v_ter + v_gru}"
    v_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_faturado), 0) FROM fato_faturamento_interno "
        "WHERE sk_filial = %s AND data_faturamento BETWEEN %s AND %s", (f, ANO_INI, ANO_FIM)))
    assert abs(v_gru - v_sql) < 1, f"interno PROPACK: tool={v_gru} sql={v_sql}"
    assert {r["grupo"] for r in tod} <= {"terceiros", "grupo"}, f"tipo_cliente: {tod}"
    print(f"   PROPACK 2026: terceiros R$ {v_ter:,.0f} + grupo R$ {v_gru:,.0f} "
          f"= todos R$ {v_tod:,.0f} ok")

    # Margem do interno só com CPV, em qualquer escopo (sem CPV o ERP grava
    # margem = preço, ~80%).
    for escopo in (None, f):
        for r in resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="negocio",
                                    filial=escopo, clientes="grupo"):
            if r["total_cpv"] is None:
                assert r["total_margem"] is None, (
                    f"interno sem CPV com margem (filial={escopo}): {r['grupo']} "
                    f"{r['total_margem']}")
    for n in faturamento_detalhe(ANO_INI, ANO_FIM, filial=f, clientes="grupo", limite=200):
        assert n["tipo_cliente"] == "grupo", n
        if n["vlr_total_cpv"] is None:
            assert n["vlr_total_margem"] is None, f"nota interna sem CPV com margem: {n}"
    print("   margem do interno só com CPV (resumo nos 2 escopos e detalhe) ok")

    # Com 'todos' sem filial, a margem dos terceiros continua a coluna crua.
    if GRUPO_NEGOCIO:
        mg_ter = _soma(resumo_faturamento(ANO_INI, ANO_FIM, agrupar_por="mes"), "total_margem")
        mg_tod = sum(float(r["total_margem"] or 0) for r in resumo_faturamento(
            ANO_INI, ANO_FIM, agrupar_por="tipo_cliente", clientes="todos")
            if r["grupo"] == "terceiros")
        assert abs(mg_ter - mg_tod) < 1, f"margem de terceiros mudou no 'todos': {mg_ter} x {mg_tod}"
        print(f"   margem {GRUPO_NEGOCIO} de terceiros igual em 'todos': R$ {mg_ter:,.0f} ok")


def _secao_compras() -> None:
    """34. Compras: entradas, OCs pendentes e prazo (ETL de7050f, 04/12/2026)."""
    print("\n34. Compras (entradas, OCs pendentes, prazo de pagamento):")

    por_origem = compras_resumo(ANO_INI, ANO_FIM, agrupar_por="origem")
    v_tool = _soma(por_origem, "total_entrada")
    v_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_total_entrada), 0) FROM fato_compras_entrada "
        "WHERE dat_entrada >= %s AND dat_entrada < %s",
        (ANO_INI, ANO_FIM + timedelta(days=1))))
    assert abs(v_tool - v_sql) < 1, f"compras 2026: tool={v_tool} sql={v_sql}"
    print(f"   entradas 2026 por origem {[(r['grupo'], r['total_entrada']) for r in por_origem]}"
          f" = SQL direto ok")

    # dat_entrada tem HORA: o último dia do período tem que entrar inteiro.
    ultimo = _escalar("SELECT DATE(MAX(dat_entrada)) FROM fato_compras_entrada")
    n_sql = int(_escalar(
        "SELECT COUNT(*) FROM fato_compras_entrada WHERE DATE(dat_entrada) = %s", (ultimo,)))
    n_tool = len(compras_entradas(ultimo, ultimo, limite=500))
    assert n_sql > 0 and n_tool == min(n_sql, 500), (
        f"entradas de {ultimo}: tool={n_tool} sql={n_sql} (fim do período com hora?)")
    print(f"   último dia ({ultimo}) entra inteiro: {n_tool} itens ok")

    tot = totais_ordens_compra()
    n_oc = int(_escalar("SELECT COUNT(*) FROM fato_ordens_compra"))
    assert int(tot["linhas"]) == n_oc, f"totais OCs: {tot['linhas']} x {n_oc}"
    atrasadas = ordens_compra(apenas_atrasadas=True, limite=500)
    assert all(int(o["dias_atraso"]) > 0 for o in atrasadas), "atrasada com dias_atraso 0"
    assert len(atrasadas) == min(int(tot["linhas_atrasadas"]), 500), (
        f"atrasadas: lista={len(atrasadas)} totais={tot['linhas_atrasadas']}")
    print(f"   OCs pendentes: {tot['linhas']} linhas, {tot['ocs']} OCs, "
          f"{tot['linhas_atrasadas']} atrasadas, saldo líq. R$ {float(tot['saldo_liquido']):,.0f} ok")

    prazo = compras_prazo_pagamento(ANO_INI, ANO_FIM, agrupar_por="filial")
    p_tool = sum(int(r["parcelas"]) for r in prazo)
    p_sql = int(_escalar(
        "SELECT COUNT(*) FROM fato_compras_prazo_pagamento "
        "WHERE dat_entrada >= %s AND dat_entrada < %s", (ANO_INI, ANO_FIM + timedelta(days=1))))
    assert p_tool == p_sql, f"prazo: tool={p_tool} sql={p_sql}"
    print(f"   prazo por filial: {p_tool} parcelas = SQL direto ok "
          f"{[(r['grupo'], r['prazo_medio_dias']) for r in prazo]}")

    try:
        compras_resumo(ANO_INI, ANO_FIM, filial="63-1")
        raise AssertionError("filial '63-1' deveria ser recusada")
    except ValueError:
        print("   filial em formato inválido recusada ok")


# Contas de folha: têm de estar TODAS no pacote PESSOAL — a máscara do
# favorecido (nomes de pessoas físicas) é por pacote.
_CONTAS_FOLHA = (
    "SALARIO%", "%ORDENADO%", "%PRO LABORE%", "FERIAS%", "13%SALARIO%",
    "%RESCISAO%", "FGTS%", "PREVIDENCIA SOCIAL%", "HORA EXTRA%",
)


def _secao_despesas() -> None:
    """35. Despesas da indústria, COM a folha desde 11/12/2026 (ETL de7050f)."""
    print("\n35. Despesas da indústria (custo fixo, com a folha mascarada):")

    # Premissa de somar a meta: uma linha de meta por conta × mês × seção.
    repetidas = _escalar(
        "SELECT COUNT(*) FROM (SELECT 1 FROM fato_despesas_industria WHERE vlr_meta <> 0 "
        "GROUP BY sk_filial, nro_seq_cta, dat_referencia, cod_depto, cod_secao "
        "HAVING COUNT(*) > 1) x")
    assert repetidas == 0, f"{repetidas} grupos com meta repetida: SUM(meta) inflaria"
    print("   meta sem repetição por conta × mês × seção (premissa) ok")

    # A máscara do favorecido é por pacote: conta de folha fora do pacote 1
    # mostraria o nome de quem recebeu.
    likes = " OR ".join(["des_conta LIKE %s"] * len(_CONTAS_FOLHA))
    fora = _escalar(
        f"SELECT COUNT(*) FROM fato_despesas_industria "
        f"WHERE cod_pacote <> %s AND ({likes})", (PACOTE_PESSOAL, *_CONTAS_FOLHA))
    assert fora == 0, (
        f"{fora} lançamentos de folha FORA do pacote {PACOTE_PESSOAL}: a máscara do "
        "favorecido não os cobre — revise erp/despesas.py")

    # A folha entra por padrão e sai com excluir_pessoal.
    pacotes = {r["grupo"] for r in despesas_resumo(ANO_INI, ANO_FIM, agrupar_por="pacote",
                                                   limite=500)}
    assert "PESSOAL" in pacotes, f"pacote PESSOAL deveria estar no resumo: {pacotes}"
    sem = {r["grupo"] for r in despesas_resumo(ANO_INI, ANO_FIM, agrupar_por="pacote",
                                               limite=500, excluir_pessoal=True)}
    assert "PESSOAL" not in sem, f"excluir_pessoal não tirou a folha: {sem}"

    # Favorecido e nota mascarados na folha: lançamentos, agrupamento e filtro.
    folha = despesas_lancamentos(ANO_INI, ANO_FIM, pacote="PESSOAL", ordenar_por="valor",
                                 limite=500)
    assert folha and all(r["pacote"] == "PESSOAL" for r in folha), "pacote PESSOAL"
    vazou = [r for r in folha if r["fornecedor"] or r["cod_fornecedor"] or r["nro_nota"]]
    assert not vazou, f"{len(vazou)} lançamentos da folha com favorecido/nota expostos"
    grupos_forn = despesas_resumo(ANO_INI, ANO_FIM, agrupar_por="fornecedor",
                                  pacote="PESSOAL", limite=500)
    assert [r["grupo"] for r in grupos_forn] == [None], (
        f"agrupamento por fornecedor expôs favorecidos da folha: {len(grupos_forn)} grupos")
    nome = _escalar(
        "SELECT MIN(nom_pessoa) FROM fato_despesas_industria WHERE cod_pacote = %s "
        "AND COALESCE(nom_pessoa, '') <> '' AND vlr_realizado <> 0 "
        "AND dat_referencia BETWEEN %s AND %s", (PACOTE_PESSOAL, ANO_INI, ANO_FIM))
    if nome:
        achou = despesas_lancamentos(ANO_INI, ANO_FIM, fornecedor=str(nome), limite=500)
        assert not [r for r in achou if r["pacote"] == "PESSOAL"], (
            "filtro fornecedor alcançou a folha (revelaria o valor pago à pessoa)")
    print(f"   folha no resumo, fora com excluir_pessoal; favorecido/nota nulos em "
          f"{len(folha)} lançamentos; agrupamento e filtro por fornecedor não a alcançam ok")

    por_ano = despesas_resumo(ANO_INI, ANO_FIM, agrupar_por="ano")
    r_tool, m_tool = _soma(por_ano, "realizado"), _soma(por_ano, "meta")
    r_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_realizado), 0) FROM fato_despesas_industria "
        "WHERE dat_referencia BETWEEN %s AND %s", (ANO_INI, ANO_FIM)))
    assert abs(r_tool - r_sql) < 1, f"despesas 2026: tool={r_tool} sql={r_sql}"
    for r in por_ano:
        assert abs(float(r["variacao"]) - (float(r["realizado"]) - float(r["meta"]))) < 0.05, r
    sem_ano = despesas_resumo(ANO_INI, ANO_FIM, agrupar_por="ano", excluir_pessoal=True)
    r_sem = _soma(sem_ano, "realizado")
    r_sem_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_realizado), 0) FROM fato_despesas_industria "
        "WHERE cod_pacote <> %s AND dat_referencia BETWEEN %s AND %s",
        (PACOTE_PESSOAL, ANO_INI, ANO_FIM)))
    assert abs(r_sem - r_sem_sql) < 1, f"sem folha 2026: tool={r_sem} sql={r_sem_sql}"
    print(f"   2026 com folha: realizado R$ {r_tool:,.0f} x meta R$ {m_tool:,.0f}; sem "
          f"folha R$ {r_sem:,.0f} — ambos = SQL direto; variacao = realizado − meta ok")

    # Período mensal: início no meio do mês não perde o próprio mês.
    meio = despesas_resumo(date(2026, 10, 15), date(2026, 10, 31), agrupar_por="mes")
    assert [r["grupo"] for r in meio] == ["2026-10"], f"período mensal: {meio}"
    print("   início no meio do mês mantém o mês ok")


def _secao_fitec() -> None:
    """36. Fichas técnicas dos bags (planilhas FITEC, 04/12/2026) — sem custo."""
    from erp.fitec import _num_fitec

    print("\n36. FITEC — fichas técnicas, formulação e revisões:")

    # Premissas da chave da ficha e do elo com o ERP.
    with obter_cursor() as cur:
        cur.execute("SELECT num_fitec FROM fitec")
        numeros = [r["num_fitec"] for r in cur.fetchall()]
    fora = [n for n in numeros if _num_fitec(n) != n]
    assert not fora, f"num_fitec fora do padrão CFN-NNN (a normalização erraria): {fora[:10]}"
    nao_num = _escalar(
        "SELECT COUNT(*) FROM fitec WHERE TRIM(cod_sistema) NOT REGEXP '^[0-9]+$'")
    assert nao_num == 0, f"{nao_num} fichas com cod_sistema não numérico (CAST viraria 0)"
    repetidos = _escalar(
        "SELECT COUNT(*) FROM (SELECT TRIM(cod_sistema) c FROM fitec "
        "GROUP BY c HAVING COUNT(*) > 1) x")
    assert repetidos == 0, f"{repetidos} cod_sistema em mais de uma ficha"
    print(f"   {len(numeros)} fichas no padrão CFN-NNN; cod_sistema numérico e único ok")

    # Totais = SQL direto.
    tot = totais_fichas()
    assert tot["fichas"] == len(numeros), f"totais_fichas={tot} x {len(numeros)}"
    com_erp = _escalar(
        "SELECT COUNT(*) FROM fitec f JOIN dim_produtos p "
        "ON CAST(p.sk_produto AS CHAR) = TRIM(f.cod_sistema)")
    assert tot["fichas_com_produto_erp"] == com_erp, f"{tot} x SQL {com_erp}"
    print(f"   totais: {tot['fichas']} fichas, {com_erp} com produto no ERP "
          f"({com_erp / tot['fichas']:.0%}), última carga {tot['ultima_atualizacao']}")

    # Ordem natural e paginação.
    todas = fitec_fichas(limite=500)
    nums = [int(f["num_fitec"][4:]) for f in todas]
    assert nums == sorted(nums), "fitec_fichas fora da ordem numérica"
    pag2 = fitec_fichas(limite=500, offset=500)
    assert not {f["num_fitec"] for f in todas} & {f["num_fitec"] for f in pag2}, "offset repete"
    print("   ordem numérica e paginação sem repetição ok")

    # Busca pelo número só com dígitos e ida e volta pelo sk_produto.
    alvo = next(f for f in todas if f["produto_erp"] and f["componentes"] > 3)
    por_num = fitec_fichas(num_fitec=str(int(alvo["num_fitec"][4:])))
    assert [f["num_fitec"] for f in por_num] == [alvo["num_fitec"]], por_num
    por_sk = fitec_fichas(sk_produto=int(alvo["sk_produto"]))
    assert [f["num_fitec"] for f in por_sk] == [alvo["num_fitec"]], por_sk
    print(f"   {alvo['num_fitec']} por número e por sk_produto={alvo['sk_produto']} "
          f"-> {alvo['produto_erp']!r} ok")

    # Formulação da ficha: lista = totais = SQL; peso fecha com o cabeçalho.
    comps = fitec_formulacao(num_fitec=alvo["num_fitec"])
    tform = totais_formulacao(num_fitec=alvo["num_fitec"])
    n_sql = _escalar(
        "SELECT COUNT(*) FROM fitec_formulacao WHERE num_fitec = %s", (alvo["num_fitec"],))
    assert len(comps) == tform["componentes"] == n_sql == alvo["componentes"], (
        f"formulação: lista={len(comps)} totais={tform} sql={n_sql}")
    assert [c["ordem"] for c in comps] == sorted(c["ordem"] for c in comps), "ordem"
    sem_emb = fitec_formulacao(num_fitec=alvo["num_fitec"], incluir_embalagem=False)
    assert all(not c["is_embalagem"] for c in sem_emb)
    peso = sum(float(c["peso_kg"] or 0) for c in sem_emb)
    print(f"   formulação: {len(comps)} componentes; peso sem embalagem {peso:.3f} kg "
          f"x cabeçalho {float(alvo['peso_bag_vazio_kg']):.3f} kg")

    # Busca inversa por matéria-prima = SQL direto.
    mp = max(comps, key=lambda c: float(c["peso_kg"] or 0))["cod_mp"]
    inv = totais_formulacao(cod_mp=mp)
    fichas_sql = _escalar(
        "SELECT COUNT(DISTINCT num_fitec) FROM fitec_formulacao WHERE cod_mp = %s", (mp,))
    assert inv["fichas"] == fichas_sql and inv["materias_primas"] == 1, f"{inv} x {fichas_sql}"
    print(f"   busca inversa: MP {mp} em {fichas_sql} fichas = SQL ok")

    try:
        fitec_formulacao()
    except ValueError:
        print("   formulação sem filtro recusada ok")
    else:
        raise AssertionError("fitec_formulacao sem filtro devolveu a base inteira")

    # Revisões: ordem por seq e período sem as datas vazias.
    com_rev = next((f for f in todas if f["revisoes_registradas"] > 1), None)
    if com_rev:
        revs = fitec_revisoes(num_fitec=com_rev["num_fitec"])
        seqs = [r["seq"] for r in revs]
        assert seqs == sorted(seqs, reverse=True), f"revisões fora de ordem: {seqs}"
        assert len(revs) == com_rev["revisoes_registradas"]
    no_periodo = fitec_revisoes(data_inicio=ANO_INI, data_fim=ANO_FIM, limite=500)
    assert all(r["data"] is not None for r in no_periodo), "período trouxe revisão sem data"
    print(f"   revisões: ordem por seq ok; {len(no_periodo)} com data em 2026 "
          "(as sem data ficam fora do período)")

    # Custo fora de propósito: nenhuma coluna de custo/margem sai.
    chaves = set(alvo) | set(comps[0]) | (set(no_periodo[0]) if no_periodo else set())
    vazou = {c for c in chaves if "custo" in c or "margem" in c or "vlr" in c}
    assert not vazou, f"coluna de custo exposta nas tools FITEC: {vazou}"
    print("   nenhuma coluna de custo/margem exposta ok")


def _secao_producao_bag() -> None:
    """37. OPs das fábricas de bag: origem + derivadas, sem a PROPACK (04/12/2026)."""
    print("\n37. Ordens de produção das fábricas de bag (origem + derivadas):")
    ini, fim = date(2025, 1, 1), date.today()

    # Premissas da hierarquia e do período.
    viol = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao WHERE "
        "(tipo_op = 'ORIGEM' AND op_origem IS NOT NULL) OR "
        "(tipo_op = 'FILHA' AND op_origem IS NULL) OR tipo_op NOT IN ('ORIGEM', 'FILHA')")
    assert viol == 0, f"{viol} OPs violam origem=sem pai / derivada=com pai"
    com_hora = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao WHERE TIME(dat_producao) <> '00:00:00'")
    assert com_hora == 0, f"dat_producao passou a ter hora ({com_hora}): revise o período"
    with obter_cursor() as cur:
        cur.execute(
            "WITH RECURSIVE arv AS ("
            " SELECT num_op, 0 AS nivel, CAST(num_op AS CHAR(1000)) AS caminho"
            "   FROM fato_ordens_producao WHERE tipo_op = 'ORIGEM'"
            " UNION ALL"
            " SELECT f.num_op, a.nivel + 1, CONCAT(a.caminho, ',', f.num_op)"
            "   FROM fato_ordens_producao f JOIN arv a ON f.op_origem = a.num_op"
            "  WHERE FIND_IN_SET(f.num_op, a.caminho) = 0 AND a.nivel < 10)"
            " SELECT MAX(nivel) AS prof FROM arv")
        prof = cur.fetchone()["prof"]
    assert prof <= 5, f"árvore de OPs com {prof} níveis — revise _MAX_NIVEL e as docstrings"
    print(f"   origem sem pai / derivada com pai, sem hora, profundidade {prof} ok")

    # Escopo: tudo menos a 63_1, e o total bate com o SQL direto.
    por_filial = producao_resumo(ini, fim, agrupar_por="filial", tipo=None)
    assert not any(str(r["grupo"]).startswith("63_1") for r in por_filial), "PROPACK no escopo"
    n_sql = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao WHERE sk_filial <> %s "
        "AND dat_producao BETWEEN %s AND %s", (FILIAL_PROPACK, ini, fim))
    n_tool = sum(int(r["qtd_ops"]) for r in por_filial)
    assert n_tool == n_sql, f"OPs: tool={n_tool} sql={n_sql}"
    por_tipo = {r["grupo"]: int(r["qtd_ops"])
                for r in producao_resumo(ini, fim, agrupar_por="tipo", tipo=None)}
    origens_sql = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao WHERE sk_filial <> %s AND tipo_op = 'ORIGEM' "
        "AND dat_producao BETWEEN %s AND %s", (FILIAL_PROPACK, ini, fim))
    assert por_tipo.get("origem") == origens_sql, f"{por_tipo} x origens {origens_sql}"
    print(f"   {n_tool} OPs sem a 63_1 = SQL; {por_tipo} ok")
    bags = producao_resumo(ini, fim, agrupar_por="linha", linha="cfn-")
    assert [r["grupo"] for r in bags] == ["CFN-"], f"filtro linha: {bags}"
    bags_sql = _escalar(
        "SELECT COUNT(*) FROM fato_ordens_producao f JOIN dim_produtos p "
        "ON p.sk_produto = f.cod_material WHERE f.sk_filial <> %s AND f.tipo_op = 'ORIGEM' "
        "AND p.linha_produto = 'CFN-' AND f.dat_producao BETWEEN %s AND %s",
        (FILIAL_PROPACK, ini, fim))
    assert int(bags[0]["qtd_ops"]) == bags_sql, f"bags: {bags} x {bags_sql}"
    print(f"   origens de bag (linha CFN-): {bags_sql} OPs, "
          f"{float(bags[0]['qtd_programada']):,.0f} peças = SQL ok")
    try:
        producao_ordens(filial=FILIAL_PROPACK)
    except ValueError:
        print("   filial 63_1 recusada (vai para as propack_*) ok")
    else:
        raise AssertionError("producao_ordens aceitou a PROPACK — dupla contagem com propack_*")

    # Bag com ficha: filtro por num_fitec e contagem de derivadas.
    with obter_cursor() as cur:
        cur.execute(
            "SELECT o.num_op, COUNT(d.num_op) AS n FROM fato_ordens_producao o "
            "JOIN fato_ordens_producao d ON d.op_origem = o.num_op AND d.num_op <> o.num_op "
            "WHERE o.tipo_op = 'ORIGEM' AND o.des_geral LIKE 'CFN-%%' AND o.sk_filial <> %s "
            "GROUP BY o.num_op HAVING n >= 5 ORDER BY o.num_op DESC LIMIT 1", (FILIAL_PROPACK,))
        alvo = cur.fetchone()
    op, n_filhas = int(alvo["num_op"]), int(alvo["n"])
    fam = producao_familia(op)
    raiz = fam[0]
    assert raiz["num_op"] == op and raiz["tipo"] == "origem" and raiz["nivel"] == 0, raiz
    assert raiz["num_fitec"], f"origem CFN sem num_fitec: {raiz}"
    nivel1 = [r for r in fam if r["nivel"] == 1]
    assert len(nivel1) == n_filhas, f"derivadas diretas: árvore={len(nivel1)} sql={n_filhas}"
    assert len({r["num_op"] for r in fam}) == len(fam), "OP repetida na família"
    do_filho = producao_familia(int(nivel1[0]["num_op"]))
    assert {r["num_op"] for r in do_filho} == {r["num_op"] for r in fam}, (
        "família vista da derivada difere da vista da origem")
    da_ficha = producao_ordens(num_fitec=raiz["num_fitec"], tipo="origem", limite=500)
    assert da_ficha and all(r["num_fitec"] == raiz["num_fitec"] for r in da_ficha), "num_fitec"
    assert op in {r["num_op"] for r in da_ficha}
    linha = next(r for r in da_ficha if r["num_op"] == op)
    assert linha["derivadas"] == n_filhas, f"derivadas={linha['derivadas']} x {n_filhas}"
    print(f"   família da OP {op} ({raiz['num_fitec']}): {len(fam)} OPs, {n_filhas} derivadas "
          "diretas = SQL; igual vista de uma derivada; filtro por ficha ok")

    # Autorreferência / ciclo: a árvore termina e não repete OP.
    auto = _escalar(
        "SELECT MIN(num_op) FROM fato_ordens_producao WHERE op_origem = num_op")
    if auto is not None:
        fam_auto = producao_familia(int(auto))
        assert len({r["num_op"] for r in fam_auto}) == len(fam_auto), "loop na autorreferência"
        print(f"   OP {auto} (pai = ela mesma): árvore com {len(fam_auto)} OPs, sem loop ok")


_COLUNAS_QUADRO = {
    "sk_filial", "dat_referencia", "ano", "mes", "cod_empresa", "cod_filial",
    "dpto_criado", "funcionarios", "headcount", "admissoes_mes", "rescisoes_mes",
    "saidas_mes", "massa_salarial", "dat_carga",
}


def _secao_quadro_pessoal() -> None:
    """38. Quadro de pessoal agregado: headcount + massa salarial (11/12/2026)."""
    print("\n38. Quadro de pessoal (headcount + massa salarial, agregado):")

    # A gold não pode ganhar dado individual (código, nome, cargo, salário de
    # alguém): coluna nova obriga a rever a exposição antes de seguir.
    with obter_cursor() as cur:
        cur.execute("SHOW COLUMNS FROM fato_quadro_pessoal")
        colunas = {r["Field"].lower() for r in cur.fetchall()}
    assert colunas == _COLUNAS_QUADRO, (
        f"colunas da fato_quadro_pessoal mudaram: +{sorted(colunas - _COLUNAS_QUADRO)} "
        f"-{sorted(_COLUNAS_QUADRO - colunas)} — revise a privacidade em erp/pessoal.py")
    dup = _escalar(
        "SELECT COUNT(*) FROM (SELECT 1 FROM fato_quadro_pessoal "
        "GROUP BY dat_referencia, sk_filial, dpto_criado HAVING COUNT(*) > 1) x")
    assert dup == 0, f"{dup} grupos mês × filial × área repetidos: o grão mudou"

    # Totais por mês = SQL direto.
    total = quadro_pessoal(agrupar_por="total", limite=500)
    with obter_cursor() as cur:
        cur.execute(
            "SELECT DATE_FORMAT(dat_referencia, '%Y-%m') AS mes, SUM(funcionarios) AS f, "
            "SUM(headcount) AS h, SUM(admissoes_mes) AS a, SUM(saidas_mes) AS s, "
            "SUM(massa_salarial) AS m FROM fato_quadro_pessoal GROUP BY 1 ORDER BY 1")
        ref = cur.fetchall()
    assert [r["mes"] for r in total] == [r["mes"] for r in ref], "meses/ordem divergem do SQL"
    for t, r in zip(total, ref):
        assert (t["funcionarios"], t["headcount"], t["admissoes"]) == (
            int(r["f"]), int(r["h"]), int(r["a"])), (t, r)
        assert t["saidas"] == (None if r["s"] is None else int(r["s"])), (t, r)
        assert abs(float(t["massa_salarial"]) - float(r["m"])) < 0.01, (t, r)
    assert total[0]["saidas"] is None, "1º mês da série deveria ter saídas nulas"
    assert set(total[0]) == {
        "mes", "grupo", "funcionarios", "headcount", "admissoes", "saidas",
        "massa_salarial", "salario_medio"}, f"colunas expostas mudaram: {sorted(total[0])}"

    # Filiais somam o total, mês a mês.
    por_filial = quadro_pessoal(agrupar_por="filial", limite=500)
    for t in total:
        do_mes = [r for r in por_filial if r["mes"] == t["mes"]]
        assert sum(r["funcionarios"] for r in do_mes) == t["funcionarios"], t["mes"]
        assert abs(sum(float(r["massa_salarial"]) for r in do_mes)
                   - float(t["massa_salarial"])) < 0.05, t["mes"]

    # Limite corta os meses ANTIGOS e mantém a ordem cronológica.
    ultimos = quadro_pessoal(agrupar_por="total", limite=3)
    assert [r["mes"] for r in ultimos] == [r["mes"] for r in total][-3:], ultimos

    # Piso de privacidade: acima dele a massa some; abaixo do padrão não desce.
    alto = quadro_pessoal(agrupar_por="filial", limite=500, minimo_massa=10)
    for r in alto:
        assert (r["massa_salarial"] is None) == (r["funcionarios"] < 10), r
    ocultos = sum(r["massa_salarial"] is None for r in alto)
    baixo = quadro_pessoal(agrupar_por="filial", limite=500, minimo_massa=0)
    assert baixo == por_filial, "minimo_massa abaixo do piso alterou a resposta"
    for r in por_filial:
        assert (r["massa_salarial"] is None) == (r["funcionarios"] < MIN_FUNCIONARIOS_MASSA), r

    # Filtro de filial.
    prosper = quadro_pessoal(agrupar_por="filial", filial="62_1", limite=500)
    assert prosper and all(r["grupo"].startswith("62_1") for r in prosper), prosper
    try:
        quadro_pessoal(filial="CLI")
        raise AssertionError("filial inválida deveria levantar ValueError")
    except ValueError:
        pass

    ult = total[-1]
    print(f"   {len(total)} meses ({total[0]['mes']} a {ult['mes']}) = SQL; filiais somam o "
          f"total; {ult['mes']}: headcount {ult['headcount']}, massa R$ "
          f"{float(ult['massa_salarial']):,.0f}")
    print(f"   piso de privacidade ok (com 10: {ocultos} linhas ocultas; padrão "
          f"{MIN_FUNCIONARIOS_MASSA} não desce); sem coluna individual ok")


def _secao_niveis_e_totais() -> None:
    """39. Abertura em níveis e totais do detalhe de compras e despesas (16/12/2026)."""
    print("\n39. Compras e despesas: abertura em níveis e totais do detalhe:")
    mes_ini, mes_fim = date(2026, 1, 1), date(2026, 11, 30)

    # Despesas: níveis = SQL (combinações e soma) e a máscara da folha vale.
    linhas, grupos = despesas_resumo_niveis(
        mes_ini, mes_fim, ["pacote", "mes"], limite=500)
    ref = _escalar(
        "SELECT COUNT(*) FROM (SELECT 1 FROM fato_despesas_industria "
        "WHERE dat_referencia BETWEEN %s AND %s GROUP BY des_pacote, dat_referencia) x",
        (mes_ini, mes_fim))
    assert grupos == ref and len(linhas) == ref, (grupos, len(linhas), ref)
    assert list(linhas[0])[:2] == ["pacote", "mes"], list(linhas[0])
    total = _escalar(
        "SELECT SUM(vlr_realizado) FROM fato_despesas_industria "
        "WHERE dat_referencia BETWEEN %s AND %s", (mes_ini, mes_fim))
    assert abs(_soma(linhas, "realizado") - float(total)) < 1, (_soma(linhas, "realizado"), total)
    # Ordem de relatório: pacote em blocos por subtotal decrescente, mês crescente.
    blocos: list[str] = []
    for r in linhas:
        if not blocos or blocos[-1] != r["pacote"]:
            blocos.append(r["pacote"])
    assert len(blocos) == len(set(blocos)), "pacote fora de bloco contíguo"
    sub = [_soma([r for r in linhas if r["pacote"] == b], "realizado") for b in blocos]
    assert all(a >= b - 0.01 for a, b in zip(sub, sub[1:])), sub
    for a, b in zip(linhas, linhas[1:]):
        assert a["pacote"] != b["pacote"] or a["mes"] < b["mes"], (a, b)
    # Com corte: grupos_no_filtro segue contando tudo, e o corte é o topo do relatório.
    cortado, grupos_c = despesas_resumo_niveis(mes_ini, mes_fim, ["pacote", "mes"], limite=5)
    assert len(cortado) == 5 and grupos_c == grupos and cortado == linhas[:5]
    folha, _ = despesas_resumo_niveis(
        mes_ini, mes_fim, ["fornecedor", "subpacote"], pacote="PESSOAL", limite=500)
    assert {r["fornecedor"] for r in folha} == {None}, "favorecido da folha vazou nos níveis"
    for invalido in (["mes", "mes"], ["mes", "conta", "secao", "area"], ["mes", "xpto"], []):
        try:
            despesas_resumo_niveis(mes_ini, mes_fim, invalido)
            raise AssertionError(f"agrupar_por {invalido} deveria levantar ValueError")
        except ValueError:
            pass

    # Despesas: totais do detalhe = o que o detalhe pagina, página a página.
    filtros = dict(data_inicio=mes_ini, data_fim=mes_fim, pacote="MANUTEN")
    tot = totais_lancamentos(**filtros)
    paginas = [despesas_lancamentos(**filtros, limite=500)]
    while len(paginas[-1]) == 500:
        paginas.append(despesas_lancamentos(**filtros, limite=500, offset=500 * len(paginas)))
    todas = [r for p in paginas for r in p]
    assert len(todas) == tot["lancamentos"], (len(todas), tot["lancamentos"])
    assert abs(_soma(todas, "vlr_realizado") - float(tot["realizado"])) < 0.05, tot
    assert tot["linhas"] > tot["lancamentos"], "as linhas de meta deveriam contar em `linhas`"

    # Compras: níveis = total do resumo; totais do detalhe = SQL.
    niveis, grupos_n = compras_resumo_niveis(
        mes_ini, mes_fim, ["subgrupo", "fornecedor", "mes"], limite=500)
    assert list(niveis[0])[:3] == ["subgrupo", "fornecedor", "mes"], list(niveis[0])
    sub_forn, grupos_sf = compras_resumo_niveis(
        mes_ini, mes_fim, ["subgrupo", "fornecedor"], limite=500)
    assert len(sub_forn) == grupos_sf, "subgrupo × fornecedor passou de 500: ajuste o teste"
    por_origem = compras_resumo(mes_ini, mes_fim, agrupar_por="origem")
    assert abs(_soma(sub_forn, "total_entrada") - _soma(por_origem, "total_entrada")) < 1
    tot_c = totais_entradas(mes_ini, mes_fim, subgrupo="RESINA")
    ref_c = _escalar(
        "SELECT COUNT(*) FROM fato_compras_entrada WHERE dat_entrada >= %s "
        "AND dat_entrada < %s AND des_subgrupo LIKE %s",
        (mes_ini, mes_fim + timedelta(days=1), "%RESINA%"))
    assert tot_c["itens"] == ref_c, (tot_c["itens"], ref_c)
    resinas = compras_resumo(mes_ini, mes_fim, agrupar_por="subgrupo", subgrupo="RESINA")
    assert abs(float(tot_c["total_entrada"]) - _soma(resinas, "total_entrada")) < 0.05

    print(f"   despesas pacote × mês: {grupos} combinações = SQL, soma = total, ordem de "
          f"relatório ok; folha mascarada; totais da manutenção = {len(paginas)} páginas "
          f"({tot['lancamentos']} lançamentos)")
    print(f"   compras: subgrupo × fornecedor soma o total ({grupos_sf} combinações); "
          f"3 níveis = {grupos_n}; totais das resinas = SQL ({tot_c['itens']} itens, "
          f"R$ {float(tot_c['total_entrada']):,.0f})")



def _secao_crm_bag() -> None:
    """40. CRM do BAG lido nas tabelas do app: motivo, funil, painel, planos (16/12/2026)."""
    print("\n40. CRM do BAG — motivo da ação, funil, painel de cobranças, planos:")

    # Motivo: vem da tabela crm_acoes por JOIN; toda ação da view precisa casar.
    sem_par = _escalar(
        "SELECT COUNT(*) FROM vw_crm_acoes a "
        "LEFT JOIN crm_acoes c ON c.id = a.acao_id WHERE c.id IS NULL")
    assert sem_par == 0, f"{sem_par} ações da view sem linha em crm_acoes (motivo sumiria)"
    por_motivo = crm_resumo_acoes(agrupar_por="motivo", limite=100)
    total_acoes = _escalar("SELECT COUNT(*) FROM vw_crm_acoes")
    assert sum(r["total"] for r in por_motivo) == total_acoes, "motivo não soma o total"
    motivos = [r["grupo"] for r in por_motivo if r["grupo"]]
    if motivos:
        amostra = crm_acoes(motivo=motivos[0], limite=20)
        assert amostra and all(a["motivo"] == motivos[0] for a in amostra), "filtro motivo"

    # Funil: soma = tabela, etapa na ordem do quadro, níveis somam, cards = resumo.
    for quadro, tabela, board in (("vendedor", "crm_kanban", "crm"),
                                  ("sdr", "crm_kanban_sdr", "sdr")):
        n_cards = _escalar(f"SELECT COUNT(*) FROM {tabela}")
        linhas, grupos, totais = crm_funil_resumo(quadro=quadro, limite=100)
        assert sum(r["cards"] for r in linhas) == n_cards == totais["cards"], quadro
        sem_rotulo = _escalar(
            f"SELECT COUNT(*) FROM {tabela} k LEFT JOIN crm_kanban_etapas e "
            "ON e.board = %s AND e.id = k.etapa WHERE e.id IS NULL", (board,))
        assert sem_rotulo == 0, f"{sem_rotulo} cards do quadro {quadro} com etapa sem rótulo"
        with obter_cursor() as cur:
            cur.execute("SELECT label FROM crm_kanban_etapas WHERE board = %s "
                        "ORDER BY posicao", (board,))
            ordem = [r["label"] for r in cur.fetchall()]
        etapas = [r["etapa"] for r in linhas]
        assert etapas == [e for e in ordem if e in etapas], f"ordem das etapas: {etapas}"
        cards, no_filtro = crm_funil_cards(quadro=quadro, etapa=etapas[0], limite=1)
        assert no_filtro == linhas[0]["cards"], (quadro, no_filtro, linhas[0]["cards"])
        # "Na etapa desde" = último movimento: ele precisa bater com a etapa atual.
        divergentes = _escalar(
            f"""SELECT COUNT(*) FROM (
                    SELECT card_id, etapa_destino, ROW_NUMBER() OVER (
                        PARTITION BY card_id ORDER BY criado_em DESC, id DESC) AS rn
                    FROM crm_kanban_movimentos WHERE board = %s) m
                JOIN {tabela} k ON k.id = m.card_id
                WHERE m.rn = 1 AND NOT (m.etapa_destino <=> k.etapa)""", (board,))
        assert divergentes == 0, f"{divergentes} cards do {quadro} fora da etapa do último movimento"
    n_vend = _escalar("SELECT COUNT(*) FROM crm_kanban")
    niveis, grupos_n, _ = crm_funil_resumo(agrupar_por=["responsavel", "etapa"], limite=500)
    assert grupos_n <= 500 and sum(r["cards"] for r in niveis) == n_vend, "responsavel × etapa"
    assert all(r["responsavel"] for r in niveis), "card sem vendedor na dim_vendedores"
    try:
        crm_funil_resumo(quadro="sdr", sk_vendedor=1)
        raise AssertionError("o quadro sdr deveria recusar sk_vendedor")
    except ValueError:
        pass

    # Movimentos: total = tabela; transições somam o total.
    n_mov = _escalar("SELECT COUNT(*) FROM crm_kanban_movimentos")
    _, no_filtro_mov, transicoes = crm_funil_movimentos(limite=1)
    assert no_filtro_mov == n_mov, (no_filtro_mov, n_mov)
    if len(transicoes) < 100:
        assert sum(t["movimentos"] for t in transicoes) == n_mov, "transições não somam"

    # Painel: itens = tabela; o placar confere com as cobranças do dia.
    painel = crm_painel(listar=True, limite=500)
    data_p = painel["data"]
    assert data_p is not None, "painel sem foto"
    n_cob = _escalar("SELECT COUNT(*) FROM crm_painel_cobrancas WHERE data = %s", (data_p,))
    assert sum(r["itens"] for r in painel["linhas"]) == n_cob, "resumo do painel"
    tipos = {r["tipo"] for r in painel["linhas"]}
    assert tipos <= set(TIPOS_COBRANCA), f"tipo de cobrança novo: {tipos - set(TIPOS_COBRANCA)}"
    prefixos = _escalar(
        "SELECT GROUP_CONCAT(DISTINCT SUBSTRING_INDEX(chave, ':', 1)) "
        "FROM crm_painel_cobrancas WHERE data = %s", (data_p,))
    assert set(prefixos.split(",")) <= {"acao", "ativo", "cot", "prosp", "semdono"}, prefixos
    if n_cob <= 500:
        sem_alvo = [i["tipo"] for i in painel["itens"] if not i["alvo"]]
        assert not sem_alvo, f"{len(sem_alvo)} cobranças sem alvo: {set(sem_alvo)}"
    placar = {k["chave"]: float(k["valor"]) for k in painel["placar"]}
    por_tipo = {r["tipo"]: r for r in painel["linhas"]}

    def _n(tipo: str) -> int:
        return por_tipo.get(tipo, {}).get("itens", 0)

    def _rs(tipo: str) -> float:
        return float(por_tipo.get(tipo, {}).get("valor", 0) or 0)

    conferencias = {
        "cob_abertas": n_cob,
        "cot_aband_n": _n("cot_abandonada"),
        "cot_aband_rs": _rs("cot_abandonada"),
        "cot_sem_fu_n": _n("cot_sem_followup"),
        "cot_sem_fu_rs": _rs("cot_sem_followup"),
        "sem_dono_n": _n("sem_dono"),
        "sem_dono_rs": _rs("sem_dono"),
        "rs_risco": _rs("cot_abandonada") + _rs("cot_sem_followup") + _rs("ativo_sem_ativ"),
    }
    for chave, esperado in conferencias.items():
        if chave in placar:
            assert abs(placar[chave] - esperado) < 1, (
                f"placar {chave}={placar[chave]} != {esperado}: a regra do app mudou — "
                "revise as descrições em erp/crm.py (_PLACAR)")

    # Planos: EXCLUIDO fora por padrão; com eles, todos os planos e itens.
    todos = crm_planos_acao(incluir_excluidos=True, limite=500)
    n_planos = _escalar("SELECT COUNT(*) FROM crm_planos_acao")
    if n_planos <= 500:
        assert len(todos) == n_planos, (len(todos), n_planos)
        n_itens = _escalar("SELECT COUNT(*) FROM crm_planos_acao_itens")
        assert sum(p["itens_total"] for p in todos) == n_itens, "itens dos planos"
    ativos = crm_planos_acao(limite=500)
    assert all(p["status"] != "EXCLUIDO" for p in ativos), "plano EXCLUIDO no padrão"

    print(f"   motivo: {len(motivos)} motivos, {total_acoes} ações casam com crm_acoes; "
          f"funil: {n_vend} cards (vendedor), etapas na ordem do quadro, último movimento "
          f"= etapa atual; {n_mov} movimentos")
    print(f"   painel {data_p}: {n_cob} cobranças, placar confere "
          f"({len([c for c in conferencias if c in placar])} KPIs); planos: "
          f"{len(ativos)} ativo(s) de {n_planos}")


def _secao_rc_genetica() -> None:
    """41. RC Genética (filial 66_1): pedidos com a situação pelas notas (16/12/2026)."""
    print("\n41. RC Genética (filial 66_1):")
    f = FILIAL_RC_GENETICA
    notas_rc = (
        "SELECT sk_pedido_origem, sk_produto, vlr_faturado, vlr_total_cpv "
        "FROM fato_faturamento WHERE sk_filial = %s UNION ALL "
        "SELECT sk_pedido_origem, sk_produto, vlr_faturado, vlr_total_cpv "
        "FROM fato_faturamento_interno WHERE sk_filial = %s")

    # Premissas do vínculo: item de pedido único por (pedido, produto) — senão
    # as notas contariam em dobro — e quantidade pedida > 0 (fração sem nota).
    dup = _escalar(
        "SELECT COUNT(*) FROM (SELECT sk_pedido, sk_produto FROM fato_pedidos "
        "WHERE sk_filial = %s GROUP BY 1, 2 HAVING COUNT(*) > 1) d", (f,))
    assert dup == 0, f"{dup} itens repetidos (pedido, produto) na RC: revise erp/rc_genetica.py"
    sem_qtd = _escalar(
        "SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s "
        "AND NOT COALESCE(qtd_pedido, 0) > 0", (f,))
    assert sem_qtd == 0, f"{sem_qtd} linhas da RC sem quantidade pedida"

    # Premissa de "sem margem": a RC não tem custo no ERP. Se ganhar, as tools
    # rcgenetica_* escondem uma margem que passou a existir.
    cpv = int(_escalar(
        "SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s "
        "AND vlr_total_cpv IS NOT NULL", (f,)))
    cpv += int(_escalar(
        f"SELECT COUNT(*) FROM ({notas_rc}) t WHERE vlr_total_cpv IS NOT NULL", (f, f)))
    assert cpv == 0, f"{cpv} linhas da RC com CPV: avalie expor margem nas rcgenetica_*"

    # Pedidos: contagem e valor = SQL; as situações somam o total.
    n_sql = int(_escalar("SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s", (f,)))
    v_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_total_pedido), 0) FROM fato_pedidos WHERE sk_filial = %s",
        (f,)))
    linhas, no_filtro = rc_pedidos(limite=500)
    assert no_filtro == n_sql, f"rc_pedidos: {no_filtro} x SQL {n_sql}"
    if n_sql <= 500:
        assert len(linhas) == n_sql
        assert abs(_soma(linhas, "vlr_total_pedido") - v_sql) < 1, "valor dos pedidos RC"
    por_sit, totais = rc_resumo_pedidos(agrupar_por="situacao")
    assert {r["grupo"] for r in por_sit} <= set(SITUACOES_RC), por_sit
    assert sum(int(r["linhas"]) for r in por_sit) == n_sql == int(totais["linhas"])
    for campo in ("total_pedido", "total_faturado_nf", "total_sem_nota"):
        assert abs(_soma(por_sit, campo) - float(totais[campo])) < 1, f"totais.{campo}"
    assert abs(float(totais["total_pedido"]) - v_sql) < 1, "totais.total_pedido x SQL"
    for sit in SITUACOES_RC:
        _, n_sit = rc_pedidos(situacao=sit, limite=1)
        grupo = next((int(r["linhas"]) for r in por_sit if r["grupo"] == sit), 0)
        assert n_sit == grupo, f"situacao={sit}: filtro {n_sit} x resumo {grupo}"

    # Faturado pelas notas = SQL direto (terceiros + interno, itens de pedido da RC).
    fat_sql = float(_escalar(
        f"SELECT COALESCE(SUM(t.vlr_faturado), 0) FROM ({notas_rc}) t "
        "JOIN fato_pedidos p ON p.sk_pedido = t.sk_pedido_origem "
        "AND p.sk_produto = t.sk_produto AND p.sk_filial = %s", (f, f, f)))
    assert abs(float(totais["total_faturado_nf"]) - fat_sql) < 1, (
        f"faturado pelas notas {totais['total_faturado_nf']} x SQL {fat_sql}")

    # Faturamento pelo repositório com a filial: total = SQL e margem anulada.
    desde, ate = date(2020, 1, 1), date.today()
    fat = resumo_faturamento(desde, ate, agrupar_por="tipo_cliente", filial=f,
                             clientes="todos")
    fat_tool = _soma(fat, "total_faturado")
    fat_todos = float(_escalar(
        "SELECT COALESCE(SUM(vlr_faturado), 0) FROM ("
        "SELECT vlr_faturado FROM fato_faturamento WHERE sk_filial = %s "
        "AND data_faturamento BETWEEN %s AND %s UNION ALL "
        "SELECT vlr_faturado FROM fato_faturamento_interno WHERE sk_filial = %s "
        "AND data_faturamento BETWEEN %s AND %s) t", (f, desde, ate, f, desde, ate)))
    assert abs(fat_tool - fat_todos) < 1, f"faturamento RC: tool={fat_tool} sql={fat_todos}"
    assert all(r["total_margem"] is None for r in fat), "margem na RC sem CPV"

    # Informativo: o ERP segue sem baixar os pedidos faturados da RC?
    sem_baixa = _escalar(
        "SELECT COUNT(*) FROM fato_pedidos p JOIN (SELECT DISTINCT sk_pedido_origem, "
        f"sk_produto FROM ({notas_rc}) t) n ON n.sk_pedido_origem = p.sk_pedido "
        "AND n.sk_produto = p.sk_produto WHERE p.sk_filial = %s "
        "AND COALESCE(p.qtd_faturada, 0) = 0", (f, f, f))
    print(f"   {n_sql} linhas de pedido = SQL; situações "
          f"{[(r['grupo'], int(r['linhas'])) for r in por_sit]} somam o total; "
          f"faturado pelas notas R$ {fat_sql:,.0f} = SQL")
    print(f"   faturamento terceiros + interno R$ {fat_tool:,.0f} = SQL, sem margem; "
          f"{sem_baixa} linhas com nota e qtd_faturada 0 no ERP (por isso a situação vem das notas)")


def _secao_prosper() -> None:
    """42. PROSPER (filial 62_1): laticínio Nata do Campo + leite a granel (17/12/2026)."""
    print("\n42. PROSPER (filial 62_1):")
    f = FILIAL_PROSPER
    desde, ate = date(2020, 1, 1), date.today()

    # Pedidos: a filial inteira (não só o BAG), linhas e valor = SQL.
    por_status = resumo_pedidos(desde, ate, agrupar_por="status", filial=f, limite=500)
    n_sql = int(_escalar(
        "SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s AND data_emissao >= %s "
        "AND data_emissao < DATE_ADD(%s, INTERVAL 1 DAY)", (f, desde, ate)))
    v_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_total_pedido), 0) FROM fato_pedidos WHERE sk_filial = %s "
        "AND data_emissao >= %s AND data_emissao < DATE_ADD(%s, INTERVAL 1 DAY)",
        (f, desde, ate)))
    n_tool = sum(int(r["qtd_linhas"]) for r in por_status)
    assert n_tool == n_sql, f"pedidos PROSPER: tool={n_tool} sql={n_sql}"
    assert abs(_soma(por_status, "total_pedido") - v_sql) < 1, "valor dos pedidos PROSPER"

    # Faturamento terceiros + interno = SQL.
    fat = resumo_faturamento(desde, ate, agrupar_por="tipo_cliente", filial=f, clientes="todos")
    fat_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_faturado), 0) FROM ("
        "SELECT vlr_faturado FROM fato_faturamento WHERE sk_filial = %s "
        "AND data_faturamento BETWEEN %s AND %s UNION ALL "
        "SELECT vlr_faturado FROM fato_faturamento_interno WHERE sk_filial = %s "
        "AND data_faturamento BETWEEN %s AND %s) t", (f, desde, ate, f, desde, ate)))
    assert abs(_soma(fat, "total_faturado") - fat_sql) < 1, (
        f"faturamento PROSPER: tool={_soma(fat, 'total_faturado')} sql={fat_sql}")

    # Leite a granel: total por cliente = SQL e sem margem (não há CPV).
    with obter_cursor() as cur:
        cur.execute("SELECT sk_produto FROM dim_produtos WHERE descricao LIKE %s",
                    ("LEITE FLUIDO A GRANEL%",))
        granel = [int(r["sk_produto"]) for r in cur.fetchall()]
    assert len(granel) == 1, f"produto do leite a granel: {granel} (as docstrings citam um só)"
    por_cliente = resumo_faturamento(desde, ate, agrupar_por="cliente", filial=f,
                                     sk_produto=granel[0], limite=500)
    g_sql = float(_escalar(
        "SELECT COALESCE(SUM(vlr_faturado), 0) FROM fato_faturamento "
        "WHERE sk_filial = %s AND sk_produto = %s", (f, granel[0])))
    assert abs(_soma(por_cliente, "total_faturado") - g_sql) < 1, "granel PROSPER x SQL"
    assert all(r["total_margem"] is None for r in por_cliente), "margem no granel sem CPV"

    # Premissa de "o granel só aparece nas prosper_*": o coletor do NDC o exclui.
    n_ndc = int(_escalar(
        "SELECT COUNT(*) FROM dw_amb.gold_faturamento_ndc_venda WHERE des_geral LIKE %s",
        ("%GRANEL%",)))
    assert n_ndc == 0, f"{n_ndc} notas de granel no NDC: revise os avisos das prosper_*"

    # Escopo de filial: margem só onde há CPV.
    por_produto = resumo_faturamento(desde, ate, agrupar_por="produto", filial=f, limite=500)
    for r in por_produto:
        if r["total_cpv"] is None:
            assert r["total_margem"] is None, f"{r['grupo']} sem CPV com margem {r['total_margem']}"

    # Informativo: o laticínio da 62_1 bate com o NDC (último mês fechado)?
    fim_mes = date.today().replace(day=1) - timedelta(days=1)
    ini_mes = fim_mes.replace(day=1)
    lat_erp = float(_escalar(
        "SELECT COALESCE(SUM(f.vlr_faturado), 0) FROM fato_faturamento f "
        "JOIN dim_produtos p ON p.sk_produto = f.sk_produto WHERE f.sk_filial = %s "
        "AND f.data_faturamento BETWEEN %s AND %s AND f.sk_produto <> %s "
        "AND (p.descricao LIKE 'LEITE%%' OR p.descricao LIKE 'IOGURTE%%' "
        "OR p.descricao LIKE 'QUEIJO%%')", (f, ini_mes, fim_mes, granel[0])))
    lat_ndc = float(_escalar(
        "SELECT COALESCE(SUM(valor_total), 0) FROM dw_amb.gold_faturamento_ndc_venda "
        "WHERE cod_empresa = 62 AND ano = %s AND mes = %s", (ini_mes.year, ini_mes.month)))
    print(f"   pedidos: {n_tool} linhas, R$ {v_sql:,.0f} = SQL "
          f"{[(r['grupo'], int(r['qtd_linhas'])) for r in por_status]}")
    print(f"   faturamento terceiros + interno R$ {fat_sql:,.0f} = SQL; margem só com CPV ok")
    print(f"   leite a granel (sk {granel[0]}) R$ {g_sql:,.0f} = SQL, sem margem, fora do NDC: "
          f"{[(r['grupo'], round(float(r['total_faturado']))) for r in por_cliente]}")
    print(f"   laticínio {ini_mes:%m/%Y}: gold R$ {lat_erp:,.0f} x NDC R$ {lat_ndc:,.0f} "
          "(informativo: o coletor do NDC roda de 4 em 4 h)")


def _secao_fim_do_dia() -> None:
    """43. O fim do período inclui o dia inteiro nas colunas com hora (17/12/2026).

    Regressão: com `<= data_fim`, pedidos e cotações do último dia depois da
    meia-noite caíam ("pedidos de 15/12" voltava vazio).
    """
    print("\n43. Fim de período = o dia inteiro (colunas com hora):")
    # Pedidos: o último dia com pedido da PROSPER (escopo de filial, sem o
    # filtro de negócio), consultado como período de um dia só.
    f = FILIAL_PROSPER
    dia = _escalar(
        "SELECT DATE(MAX(data_emissao)) FROM fato_pedidos WHERE sk_filial = %s "
        "AND TIME(data_emissao) <> '00:00:00' AND data_emissao < CURDATE()", (f,))
    n_sql = int(_escalar(
        "SELECT COUNT(*) FROM fato_pedidos WHERE sk_filial = %s AND DATE(data_emissao) = %s",
        (f, dia)))
    n_tool = sum(int(r["qtd_linhas"])
                 for r in resumo_pedidos(dia, dia, agrupar_por="mes", filial=f))
    assert n_sql > 0 and n_tool == n_sql, f"pedidos de {dia}: tool={n_tool} sql={n_sql}"
    n_det = len(pedidos_periodo(dia, dia, filial=f, limite=500))
    assert n_det == min(n_sql, 500), f"pedidos_periodo de {dia}: {n_det} x {n_sql}"

    # Cotações: o último dia com cotação no escopo de negócio.
    filtro_neg = "AND negocio = %s" if GRUPO_NEGOCIO else ""
    extra = (GRUPO_NEGOCIO,) if GRUPO_NEGOCIO else ()
    dia_cot = _escalar(
        "SELECT DATE(MAX(data_inclusao)) FROM fato_cotacoes "
        f"WHERE data_inclusao < CURDATE() {filtro_neg}", extra)
    c_sql = int(_escalar(
        f"SELECT COUNT(*) FROM fato_cotacoes WHERE DATE(data_inclusao) = %s {filtro_neg}",
        (dia_cot, *extra)))
    c_tool = sum(int(r["qtd_cotacoes"])
                 for r in resumo_cotacoes(dia_cot, dia_cot, agrupar_por="mes"))
    assert c_sql > 0 and c_tool == c_sql, f"cotações de {dia_cot}: tool={c_tool} sql={c_sql}"
    print(f"   pedidos PROSPER de {dia}: {n_tool} linhas = SQL; "
          f"cotações de {dia_cot}: {c_tool} itens = SQL")


if __name__ == "__main__":
    main()
