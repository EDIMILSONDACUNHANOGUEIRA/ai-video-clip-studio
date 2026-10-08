# Segurança do site: o que foi verificado, o que foi corrigido e o que falta

Data: 08/10/2026. Escopo: o site em modo nuvem (contas, navegador, API, workers e imagens Docker). O modo
local (um operador, endereço 127.0.0.1) mantém o comportamento anterior.

## Resumo

| Área | Situação encontrada | O que foi feito | Testes |
| --- | --- | --- | --- |
| XSS | O React já escapa o texto; nenhum `dangerouslySetInnerHTML`; respostas da API em JSON. Faltava uma política de conteúdo (CSP). | CSP por requisição com *nonce* (`script-src 'self' 'nonce-…' 'strict-dynamic'`, sem `unsafe-inline` para scripts), `frame-ancestors 'none'`, `object-src 'none'`; toda resposta da API repassada pelo site vem com `sandbox`; links externos aceitam só http(s); e-mails escapam todo valor. | `accounts-ui` (títulos, ganchos e motivos com `<img onerror>` e `<script>`), `account-security-proxy` (CSP), verificação em servidor real: 8 de 8 scripts com o nonce da requisição |
| CSRF | Cookie `SameSite=Strict` e exigência de `Origin` nas escritas autenticadas. | Token CSRF por sessão exigido em toda escrita no modo nuvem (`X-CSRF-Token`); `Origin` também obrigatório nos formulários públicos (entrar, cadastrar, links por e-mail). | `test_account_flows` |
| Cabeçalhos | O site já mandava `nosniff`, `X-Frame-Options`, `Referrer-Policy` e `Permissions-Policy`. | API: `nosniff`, `DENY`, `no-referrer`, `Cross-Origin-Resource-Policy`, CSP e `no-store` no JSON, HSTS com cookies seguros. Site: CSP, `Cross-Origin-Opener-Policy`, HSTS no modo nuvem. | `test_account_flows`, `account-security-proxy` |
| Força bruta e abuso | Só a entrada tinha limite (5 erros por conta em 15 min). | Limites por conta, por e-mail e por endereço IP em entrar, cadastrar, "esqueci", redefinir, confirmar, reenviar, trocar senha e e-mail, uploads, importação por link, exportação e exclusão; limite de borda no gateway para `/v1/auth/`; Turnstile no cadastro e no "esqueci" (sem resposta da Cloudflare, recusa). | `test_account_flows` (limites e CAPTCHA) |
| Download por link (SSRF) | Já bem protegido: só links canônicos do YouTube e do Vimeo; cada salto, inclusive redirecionamentos, exige HTTPS na porta 443 e endereços públicos (bloqueia 127.0.0.0/8, 10/8, 172.16/12, 192.168/16, 169.254/16 dos metadados de nuvem, IPv6 local e IPv4 embutido); conexão presa ao IP validado (sem *DNS rebinding*); até 6 redirecionamentos; limites de tamanho, duração e tempo; sem cookies nem credenciais repassados. | Contêiner opcional `download_fetcher`: o yt-dlp roda sem nenhuma credencial (banco, Redis, armazenamento), alcançável só pelo worker de download; o arquivo só é aceito com o tamanho e o SHA-256 anunciados. | `test_imports`, `test_assets` (existentes), `test_isolated_download` |
| Uploads | Extensão, tipo e assinatura real do arquivo nos dois caminhos (upload direto e conclusão do upload assinado); quarentena e validação com ffprobe no worker antes de liberar; limite de bytes contado no fluxo; músicas só WAV/MP3; imagens de marca só PNG/JPEG (sem SVG); workers com sistema de arquivos só leitura, sem privilégios e com limites de CPU e memória. | Limite de uploads por conta. | existentes + `test_route_isolation` |
| Isolamento entre contas (IDOR) | Cada rota filtra pelo dono no banco. | Teste que chama as ~55 rotas com id de recurso (todos os métodos) e os ids dentro do corpo, como outra conta, com corpos e arquivos válidos para que a recusa venha da checagem de dono. Nenhuma rota respondeu com sucesso e nenhuma resposta continha dados da outra conta. | `test_route_isolation` |
| Segredos | `.env` fora do Git; logs já mascaravam segredos. | Teste que procura formatos de chaves (Stripe, Resend, AWS, GitHub, Google, Slack, Turnstile, chaves privadas) no repositório; CI com gitleaks no histórico, pip-audit nos *locks* e pnpm audit; segredos entregues só ao serviço que os usa (Turnstile → API; SMTP → worker de e-mail, que não tem acesso ao banco). | `test_repository_hygiene`, `.github/workflows/ci.yml` |
| LGPD | Não havia termos, política, exportação nem exclusão de conta. | Termos de Uso, Política de Privacidade, registro do aceite, "Baixar meus dados" e "Excluir minha conta" (`docs/ACCOUNTS.md`). | `test_account_data` |

## Requisitos de operação antes de abrir o site

1. **Endereço real do visitante.** Com a Cloudflare na frente, monte no gateway um `realip.conf` com as
   faixas de IP da Cloudflare (`set_real_ip_from …`) e `real_ip_header CF-Connecting-IP;`. Sem isso, os
   limites por IP contariam os endereços da Cloudflare e bloqueariam pessoas que não têm nada a ver.
2. **Só o site é público.** Na nuvem, publique apenas a porta 443 do site. A porta 8081 do gateway (API
   direta) e os demais serviços ficam na rede interna.
3. **HTTPS** em tudo (certificado na Cloudflare ou no gateway). O modo nuvem já recusa origens sem HTTPS.
4. **Chaves:** Turnstile do domínio; Resend com o domínio verificado (SPF, DKIM e DMARC) para os e-mails
   não caírem no spam; `STUDIO_SESSION_SECRET` forte e exclusivo da produção.
5. **Registros de acesso por 6 meses** (Marco Civil da Internet, art. 15): hoje o gateway não grava
   *access log*. Configure a coleta (data, hora e IP) em armazenamento com acesso restrito, como a
   Política de Privacidade descreve.
6. **Backups** criptografados do PostgreSQL e bucket privado.
7. **Revisão jurídica** dos Termos e da Política (os campos entre colchetes precisam ser preenchidos).
8. **Download isolado:** em produção, ligue o `download_fetcher` (perfil `isolated-download`,
   `STUDIO_DOWNLOAD_FETCHER_URL=http://download_fetcher:8090` e um token de 32+ caracteres).

## Riscos que continuam e o que depende de teste de invasão externo

- **Leitores de mídia** (FFmpeg, yt-dlp) são programas grandes que processam arquivos de terceiros. Eles
  rodam isolados e com limites, mas uma falha nova neles é possível: mantenha as imagens atualizadas e
  inclua testes com arquivos malformados (*fuzzing*) no teste de invasão.
- **Estilos inline** (`style-src 'unsafe-inline'`) continuam permitidos, porque a interface usa estilos
  em atributos. Scripts não.
- **O cadastro diz se um e-mail já tem conta** (`EMAIL_TAKEN`). Isso é atenuado pelo CAPTCHA e pelos limites
  por IP; o "esqueci minha senha" e a troca de e-mail não revelam.
- **Links nos e-mails** passam pela fila (Redis, rede interna, com senha) enquanto aguardam envio.
- **Cobrança e cotas** (Parte D) ainda não existem e precisarão de revisão própria (webhooks, abuso do
  plano gratuito).
- **Para a empresa de teste de invasão:** fluxos de conta (tempo de resposta, enumeração, sessões),
  regras de negócio (cotas, exclusão), upload e processamento de mídia, tentativas de contornar a proteção
  do download por link, configuração da nuvem (rede, bucket, permissões, segredos) e resistência a
  sobrecarga (com a Cloudflare na frente).

## Como verificar

```bash
python -m pytest tests/unit -q
cd apps/web && pnpm exec tsc --noEmit && pnpm test && pnpm build
```

No GitHub, `.github/workflows/ci.yml` roda tudo isso, mais gitleaks, pip-audit e pnpm audit, a cada envio
para a `main` e em cada pull request.
