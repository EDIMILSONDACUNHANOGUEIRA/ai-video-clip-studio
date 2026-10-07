# AI Auto Video Editor: arquitetura incremental

Análise de 03/10/2026, anterior à implementação da fase 1. Este documento preserva o desenho inicial; a integração implementada na fase 2 está em [AI_EDITOR_PHASE2.md](AI_EDITOR_PHASE2.md). O código permanece privado; nenhuma licença nova é aplicada.

## Arquitetura atual verificada

| Área | Implementação e reutilização |
| --- | --- |
| Interface | Next.js/React em `apps/web`; Studio, upload/importação, jobs por SSE com recuperação por polling, editor de revisões e player com Zustand por instância. |
| API e segurança | FastAPI em `backend/api`, sessão HttpOnly, ownership, proteção de origem, quotas, uploads em quarentena e Range para MP4. HTTP aceita trabalho e retorna identificador; não aguarda render. |
| Estado durável | PostgreSQL/SQLAlchemy/Alembic: Project, Video, ProcessingJob, JobStep, OutboxEvent, JobEvent, MediaArtifact, Transcript/Segment/Word, Scene, ClipCandidate, Clip, ClipRevision, RenderJob e MusicAsset. |
| Execução | `backend/services/jobs.py`, dispatcher/outbox, Redis/Celery, leases com fencing, heartbeat, retry e recuperação. Filas por papel `cpu`, `cpu-light`, `io` e `motion`, com os nomes anteriores consumidos durante a transição ([SERVICE_SPLIT.md](SERVICE_SPLIT.md)). Os nomes de fila não habilitam GPU; clips ainda agrupam várias etapas num mesmo job. |
| Entrada | Upload autorizado e importação pública YouTube/Vimeo com yt-dlp, validação de rede, timeout, checksum e isolamento em `workers/downloads` e `workers/tasks/download.py`. |
| Preparação | `workers/rendering/media.py`: FFprobe, limites, decode, áudio PCM e proxy; subprocessos com argumentos controlados, timeout e interrupção de descendentes. |
| Transcrição | `workers/transcription`: faster-whisper local, modelo fixado/verificado, tempos canônicos em microssegundos, origem de timestamps e qualidade explícita. Não inventa alinhamento de palavras. |
| Análise | `workers/scene_detection` mede mudanças HSV; `workers/pacing/audio.py` mede RMS/saturação/baixa energia; `workers/scoring` gera, pontua e seleciona candidatos. Baixa energia não equivale a VAD. |
| IA opcional | `workers/llm`: abstração de providers, Ollama e protocolo OpenAI-compatible SOMENTE local, JSON validado, limites, bloqueio cloud/redirect/proxies e fallback integral. Score e pesos atuais serão preservados. |
| Legendas | `workers/captions`: ASS/SRT/VTT, fontes locais e cinco presets. Remapeamento após cortes em `workers/rendering/edl.py`. Ainda não existe consumo do novo destaque por palavra. |
| Enquadramento | `workers/reframing/tracking.py`: centro/fit, rostos/movimento, trajetória limitada. `face_frames` mede frames com detecção, não o número de pessoas distintas. |
| Ritmo | `workers/pacing/edl.py`: remoção opt-in de pausas medidas, padding, proteção da fala, conservação diante de dados incompletos e limite de remoção. Hesitações são apenas sugestões. |
| Render e música | `workers/rendering/clips.py`: trim/concat/crop/scale/subtitles/encoding, volume e mixagem/ducking de música autorizada, checksum e export versionado. Zoom é atualmente uma opção global de enquadramento. Não há biblioteca de SFX, resolvedor de B-roll ou composição Remotion. |
| Storage | `StorageProvider` e `LocalStorageProvider` em `storage`, fábrica única, objetos imutáveis, SHA256, caminhos restritos e workspace por tentativa. S3/MinIO ainda não implementados. |
| Infraestrutura | Compose com oito serviços, volumes persistentes, workers limitados e gateway em loopback. Secrets em `.env` local ignorado; locks Python e frontend existentes. |

### Pipeline atual

```mermaid
flowchart LR
    V[Upload ou importação autorizada] --> A[FastAPI / Video]
    A --> J[Job + Outbox no PostgreSQL]
    J --> D[Dispatcher / Redis / Celery]
    D --> P[Validação / PCM / Proxy]
    P --> T[Whisper local]
    T --> S[Cenas / Energia / Candidatos / Score]
    S --> L[LLM local opcional e seleção]
    L --> C[Clip + revisão inicial]
    C --> R[FFmpeg / crop / captions]
    R --> O[Artefatos imutáveis / MP4 / SSE]
    C --> E[Editor manual / nova revisão]
    E --> R
```

Modos `media_preparation`, `transcription`, `analysis`, `clips` e `render` continuam disponíveis. A publicação editorial e o fechamento do job passam pela transação com lease, nunca diretamente por uma resposta do LLM.

## Alteração proposta e impacto

Adicionar um núcleo puro de planejamento, consumindo dados normalizados existentes. O diretor produz `ai-edit-plan-v1`; nesta fase nenhum endpoint, job, migration, revisão ou renderer passa a consumi-lo automaticamente. Portanto o comportamento das exportações atuais permanece igual. A flag `STUDIO_AI_EDITOR_ENABLED` governa a construção explícita desse núcleo; habilitá-la não adiciona efeitos ao pipeline atual.

O núcleo oferece:

- categoria manual prioritária ou heurística local PT/EN, com evidências, sinais ausentes e confiança **não calibrada**; conteúdo ambíguo retorna `unknown`;
- dez perfis (podcast, gameplay, educational, storytelling, motivational, vlog, interview, technology, news e tutorial), além do fallback conservador;
- intensidades `soft`, `dynamic`, `high`, com limites de frequência/amplitude; não autorizam cortes de fala nem remoção de fillers;
- decisões tipadas inicialmente para `caption`, `caption_emphasis`, `zoom` e `pause_removal`; políticas de enquadramento, música, normalização, transições e assets ficam como recomendações do perfil;
- justificativa e referência à evidência de cada decisão; nenhuma ação aleatória para preencher uma quota;
- provider estruturado reutilizando transporte LLM local existente, nunca um comando shell ou expressão FFmpeg;
- fallback integral das sugestões LLM inválidas, indisponíveis ou excessivas para o plano determinístico.

### Contratos e conflitos

1. **Duas EDLs com responsabilidades diferentes.** `backend/schemas/editing.py::EditDecisionList` é um plano editorial em tempos absolutos da fonte (`timeline_basis=canonical_video`, `unit=microseconds`). `workers/rendering/edl.py::edit_decision_list` continua sendo o mapa fonte→saída. Na fase 2 um compilador confiável traduzirá pausas para keep intervals e projetará todos os efeitos/captions, sem somar a origem de áudio novamente.
2. **Plano não é vídeo editado.** `planning_only=true` é obrigatório nesta versão. Não contar recomendações como efeitos realizados. Apenas o renderer e seus testes futuros podem declarar aplicação.
3. **Escopo temporal.** O núcleo aceita uma janela de clip de até 120 segundos dentro de uma fonte de até quatro horas, compatível com os limites máximos existentes. Vídeos longos devem ser analisados antes e planejados por clip, evitando um prompt integral e planos ilimitados.
4. **Evidência incompleta.** O relatório de scoring não guarda bins PCM. O adapter só permite remoção de pausas quando recebe as medições originais explicitamente e a transcrição protetora. Lacunas ASR, `POSSIBLE_HESITATION` e `face_frames` não se tornam fatos acústicos/contagem de pessoas.
5. **Preservação da fala e narrativa.** Reutilizar `plan_silence_edits`, manter margens e suas proteções; excluir também pausas marcadas dramáticas e cortes próximos a mudanças fortes de cena. Storytelling preserva todas as pausas por padrão. Um LLM não pode pedir cortes, mudanças de velocidade ou reescrita de texto nesta fase.
6. **Composição temporal.** Overlays distintos podem coexistir. Zooms não se sobrepõem; decisões no intervalo removido não são aceitas. Todos os intervalos permanecem internos à janela e as remoções mantêm pelo menos um segundo e no máximo metade da janela.
7. **Persistência futura.** Na fase 2 salvar o plano JSON versionado como MediaArtifact vinculado ao job/video/projeto e associá-lo à nova ClipRevision. Não criar EditingDecision/GeneratedRender duplicando revisões e RenderJob. Nenhuma migration é necessária na fase 1.
8. **Carga e filas.** Planejamento leve pode usar `io_light`, mas análise acústica/Whisper e render continuam no worker pesado. Handoff futuro precisa de checkpoints duráveis, deadline e fencing; task route sozinho não desmembra o pipeline.

## Arquivos exatos da fase 1

Novos: `backend/schemas/editing.py`; `workers/ai_editor/{__init__,context,profiles,category_detector,rules,director}.py`; `tests/unit/test_ai_editor.py`; estes dois documentos.

Alterações pontuais: `workers/llm/providers.py` (método estruturado reutilizável, sem mudar score); `backend/core/settings.py` e `.env.example` (flag do núcleo); `tests/integration/test_llm_local.py` (estender o servidor fictício e verificar o novo contrato em ambos os protocolos); `README.md` (entrada e limites). Nenhuma dependência nova, banco, UI, Docker ou renderer precisa mudar nesta fase.

## Evolução posterior

```mermaid
flowchart TD
    A[Análise existente / transcrição / cenas / áudio] --> B[Contexto validado por clip]
    B --> C[CategoryDetector + presets]
    C --> D[AIEditingDirector + regras + LLM local opcional]
    D --> E[EditDecisionList validada]
    E --> F[Resolvedor de assets opcional - fases 3/4/7]
    E --> G[Compilador confiável da timeline - fase 2]
    F --> G
    G --> H[FFmpeg existente]
    G -. avaliação fase 6 .-> I[Remotion para gráficos complexos]
    H --> J[Nova revisão / artefatos / export]
    I -.-> J
```

Os futuros estágios ANALYZING_CONTENT, DETECTING_CATEGORY, CREATING_EDIT_PLAN, SEARCHING_ASSETS, DOWNLOADING_ASSETS, PREPARING_TIMELINE, APPLYING_EFFECTS, RENDERING e COMPLETED serão valores de `stage` com estados duráveis existentes; não duplicar enums/status e inventar progresso de etapas que não rodaram.

## Referências estudadas e decisão

Revisão documental e estática, sem executar projetos terceiros ou copiar seus módulos. O estudo detalhado dos snapshots PrimeClip, ClippingBot, AI Clipper e Auto-Editor já está em [REPOSITORY_RESEARCH.md](REPOSITORY_RESEARCH.md), com links fixados e limitações. Os READMEs públicos foram consultados novamente em 03/10/2026.

| Referência primária | Conceito útil e decisão |
| --- | --- |
| [ShortGPT](https://github.com/RayVentura/ShortGPT) | EditingEngine separa decisões JSON/markup, assets e execução. Adotar a separação; manter nosso FFmpeg, transcrição e persistência, sem MoviePy/TinyDB ou serviços pagos obrigatórios. |
| [PrimeClip](https://github.com/lucianodiisouza/PrimeClip) | Pipeline transcrição/cenas/provider/crop/captions/render confirma os pontos já implementados. Reutilizar nossos contratos e jobs duráveis em vez de importar sua arquitetura desktop. |
| [ClippingBot](https://github.com/tayfunkorkmaz/ClippingBot) | B-roll opcional/cache e análise visual orientam fases futuras; matching de keywords não comprova relevância. Nossa remoção de pausas conserva fala e nunca autoriza remover fillers só pelo texto. |
| [AI Clipper](https://github.com/Kusdev00/ai-clipper) | Sinais de hook/densidade/energia são heurísticas, não probabilidade de viralização. Preservar os pesos/scoring atuais e não confundir detecção de categoria com ranking de clips. |
| [Auto-Editor](https://github.com/WyattBlue/auto-editor), [conductor](https://github.com/WyattBlue/auto-editor/blob/master/src/conductor.nim) | Margens, máscaras e timeline central orientam nossa EDL existente. Não introduzir runtime Nim; energia baixa não prova ausência de fala. |
| [Remotion](https://github.com/remotion-dev/remotion), [licença](https://github.com/remotion-dev/remotion/blob/main/LICENSE.md) e [termos oficiais](https://www.remotion.dev/docs/license) | Composições React são uma opção para gráficos complexos. Licença específica e requisitos comerciais precisam de revisão no uso concreto; não presumir MIT. Fase 6 exige PoC de React/Node/render, custo/memória, privacidade/telemetria e licença antes de decisão. |

Para assets futuros: [Pexels API](https://www.pexels.com/api/documentation/) distingue pesquisa de fotos e vídeos; [Freesound API](https://freesound.org/docs/api/overview.html) distingue previews de downloads originais (estes exigem OAuth2). API key sozinha não garante acesso aos originais ou licença de uso de um som. Essas APIs não serão chamadas nesta fase.

## Segurança, privacidade e falhas

Schemas estritos rejeitam campos desconhecidos, NaN/infinito, timestamps negativos/fora da fonte, amplitudes excessivas e ação sem referência real. Textos são dados, nunca comandos/HTML/paths. O núcleo não importa subprocessos, não baixa assets, não recebe chaves nem resolve URLs arbitrárias.

O diretor faz grounding contra seu contexto normalizado. A EDL carrega referências e intervalos de evidência para validação estrutural e explicabilidade. Um JSON acompanhado de evidências autodeclaradas não comprova autenticidade: na fase 2, antes de compilar uma revisão recebida do cliente, comparar referências/intervalos com a análise canônica carregada pelo servidor e reaplicar as regras de preservação. `model_reason` conserva a justificativa subjetiva do modelo local, separada da explicação confiável `reason`; é texto não confiável, não prova factual nem instrução executável.

Providers locais conservam bloqueio de URLs externas, modelos cloud, redirects e proxies; nenhuma transcrição, vídeo ou documento é enviado a serviços externos. Erros de provider viram códigos fixos e não incluem prompt/resposta bruta. Fallback não altera regras atuais de scoring. A confiança de categoria e o julgamento do LLM não são calibrados nem benchmark de qualidade editorial.

Assets das fases seguintes exigem flags independentes desativadas por padrão, secrets em env não versionado, licença/autor/origem/checksum, escrita imutável e quotas/TTL/limite de tamanho. Downloads devem revalidar DNS/destino/redirect e bloquear redes privadas, loopback, link-local, metadata e esquemas não HTTP/HTTPS. Reutilizar e adaptar a proteção de `workers/downloads/network.py` para os CDNs reais; não liberar downloads genéricos. Cache compartilhado não autoriza acesso entre usuários. Logs devem usar IDs técnicos, contagens e códigos, sem conteúdo pessoal ou queries derivadas de material confidencial.

Falhas Pexels → nenhuma inserção; Freesound → biblioteca local autorizada; ElevenLabs → pular; LLM → regras. B-roll → foto → nenhuma inserção, sem geração artificial obrigatória. Normalização é uma recomendação condicionada a medição real, não loudness LUFS inventado.

## Validação prevista

Testes unitários com textos fictícios e FakeLLMProvider: schemas, categorias/ambiguidade/manual override, presets/intensidades, clipping temporal, budgets, pausas medidas e fala protegida, cenas/narrativa, grounding de palavras, fallback atômico e bloqueio remoto antes do transporte. Testes dos protocolos locais em servidor fictício; regressão da suíte Python atual; lint/format. Fase 2 adicionará vídeo sintético com transcrição→plano→render e verificação ffprobe de áudio/duração/validade. A fase 1 não deverá declarar esse novo render E2E concluído.
