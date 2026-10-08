# Modo nuvem, contas, cotas, saúde e logs (Fase 6)

Data: 07/10/2026. O mesmo código atende dois modos, escolhidos por `STUDIO_DEPLOYMENT_MODE`:

| | `local` (padrão) | `cloud` |
| --- | --- | --- |
| Entrada | token do operador | e-mail e senha de cada conta |
| Armazenamento | pasta local ou S3 | S3 compatível (obrigatório) |
| Chaves dos objetos | `sources/…`, `artifacts/…` (como sempre) | `users/{conta}/projects/{projeto}/…` |
| Cotas | nenhuma (o uso aparece só para acompanhamento) | por plano, checadas antes de enfileirar |
| Logs | texto | JSON, uma linha por evento |
| Gerenciar modelos e caches | o operador | só contas `admin` |

A instalação local continua exatamente como antes; nada muda até alguém ligar o modo nuvem.

## O que o modo nuvem exige

A API não inicia (erro `CLOUD_CONFIGURATION_INVALID` com a lista) se faltar algum destes itens:

- `STUDIO_STORAGE_BACKEND=s3` (bucket privado);
- `STUDIO_COOKIE_SECURE=true` e todas as origens em HTTPS;
- hosts públicos em `STUDIO_ALLOWED_HOSTS` (não só `localhost`);
- chaves por conta (`STUDIO_STORAGE_KEY_LAYOUT=user`, o padrão do modo nuvem);
- com cadastro aberto: o worker de e-mail (`STUDIO_EMAIL_ENABLED=true`), o endereço público em HTTPS
  (`STUDIO_PUBLIC_BASE_URL`) e o Cloudflare Turnstile (ver `docs/ACCOUNTS.md`).

## Contas

- Senhas guardadas só como hash scrypt com sal (biblioteca padrão do Python, resistente a força bruta
  em GPU). Mínimo de 12 caracteres.
- A entrada responde igual para e-mail desconhecido, senha errada e conta desativada, gasta o mesmo
  tempo nos três casos e bloqueia a conta por 15 minutos após 5 erros (`STUDIO_LOGIN_MAX_ATTEMPTS`,
  `STUDIO_LOGIN_WINDOW_SECONDS`). Sem o Redis para contar as tentativas, a entrada é recusada.
- A sessão é um cookie assinado, HTTP-only, `SameSite=Strict` e `Secure`, que guarda o id da conta, a
  época da sessão e o token CSRF. Toda requisição confere no banco que a conta existe, está ativa e está
  na mesma época; desativar a conta, trocar a senha ou o e-mail derruba as sessões na hora. Toda escrita
  exige o token CSRF da sessão (`docs/SECURITY.md`).
- Confirmação de e-mail, "esqueci minha senha", troca de senha e de e-mail, exportação dos dados e
  exclusão da conta: `docs/ACCOUNTS.md`.
- No modo nuvem o token do operador não autentica nada.
- Cadastro fechado por padrão (`STUDIO_REGISTRATION_MODE=closed`). O primeiro administrador é criado
  dentro do contêiner da API, com a senha digitada duas vezes no terminal:

```bash
python -m backend.cli.accounts --email admin@exemplo.com --role admin
```

## Isolamento

Cada projeto pertence a uma conta e toda rota filtra pelo dono no banco; outra conta recebe 404. As
chaves novas ficam sob `users/{conta}/projects/{projeto}/` e o worker não consegue gravar fora do
prefixo do próprio job (a chave final é montada pelo serviço de jobs a partir do dono no banco). Os
painéis contam só o que é da conta (incluindo os processamentos ativos). Testes cobrem projetos,
vídeos, jobs, cortes, músicas, prévia de exclusão, upload, upload assinado e o painel Espaço.

Objetos antigos, de antes do modo nuvem, podem ir para o novo formato sem apagar nada:

```bash
python -m backend.cli.storage_layout            # prévia
python -m backend.cli.storage_layout --apply    # copia, confere SHA-256 e aponta a linha para a nova chave
```

Os objetos antigos continuam onde estavam; removê-los é uma decisão separada.

## Planos e cotas

Tabelas `plans`, `user_quotas` (plano de cada conta e exceções) e `usage_records` (uso medido). Não há
cobrança. Planos criados pela migração: `local` (sem limites) e `free` (5 GB, 60 min de
renderização, 10 min de GPU e 3 gerações com IA por período de 30 dias).

| Limite | Checado em | Registrado quando |
| --- | --- | --- |
| Armazenamento | uploads (vídeo, upload assinado, música, recursos, marca), downloads e recursos | (é o total atual) |
| Minutos de renderização | criação do job de render | o render termina (tempo do job) |
| Minutos de GPU | antes de cada operação: esgotado → roda na CPU (`GPU_QUOTA_EXCEEDED`) | o job termina (tempo real na GPU) |
| Gerações com IA | criação do job generativo | a geração termina |

As checagens rodam na mesma transação que admite o trabalho, com a linha da conta travada; o uso é
gravado na mesma transação que publica o resultado, então uma tentativa repetida nunca conta duas
vezes. O painel Espaço mostra o plano e o uso do período.

## Saúde e painel Serviços

- `/health/api`, `/health/database`, `/health/redis`, `/health/storage`, `/health/cpu-worker`,
  `/health/cpu-light-worker`, `/health/io-worker`, `/health/hyperframes`, `/health/gpu`,
  `/health/comfy`, `/health/ollama` e `/health/models`: respondem só `ok`, `degraded`, `down` ou
  `disabled` (HTTP 503 quando `down`), com cache de 5 segundos. Servem para balanceador e monitor.
- Cada papel de worker publica um sinal de vida a cada 30 s; o worker de processamento também diz se o
  Ollama responde com o modelo configurado (é ele quem alcança o Ollama).
- O botão **Serviços** no topo mostra cada serviço, se é essencial ou opcional e o motivo, incluindo a
  alternativa (GPU fora → CPU; ComfyUI fora → B-roll tradicional; Ollama fora → regras).

## Cancelamento

O botão **Cancelar processamento** (painel de processamento) para o job na próxima etapa, limpa os
temporários da tentativa e preserva a fonte e as revisões anteriores. É o mesmo mecanismo usado pela
exclusão de projetos, agora disponível para qualquer job.

## Modo de edição

No editor: **Normal** (FFmpeg), **Pro** (recursos profissionais) e **Generativo** (B-roll com IA). Cada
modo inclui o anterior; o que não está disponível fica desabilitado com o motivo, e o editor abre no
modo mais completo disponível. Se a disponibilidade não puder ser lida, nada é escondido.

## Logs

Em JSON (padrão no modo nuvem): `ts`, `level`, `logger`, `service`, `message` e, quando conhecidos,
`job_id`, `user_id`, `project_id`, `worker`, `phase`, `duration_ms`, `provider`, `model` e `status`.
Cada job termina com uma linha `job finished` com o status e a duração. Em qualquer formato, antes de
escrever: valores secretos da configuração, tokens Bearer, `password=`/`token=`/`api_key=`, credenciais
dentro de URLs e parâmetros de URLs assinadas viram `[REDACTED]`, e rastros de exceção (que podem ter
caminhos ou senhas de conexão) viram só o tipo do erro.

## Testado

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

