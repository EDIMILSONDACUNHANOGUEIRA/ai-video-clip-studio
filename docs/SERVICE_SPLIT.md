# Separação de serviços por papel (Fase 3)

Data: 07/10/2026. A API deixou de carregar FFmpeg, ASR, visão e downloads; cada worker tem um
papel, uma fila e uma imagem própria; o HyperFrames entrou como `worker-motion` opcional
([MOTION_HYPERFRAMES.md](MOTION_HYPERFRAMES.md)). Nenhum algoritmo de edição mudou e o render
padrão continua byte-idêntico.

## Serviços, papéis e filas

| Serviço (compose) | Imagem | Papel | Filas consumidas | O que não tem |
| --- | --- | --- | --- | --- |
| `api` | `infra/docker/api.Dockerfile` | — | publica; não consome | FFmpeg, faster-whisper, OpenCV, NumPy, PyAV, yt-dlp, torch |
| `worker` | `infra/docker/worker-cpu.Dockerfile` | `cpu` | `cpu` + `gpu_heavy`, `media` | servidor da API, docs, testes, web |
| `io_worker` | mesma do `worker` | `cpu-light` | `cpu-light` + `io_light` | idem |
| `download_worker` | `infra/docker/worker-io.Dockerfile` | `io` | `io` + `downloads` | idem (é o único com internet e chaves de provedores) |
| `worker_motion` (perfil `motion`) | `infra/docker/worker-motion.Dockerfile` | `motion` | `motion` | credenciais do banco, pipeline de mídia, ASR, visão |
| `web`, `gateway` | `infra/docker/web.Dockerfile`, `gateway.Dockerfile` | — | — | — |

Os nomes dos serviços foram mantidos (scripts, backups e o inicializador dependem deles); o papel
é escolhido por `python -m workers.serve <papel>`, que monta a lista de filas e importa só as
tarefas daquele papel. As filas antigas (`gpu_heavy`, `media`, `io_light`, `downloads`) continuam
sendo consumidas pelo papel equivalente durante a transição: uma mensagem publicada por uma API
anterior nunca fica parada. As rotas novas estão em `workers/queue.py`:

| Tarefa | Fila |
| --- | --- |
| `studio.ingest`, `studio.rendering`, `studio.reframing*` | `cpu` |
| `studio.scoring`, `studio.llm*`, `studio.music_validation` | `cpu-light` |
| `studio.download_video`, `studio.assets` | `io` |
| `studio.motion.render` | `motion` |

### Correção: mensagens copiadas para todas as filas

A auditoria do broker durante esta fase mostrou um defeito antigo: as filas eram declaradas sem
exchange próprio, então todas ficavam ligadas ao exchange padrão do Celery com a mesma routing key
(antes `gpu_heavy`). No Redis, cada tarefa publicada era copiada para **todas** as filas declaradas.
O lease dos jobs impedia processamento duplo, mas qualquer worker podia pegar qualquer job (por
exemplo, o worker de download, que não tem o modelo de ASR montado, podia assumir uma transcrição).

Agora cada fila tem um exchange direto próprio (`studio.<fila>`) e routing key igual ao nome; uma
mensagem chega só à sua fila. Os nomes `studio.*` não colidem com as ligações antigas que ficam no
Redis. Há teste unitário das ligações e um teste com Redis real que declara as filas de todos os
papéis e confere que cada tarefa entra em exatamente uma fila.

## Matriz de dependências (todas com hash)

| Lock | Usado por | Conteúdo |
| --- | --- | --- |
| `requirements-api.lock` (49 pacotes) | `api` | FastAPI, SQLAlchemy, Alembic, psycopg, Celery/Redis, httpx, boto3 |
| `requirements.lock` | `worker`, `io_worker`, `download_worker` | lock completo (faster-whisper, PyAV, OpenCV, NumPy, yt-dlp…) |
| `requirements-motion.lock` (29 pacotes) | `worker_motion` | Celery/Redis, pydantic, boto3 |
| `infra/motion/package-lock.json` | `worker_motion` | HyperFrames 0.8.117 e dependências, com `integrity` |
| `requirements-editor/vision/mediapipe/segmentation.lock` | opcionais, como antes | OCIO/OTIO, torch CPU, MediaPipe, SAM2 |

Os locks por papel são gerados com `uv pip compile <papel>.in --constraint requirements.lock
--generate-hashes`, então todo pino é igual ao do lock completo (há teste para isso).

## Regras das imagens

- Multi-stage: as dependências são instaladas num venv (`/opt/studio`) num estágio próprio, a partir
  só dos arquivos de lock; o código entra depois, então mudar código não reinstala nada.
- `COPY` seletivo: `backend/`, `workers/`, `storage/`, `assets/` (e `alembic.ini` na API). Nada de
  `docs/`, `tests/`, `apps/` ou `registro-local` nas imagens Python. A variante de teste da API
  (`STUDIO_INSTALL_TEST_DEPS=true`, usada por `scripts/run_integration.py`) acrescenta testes,
  scripts, FFmpeg e o lock completo, como antes.
- O projeto não é mais instalado com `pip install .` (que baixava setuptools sem hash): um arquivo
  `.pth` no venv aponta para `/app`, o que vale também para subprocessos com ambiente reduzido.
- Imagens base fixadas por digest; Chrome do motion fixado por versão e SHA-256.

## API sem FFmpeg: música validada pelo worker

O upload de música era a única operação da API que executava ffprobe/FFmpeg. Agora:

1. A API confere nome, tipo e assinatura (sem decodificar), grava o arquivo e publica
   `studio.music_validation` (fila `cpu-light`, mensagem com expiração de 30 min).
2. O worker confere o SHA-256, faz probe, decodificação completa e a amostra de ritmo, e marca a
   música como `READY` ou `FAILED` (com a mesma mensagem de erro de antes).
3. A API espera o sinal do worker por até `STUDIO_MUSIC_VALIDATION_WAIT_SECONDS` (45 s). No caso
   normal a resposta é a mesma de antes (201 com a música validada, ou 422 com o motivo). Se o worker
   demorar, a resposta é 201 com `QUARANTINED` e o painel de música acompanha até o resultado.
4. Broker indisponível: 503 `MUSIC_VALIDATION_UNAVAILABLE`. Mensagem expirada: a música aparece como
   `FAILED` / `MUSIC_VALIDATION_TIMEOUT`.

Um teste estático percorre o grafo de imports da API (inclusive os imports feitos dentro de rotas)
e falha se algum módulo que uma requisição possa carregar importar pacote fora de
`requirements-api.lock`.

## Operação

- Ligar o HyperFrames: `STUDIO_MOTION_ENABLED=true` no `.env`; o inicializador passa a subir também o
  perfil `motion`. Desligar: `false` (os renders voltam ao lower third estático).
- Os timeouts novos: `STUDIO_MOTION_WAIT_SECONDS` (espera do render, 120 s),
  `STUDIO_MOTION_RENDER_TIMEOUT_SECONDS` (limite do HyperFrames, 180 s).

## Imagens medidas (build de 07/10/2026)

| Imagem | Antes | Agora |
| --- | --- | --- |
| api | 1,92 GB | **0,43 GB** |
| worker / io_worker (worker-cpu) | 3,56 GB | 3,56 GB |
| download_worker (worker-io) | 2,06 GB | 2,06 GB |
| worker-motion | — | 1,67 GB (novo, opcional) |
| web | 0,38 GB | 0,38 GB |

## Testes executados

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

## Limites e próximos passos

- `download_worker` ainda usa o lock completo: o grafo de imports do papel `io` alcança OpenCV, NumPy
  e yt-dlp, e não há aceite offline de importação por link para validar um lock menor. Um
  `requirements-io.lock` fica para quando houver esse aceite.
- O lower third é a única operação com engine alternativa; outras animações (legendas animadas,
  callouts) podem usar o mesmo caminho, cada uma com template e aceite próprios.
- O compose de staging/nuvem (Fase 7) vai publicar as imagens por papel num registry; as variáveis S3
  continuam fora do `docker-compose.yml` local.
