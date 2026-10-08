# Contas: cadastro, confirmação de e-mail, senha e dados pessoais

Data: 08/10/2026. Vale para o modo nuvem (`STUDIO_DEPLOYMENT_MODE=cloud`, ver `docs/CLOUD_MODE.md`).
A instalação local continua entrando com o token do operador; nada desta página muda o modo local.

## O que a pessoa vê

| Fluxo | Como funciona |
| --- | --- |
| Cadastro | E-mail, senha (12 a 256 caracteres), aceite dos Termos e da Política de Privacidade e o desafio Turnstile. A conta já entra no Studio, mas só pode ler: enviar, importar e editar vídeos fica bloqueado (`EMAIL_NOT_VERIFIED`) até o e-mail ser confirmado. Um aviso no topo oferece "Reenviar e-mail". |
| Confirmar e-mail | Link de uso único, válido por 24 h (`STUDIO_EMAIL_VERIFICATION_HOURS`). A página `/conta/confirmar` confirma ao abrir. Reenviar cancela o link anterior (no máximo 3 por hora). |
| Esqueci minha senha | Na tela de entrada. A resposta é sempre a mesma, exista ou não a conta, e o trabalho acontece depois da resposta (o tempo também não revela). Link de uso único, válido por 30 min (`STUDIO_PASSWORD_RESET_MINUTES`). Limite: 3 pedidos por hora por e-mail e 10 por endereço IP. |
| Redefinir a senha | `/conta/redefinir`: nova senha duas vezes. Uma senha fraca não gasta o link. Ao redefinir, todas as sessões abertas terminam, as tentativas erradas de login são zeradas e um aviso é enviado por e-mail. |
| Trocar a senha (logado) | "Minha conta". Pede a senha atual; este navegador continua conectado e os outros saem. Aviso por e-mail. |
| Trocar o e-mail | "Minha conta". Pede a senha atual e envia um link para o endereço novo; a resposta é a mesma se o endereço já estiver em uso. Só depois de abrir o link (`/conta/novo-email`, com botão de confirmar) o e-mail muda; todas as sessões terminam e o endereço antigo recebe um aviso. |
| Baixar meus dados | "Minha conta" → arquivo JSON com tudo o que guardamos (conta, plano e uso, e por projeto as configurações, vídeos, transcrições, cortes com todas as revisões, músicas e processamentos). Nunca contém a senha. No máximo 3 por dia. |
| Excluir minha conta | "Minha conta" → senha atual e a palavra `EXCLUIR`. A conta é desativada na hora (todas as sessões terminam), os processamentos em andamento recebem pedido de parada e um aviso é enviado. Em seguida o serviço apaga cada projeto (arquivos e registros) e anonimiza a conta. O mesmo e-mail pode se cadastrar de novo depois. |

## Como foi feito

- **Links:** 32 bytes aleatórios (43 caracteres). Só um HMAC do link fica no banco (`account_tokens`), com
  chave derivada de `STUDIO_SESSION_SECRET`: uma cópia do banco não gera links válidos. Cada link vale
  uma vez, até expirar, só para a sua finalidade e só enquanto a conta estiver ativa e com a mesma
  "época de sessão". Toda recusa tem a mesma resposta (`TOKEN_INVALID`).
- **Sessões:** o cookie assinado guarda a conta, a época (`users.session_epoch`) e o token CSRF. Trocar
  a senha ou o e-mail aumenta a época e encerra todas as sessões anteriores. Sessões emitidas antes desta
  versão (sem época) continuam válidas.
- **Links por e-mail:** o token vai no fragmento da URL (`#token=`), que o navegador não envia ao
  servidor, e a página o apaga da barra de endereço assim que o lê.
- **E-mails:** a API só põe na fila (Celery, fila `mail`) um pedido validado; o worker `mail`
  (`workers/mail/`) monta a mensagem em português e envia por SMTP com TLS. Ele é o único serviço com a
  senha do SMTP e não tem acesso ao banco. Falhas temporárias são repetidas (até 5 vezes); a mensagem
  nunca é entregue depois que o link venceu. Os logs dizem o tipo e o resultado, nunca o endereço ou o link.
- **Consentimento:** a versão aceita dos Termos (`users.terms_version`, hoje `2026-10-08`) e o momento
  (`users.terms_accepted_at`) ficam registrados.
- **Exclusão em duas etapas:** o pedido marca `users.deletion_requested_at` e desativa a conta; a rotina
  `AccountPurger` (no laço de fundo da API, uma vez por minuto) usa o mesmo serviço de exclusão do
  Studio, que confere cada arquivo e espera os workers confirmarem o cancelamento. Uploads diretos que não
  podem mais terminar são liberados depois que a URL assinada expira. Os registros de uso ficam, sem nada
  que identifique a pessoa, para a contabilidade.
- **Migrações:** `0007_account_security` (confirmação, épocas, links; contas existentes ficam
  confirmadas na data de criação) e `0008_account_lifecycle` (consentimento e pedido de exclusão).

## Configuração (modo nuvem)

A API não inicia se o cadastro estiver aberto sem e-mail (`CLOUD_REQUIRES_EMAIL`), se os links não
apontarem para HTTPS (`CLOUD_REQUIRES_PUBLIC_BASE_URL`) ou sem o Turnstile (`CLOUD_REQUIRES_CAPTCHA`).

```bash
STUDIO_DEPLOYMENT_MODE=cloud
STUDIO_REGISTRATION_MODE=open
STUDIO_EMAIL_ENABLED=true
STUDIO_PUBLIC_BASE_URL=https://app.seudominio.com.br
STUDIO_MAIL_FROM=ClipStudio <no-reply@seudominio.com.br>
# Resend (SMTP): crie a chave no painel e confirme o domínio (SPF, DKIM e DMARC).
STUDIO_SMTP_HOST=smtp.resend.com
STUDIO_SMTP_PORT=465
STUDIO_SMTP_SECURITY=ssl
STUDIO_SMTP_USERNAME=resend
STUDIO_SMTP_PASSWORD=<chave da Resend>
# Cloudflare Turnstile: crie um widget para o domínio do site.
STUDIO_TURNSTILE_SITE_KEY=<chave pública>
STUDIO_TURNSTILE_SECRET_KEY=<chave secreta>
```

Subir com o worker de e-mail e a saída de rede da API para o Turnstile:

```bash
docker compose -f docker-compose.yml -f docker-compose.cloud.yml --profile mail up -d
```

O primeiro administrador continua sendo criado no terminal (a conta já nasce confirmada):

```bash
python -m backend.cli.accounts --email admin@seudominio.com.br --role admin
```

**Antes de abrir o site:** completar os campos entre colchetes de `/termos` e `/privacidade` (razão
social, CNPJ, endereço, contatos, encarregado de dados, foro) e pedir a revisão de um advogado.

## Testes com e-mails de verdade (Mailpit)

O perfil `mailtest` sobe o Mailpit, que recebe todos os e-mails sem enviá-los a ninguém (caixa em
http://127.0.0.1:8025). Aponte o worker para ele com `STUDIO_SMTP_HOST=mailpit`, `STUDIO_SMTP_PORT=1025` e
`STUDIO_SMTP_SECURITY=none` (aceito somente para esse host).

## Testado

| Teste | O que cobre |
| --- | --- |
| `tests/unit/test_account_flows.py` | cadastro e confirmação, link usado/expirado/de outra finalidade/malformado, reenvio substitui o anterior e tem limite, CAPTCHA obrigatório e indisponível, "esqueci" com resposta igual para e-mail existente/inexistente/desativado, maiúsculas e espaços, limites por e-mail e por IP, redefinição encerra sessões e zera tentativas, senha fraca não gasta o link, link de outra conta só muda a conta dona, troca de senha e de e-mail, CSRF, origem, sessões antigas, cabeçalhos de segurança, exigências do modo nuvem |
| `tests/unit/test_account_data.py` | consentimento obrigatório e registrado, exportação completa e só da própria conta, limite diário, exclusão com senha e palavra, objetos do S3 realmente apagados (moto), espera por processamentos em andamento, e-mail livre depois |
| `tests/unit/test_mail_worker.py` | mensagens em português, link no fragmento, HTML escapado, pedidos inválidos recusados (inclusive tentativa de injetar cabeçalho), TLS e login, falhas temporárias e definitivas, logs sem endereço nem link |
| `tests/integration/test_postgres.py` | migrações 0007/0008 iguais aos modelos e reversíveis; links com trava de linha no PostgreSQL real |
| Frontend (`accounts-ui`, `account-security-proxy`) | "Esqueci minha senha", Turnstile, aceite dos Termos, páginas dos links (token removido da URL, botão para trocar e-mail), "Minha conta", exportação e exclusão, token CSRF, rotas do proxy |
