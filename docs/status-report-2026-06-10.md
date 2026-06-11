# AMBI — Status Report para a Diretoria

**Data:** 10/06/2026 · **Status geral:** 🟢 Fase 1 entregue e em operação

---

## 1. O que é o AMBI (recap em uma frase)

Sistema de inteligência do Grupo AMB que permite à diretoria **consultar os
dados da empresa em linguagem natural** — como uma conversa — começando pelo
ERP e, nas próximas fases, incorporando WhatsApp, e-mail e arquivos de rede,
com alertas proativos.

---

## 2. Marco alcançado hoje: Fase 1 entregue

**A diretoria já pode conversar com o ERP.** Perguntas feitas em português,
direto no Claude, respondidas com dados reais e atuais da operação:

> *"Quais cotações quentes estão abertas?"*
> *"Resumo do faturamento de maio por vendedor."*
> *"Quais pedidos da JBS ainda estão pendentes?"*
> *"Quanto faturamos por segmento neste trimestre?"*

### O que está disponível nesta fase

| Capacidade | O que responde |
|------------|----------------|
| Cotações abertas | Oportunidades em aberto, priorizadas por temperatura (quente/morno/frio) |
| Pedidos por período | Pedidos emitidos, com filtro de pendentes (não atendidos) |
| Resumo de faturamento | Totais por vendedor, cliente, segmento ou mês |
| Busca de clientes e vendedores | Localiza qualquer cliente/vendedor por nome |

Cobertura de dados: **~34 mil registros** de cotações, pedidos e faturamento,
mais as bases de 2 mil clientes, 55 vendedores e 1,7 mil produtos — sempre
atualizados, pois a consulta é feita **ao vivo** na base oficial (sem cópias).

---

## 3. Custo

| Item | Valor |
|------|-------|
| Infraestrutura nova | **R$ 0** — reaproveitamos o servidor local (VM) e o servidor web (VPS) que a empresa já possui e paga |
| Mensalidades novas de serviços | **R$ 0** — alternativas pagas de mercado foram avaliadas e dispensadas em favor de solução própria |
| Software | Assinatura Claude já existente |

Decisão relevante de arquitetura: o acesso externo foi montado **sobre a infra
própria da empresa** (domínio e servidor já contratados), evitando assinatura
mensal de intermediários e mantendo controle total.

---

## 4. Segurança (resumo executivo)

- **Criptografia de ponta a ponta**: todo o tráfego usa HTTPS com certificado
  válido no domínio da empresa (mcp.grupoamb.app.br).
- **Duplo controle de acesso**: endereço de conexão secreto + token de
  autenticação obrigatório no servidor; quem não tem ambos é bloqueado.
- **Somente leitura, em duplo nível**: as ferramentas apenas consultam o ERP, e
  o próprio acesso ao banco usa um usuário **restrito a leitura** de um único
  conjunto de dados — comprovadamente incapaz de alterar, incluir ou excluir.
- **Volume de consulta limitado**: cada consulta tem teto de linhas, evitando
  extração em massa.
- **Sem exposição da rede interna**: nenhuma porta foi aberta para a internet;
  a conexão sai de dentro para fora, pelo padrão de mercado (túnel reverso).
- **Sistemas existentes intocados**: site, e-mail e banco de dados da empresa
  não sofreram nenhuma alteração.
- **Revisão de segurança aplicada na entrega**: credenciais de implantação
  rotacionadas e privilégios de banco reduzidos ao mínimo antes do go-live.

---

## 5. Roadmap — próximas fases

| Fase | Entrega | Status |
|------|---------|--------|
| **1. ERP conversacional** | Consultas de cotações, pedidos e faturamento em linguagem natural | ✅ **Entregue (10/06)** |
| **2. Memória institucional** | WhatsApp, e-mail e arquivos de rede pesquisáveis na mesma conversa (ex.: *"o que combinamos com a JBS este mês?"*) | ⬜ Próxima — começa pelo pipeline de ingestão |
| **3. Alertas proativos** | O sistema avisa sem ser perguntado: cotação quente sem follow-up, queda de faturamento de cliente, pedido pendente vencendo | ⬜ Após a Fase 2 |

Ponto importante para o planejamento: **a parte mais difícil já foi feita.** A
"estrada" (servidor, acesso externo seguro, conexão com o Claude) é construída
uma única vez e está pronta; as próximas fases apenas adicionam novas
capacidades sobre ela — sem retrabalho de infraestrutura.

---

## 6. Riscos e pontos de atenção

| Risco | Mitigação |
|-------|-----------|
| Consultas processadas pela IA (Claude/Anthropic) na nuvem | Tráfego criptografado e autenticado; avaliar termos de privacidade corporativos conforme o uso escalar |
| Queda da conexão externa (internet/energia da VM) | Reconexão automática em segundos; serviços reiniciam sozinhos com a máquina |
| Credenciais de acesso geradas durante a implantação | ✅ Rotacionadas antes do go-live; usuário de banco reduzido a somente-leitura |
| Autenticação do conector usa rota secreta (limitação atual da plataforma Claude) | Funciona com segurança; evolução para OAuth nativo registrada no backlog |

---

## 7. Resumo em 3 linhas (para abertura da apresentação)

1. **Entregue:** a diretoria já consulta cotações, pedidos e faturamento do ERP
   conversando em português com a IA — dados ao vivo, com segurança e custo zero
   de infraestrutura adicional.
2. **Próximo passo:** dar memória à empresa — WhatsApp, e-mail e arquivos
   pesquisáveis na mesma conversa.
3. **Visão:** um sistema que não só responde, mas **avisa** — alertas proativos
   sobre o que exige ação comercial.
