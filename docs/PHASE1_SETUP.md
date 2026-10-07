# Fase 1 — execução local e infraestrutura

Esta fase contém API, worker, PostgreSQL e Redis. A interface Web está prevista para a fase 5. Os comandos abaixo são instruções de execução; a existência dos arquivos não comprova que as imagens foram construídas ou que o Compose foi executado.

## Pré-requisitos

- Python 3.12 para executar o gerador de configuração e os testes locais.
- Docker Engine/Desktop com suporte a containers Linux e Docker Compose v2 para executar a infraestrutura descrita.
- Espaço e recursos suficientes para as imagens, volume PostgreSQL e mídia. API e worker têm limites iniciais de 1 GiB/1 CPU e 2 GiB/2 CPUs; isso não é benchmark de capacidade.

As imagens usam tags específicas: `python:3.12.15-slim-bookworm`, `postgres:17.11-alpine3.23` e `redis:7.2.16-alpine3.21`. Foram conferidas na fonte pública de [Python](https://github.com/docker-library/official-images/blob/master/library/python), [PostgreSQL](https://github.com/docker-library/official-images/blob/master/library/postgres) e [Redis](https://github.com/docker-library/official-images/blob/master/library/redis). Tags podem ser reconstruídas; não equivalem a um digest imutável. O lock Python fixa dependências; pacotes Debian da imagem dependem do repositório durante o build. Auditoria de distribuição/licenças e pin por digest continuam pendências antes de publicar a imagem.

## Preparar configuração privada

Na raiz do projeto:

```powershell
python scripts/setup_local.py
docker compose config --quiet
```

O script cria `.env` somente quando ele não existe, sem ler ou sobrescrever uma configuração anterior. Gera senhas do PostgreSQL/Redis, token local, chave de sessão e UUID do usuário local. As URLs são montadas com escape dos componentes de senha; os nomes de usuário/base são exemplos locais `studio`. Nenhum segredo é impresso. Em Unix, o arquivo nasce com modo 0600; no Windows, herda as ACLs do diretório. Restrinja essas ACLs se outros usuários tiverem acesso à pasta.

`STUDIO_ALLOWED_HOSTS` e `STUDIO_ALLOWED_ORIGINS` são listas JSON. `STUDIO_DATABASE_URL` usa `postgresql+psycopg`; `STUDIO_REDIS_URL` inclui autenticação. Os valores gerados usam hostnames internos `postgres`/`redis` e caminhos Linux: destinam-se ao Compose, não a um processo Python rodando diretamente no Windows.

O Compose exige todos os segredos e não oferece senha padrão. `.env` fica fora do Git e do build context. Não execute `docker compose config` sem `--quiet`, não publique `docker inspect`, não cole `.env` em logs, issues ou chats. A interpolação completa pode revelar valores privados. `STUDIO_POSTGRES_PASSWORD` e `STUDIO_DATABASE_URL` precisam continuar consistentes; trocar só a variável não altera uma senha já persistida no banco.

## Iniciar os quatro serviços

```powershell
docker compose up --build -d
docker compose ps
```

A API publica somente `127.0.0.1:8000`; PostgreSQL e Redis não publicam portas no host. A rede privada é `internal: true`, sem egress da aplicação nesta fase. Download de modelos e importação externa precisam de estratégia própria em fases posteriores; não abrir a rede para resolver uma falha sem revisar essa mudança.

A API aguarda os healthchecks do PostgreSQL/Redis, executa `alembic upgrade head` e só então inicia Uvicorn. O worker aguarda a API saudável e executa `workers.celery_app:app`, com concorrência 1 e prefetch 1. Alterações de schema devem passar pela migração; o worker não cria schema por conta própria.

API/worker executam como UID/GID 10001. Cada imagem cria `/var/lib/studio/media` com esse dono e modo 0700 antes do runtime; um volume Docker novo recebe essa propriedade por cópia inicial. Ambos compartilham `studio_media` com o mesmo UID. Isso não corrige automaticamente um volume antigo com outro dono: não use `chmod 777`, não monte pastas pessoais e não remova volumes para contornar uma falha de permissão. PostgreSQL e Redis executam com os usuários próprios das imagens.

FFmpeg/ffprobe estão instalados em `/usr/bin`. O filesystem das aplicações é somente leitura; `/tmp` é temporário e limitado. Mídia, PostgreSQL e Redis têm volumes próprios persistentes. Redis grava AOF com `appendfsync everysec`, usa `maxmemory 192mb` dentro do limite de 256 MiB e `noeviction`: ao atingir o orçamento, novas escritas podem falhar, preservando comandos existentes para retry/reconciliação. AOF everysec não garante ausência de perda numa queda abrupta; PostgreSQL mantém comandos/estado duráveis e a outbox precisa reconciliar o broker. Confirmar permissões do volume `/data` e comportamento de reinício no teste Docker; não declarar durabilidade apenas porque o container reinicia.

## Verificações manuais sem expor dados

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:8000/health/live
Invoke-RestMethod -Uri http://127.0.0.1:8000/health/ready
docker compose exec -T api python -c "import os; print('uid=', os.getuid()); print('media_writable=', os.access('/var/lib/studio/media', os.W_OK))"
docker compose exec -T worker ffmpeg -version
docker compose exec -T worker ffprobe -version
```

Os endpoints de projeto/upload/status exigem o token local ou a sessão prevista no backend. Use somente mídia sintética ou autorizada para verificar o fluxo. Um healthcheck positivo não valida upload, fila ou processamento completo.

## Testes no host e no Compose isolado

As instruções gerais de teste constam no README. Para mídia real, FFmpeg/ffprobe precisam existir no host ou ser executados no container. Testes que dependem de serviços não devem apontar para bancos, filas ou containers do usuário.

O helper abaixo usa somente um projeto Compose explicitamente isolado e já iniciado. Não cria/remove serviços, volumes ou dados automaticamente:

```powershell
$env:STUDIO_INSTALL_TEST_DEPS = "true"
docker compose --project-name ai-video-clip-studio-phase1-tests up --build -d
$env:STUDIO_INSTALL_TEST_DEPS = "false"
python scripts/run_integration.py --marker real_media
```

O opt-in de build instala `requirements-dev.lock` na imagem API usada pelos testes. O build normal deixa essa opção desativada e instala somente o lock de produção; não contém pytest. Não declarar resultados do helper antes de construir a imagem de testes.

Não inicie esse projeto ao mesmo tempo que outra instância ocupa a porta 8000. Seu volume tem namespace próprio. Para testes `postgres`, é obrigatório definir `STUDIO_TEST_DATABASE_URL` apontando para **um banco novo descartável `studio_test_*` no host interno `postgres`**. Para `queue`, é obrigatório `STUDIO_TEST_REDIS_URL` no host interno `redis`, índice de testes entre 1 e 15. Essas variáveis são lidas do ambiente do processo e encaminhadas sem incluir valores nos argumentos ou imprimir logs. A criação desses bancos e a configuração privada de teste são passos explícitos; o helper não reutiliza a URL de produção.

```powershell
python scripts/run_integration.py --marker postgres
python scripts/run_integration.py --marker queue
```

O teste `queue` também exige `STUDIO_TEST_DATABASE_URL`: ele verifica o fluxo completo entre API, PostgreSQL, broker, Celery e FFmpeg. Cada execução cria um schema aleatório e uma fila/hostname exclusivos; os schemas sintéticos são preservados e nenhum `DROP`, `TRUNCATE` ou `FLUSHDB` é executado. O helper envia `STUDIO_TEST_COMPOSE=1` apenas ao processo de teste dentro do projeto Compose isolado, habilitando os hostnames internos conhecidos. Sem esse opt-in, os testes reais aceitam somente conexões loopback.

Para executar diretamente no host, configure as URLs privadas dos serviços descartáveis por um mecanismo local seguro e rode:

```powershell
.venv\Scripts\python -m pytest -q -p no:cacheprovider -m postgres
.venv\Scripts\python -m pytest -q -p no:cacheprovider -m queue
```

O nome do banco precisa começar com `studio_test_`, e o índice Redis deve estar entre 1 e 15. Não use a configuração de produção nem um banco existente com dados reais. Os testes de fila usam `--pool=solo` para compatibilidade com Windows; o worker Linux do Compose usa seu pool normal. O helper retorna falha se nenhum teste aprovado aparecer no resultado; testes pulados ou seleção vazia não contam como validação. Quando há falha, a saída capturada não é exposta automaticamente. Faça diagnóstico local com fixtures sintéticas, preservando tokens, URLs privadas e dados.

Para parar os serviços, preservando volumes:

```powershell
docker compose --project-name ai-video-clip-studio-phase1-tests stop
```

Não executar `down -v`, limpeza global Docker ou exclusão de arquivos sem autorização explícita.

## Limite do ambiente desta entrega

Docker não estava disponível no Windows usado para esta implementação. Portanto, build das imagens, execução do Compose, healthchecks e permissões no volume precisam de validação num runtime Docker Linux. Testes locais com binários portáteis não substituem essa validação.

Para executar testes reais sem instalar serviços do sistema, foram identificados o [ZIP PostgreSQL oficial distribuído pela EDB](https://www.enterprisedb.com/download-postgresql-binaries) e o [Redis portátil de redis-windows](https://github.com/redis-windows/redis-windows/releases/tag/7.2.16). O Redis Windows é uma distribuição de terceiros; não é a imagem Linux entregue pelo Compose. Se usados, extração, banco, logs sanitizados e processos ficam somente em `registro-local`, com portas loopback escolhidas para testes e encerramento explícito. Não instalar Windows Service, modificar PATH global ou usar bancos existentes. Versões, hashes e resultados devem ser registrados separadamente pela validação realmente executada.
