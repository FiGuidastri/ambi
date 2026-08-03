# Acesso externo ao MCP server (item 1.4)

> Decisão de arquitetura sobre como expor o MCP server ao Claude Cowork.
> Registra a escolha atual, a questão de custo e os planos de migração.

## Objetivo

Expor o MCP server (`localhost:8011`, na VM) ao **Claude Cowork** (nuvem) por
uma **URL HTTPS estável e autenticada**, sem abrir portas de entrada na VM e sem
depender de IP fixo da VM.

## Decisão atual: Plano C — túnel reverso SSH para o VPS próprio

> O Tailscale foi DESCARTADO em 2026-06-10: a rede corporativa bloqueia
> `*.tailscale.com` por DPI (TCP conecta, handshake TLS é resetado pelo SNI).
> Sem alcançar `controlplane.tailscale.com`, o Tailscale não opera. Detalhes na
> seção "Histórico".

- A VM abre túnel SSH **reverso outbound** para o VPS HostGator
  (`grupoamb.app.br` = 162.240.96.161, SSH na porta **22022** — confirmado
  alcançável da VM em 2026-06-10).
- No VPS, um proxy (Apache/cPanel ou Caddy) serve `mcp.grupoamb.app.br` em
  HTTPS (Let's Encrypt) e repassa para a ponta local do túnel.
- **DNS:** apenas ADICIONA o subdomínio `mcp.grupoamb.app.br → 162.240.96.161`
  no DNS atual (aditivo, sem migração, risco baixíssimo).
- Proteção de aplicação: o `MCP_BEARER_TOKEN` continua obrigatório no `/mcp`.
- Por que escapa do bloqueio DPI: o destino é o PRÓPRIO servidor da empresa,
  não um domínio de provedor de VPN reconhecido pelo firewall.

## Plano A (descartado) — Tailscale Funnel

Mantido como referência caso a rede mude (ex.: liberação no firewall).

## Questão de custo do Tailscale (se voltar a ser viável)

- **Plano Personal (grátis)** cobre tecnicamente: até 100 dispositivos, 3
  usuários, Funnel incluído, HTTPS grátis, até 3 portas. **Não há risco de corte
  técnico** — tecnicamente roda de graça por tempo indeterminado.
- **O gatilho de pagamento é o uso COMERCIAL, não um limite.** O plano Personal
  é destinado a uso individual/não-comercial. Como o AMBI é um sistema de
  **produção de empresa** (Grupo AMB), o caminho licenciado é um plano de
  negócio: **Starter ≈ US$ 6/usuário/mês**, podendo começar com **1 assento
  (~US$ 6/mês)**.
- **Plano de ação:** começar no grátis para montar e validar; **orçar ~US$ 6/mês**
  para regularizar a licença quando virar operação séria.
- **Reavaliar quando:** precisar de mais usuários/ACLs, houver exigência de
  compliance/contrato, ou se a URL `ts.net` (sem marca própria) incomodar.

## Plano B — migração futura para Cloudflare (named tunnel)

Caso se queira sair do Tailscale (URL com marca própria, evitar a questão de
licença comercial, etc.):

- **Cloudflare-2 (recomendada se for pra Cloudflare):** registrar um **domínio
  separado** só para a infra (~US$ 10–15/ano) e colocá-lo no Cloudflare. **Risco
  ZERO ao `grupoamb.app.br`.** URL tipo `mcp.ambi-infra.com`.
- **Cloudflare-1 (NÃO recomendada):** migrar os *nameservers* do
  `grupoamb.app.br` para o Cloudflare. **RISCO REAL:** é preciso replicar todos
  os registros **antes** de virar os NS e marcar os serviços não-web como
  **DNS-only (nuvem cinza)**, senão quebram:
  - **MySQL `grupoamb.app.br:3306`** (usado pelo `erp/`) — se ficar *proxied*,
    **QUEBRA** (Cloudflare grátis não faz proxy de TCP arbitrário).
  - **E-mail** (registro MX, A do mailserver, TXT de SPF/DKIM/DMARC) — se
    *proxied*, **QUEBRA**.
  - Há janela de propagação ao trocar os nameservers.
- Em ambas, o `cloudflared` roda como serviço NSSM, é outbound e não abre
  firewall.

## Detalhes do Plano C (escolhido)

- Túnel: `autossh -R` da VM até `grupoamb.app.br:22022` (outbound; sobrevive a
  IP dinâmico da VM). Registrar como serviço NSSM `ambi-tunel`.
- Autenticação do túnel: chave SSH dedicada, restrita no `authorized_keys` do
  VPS (sem shell, só port-forward).
- Proxy no VPS: depende de o VPS ser cPanel/WHM (usar Apache/ProxyPass) ou root
  puro (Caddy). As portas 80/443 do VPS já respondem (site no ar).
- **Custo:** zero adicional. URL na própria marca (`mcp.grupoamb.app.br`).
- **Contra:** mais peças para manter (túnel + proxy + certificado).
- **Divisão de execução:** o lado VM é executado pelo Claude Code; o lado VPS é
  executado pelo desenvolvedor (credenciais do VPS não passam pelo assistente).

## Runbook — problemas já vistos e suas correções

| Sintoma | Causa | Correção |
|---------|-------|----------|
| 502 Proxy Error no Apache | ssh.exe do Windows resolvia `localhost` para `::1` (IPv6); uvicorn escuta só IPv4 | Destino do `-R` explícito: `127.0.0.1:8011` (já corrigido no instalar_tunel.ps1) |
| 421 "Invalid Host header" no /mcp | Proteção anti-DNS-rebinding do SDK MCP não conhecia o host público | `MCP_HOST_PUBLICO` no .env + `transport_security` no servidor.py |
| "bad permissions" da chave no log do túnel | Serviço roda como SYSTEM: o OpenSSH exige dono SYSTEM/Administrators e ACL só com SYSTEM/Administrators | `takeown /F <chave> /A` + `icacls /inheritance:r`, ACEs só SYSTEM:(R) e Administrators:(R) |
| "Connection reset" na 22022 em loop | Proteção anti-força-bruta do VPS após falhas repetidas de auth (loop do NSSM com chave quebrada) | Corrigir a causa da falha de auth; bloqueio expira sozinho. Se urgente: `whmapi1 flush_cphulk_login_history_for_ips ips-0=<IP>` (cPHulk pode não ser a origem — verificar). Whitelist do IP da empresa foi avaliada e adiada (trade-off registrado em conversa: desabilita rate-limit para toda a rede interna) |
| Renovação AutoSSL do subdomínio falhar no futuro | Proxy interceptando `/.well-known` | Já prevenido: `ProxyPass /.well-known !` no proxy.conf |
| Conector do Claude: "Não foi possível registrar no serviço de login" | O conector customizado do Claude só suporta OAuth ou sem-auth — não tem campo de header Bearer; ao receber 401 ele tenta registro OAuth, que o servidor não oferece | Rota secreta no proxy: `<Location /c/SEGREDO/>` com `RequestHeader set Authorization` injetando o bearer; o conector usa a URL secreta sem auth. O segredo fica na URL (logs do Apache local) — trade-off aceito. **Complemento (03/08):** mesmo com a URL certa o erro voltava porque as sondas de OAuth do cliente (`/.well-known/*`, `/register`, `/404.shtml` do Apache) recebiam **401** do middleware e o cliente insistia no fluxo OAuth; o `servidor.py` agora responde **404** a qualquer rota fora `/mcp` e `/health`, e a sonda desiste limpa. Melhoria futura: OAuth nativo no MCP server |
| Conector dá 401 na URL secreta; no log da VM o request chega com o path `/c/<algo>/mcp` **cru** e sem header (visto 03/08) | **Segredo da URL ≠ bearer token.** Ao (re)configurar o conector, usou-se o `MCP_BEARER_TOKEN` (do `.env` da VM) no path em vez do **segredo da URL** (que só existe no `proxy.conf` do VPS). O path errado não casa com o `<Location /c/<segredo>/>`, cai no catch-all `ProxyPass /` e chega cru na VM → 401 | URL do conector: `https://mcp.grupoamb.app.br/c/<SEGREDO>/mcp`, sem auth/OAuth. O segredo se consulta no VPS: `cat /etc/apache2/conf.d/userdata/ssl/2_4/wwgrup/mcp.grupoamb.app.br/proxy.conf`. Diagnóstico rápido: path cru no log da VM = URL errada no conector; include caído se descarta com `httpd -t -D DUMP_INCLUDES \| grep mcp`. Validar: initialize na URL secreta **sem** header → 200 |

## Componentes implantados (2026-06-10)

- VPS: subdomínio `mcp.grupoamb.app.br` (cPanel, AutoSSL/Let's Encrypt), include
  `/etc/apache2/conf.d/userdata/{ssl,std}/2_4/wwgrup/mcp.grupoamb.app.br/proxy.conf`
  (ProxyPass → 127.0.0.1:18011, flushpackets=on), usuário `ambitunel`
  (nologin, chave `restrict,port-forwarding`).
- VM: serviço NSSM `ambi-tunel` (ssh.exe nativo, `-R 127.0.0.1:18011:127.0.0.1:8011`,
  porta 22022, keepalive 30s, restart 5s), chave em `C:\ambi\tunel\` (dono
  Administrators, ACL SYSTEM/Administrators).
- Validado ponta a ponta: /health 200, /mcp 401 sem token, initialize 200 com token.
- Conector Claude Cowork: URL secreta `https://mcp.grupoamb.app.br/c/<segredo>/mcp`
  (sem auth no conector; Apache injeta o bearer). Segredo e token: no proxy.conf
  do VPS e no .env do mcp-server — não versionados.

## Invariantes (valem em qualquer opção)

- O `MCP_BEARER_TOKEN` **sempre** protege o `/mcp` (no `.env`, fora do git).
- O túnel é **sempre outbound** — sem abrir porta de entrada na VM, sem depender
  de IP fixo da VM.
- Trocar de abordagem **não altera o servidor** (`servidor.py`); muda só a camada
  de exposição. O custo de migrar entre Tailscale / Cloudflare / VPS é baixo.

## Histórico

- 2026-06-10 — Escolhido Tailscale Funnel (grátis) para subir rápido sem mexer em
  DNS. Cloudflare descartado no curto prazo por receio de impacto no
  `grupoamb.app.br` (VPS de produção com MySQL e e-mail). Custo comercial do
  Tailscale e rota de migração para Cloudflare registrados aqui.
- 2026-06-10 (mais tarde) — **Tailscale descartado**: diagnóstico mostrou que a
  rede corporativa derruba o handshake TLS para `*.tailscale.com` (DPI por SNI;
  TCP 443 conecta, TLS é resetado — `microsoft.com`/`example.com` OK no mesmo
  teste). MSI 1.98.4 chegou a ser baixado (`C:\ambi\tailscale-setup-*.msi`),
  não instalado. **Escolhido o Plano C** (túnel reverso SSH → VPS próprio):
  SSH do VPS confirmado na porta **22022** (banner ED25519), alcançável da VM;
  saída SSH da rede corporativa funciona (github/gitlab:22 abrem). Cloudflare
  segue como plano B; teste de DPI contra Cloudflare foi inconclusivo.
