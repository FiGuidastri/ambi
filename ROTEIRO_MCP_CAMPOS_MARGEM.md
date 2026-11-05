# Roteiro para o MCP AMBI: campos de margem, comissão e tributos

Origem: solicitação do Rubens Camara (05/11/2026), "Campos de margem e comissão a incluir no conector BI AMB".

Este repositório (lakehouse_tracking) já grava todos os campos na Gold. Para o Rubens enxergá-los, falta o MCP (`C:\ambi\mcp-server\erp\repositorio.py`) selecioná-los. Basta acrescentar colunas aos SELECTs abaixo. Nenhuma tabela nova é necessária.

## Antes de começar

- **Unidades.** Os campos `pct_*` e `percentual_comissao` vêm em **fração**: 0.17 significa 17%. A exceção é `percentual_icms`, que vem em pontos percentuais (12 significa 12%). Vale dizer isso na docstring das tools, para o modelo não ler 0.03 como 0,03%.
- **Mudou o significado de `vlr_total_margem`, e o resumo de pedidos vai subir.**
  - Até 05/11/2026, `vlr_total_margem`, `vlr_total_margem_liquida`, `vlr_total_cpv` e `vlr_total_liquido` eram calculados sobre a quantidade **pendente**. Por isso, os pedidos atendidos ficavam com margem 0.
  - Agora esses campos usam a quantidade **pedida**, a mesma base de `vlr_total_pedido`.
  - Consequência: o `total_margem` de `resumo_pedidos` (linha ~710) passa a incluir os pedidos atendidos e sobe bastante.
  - Para a margem só da carteira, use os campos novos `vlr_total_margem_pendente` e `vlr_total_margem_liquida_pendente`.
- **`faixa_comissao`** sempre vem `0.000 / 0.000` do ERP. Pode ser exposta como foi pedida, mas não traz informação.
- **`percentual_comissao` no faturamento:**
  - Vem do campo de comissão comercial da nota.
  - Quando a nota não tem o valor, a Gold usa a comissão do pedido de origem.
  - Notas sem nenhuma das duas fontes ficam NULL.

## Pedidos: `listar_pedidos` (linha ~80, usada por `pedidos_periodo`)

Acrescente ao SELECT:

```sql
f.tipo_frete,
f.qtd_faturada,
f.pct_atendimento,
f.vlr_unitario,
f.vlr_liquido_unit,
f.vlr_unit_mc,
f.vlr_total_margem,
f.vlr_total_margem_liquida,
f.pct_margem_liquida,
f.vlr_total_cpv,
f.custo_frete_unit,
f.vlr_comissao_unit,
f.percentual_comissao,
f.custo_operacional,
f.percentual_icms,
```

## Pedidos: `resumo_pedidos` (linha ~644)

O pedido diz que o resumo também deve somar os valores. Ao lado das somas atuais, sugiro:

```sql
ROUND(SUM(f.vlr_total_margem), 2)                       AS total_margem,          -- já existe; agora sobre qtd pedida
ROUND(SUM(f.vlr_total_margem_liquida), 2)               AS total_margem_liquida,
ROUND(SUM(f.vlr_total_cpv), 2)                          AS total_cpv,
ROUND(SUM(f.qtd_pedido * f.vlr_comissao_unit), 2)       AS total_comissao,
ROUND(SUM(f.vlr_total_margem_pendente), 2)              AS total_margem_pendente,
ROUND(SUM(f.vlr_total_margem_liquida) / NULLIF(SUM(f.vlr_total_pedido), 0), 4) AS pct_margem_liquida,  -- ponderado
ROUND(SUM(f.qtd_faturada) / NULLIF(SUM(f.qtd_pedido), 0), 4)                   AS pct_atendimento      -- ponderado
```

Use as médias ponderadas acima. A média simples de `pct_*` distorce o resultado.

## Cotações: `listar_cotacoes` (linha ~155, usada por `cotacoes_periodo`) e `cotacoes_abertas` (linha ~364)

Acrescente aos dois SELECTs:

```sql
f.condicao_pagamento,
f.vlr_liquido_unit,
f.vlr_unit_mc,
f.vlr_unit_mc_liquido,
f.pct_mc,
f.vlr_custo,
f.custo_operacional,
```

Em `resumo_cotacoes` (opcional, não foi pedido), um ponderado útil é `SUM(f.vlr_mc_total) / NULLIF(SUM(f.vlr_total_cotacao), 0) AS pct_mc`.

## Faturamento: `listar_faturamento` (linha ~236, usada por `faturamento_detalhe`)

Acrescente ao SELECT:

```sql
f.vlr_receita_liquida,
f.vlr_icms,
f.vlr_ipi,
f.vlr_pis,
f.vlr_cofins,
f.vlr_frete,
f.vlr_total_tributos,
f.percentual_comissao,
f.faixa_comissao,
```

## Faturamento: `resumo_faturamento` (linha ~484)

```sql
ROUND(SUM(f.vlr_receita_liquida), 2) AS total_receita_liquida,
ROUND(SUM(f.vlr_total_tributos), 2)  AS total_tributos,
ROUND(SUM(f.vlr_icms), 2)            AS total_icms,
ROUND(SUM(f.vlr_ipi), 2)             AS total_ipi,
ROUND(SUM(f.vlr_pis), 2)             AS total_pis,
ROUND(SUM(f.vlr_cofins), 2)          AS total_cofins,
ROUND(SUM(f.vlr_frete), 2)           AS total_frete,
ROUND(SUM(f.vlr_receita_liquida * f.percentual_comissao), 2) AS total_comissao_estimada
```

- **Receita líquida:** use `vlr_receita_liquida`. Não use `vlr_faturado`, que é só o bruto menos o IPI.
- **Total de tributos:** `vlr_total_tributos` = ICMS + ICMS-ST + IPI + PIS + COFINS.
- **Comissão estimada:** a base de cálculo da comissão não está documentada no ERP. Confirme com o Rubens qual base ele usa (receita líquida ou bruto) antes de publicar esse total.

## Dicionário

O dicionário completo das colunas está em `SCHEMA.md`, seção 4 (tabelas fato).
