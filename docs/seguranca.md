# AMBI — Revisão de Segurança do MCP server

> Revisão de 2026-06-11 (Fase 1). Itens com status; serve de checklist vivo.

## Severidade e status

### 🔴 Crítico
- **[RESOLVIDO] Credencial MySQL god-mode.** O MCP conectava como `wwgrup_admin@%`
  (`ALL PRIVILEGES ON *.* WITH GRANT OPTION`, `SUPER`, `FILE`, `DROP`...), em
  todos os bancos, conectável de qualquer host, com 3306 aberto à internet e a
  senha em texto no `.env`.
  **Correção:** criado `ambi_ro@%` com apenas `SELECT ON wwgrup_lakehouse_gold.*`.
  Provado em 2026-06-11: SELECT OK; INSERT/UPDATE/CREATE/DROP negados (erro 1142);
  outros schemas inacessíveis. `.env` atualizado.
  **Residual:** a senha do `wwgrup_admin` apareceu no histórico de chat; trocá-la
  exige alinhar com o ETL da camada gold (que a usa) — pendência do desenvolvedor.
  `ambi_ro` já restrito à origem `138.186.1.166` (a VM) desde 2026-06-11.

### 🟠 Alto
- **[RESOLVIDO 2026-06-11] Rotacionar bearer token e segredo da URL.** Os valores
  expostos na implantação foram trocados (token no `.env` + `proxy.conf` do VPS;
  segredo da URL no `proxy.conf` + conector). Provado: URL/token antigos → 401;
  URL nova → 200.
- **[RESOLVIDO 2026-06-11] Sem teto no `limite`.** `_capar()` no servidor.py
  (1..500), ativo após restart. Provado: chamada com `limite=999999` retornou 500.
- **[PLANEJADO] Acesso tudo-ou-nada.** Um token = leitura de todos os dados
  comerciais (clientes, preços, margens, faturamento) no escopo BAG. Sem identidade
  por usuário. *Ação:* (a) **log de auditoria** de cada chamada de tool — curto
  prazo; (b) **identidade por usuário** via OAuth nativo — projeto agendado
  (mesma entrega que aposenta a rota secreta).

### 🟡 Médio
- **[PLANEJADO] Segredo na URL nos logs de acesso do Apache.** Os logs do VPS são
  legíveis apenas por root/dono da conta (não públicos), o que limita a exposição
  ao seu círculo de admins. *Ação definitiva:* OAuth nativo (remove a rota
  secreta) — projeto agendado.
- **[OPCIONAL] Sem rate-limit no endpoint HTTPS público.** cPHulk protege só o SSH.
  Entropia do token (256 bits) torna brute force inviável mesmo sem lockout — o
  ganho de um rate-limit é marginal (reduzir ruído de bots). *Ação adiada:* se
  desejado, regra no csf/lfd existente do cPanel (não instalar fail2ban — risco
  de conflito de firewall em produção).
- **[RESOLVIDO 2026-06-11] `.env` em texto puro.** ACL endurecida: removido o
  acesso de `BUILTIN\Users`; agora só SYSTEM, Administrators e o dono leem.

### 🔵 Intrínseco / governança
- **Processamento na nuvem da Anthropic (NÃO eliminável por código).** Os
  resultados das consultas trafegam para o Claude quando ele processa a pergunta.
  Isso é inerente a usar uma IA em nuvem — só desaparece trocando por um modelo
  self-hosted (contradiz a escolha do produto). *Tratamento:* decisão de negócio
  via termos contratuais da Anthropic (ex.: zero-retention/Enterprise), não um
  patch técnico. Item para a diretoria ratificar conscientemente.

## Controles já implementados (positivos)
- SQL 100% parametrizado (`%s`, inclusive `LIKE`/`LIMIT`); `GROUP BY` por whitelist
  (sem interpolação de input) — sem superfície de SQL injection.
- Token comparado com `compare_digest` (anti-timing); boot recusa sem token.
- Proteção anti-DNS-rebinding ligada (`allowed_hosts`/`allowed_origins`).
- Tools somente-leitura; usuário MySQL somente-leitura (após o fix).
- Chave do túnel restrita a `port-forwarding` + usuário `nologin`; backend só no
  loopback do VPS; nenhuma porta de entrada aberta na VM; TLS válido (Let's Encrypt).

## Próximas ações (sem nada "aceito e esquecido")
Curto prazo (rápido, alto valor):
- [x] **Restringir `ambi_ro` ao IP de saída da VM** (`138.186.1.166`) — feito
  2026-06-11 via `RENAME USER ... TO 'ambi_ro'@'138.186.1.166'`. O banco só aceita
  conexão vinda da VM; o acesso dos diretores (HTTPS público) não é afetado.
  *Caveat:* se o IP de saída da VM mudar, atualizar o host do usuário (1 comando).
- [x] **Log de auditoria** de cada chamada de tool — feito 2026-06-11 (decorator
  `auditar` no `servidor.py`; loga `TOOL <nome> args=<filtros>` no log do serviço).
  Ativa após restart. O "quem" (usuário) virá com OAuth.
- [~] fail2ban — **OPCIONAL / baixa prioridade (recomendado adiar).** Cobre
  força-bruta, mas o token de 256 bits já torna isso inviável; ganho real é só
  reduzir ruído de bots. fail2ban não está instalado e o VPS é cPanel (já roda
  csf/lfd) — instalar um 2º daemon de firewall em produção arrisca conflito.
  Se for fazer, usar o csf/lfd existente, não fail2ban. Log a vigiar (HTTPS):
  `/etc/apache2/logs/domlogs/mcp.grupoamb.app.br-ssl_log`.

Projeto agendado (fecha 2 itens estruturais de uma vez):
- [ ] **OAuth nativo no MCP server** → dá identidade por usuário E remove a rota
  secreta da URL. Recomendado antes de ampliar além do piloto.

Coordenação externa:
- [ ] Rotacionar a senha do `wwgrup_admin` (exposta no histórico) — alinhar com o
  responsável pelo ETL da camada gold, que também a usa.

Decisão da diretoria:
- [ ] Ratificar (ou tratar via contrato) o processamento na nuvem da Anthropic.

Concluído: read-only MySQL · rotação token/segredo · cap de `limite` · ACL do `.env`.
