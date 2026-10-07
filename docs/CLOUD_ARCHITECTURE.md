# Arquitetura alvo: web/SaaS (vendor-neutral)

Objetivo: mudar **onde** cada componente roda, não **o que** o editor faz. O mesmo código atende
`DEPLOYMENT_MODE=local` (Docker Compose, disco local, Ollama local) e `DEPLOYMENT_MODE=cloud`
(object storage, banco/Redis gerenciados, workers remotos). Base factual: auditoria (registro operacional local).

## 1. Visão geral

```
                         INTERNET
                            │
                     ┌──────▼──────┐
                     │  web (Next) │  login · projetos · upload direto · jobs · download · Espaço
                     └──────┬──────┘
                            │ HTTPS (cookie de sessão)
                     ┌──────▼──────┐
                     │ api (FastAPI)│ auth · permissões · URLs assinadas · filas · quotas · SSE
                     └─┬────┬────┬─┘
            ┌──────────┘    │    └───────────┐
     ┌──────▼─────┐  ┌──────▼─────┐  ┌───────▼────────┐
     │ PostgreSQL │  │   Redis    │  │ Object Storage │◄── upload/download direto (URL assinada)
     │ metadados  │  │ filas/eventos│ │ S3/R2/B2/MinIO │
     └────────────┘  └──────┬─────┘  └───────▲────────┘
                            │ filas                 │ staging local por job
        ┌───────────────────┼───────────────┬───────┴─────────┐
 ┌──────▼──────┐   ┌────────▼──────┐  ┌─────▼──────┐   ┌──────▼───────┐
 │ worker-cpu  │   │ worker-motion │  │ worker-gpu │   │ comfy-service│
 │ FFmpeg, ASR │   │ HyperFrames   │  │ (opcional) │   │ (opcional)   │
 │ cenas, áudio│   │ Node/Chromium │  │ SAM2, ESRGAN│  │ VACE, Wan,   │
 │ MediaPipe   │   │ (a integrar)  │  │ RIFE, CLIP │   │ LTX, FramePack│
 │ render base │   └───────────────┘  └────────────┘   │ (a integrar) │
 └─────────────┘                                        └──────────────┘
        LLM: LLMProvider → Ollama (local) | endpoint OpenAI-compatible/vLLM (cloud)
```

## 2. Serviços

| Serviço | Responsabilidade | Não pode conter | Estado hoje |
| --- | --- | --- | --- |
| `web` | UI, login, upload direto, acompanhamento, download, Espaço, status dos serviços | FFmpeg, CUDA, PyTorch, modelos | Existe (383 MB) |
| `api` | Auth, projetos, permissões, URLs assinadas, filas, quotas, SSE, health | Render, ASR, modelos, FFmpeg completo | Existe, mas pesada (1,87 GB) |
| `worker-cpu` | FFmpeg, faster-whisper, cenas (OpenCV), MediaPipe, áudio/DeepFilterNet, OpenCLIP CPU, legendas básicas, render, downloads | Modelos generativos, CUDA | Hoje dividido entre `worker`, `io_worker` e `download_worker` |
| `worker-motion` | HyperFrames (Node/Bun + Chromium): legendas animadas, gráficos, callouts, tipografia | CUDA, PyTorch | **A integrar** (só benchmark isolado) |
| `worker-gpu` (opcional) | SAM2, Real-ESRGAN, RIFE, OpenCLIP GPU e multimodal | Serviços de API | SAM2/ESRGAN/RIFE existem **na CPU** dentro do `worker` |
| `comfy-service` (opcional) | Workflows VACE, Wan, Wan-Move, LTX, FramePack via ComfyUI | Acesso direto do usuário | **A integrar** |
| `llm` | Ollama (local) ou endpoint OpenAI-compatible/vLLM (cloud) | — | Ollama existe; `LLMProvider` já abstrai |
| `postgres`, `redis` | Metadados; filas, locks, progresso, eventos | Blobs de mídia | Existem |
| Object storage | Fontes, áudio, miniaturas, prévias, clips, recursos, exports | — | Só disco local hoje |

Sem `worker-gpu`, `worker-motion` ou `comfy-service`, o app funciona no **modo Normal** (FFmpeg) e
desabilita na interface, com motivo, o que depende deles.

## 3. Filas e roteamento

| Fila alvo | Consumidor | Tarefas | Equivalente atual |
| --- | --- | --- | --- |
| `queue:cpu` | worker-cpu | preparo de mídia, ASR, cenas, análise, render, prévias, exports | `gpu_heavy` (que hoje roda na CPU), `media` |
| `queue:cpu-light` | worker-cpu (concorrência separada) | pontuação, LLM, relatórios | `io_light` |
| `queue:io` | worker-cpu (ou imagem de download) | importação por link, recursos externos | `downloads` |
| `queue:motion` | worker-motion | composições HyperFrames | — |
| `queue:gpu` | worker-gpu | segmentação, restauração, interpolação, embeddings GPU | — (roda na CPU em `gpu_heavy`) |
| `queue:generative` | comfy-service (via worker-gpu) | VACE, Wan, Wan-Move, LTX, FramePack | — |

O **EditingEngineRouter** (novo) escolhe a fila a partir da **operação** e das capacidades disponíveis
(`HardwareCapabilityService` + health). Exemplos: corte → FFmpeg; legenda básica → FFmpeg; legenda
avançada/gráfico/3D → HyperFrames, com fallback FFmpeg; upscale → worker-gpu, com fallback CPU ou
“não aplicar”; expandir cena → VACE, com fallback “manter original”; imagem para vídeo → Wan/LTX, com
fallback para B-roll tradicional. Ele reutiliza o `ToolRegistry`/`EffectsRegistry` atuais e **não duplica**
os providers existentes.

## 4. Storage

### Interface (evolução do `StorageProvider` atual)

```python
class StorageProvider(ABC):
    def put(self, key, source, max_bytes) -> StoredObject: ...
    def open(self, key) -> BinaryIO: ...
    def stat(self, key) -> StoredObject | None: ...
    def delete(self, key) -> None: ...
    def presign_upload(self, key, *, content_type, max_bytes, expires) -> SignedRequest: ...
    def presign_download(self, key, *, filename, expires) -> str: ...
    @contextmanager
    def stage(self, key) -> Path: ...          # cópia local temporária para FFmpeg/modelos
    def commit(self, path, key, max_bytes) -> StoredObject: ...
```

- `LocalStorageProvider`: `stage` devolve o próprio arquivo (sem cópia). As URLs assinadas apontam para
  rotas da API/gateway com token HMAC de expiração curta. **O fluxo é idêntico ao da nuvem.**
- `S3StorageProvider` (S3, R2, B2, MinIO): `stage` baixa para um temporário do job; `commit` envia com checksum.
- `resolve()` deixa de ser usado fora do provider local (15 chamadas hoje).

### Chaves

`users/{user_id}/projects/{project_id}/{tipo}/{id}.{ext}`, sempre geradas pelo servidor, por exemplo
`…/sources/`, `…/audio/`, `…/previews/`, `…/clips/`, `…/thumbnails/`, `…/assets/`, `…/exports/`.
Recursos compartilhados ficam em `shared/` e nunca entram na exclusão de um projeto.

### Upload e download diretos

1. `POST /uploads/presign`: a API valida dono, tipo, tamanho e quota e cria a chave e a URL assinada.
2. O navegador envia o arquivo direto ao storage (multipart para arquivos grandes).
3. `POST /uploads/complete`: a API confere `stat` (tamanho/checksum), registra o objeto e enfileira a validação no worker.
4. Download: a API devolve uma URL assinada curta; o arquivo não passa pela API.

## 5. Banco de dados

Mantém as 19 tabelas atuais (projetos, vídeos, jobs, revisões com o plano de edição, artefatos,
renders, exclusões etc.). Novas tabelas planejadas: `storage_objects` (chave, dono, tamanho, checksum,
tipo, compartilhado), `usage_records` (minutos de CPU/GPU, jobs generativos), `plans`/`user_quotas`,
`model_installations` e `model_jobs`. **Nenhum binário no PostgreSQL.**

## 6. Modelos e cache fora das imagens

```
/models  (somente leitura nos workers)     /cache  (gravável, descartável)
  ollama/  whisper/  openclip/               models/  huggingface/  comfy/
  mediapipe/  sam2/  realesrgan/  rife/      whisper/  assets/  previews/  semantic/
  deepfilter/  vace/  wan/  ltx/  framepack/
```

**ModelManager** (novo) lê um manifesto versionado (nome, versão, licença, SHA-256, tamanho, VRAM,
worker de destino) e mostra se cada modelo está instalado e quando foi usado pela última vez. Instalar
roda um job controlado, com download verificado por hash e sem nenhum comando livre. Desinstalar e
limpar cache pedem confirmação.

## 7. Configuração por modo

| Item | `local` | `cloud` |
| --- | --- | --- |
| Storage | `LocalStorageProvider` | `S3StorageProvider` |
| Banco/Redis | Contêineres do compose | Serviços gerenciados |
| LLM | Ollama | Endpoint OpenAI-compatible/vLLM |
| Workers | Compose (perfis `cpu`, `motion`, `gpu`, `comfy`) | Pools independentes |
| Auth | Token local → sessão | Contas multiusuário (mesmo modelo de dono) |

## 8. Saúde, progresso e observabilidade

- Health: `/health/api`, `/health/database`, `/health/redis`, `/health/storage`, `/health/cpu-worker`,
  `/health/hyperframes`, `/health/gpu`, `/health/comfy` e `/health/ollama`. A UI mostra um painel
  **Serviços** e habilita os modos Normal, Pro e Generativo conforme o que estiver disponível.
- Progresso: o SSE atual (worker → Redis → API → navegador) mostra as fases Uploading, Analyzing,
  Transcribing, Understanding, Planning, Editing, Rendering, Reviewing e Completed.
- Cancelamento: `cancel_requested` já existe internamente e passa a ser exposto para qualquer job.
  Ao cancelar, o job para os próximos passos, limpa os temporários e preserva a fonte.
- Logs JSON com `job_id`, `user_id`, `project_id`, `worker`, `phase`, `duration`, `provider`,
  `model` e `status`. Há redação obrigatória de tokens, senhas, chaves e URLs assinadas.

## 9. Retry e fallback

| Falha | Comportamento |
| --- | --- |
| Storage transitório | Retry com backoff exponencial e jitter (operações idempotentes) |
| Worker indisponível | O job continua na fila (ack tardio já existe); o painel Serviços mostra o worker offline |
| GPU offline | Caminho CPU ou recurso marcado como “não aplicado” |
| HyperFrames offline | Legenda/gráfico básico em FFmpeg |
| ComfyUI offline | Modo generativo desabilitado |
| VACE/Wan falha | Mantém o original / usa B-roll tradicional |

## 10. Segurança

Tudo passa por schemas: o cliente nunca envia chaves de storage, caminhos, comandos, argumentos de
FFmpeg nem workflows livres. Os workflows do ComfyUI vêm de modelos aprovados no servidor, com
parâmetros tipados. As URLs assinadas têm escopo de uma chave, método, tamanho e tempo curto. Toda
consulta filtra por dono. O LLM continua sem acesso a shell, caminhos ou FFmpeg (regra existente).

## 11. Imagens alvo (estimativas, a confirmar com build)

| Imagem | Conteúdo | Estimativa |
| --- | --- | --- |
| web | Next standalone | ~0,38 GB (já está assim) |
| api | FastAPI, SQLAlchemy, Redis, cliente S3, OCIO/OTIO leves; sem FFmpeg, ASR ou OpenCV | ~0,4–0,6 GB (hoje 1,87 GB) |
| worker-cpu | FFmpeg, faster-whisper, OpenCV, MediaPipe, áudio; torch CPU só se OpenCLIP/SAM2 rodarem na CPU | ~2,7 GB sem torch / ~3,4 GB com torch (hoje 3,5 GB) |
| worker-motion | Node + Chromium + HyperFrames | ~1,0–1,5 GB |
| worker-gpu | CUDA runtime + torch GPU + SAM2/ESRGAN/RIFE | ~6–9 GB (opcional) |
| comfy-service | ComfyUI + nós aprovados, sem pesos | ~6–10 GB (opcional) |

O maior ganho de espaço não vem de encolher o worker. Vem de: tirar ~1,3 GB da API e do worker de download; parar de acumular tags e cópias de cache (~87 GB hoje); e corrigir os logs do backup (~50 GB).

## 12. Implantação

- `docker-compose.local.yml`: tudo local, perfis opcionais `motion`, `gpu` e `comfy`.
- `docker-compose.staging.yml`: imagens do registry, MinIO como S3 e workers separados.
- `infra/cloud/`: descrição neutra (contêineres + Postgres/Redis gerenciados + bucket S3-compatible +
  pool de GPU opcional). O fornecedor não é escolhido nesta etapa.
