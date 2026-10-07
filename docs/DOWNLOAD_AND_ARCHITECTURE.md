# Importação por link e arquitetura — implementação de 03/10/2026

O código foi integrado ao projeto existente. PostgreSQL continua sendo a fonte de verdade dos jobs; Redis transporta comandos e notificações. A importação usa a mesma outbox, quota, idempotência, heartbeat, retomada e publicação protegida por lease do processamento existente. Nenhuma migração de schema é necessária. O projeto permanece privado, com licença própria ainda não definida.

## 1. Importação no frontend e na API

Em `apps/web/components/upload-panel.tsx`, cole um link público do YouTube ou Vimeo, declare autorização para baixar/processar e clique em **Importar**. O vídeo aparece na seleção, mas **Gerar cortes** permanece bloqueado até `upload_complete=true`. O job mostra o download em andamento; a interface recupera seu estado após recarregar.

Contrato HTTP:

```http
POST /v1/projects/{project_id}/video-imports
Content-Type: application/json
Idempotency-Key: um-identificador-novo-por-pedido
Cookie: sessão local já autenticada

{"url":"https://www.youtube.com/watch?v=IDENTIFICADOR","authorized":true}
```

Resposta `202`: os campos normais do job, `task_id` igual ao UUID do job e `video` com a reserva da fonte. Consulte `GET /v1/jobs/{task_id}` para obter status/progresso. A resposta não contém URL, caminho local ou credenciais. A task recebe somente o UUID; a URL canônica fica na configuração privada do job no banco.

Trecho real de `backend/api/main.py`:

```python
url = canonical_video_url(body.url)
video_id = uuid5(owner, f"video-import:{idempotency_key}")
job = jobs.create(
    project_id, video_id, owner, idempotency_key,
    configuration={"pipeline": "download", "source_url": url},
)
```

O banco confirma a reserva do vídeo, job e outbox na mesma transação. URLs inválidas retornam `422`; falta de autorização, `422`; conflito de idempotência, `409`; quotas, `429`. Repetir um pedido com a mesma chave e o mesmo conteúdo retorna o mesmo job. Uma falha de publicação no broker deixa a outbox disponível para retomada.

## 2. Task Celery e download protegido

Entrada real em `workers/tasks/ingest.py`:

```python
@app.task(name="studio.download_video", ignore_result=True)
def download_video(job_id: str):
    process_download_job(job_id, Settings())
```

`workers/tasks/download.py` reivindica o lease, mantém heartbeat e executa `workers/downloads/runner.py` em subprocesso. O subprocesso recebe a URL por stdin, sem colocá-la na linha de comando. Seu ambiente não recebe variáveis `STUDIO_*`, tokens, senhas ou configurações pessoais. Um diretório pessoal isolado permite a descoberta do runtime sem ler a configuração do usuário.

O runner usa `yt-dlp[default]` fixado em **2026.8.19**, scripts EJS correspondentes, Node 24 e FFmpeg. Os formatos são MP4 até 1080p, com áudio M4A quando disponível. A união de áudio/vídeo acontece sobre arquivos locais. Não há downloader FFmpeg para URLs remotas, plugins pessoais, cookies de navegador, execução de comandos de pós-processamento ou download remoto de componentes JavaScript.

`workers/downloads/network.py` é o único transporte HTTPS: valida todos os endereços DNS de cada destino, bloqueia IPs privados/loopback/link-local e conecta ao IP validado mantendo a verificação TLS do hostname. Cada redirecionamento passa pela mesma validação. Não basta conferir a URL inicial; o transporte também protege os destinos de mídia e redirecionamentos contra SSRF e DNS rebinding. A integração com o request director do yt-dlp é coberta por testes e exige revisão ao atualizar sua versão.

Limites padrão: 2 GiB de fonte, 120 minutos, 600 segundos por download, timeout de socket de 15 segundos, duas tentativas internas de rede e até três tentativas duráveis do job. O prazo efetivo também respeita o orçamento do job. Bytes reais transferidos e gravados são limitados; metadados não confiáveis não substituem esses limites. Arquivos parciais ficam isolados por tentativa, sem sobrescrever fontes ou exports existentes. Não há limpeza automática de diretórios antigos nesta versão.

Somente a conclusão sob o lease atual publica a fonte no banco. A fonte importada fica em quarentena; FFprobe, decode, checksum, duração e resolução continuam sendo verificados pelo pipeline antes da geração. O download não gera cortes automaticamente.

Falhas de rede e timeout recebem repetição limitada. URL inválida, limite excedido, transmissão ao vivo e destino bloqueado têm tratamento próprio. Mensagens públicas são sanitizadas; exceções completas de yt-dlp, banco ou filesystem não vão para os logs Celery.

## 3. Filas e workers

Configuração executável em `workers/queue.py`, usada por `workers/celery_app.py`:

Desde a Fase 3 as filas têm o nome do papel que as consome ([SERVICE_SPLIT.md](SERVICE_SPLIT.md)).
Os nomes anteriores continuam sendo consumidos pelo papel equivalente durante a transição.

```python
TASK_ROUTES = {
    "studio.download_video": "io", "studio.assets": "io",
    "studio.rendering": "cpu", "studio.reframing*": "cpu", "studio.ingest": "cpu",
    "studio.scoring": "cpu-light", "studio.llm*": "cpu-light", "studio.music_validation": "cpu-light",
    "studio.motion*": "motion",
}
```

| Worker Compose | Papel | Consumo | Rede e finalidade |
|---|---|---|---|
| `worker` | `cpu` | `cpu` + `gpu_heavy`, `media` | Processamento local pesado |
| `io_worker` | `cpu-light` | `cpu-light` + `io_light` | Análise, LLM local e validação de músicas; mesma rede local do worker |
| `download_worker` | `io` | `io` + `downloads` | Importação, com rede de saída separada e transporte protegido |
| `worker_motion` (opcional) | `motion` | `motion` | Lower third animado com HyperFrames ([MOTION_HYPERFRAMES.md](MOTION_HYPERFRAMES.md)) |

Os novos pedidos de `render` usam `studio.rendering`; os de `analysis` usam `studio.scoring`; o pipeline completo `clips` usa `studio.ingest`. Todos recebem o UUID persistido como `task_id` e mantêm ACK tardio, prefetch 1, concorrência limitada e recuperação pelo banco.

Cada papel usa o hostname Celery `<papel>@%h` (por exemplo `cpu-light@%h` no `io_worker`, que compartilha a rede do worker principal). Isso evita colisão de nomes e respostas sobrescritas nos comandos de inspeção.

**Limite arquitetural:** as etapas internas de um job `clips` continuam na mesma task para preservar a publicação atômica. `analysis` também prepara mídia/transcrição quando necessário, portanto nem todo trabalho de `io_light` é I/O leve. As rotas `studio.llm*` e `studio.reframing*` estão preparadas para futuras tasks independentes; elas não transformam automaticamente chamadas Python internas em tarefas Celery. Uma divisão completa por etapa precisa de checkpoint e handoff duráveis, armazenamento dos resultados intermediários e budgets próprios. O nome `gpu_heavy` não ativa GPU; os renders atuais continuam em CPU.

Comandos equivalentes para desenvolvimento fora do Compose:

```powershell
python -m workers.serve cpu        # filas cpu, gpu_heavy, media
python -m workers.serve cpu-light  # filas cpu-light, io_light
python -m workers.serve io         # filas io, downloads
```

No Windows, use os workers Linux do Docker para a configuração de produção. Para aplicar as imagens à instalação local preparada: `./Iniciar-Studio.ps1 -Build`. Nunca execute `down -v` ou `prune` como parte dessa atualização. O helper de backup foi atualizado para interromper também os novos writers, depois que todos os jobs terminarem.

## 4. Interface de armazenamento

`storage/base.py` define `StorageProvider(ABC)` e `StoredObject`. `LocalStorageProvider` em `storage/local.py` implementa `put`, `open`, `stat`, `resolve` e `attempt_directory`; `copy_from` está disponível no contrato. Os imports antigos de `StoredObject` continuam compatíveis.

```python
class StorageProvider(ABC):
    @abstractmethod
    def put(self, key: str, source: BinaryIO, max_bytes: int) -> StoredObject: ...
    @abstractmethod
    def open(self, key: str) -> BinaryIO: ...
    @abstractmethod
    def stat(self, key: str) -> StoredObject: ...
    @abstractmethod
    def resolve(self, key: str) -> Path: ...
    @abstractmethod
    def attempt_directory(self, project_id: str, job_id: str, token: str) -> Path: ...
```

API e workers usam o ponto único `storage.create_storage(settings)`. Um futuro adapter S3/MinIO deve: escrever objetos sem sobrescrita; manter checksum/bytes verificáveis; retornar em `resolve` um cache local verificado para FFmpeg e FileResponse; criar workspaces locais separados dos objetos remotos; aplicar autorização na API antes de materializar; obter credenciais somente por ambiente/identidade de serviço. O adapter de nuvem não foi implementado nem configurado. Trocar para nuvem exige esse adapter; o contrato evita espalhar a escolha do provedor pelo pipeline.

## 5. SSE e recuperação da interface

`GET /v1/projects/{id}/events/stream` exige autenticação e ownership. Retorna `text/event-stream`, `Cache-Control: private, no-store` e `X-Accel-Buffering: no`. O proxy Next permite apenas a rota fixa e preserva o streaming; o gateway já usa `proxy_buffering off`.

`backend/services/realtime.py` registra os recursos alterados durante flush e publica somente **após commit**. Rollbacks não notificam. Redis Pub/Sub transmite somente avisos como:

```text
event: update
data: {"resources":["jobs"]}

```

`apps/web/lib/realtime.ts` usa `EventSource` com o cookie HttpOnly existente, sem token na URL. `studio.tsx` e o acompanhamento do render no editor consultam somente os recursos avisados. Consultas simultâneas são coalescidas no Studio; snapshots idênticos preservam referências de estado. O painel de jobs recebe os dados por props e usa `memo`.

Ao conectar/reconectar, a interface recupera um snapshot completo. Há ressincronização de segurança a cada 15 segundos para mensagens perdidas, e fallback de polling em caso de erro de conexão. A conexão dura no máximo 540 segundos e não ultrapassa a expiração do cookie recebido; uma nova conexão revalida autenticação. O limite padrão é 32 conexões por processo API. Isso é SSE de invalidação com recuperação do banco, não replay de um log via `Last-Event-ID`; o histórico durável continua em `GET /v1/jobs/{id}/events`.

Para múltiplas instâncias API, Pub/Sub distribui avisos entre processos. O limite de conexões é local a cada processo; um limite global e quotas por usuário devem ser adicionados antes de expor a aplicação a múltiplos usuários na internet.

## 6. Estado volátil do editor com Zustand

`apps/web/lib/player-store.ts` cria um store vanilla **por instância** do player. `editor-player.tsx` publica posição/duração no store; somente o pequeno controle `Playhead` assina essas propriedades. O Studio e o editor completo não assinam posição nem arraste. O store não é global no servidor e não persiste no navegador.

```tsx
const [store] = useState(createPlayerStore);
// No componente pequeno, não no Studio:
const position = useStore(store, state => state.position);
const duration = useStore(store, state => state.duration);
// Eventos do vídeo escrevem fora do estado React da página:
store.getState().observe(video.currentTime, video.duration);
```

O slider controla somente o preview renderizado. Ele não altera os tempos de corte, legendas, EDL, score ou revisão. `dragging` evita que eventos de playback substituam a posição durante o arraste. Abrir outra versão remonta o player pela identidade do artefato. O editor é memoizado e recebe callbacks estáveis do Studio. Testes verificam que dez atualizações de posição não re-renderizam o componente pai nem o seletor de duração e não alteram outro store.

## Validação e referências

Regressão final Docker/Linux: **453 testes Python passaram**, incluindo PostgreSQL, fila real Celery/Redis, mídia FFmpeg, ASR local e recuperação. Windows: 387 unitários passaram e um teste de symlink foi pulado por permissão; os três testes adicionados depois passaram em rodada dirigida e na regressão Linux. Frontend: **80 testes passaram** e TypeScript passou. Ruff passou. As imagens da API, web, worker pesado, worker de análise, downloader e gateway foram construídas; os oito serviços locais iniciaram. Uma verificação de autenticação e Range comprovou acesso aos 20 MP4 existentes naquele momento, sem escrita de dados de aplicação.

Um download real de Big Buck Bunny, vídeo público usado pelo projeto yt-dlp, passou pelo subprocesso protegido no Windows (82.056.043 bytes). O E2E em Chromium também passou contra seis containers de teste novos, com banco/volumes vazios e credenciais próprias: login, checkbox de autorização, importação pela UI, task Celery, download, conclusão, 12 notificações SSE, idempotência e recuperação após reload. O resultado Linux tinha 82.055.976 bytes; containers diferentes usam versões distintas de FFmpeg para a união dos streams. Os containers de teste foram parados e seus volumes preservados; não houve criação de projetos, consumo de quota ou download de teste na instalação real.

O resultado de uma fonte pública não garante disponibilidade de todos os links; login, DRM, bloqueios regionais, lives e mudanças nos sites podem impedir a importação. Vimeo não recebeu um teste externo ao vivo nesta entrega. O teste proposto inicialmente contra o banco real foi rejeitado pela revisão automática por deixar projeto/mídia e consumir quota; a instalação isolada concluiu a mesma validação com segurança.

Fontes primárias consultadas: [yt-dlp e API Python](https://github.com/yt-dlp/yt-dlp#embedding-yt-dlp), [EJS e runtimes JavaScript](https://github.com/yt-dlp/yt-dlp/wiki/EJS), [roteamento Celery](https://docs.celeryq.dev/en/stable/userguide/routing.html), [StreamingResponse FastAPI](https://fastapi.tiangolo.com/advanced/custom-response/), [SSE no navegador](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events), [Zustand e seletores](https://github.com/pmndrs/zustand).
