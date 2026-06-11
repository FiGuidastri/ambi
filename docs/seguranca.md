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
  Recomendado também restringir `ambi_ro` à origem fixa (`138.186.1.166`) em vez
  de `@%`, e/ou fechar 3306 à internet.

### 🟠 Alto
- **[PENDENTE] Rotacionar bearer token e segredo da URL.** Ambos circularam em
  texto durante a implantação (curls/logs). Gerar novos antes da divulgação ampla.
  Lugares a atualizar: `.env` (token), `proxy.conf` do VPS (segredo + token),
  conector do Claude (URL).
- **[RESOLVIDO] Sem teto no `limite`.** Parâmetro vinha de input não confiável e ia
  direto pro `LIMIT`. Adicionado `_capar()` no servidor.py (1..500). Requer
  restart do serviço para valer.
- **[ACEITO no piloto] Acesso tudo-ou-nada.** Um token = leitura de todos os dados
  comerciais (clientes, preços, margens, faturamento) no escopo BAG. Sem identidade
  por usuário, sem trilha de auditoria. Revisar ao escalar além do piloto.

### 🟡 Médio
- **[ACEITO] Segredo na URL aparece nos logs de acesso do Apache** e na config do
  conector. Cura definitiva: OAuth nativo no MCP server (backlog).
- **[PENDENTE] Sem rate-limit no endpoint HTTPS público.** cPHulk protege só o SSH.
  Entropia do token torna brute force inviável, mas não há lockout/alerta em 401s.
  Avaliar fail2ban no Apache do VPS.
- **[PENDENTE] `.env` em texto puro** legível por qualquer processo sob o usuário da
  VM. Pós-fix crítico o dano cai muito; ainda assim restringir ACL do `.env`.

### 🔵 Baixo / informativo
- **Governança de dados:** resultados das consultas (nomes, valores, margens)
  trafegam para a nuvem da Anthropic quando o Claude processa. Garantir cobertura
  contratual/política conforme o uso crescer.
- **Sem log de auditoria** de invocações de tool (quem perguntou o quê, quando).

## Controles já implementados (positivos)
- SQL 100% parametrizado (`%s`, inclusive `LIKE`/`LIMIT`); `GROUP BY` por whitelist
  (sem interpolação de input) — sem superfície de SQL injection.
- Token comparado com `compare_digest` (anti-timing); boot recusa sem token.
- Proteção anti-DNS-rebinding ligada (`allowed_hosts`/`allowed_origins`).
- Tools somente-leitura; usuário MySQL somente-leitura (após o fix).
- Chave do túnel restrita a `port-forwarding` + usuário `nologin`; backend só no
  loopback do VPS; nenhuma porta de entrada aberta na VM; TLS válido (Let's Encrypt).

## Próximas ações recomendadas (ordem)
1. Rotacionar token + segredo da URL (antes da diretoria).
2. Restart do `ambi-mcp-server` para ativar o cap de `limite`.
3. Restringir `ambi_ro` ao IP de saída e/ou fechar 3306 à internet.
4. (Backlog) OAuth nativo; fail2ban; ACL do `.env`; log de auditoria de tools.
