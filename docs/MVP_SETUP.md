# Execução local do MVP

O Compose define oito serviços padrão: gateway local, Web Next.js, API FastAPI, worker pesado, worker de análise, downloader, PostgreSQL e Redis. Transcrição, análise e renderização acontecem localmente. Entre os workers, somente o downloader recebe rede de saída, para importar links públicos autorizados; API, Web, PostgreSQL e Redis preservam a rede privada. O gateway mantém a rede de acesso com portas publicadas em loopback. A validação histórica da fase 8 está em PHASE8_STATUS.md (registro operacional local), e a atualização com filas, SSE e importação está em [DOWNLOAD_AND_ARCHITECTURE.md](DOWNLOAD_AND_ARCHITECTURE.md). Ollama continua opcional e sem inferência real validada. Não houve publicação externa.

## Preparar configuração e ASR no host

Use Python 3.12 e o ambiente virtual/dependências com hashes descritos no README. Na raiz do projeto:

```powershell
python scripts/setup_local.py
python scripts/prepare_asr.py --download --destination ./models-cache/tiny
```

O primeiro comando cria um `.env` privado novo, sem imprimir segredos nem sobrescrever configuração existente. O segundo exige um diretório novo e baixa somente os arquivos públicos do modelo fixado; não lê nem envia áudio. O tiny e seu manifesto têm revisão, licença MIT e hashes verificados, conforme [ASR_MODEL.md](ASR_MODEL.md).

`STUDIO_ASR_MODEL_HOST_PATH` escolhe o diretório **do host**. O padrão é `./models-cache/tiny`; use um caminho absoluto dedicado se o modelo estiver em outro local. O worker recebe esse diretório em `/models/tiny` com `read_only: true` e `create_host_path: false`. Um modelo ausente falha ao montar; o Compose não cria uma pasta vazia nem baixa pesos automaticamente. `models-cache/`, mídia, credenciais e caches ficam fora do build context. Não monte pastas pessoais ou o diretório de perfil completo.

API/worker usam UID/GID 10001. Em Linux, o preparador cria diretório 0700 e arquivos 0600 pertencentes ao operador. Conceda ao UID 10001 somente travessia/leitura no diretório de pesos públicos, mantendo o dono original. Se o filesystem oferece ACL POSIX, um exemplo limitado ao diretório recém-preparado é:

```bash
setfacl -m u:10001:rx ./models-cache ./models-cache/tiny
setfacl -m u:10001:r ./models-cache/tiny/*
```

Esses comandos são orientações e não foram executados nesta máquina Windows. Confirme o caminho antes de aplicá-los; não abra leitura global com `chmod 777`. No Docker Desktop, confira as ACLs do diretório escolhido e a leitura pelo UID do container. A montagem somente leitura impede alterações pelo worker, mas não concede permissão que o host não possui.

## Origens, hosts e login

O `.env` deve conter listas JSON com hosts `localhost`, `127.0.0.1` e `api`, além das origens `http://localhost:3000`, `http://127.0.0.1:3000`, `http://localhost:8000` e `http://127.0.0.1:8000`. O host interno `api` atende o proxy Next.js. Preserve a configuração existente e, ao migrar da fase 1, revise somente essas listas e os novos caminhos/opções necessários; o gerador não altera um `.env` anterior.

O serviço Web usa `STUDIO_API_URL=http://api:8000` no servidor. Ele não recebe o token local, senha de banco ou chave de sessão por ambiente. O token `STUDIO_LOCAL_API_TOKEN` é usado no login local, e a sessão HTTP-only controla o acesso autenticado aos projetos e downloads. Consulte o valor somente no editor local; não imprima `.env`, URLs privadas ou tokens em logs/chats. Não há credencial padrão em `.env.example`.

## Iniciar e conferir

Para a instalação existente nesta máquina, execute `./Iniciar-Studio.ps1`; o iniciador detecta o projeto, preserva os volumes e verifica API/Web. `-CheckOnly` não inicia serviços; `-Build` atualiza essa instalação. Em Linux, use `python scripts/start_local.py`, com as mesmas opções em inglês. Para uma instalação nova, com Docker Engine/Desktop Linux e Compose disponíveis:

```powershell
docker compose config --quiet
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

Abra `http://127.0.0.1:3000` para a interface. Somente o gateway publica portas em loopback: 3000 → Web e 8000 → API. As aplicações, banco, broker e worker usam apenas `studio_private`, com `internal: true`; o gateway também recebe `studio_access` para a publicação local funcionar no Docker Desktop. Ele tem upstreams fixos e não recebe credenciais por ambiente. Não execute `docker compose config` sem `--quiet`, porque interpolação completa pode exibir segredos. Um healthcheck aprovado não comprova transcrição, fila ou render completo.

A API aguarda PostgreSQL/Redis, executa migrações Alembic e inicia um Uvicorn. O worker aguarda a API saudável, usa concorrência 1/prefetch 1 e o pool Linux padrão. Mídia, banco e broker têm volumes privados próprios. API/worker compartilham o mesmo UID no volume de mídia; volumes antigos não têm propriedade corrigida automaticamente. Redis preserva AOF (`everysec`) e `noeviction`. Filesystems das aplicações são somente leitura; `/tmp` é temporário e limitado.

O multipart da API usa `TMPDIR=/var/lib/studio/uploads`, em volume privado `studio_upload_tmp`, com propriedade UID 10001. Isso evita limitar uploads pelo tmpfs `/tmp` de 256 MiB. Um arquivo fictício de 264 MiB foi enviado pelo gateway/proxy: antes a leitura multipart retornava 400; após a mudança retornou 201 com tamanho/checksum preservados. O conteúdo inválido permaneceu em quarentena até ser recusado pelo worker, sem artifacts. O limite da API continua 2 GiB; o teste de 264 MiB não comprova capacidade no limite máximo. Temporários interrompidos nesse volume podem ocupar disco e não integram o backup dos objetos de mídia concluídos.

Os limites iniciais são gateway 64 MiB/0,5 CPU, API 1 GiB/1 CPU, worker 2 GiB/2 CPUs, Web 512 MiB/1 CPU, PostgreSQL 512 MiB/1 CPU e Redis 256 MiB/0,5 CPU. ASR usa duas threads no Compose. Esses valores não são benchmark nem garantia para uploads no limite. Os prazos padrão são 180 s para ASR, 120 s para análise, 300 s por render e 1.200 s para o job; a visibilidade do broker é 7.200 s. O prazo efetivo também respeita lease/visibilidade, e o runner de mídia compartilha o prazo total entre comandos.

Para verificar somente acessos técnicos do container, sem ler transcrições:

```powershell
docker compose exec -T worker python -c "import os; print('model_readable=', os.access('/models/tiny/manifest.json', os.R_OK)); print('media_writable=', os.access('/var/lib/studio/media', os.W_OK))"
docker compose exec -T worker ffmpeg -version
docker compose exec -T worker ffprobe -version
```

Para parar preservando volumes: `docker compose stop`. Exclusão de volumes, dados ou imagens não faz parte desta configuração.

## LLM local opcional

O padrão é `STUDIO_LLM_PROVIDER=disabled`. Score heurístico e seleção funcionam sem LLM; ausência ou falha do componente semântico mantém o fallback determinístico com aviso. O protocolo aceita apenas loopback numérico ou `localhost`, bloqueia URLs externas/redirects/proxies e, no provedor Ollama, verifica `/api/show` antes de enviar texto, exigindo modelo GGUF local e rejeitando indicações de cloud. Texto de transcrição é entrada de dados, sem ferramentas ou execução de instruções. A alternativa `openai_compatible` usa `STUDIO_LLM_BASE_URL=http://127.0.0.1:11434/v1` por padrão e continua estritamente local, com opt-in explícito; o nome do protocolo não habilita um serviço externo.

O perfil Compose `llm` é uma opção adicional: Ollama compartilha o namespace de rede do worker e escuta somente `127.0.0.1:11434`; não publica porta, não monta mídia e não recebe segredos da aplicação. `OLLAMA_NO_CLOUD=1` é aplicado ao **servidor**, conforme a [documentação oficial](https://docs.ollama.com/faq#how-do-i-disable-ollama-cloud). A tag declarada `ollama/ollama:0.35.0` corresponde à [release oficial](https://github.com/ollama/ollama/releases/tag/v0.35.0), mas a imagem não foi baixada/construída/executada nesta validação.

Antes de optar por esse perfil, prepare separadamente um diretório dedicado de modelos locais Ollama em formato compatível, com licença/procedência verificadas e leitura pelo UID 10001. Configure `STUDIO_OLLAMA_MODELS_HOST_PATH` para esse diretório e `STUDIO_LLM_MODEL` para o nome exato do modelo existente. Não monte o perfil completo `.ollama`, chaves de conta, pastas pessoais ou caches com credenciais. Os modelos são montados somente leitura em `/models/ollama`; a configuração não executa `ollama pull`, instala pesos ou habilita rede externa. O modelo não é fornecido por este projeto.

Após configurar localmente `STUDIO_LLM_PROVIDER=ollama`, o comando proposto é:

```powershell
docker compose --profile llm config --quiet
docker compose --profile llm up --build -d
docker compose --profile llm ps
```

O worker não aguarda Ollama na inicialização para evitar dependência circular do namespace. Inicie jobs semânticos somente depois de o serviço opcional estar saudável. Recriar o worker exige conferir/recriar também o sidecar que compartilha sua rede. Falha, modelo ausente, resposta inválida ou prazo expirado produz fallback. **O servidor/inferência Ollama real e essa topologia Docker não foram executados**; o que foi exercitado foi o protocolo contra servidor local de teste, sem inferência de um modelo. O perfil está preparado para revisão e validação Linux, sem promessa de capacidade.

## Testes e limites desta entrega

No host, testes unitários e mídia real seguem README. Os testes com PostgreSQL/Celery devem usar banco novo `studio_test_*`, schema/fila próprios e Redis de teste, conforme [PHASE1_SETUP.md](PHASE1_SETUP.md). O helper `scripts/run_integration.py` continua limitado a um projeto Compose explicitamente isolado e já iniciado; o build API pode habilitar dependências de teste com `STUDIO_INSTALL_TEST_DEPS=true`.

Não aponte testes para dados/filas de trabalho reais. ASR requer modelo local preparado e fala fictícia explícita; a fixture positiva de rosto é opt-in local fora do projeto. Testes ausentes/pulados não contam como validação. Resultados e limitações atuais estão em MVP_STATUS.md (registro operacional local).

Build Linux, pool prefork, mounts/permissões, readiness, AOF, crash e hard timeout foram executados. As imagens base e PostgreSQL/Redis estão fixados por digest; a tag opcional Ollama também tem digest, sem teste de inferência. Os pacotes apt e as ferramentas isoladas de empacotamento ainda dependem da resolução do build; isso impede prometer reprodução byte a byte. O projeto permanece privado, com licença do código adiada por decisão do proprietário. API/Web usam HTTP em loopback; operação pública/TLS/multiusuário não foi implantada. Consulte [BACKUP_RESTORE.md](BACKUP_RESTORE.md) e PHASE8_STATUS.md (registro operacional local) para procedimentos e limites comprovados.
