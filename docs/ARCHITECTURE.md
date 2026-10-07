# AI VIDEO CLIP STUDIO — Arquitetura proposta

Este documento preserva a proposta inicial. A implementação executada e a atualização de 03/10/2026 estão em PHASE8_STATUS.md (registro operacional local) e [DOWNLOAD_AND_ARCHITECTURE.md](DOWNLOAD_AND_ARCHITECTURE.md).

Data da análise: 02/10/2026. Estado: desenho para implementação incremental; aplicativo ainda não implementado nem validado em execução.

Este documento define a arquitetura própria a partir dos requisitos e da [pesquisa dos repositórios](REPOSITORY_RESEARCH.md). A sequência de entrega e os critérios de aceite estão no [plano de implementação](IMPLEMENTATION_PLAN.md). Nenhum código dos cinco projetos foi incorporado nesta entrega.

## 1. Decisões principais

| Tema | Decisão | Motivo e limite |
| --- | --- | --- |
| Organização | Monorepo; backend modular e worker separado | Reduz operações no MVP, preservando contratos entre componentes |
| Web | Next.js, React, TypeScript, Tailwind CSS | Dashboard e editor Web; componentes interativos no cliente |
| API | Python 3.12, FastAPI, Pydantic | Validação e coordenação; processamento pesado fora de requisições |
| Persistência | PostgreSQL, SQLAlchemy e Alembic | Projetos, versões, transcrições e jobs duráveis; migrations desde a fase 1 |
| Mensageria | Redis como broker, Celery como executor | Etapas, tentativas, filas e controle de processos |
| Mídia | FFmpeg/ffprobe, faster-whisper, OpenCV | Renderização, transcrição local e análise visual desacopladas |
| Storage | StorageProvider com implementação local | Identificadores opacos; sem caminhos físicos no frontend |
| IA | LLMProvider; Ollama local e adaptador OpenAI-compatible na fase 7 | Seleção determinística funciona sem LLM e sem API paga |
| Legendas | Modelo editorial comum; ASS/libass no render | Evita Chromium no worker inicial; preview CSS é aproximado |
| Importação | Upload primeiro; URL HTTPS direta em hosts explicitamente permitidos | Sem downloader genérico de plataformas, cookies ou autenticação remota |
| Publicação | Exportação de MP4 para download | Integrações para publicar nas redes ficam fora do MVP |

Versões exatas das dependências, imagens, modelos e fontes serão fixadas e testadas na fase correspondente. A combinação proposta ainda não passou por instalação em Python 3.12 ou benchmark de CPU/GPU.

## 2. Celery versus Dramatiq

Ambos podem executar tarefas demoradas com Redis. A duração do vídeo, isoladamente, não determina a escolha.

| Critério | Celery | Dramatiq |
| --- | --- | --- |
| Etapas e distribuição de trabalho | Tasks, roteamento e composição de workflows | Actors, filas e composição também disponíveis |
| Retentativas | Política explícita, backoff e limites | Retentativas automáticas e middleware; configurar limites |
| Execução pesada | Pool de processos e roteamento para workers dedicados | Processos/threads; dimensionamento e isolamento precisam ser definidos |
| Limites de tempo | Limites soft/hard; timeout próprio para subprocessos continua necessário | Limites best-effort não interrompem toda chamada nativa ou de sistema |
| Custo operacional | Mais configuração | Interface mais simples |

**Escolha: Celery**, pela adequação ao fluxo com etapas retomáveis, renderizações por clip e separação futura de CPU/GPU. É uma decisão de projeto, não um resultado de benchmark. Dramatiq continua sendo alternativa válida se a simplificação operacional se tornar prioritária. As limitações de tempo e as exigências de idempotência constam nas documentações de [Celery](https://docs.celeryq.dev/en/stable/userguide/tasks.html) e [Dramatiq](https://dramatiq.io/guide.html).

Workers serão executados em containers Linux; o desenvolvimento em Windows usará Docker/WSL2. No início, concurrency=1 e prefetch=1 são parâmetros conservadores a testar. GPU será um perfil opcional, com versões de CUDA/CTranslate2 verificadas separadamente.

Redis não será a fonte oficial de status. A documentação de [Redis no Celery](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html) descreve redelivery por visibility timeout. O timeout do broker deve exceder o limite total de uma etapa, incluindo espera prevista; aumentar esse limite também atrasa a recuperação de mensagens perdidas. Etapas devem ser limitadas, com checkpoint, e não um processamento ilimitado de horas sem recuperação.

## 3. Topologia

```mermaid
flowchart LR
    U[Usuário] --> W[Next.js Web]
    W --> A[FastAPI]
    A --> P[(PostgreSQL)]
    A --> S[StorageProvider local]
    O[OutboxDispatcher] --> P
    O --> R[(Redis broker)]
    R --> C[Celery worker]
    C --> P
    C --> S
    C --> F[FFmpeg / ffprobe]
    C --> T[faster-whisper]
    C --> V[OpenCV]
    C --> L[LLMProvider opcional]
    L --> OL[Ollama local]
    L -. configuração autorizada .-> EX[API compatível externa]
```

No Compose final haverá `web`, `api`, `worker`, `postgres` e `redis`. API e worker compartilham o volume de mídia no mesmo host. PostgreSQL/Redis não terão portas publicadas por padrão. O OutboxDispatcher começa como rotina leve no ciclo de vida da API; pode virar um serviço separado ao escalar. Ele só coordena mensagens e recuperação, sem transcrever ou renderizar.

A API pode ter ffprobe para validação técnica em subprocesso isolado. O worker contém FFmpeg com libass, modelos de transcrição e dependências visuais. Não compartilhar um modelo Whisper carregado através de fork: inicializar/cachear dentro de cada processo de worker.

## 4. Estrutura prevista

Esta é a árvore futura, não uma lista de arquivos já criados.

```text
ai-video-clip-studio/
├── apps/web/                 # Next.js: dashboard, upload, clips, editor
├── backend/
│   ├── api/                  # endpoints, auth, dependências HTTP
│   ├── core/                 # settings, segurança, tempo, contratos
│   ├── models/               # SQLAlchemy; entidades PostgreSQL
│   ├── schemas/              # DTOs Pydantic e configuração versionada
│   ├── services/             # casos de uso, jobs, projetos, edições
│   └── migrations/           # Alembic
├── workers/
│   ├── tasks/                # entrada Celery e coordenação de etapas
│   ├── transcription/        # transcriber
│   ├── scene_detection/      # detector e vision_analyzer
│   ├── scoring/              # segmenter, ClipScoringEngine, selector
│   ├── pacing/               # PacingEngine e filler_remover
│   ├── reframing/            # face tracking e crop planner
│   ├── captions/             # captioner, presets, ASS
│   └── rendering/            # clipper, FFmpegRunner, renderer
├── storage/                  # contratos e LocalStorageProvider
├── tests/{unit,integration,e2e,fixtures}/
├── docker/                   # Dockerfiles web/API/worker
├── docs/                     # arquitetura, pesquisa, plano, decisões
├── scripts/                  # setup, dispatcher/recovery, fixtures
├── pyproject.toml            # pacotes backend/workers e lock associado
├── .env.example              # nomes/valores fictícios; sem segredos
├── .gitignore
├── docker-compose.yml
└── README.md
```

Camada HTTP chama serviços; serviços emitem comandos com IDs; tasks usam componentes de processamento; componentes recebem estruturas tipadas e retornam artefatos. Algoritmos de scoring, segmentação e tempo devem ser testáveis sem FastAPI, PostgreSQL, Celery ou Whisper.

## 5. Contratos entre componentes

| Componente | Entrada → saída | Responsabilidade |
| --- | --- | --- |
| StorageProvider | chave opaca/stream → objeto, metadados, stream | Leitura/escrita e integridade; implementação local primeiro |
| MediaProbe | arquivo validado → MediaMetadata | Streams, codecs, duração, resolução, rotação, timebase |
| AudioExtractor | vídeo → PCM + origem temporal | Áudio para ASR e métricas; preserva alinhamento com vídeo |
| Transcriber | áudio/configuração → TranscriptResult | Texto, segmentos, palavras e qualidade disponível |
| SceneDetector | vídeo → SceneBoundary[] | Mudanças de cena com versão do algoritmo |
| VisionAnalyzer | frames amostrados → VisualSignals | Movimento/saliência; não identifica pessoas por nome |
| AudioAnalyzer | PCM → AudioSignals | Energia, VAD, clipping e pausas; não confundir volume com qualidade |
| Segmenter | transcrição/cenas/configuração → Candidate[] | Intervalos compreensíveis dentro dos limites de duração |
| ClipScoringEngine | candidato/sinais → ScoreBreakdown | Métricas normalizadas, pesos, motivos e cobertura |
| ClipSelector | candidatos → seleção ordenada | Diversidade, limites e controle de sobreposição |
| PacingEngine | áudio/VAD/palavras → sugestões de pausa | Sugere intervalos; remoção configurável e desligada inicialmente |
| FillerRemover | palavras/regras aprovadas → sugestões | Hesitações; edição opcional sem alterar a transcrição original |
| Reframer | vídeo/candidato/detecções → CropTrack | Região de interesse, suavização e fallback |
| Captioner | palavras/EditDecisionList/estilo → CaptionDocument + ASS | Agrupamento e sincronização na timeline de saída |
| Clipper | fonte/EditDecisionList → sequência de mídia | Cortes precisos e áudio/vídeo sincronizados |
| Renderer | mídia/crop/captions/configuração → MP4 + relatório | FFmpeg com argumentos e filtros controlados |
| LLMProvider | contexto permitido/schema → SemanticAssessment | Ollama/compatível; timeouts, validação e fallback |

Contratos incluem `schema_version`, IDs, tempos, avisos e metadados de origem. Artefatos são identificados por hash da fonte, versão do algoritmo/modelo e hash de configuração. Contratos rejeitam NaN, infinitos, intervalos invertidos e referências fora da mídia.

## 6. Fluxo e durabilidade dos jobs

1. Usuário cria projeto e confirma que tem autorização para processar a mídia.
2. Upload vai para área de quarentena com nome gerado. Contar bytes durante streaming; extensão/MIME declarado não bastam.
3. Validar assinatura do container e fazer ffprobe com limite de tempo/recursos. Rejeitar arquivos sem stream de vídeo decodificável ou fora dos limites. Fonte aprovada vira objeto imutável.
4. Criar ProcessingJob e evento OutboxEvent na mesma transação PostgreSQL; responder `202` com job_id. A requisição não espera processamento de vídeo.
5. Dispatcher reclama outbox atomicamente, com lease e `FOR UPDATE SKIP LOCKED`, e publica somente IDs no Redis. Marcar publicado após aceite do broker. Se Redis estiver indisponível, o evento permanece pendente e o cliente vê o estado de espera. A confirmação perdida pode gerar duplicata; a chave de idempotência da outbox é única.
6. Worker adquire lease/token da etapa por operação atômica no PostgreSQL, verifica versão e checkpoints, e processa fora de transação longa.
7. Concluir uma etapa publica artefatos imutáveis e registra referência/checkpoint e próxima outbox em transação curta. Tentativas têm caminhos próprios; compare-and-swap no banco condiciona checkpoint e ponteiro do artefato ao token/versão atuais. JobStep controla leases também de RenderJob.
8. Após transcrição, executar detecção de cenas e análises; segmentar, pontuar e selecionar. RenderJob independente para cada clip.
9. Atualizar progresso durável; disponibilizar preview/download autenticado. Marcar COMPLETED apenas após todos os renders requeridos terem sucesso.

`acks_late` só será usado com tarefas idempotentes. Duplicatas, falha entre publicação e commit, worker perdido e lease expirada serão casos de teste. Não prometer exactly-once. Um reconciliador do dispatcher verifica leases vencidas, orçamento de tentativas e outbox não publicada. Fencing token impede que worker antigo sobrescreva o resultado de tentativa atual.

Retries limitados para falhas transitórias; mídia inválida e erros de configuração são permanentes. Timeout de FFmpeg termina apenas o grupo de processos daquele job. Hard kill de worker pode deixar filhos: executar subprocessos com supervisão/grupo próprio, shutdown controlado e limite de recursos no container. Não usar cancelamento global de todos os vídeos.

## 7. Estados e progresso

Estados de ProcessingJob/RenderJob: `PENDING`, `DOWNLOADING`, `TRANSCRIBING`, `ANALYZING`, `SELECTING`, `EDITING`, `RENDERING`, `COMPLETED`, `FAILED`. `stage` detalha ingestão, extração de áudio, cenas, scoring, captions etc. Upload local pula DOWNLOADING. EDITING no job representa preparação automatizada; o rascunho humano usa estado próprio `DRAFT`/`READY` em ClipRevision e não mantém worker ocupado.

Falhas têm `error_code`, mensagem pública sanitizada, tentativa e fase. Resultados parciais são preservados, mas o job fica FAILED com `partial_results=true` quando algum render obrigatório falha. Transição/retry fica no histórico; reprocessamento cria nova execução. Cancelamento cooperativo completo é evolução posterior; não anunciar esse botão antes de implementar e testar um estado explícito.

Se não houver candidato elegível, concluir a análise com COMPLETED, `outcome=no_eligible_candidates`, lista vazia e explicação; não informar que houve renderização. Para casos com clips selecionados, exigir artefatos verificáveis antes de COMPLETED.

Marcos iniciais de interface, **propostos e sem promessa de tempo restante**:

| Etapa | Intervalo de progresso |
| --- | --- |
| Ingestão, probe e extração | 0–10% |
| Transcrição | 10–35% |
| Cenas, áudio e visão | 35–50% |
| Segmentação, scoring e seleção | 50–60% |
| Pacing/reframe/preparação | 60–78% |
| Legendas e estilo | 78–85% |
| Renders de todos os clips | 85–99% |
| Commit e verificação final de artefatos | 100% |

Dentro de etapas usar informação mensurável: segundos transcritos, frames analisados, `out_time` do FFmpeg e renders concluídos. Se indisponível, exibir atividade indeterminada. Progresso monotônico por execução; nova tentativa explícita, sem porcentagem fictícia. Polling HTTP inicial; SSE com reconexão/eventos duráveis posteriormente. Não depender de WebSocket global em memória.

## 8. Modelo PostgreSQL

| Entidade | Campos/relacionamentos essenciais |
| --- | --- |
| User | UUID, identificador local, created_at; provedor de identidade posterior |
| Project | user_id, título, plataforma, duração, estilo, configuração versionada, status |
| Video | project_id, storage_key, checksum, bytes, MIME detectado, metadados, duration_us, autorização/origem |
| Transcript | video_id, modelo/revisão, idioma, language_probability, texto, status |
| TranscriptSegment | transcript_id, ordinal, start_us/end_us, texto, avg_logprob/no_speech_prob quando disponíveis |
| TranscriptWord | segment_id, ordinal, start_us/end_us, texto, probability nullable, timestamp_source |
| Scene | video_id, start_us/end_us, sinal de mudança, detector_version |
| ClipCandidate | processing_job_id, video_id, intervalo, métricas, pesos, score, reasons, coverage, versão |
| Clip | project_id, candidate_id opcional, intervalo-fonte, current_revision_id, score original |
| ClipRevision | clip_id, revision, EditDecisionList, captions corrigidas, crop, áudio, estilo, created_at |
| ProcessingJob | project_id, execução/configuração, status, stage, progress, tentativas, heartbeat, lease/token |
| RenderJob | clip_revision_id, status, progress, configuração, artefatos, erro/tentativas |
| JobStep / JobEvent | job_id, etapa, checkpoints, transições, seq, tempos, erro sanitizado |
| OutboxEvent | comando/IDs, chave de idempotência, estado, tentativas, next_attempt_at |
| MediaArtifact | chave, checksum, tipo, bytes, origem/versão; referências de vídeo, preview, ASS e MP4 |

Tempo de mídia: BIGINT em microssegundos relativos à origem canônica do vídeo; intervalos semiabertos `[start_us,end_us)`. Guardar start_time/PTS/timebase e offsets de cada stream, inclusive negativos, nos metadados brutos; converter para origem canônica antes de juntar áudio, vídeo e ASR. Timestamps de auditoria: timestamptz em UTC. FPS/timebase racionais nos metadados; evitar decisões com floats cumulativos. Checks start>=0, end>start e limites da fonte; ordenação explícita. Índices por owner/projeto, job/status/updated_at e transcrição/ordinal. Configurações em JSONB com schema/version; IDs e relações centrais em colunas/FKs.

Não converter ausência de probabilidade em zero nem chamar avg_logprob de confiança calibrada. Armazenar métricas originais do ASR; se a interface exibir confiança estimada, indicar derivação e versão. A documentação de [faster-whisper](https://github.com/SYSTRAN/faster-whisper#word-level-timestamps) confirma timestamps por palavra; VAD/ASR não garantem precisão editorial.

## 9. ClipScoringEngine e seleção

Gerar candidatos por fronteiras de frases/palavras e pausas, aproveitando cenas como sinal, sem cortar uma ideia em toda mudança visual. Janelas controladas cobrem 15–30, 30–60 e 60–90 segundos. Automático escolhe entre esses intervalos segundo continuidade. Vídeo curto demais ou sem segmentos elegíveis produz explicação explícita, não um clip inventado.

Cada métrica `m_i` fica em [0,1]. Métricas e pesos precisam ser finitos; pesos `w_i` não negativos, versionados e com soma do perfil igual a 1 dentro de tolerância numérica proposta de 1e-6. Para métricas disponíveis `A`:

`Clip Score = round(100 * sum(w_i*m_i, i in A) / sum(w_i, i in A))`

Se o denominador for zero, resultado indisponível. Coverage é a fração do peso configurado que foi observada. Ausência de métrica não recebe valor fictício; scores de perfis/coberturas diferentes não são diretamente comparáveis. Exibir score, cobertura, motivos e limitações. Persistir todos os termos para auditoria.

| Sinal | Medição proposta | Peso fase 3 | Peso fase 7 |
| --- | --- | --- | --- |
| hook | Começo, perguntas/curiosidade e sinais de abertura por idioma | 0,20 | 0,20 |
| speech | Densidade de palavras/fala, pausas e penalização de fala truncada | 0,20 | 0,15 |
| audio | VAD, energia relativa, contraste e penalização de saturação | 0,15 | 0,10 |
| visual | Mudanças, atividade visual e continuidade; limitar excesso | 0,15 | 0,10 |
| semantic | Coerência, informação, curiosidade, independência e conclusão via LLM | 0,00 | 0,20 |
| standalone | Fronteiras completas e dependência contextual aproximada por heurísticas | 0,30 | 0,25 |

Pesos são **proposta inicial**, não derivados de resultados medidos. Em fases sem LLM, heurísticas não comprovam entendimento semântico. Na fase 7, sinais determinísticos continuam com 80% do peso: standalone permanece heurístico; toda avaliação LLM pertence somente à dimensão semantic (20%), evitando contagem dupla. Registrar configuração efetiva se LLM faltar; mudar a participação de IA exige nova configuração explícita.

Motivos devem refletir evidências: “inicia com pergunta” pode ser determinístico; “conclusão clara” só aparece como avaliação heurística/IA identificada, não fato garantido. Seleção ordena por score, limita quantidade configurável, usa interseção real dos intervalos/IoU para evitar duplicatas e promove diversidade por tema/região temporal. Perguntas e volume alto, isoladamente, não implicam engajamento.

Gameplay sem fala requer perfil específico com áudio/cenas/atividade e aviso de baixa cobertura; não reutilizar o perfil de podcast nem anunciar análise de eventos do jogo sem detector próprio. O indicador é **Clip Score**, nunca probabilidade ou garantia de viralização.

## 10. Pacing, corte e sincronização

PacingEngine combina RMS/energia em janelas, VAD e timestamps de fala. Parâmetros versionados: mínimo de pausa, limiar, margem anterior/posterior, preservação de respiração e proporção máxima removida. Só lacunas ASR não são prova de silêncio. Sugestões exigem ausência de fala/atividade relevante; não remover contexto, música intencional ou reação apenas por volume baixo.

FillerRemover separado, idioma explícito e desligado por padrão. Não remover palavra necessária ao sentido. Transcrição original permanece imutável; editar somente uma ClipRevision. Sem regra de remoção automática aprovada, exportar o intervalo contínuo.

EditDecisionList contém intervalos-fonte mantidos, ordenados e não sobrepostos, com offsets de saída contíguos. Para cada trecho, `output_time = accumulated_kept_duration + (source_time - kept_start)`. Palavras/cenas/crop são intersectados e remapeados; palavras cortadas parcialmente exigem ajuste da borda ou rejeição. Mudar início/fim ou remover pausas recalcula duração, captions e crop. Mostrar tempo da fonte e tempo do clip separadamente.

## 11. Auto-reframe

Normalizar rotação/SAR antes da análise. Para 1920x1080, uma janela 9:16 preservando altura tem largura próxima de 607,5 pixels; limitar/coordenar dimensões pares e escalar para 1080x1920. O upscale não recupera detalhe ausente.

OpenCV detecta faces com modelo/cascade cuja licença e checksum serão verificados antes de distribuir. Amostrar frames, associar detecções temporalmente, escolher assunto por persistência/tamanho/localização e permitir escolha manual. EMA/interpolação com velocidade máxima e reset por cena evitam oscilações. Perder uma face mantém brevemente a posição e depois retorna ao fallback; várias pessoas exigem composição conservadora.

Sem face, combinar movimento/saliência simples e continuidade; fallback explícito de crop central ou fit com fundo preenchido. Gameplay/telas podem preferir fit para preservar interface. Não apresentar isso como compreensão universal do assunto.

CropTrack guarda posições normalizadas e timestamps. Na fase 4, renderizar o trajeto por expressões FFmpeg geradas internamente e limitadas ou por interpolação de frames no worker, escolhendo após benchmark. Testar que o render consome todos os keyframes: um primeiro keyframe ou mediana isolada produz crop estático.

## 12. Legendas, efeitos e editor

CaptionDocument: palavras, tempos na saída, agrupamentos, estilo e resolução de referência. Presets Minimal, Bold, Podcast, Dynamic e Karaoke são configurações próprias. Controles: fonte permitida, tamanho limitado, posição normalizada, máximo de palavras, cor/highlight, background, outline e shadow. Karaoke exige tempos por palavra disponíveis; caso contrário desabilitar ou indicar estimativa aprovada.

ASS/libass fornece burn-in no MP4. Escapar texto e impedir tags ASS arbitrárias. Usar uma fonte aberta local com licença arquivada; não baixar fontes de origem desconhecida. Exportar SRT/VTT como complemento previsto, sem prometer highlight equivalente nesses formatos.

Preview no navegador usa os mesmos tempos/configuração, mas CSS e libass podem diferir. “Preview fiel” será o MP4 de proxy renderizado no backend; não afirmar igualdade visual entre implementações. Testes com acentos, quebras, alinhamento e resolução são critério de aceite. A estratégia HTML/Playwright do Cutstorm é alternativa futura se o requisito de equivalência justificar o custo.

Editor fase 6: player, timeline simples, trim, texto/tempos das captions, estilo/posição, crop/zoom e volume. Música somente de arquivo autorizado do usuário, sem catálogo externo automático; mix/ducking opcionais e limitados. Waveform, múltiplas faixas, B-roll automático e editor complexo ficam para evolução posterior.

Salvar rascunho versionado com controle otimista (`revision`/ETag); conflito retorna 409. Render solicitado captura uma revisão imutável, cria RenderJob e retorna 202. Cada export tem chave/ID próprios, preservando anteriores. Edição manual torna o score de seleção original historicamente informativo; não exibir score original como reavaliação automática do trecho editado.

Primeiro MP4 alvo: 1080x1920, H.264/AAC, yuv420p, SAR 1:1, faststart e FPS configurado. Defaults propostos de 30 FPS/CFR precisam de teste com VFR e diferenças de origem. Presets de plataforma são conveniência, não garantia de cumprir regras atuais de publicação; conferir requisitos oficiais antes da fase de exportação.

## 13. API inicial

| Método/rota | Contrato |
| --- | --- |
| POST /v1/projects | Criar projeto com plataforma/duração/estilo e autoria |
| POST /v1/projects/{id}/videos | Upload multipart validado e autorização declarada |
| POST /v1/projects/{id}/imports | URL permitida; 202 e job_id; adaptador restrito |
| POST /v1/projects/{id}/processing-jobs | Iniciar geração; Idempotency-Key; 202 |
| GET /v1/jobs/{id} | Status, etapa, progresso, avisos/erro sanitizado |
| GET /v1/projects/{id}/clips | Lista com score/motivos/intervalos e artefatos |
| GET /v1/clips/{id}/revisions/{revision} | Rascunho/versionamento |
| PATCH /v1/clips/{id} | Nova revisão validada, controle otimista |
| POST /v1/clips/{id}/renders | Render da revisão solicitada; 202 |
| GET /v1/artifacts/{id}/content | Stream/Range autorizado para preview/download |
| GET /health/live e /health/ready | Processo e dependências/configuração, sem segredos |

Validação barata acontece na API; inspeção custosa e importação ocorrem em etapa de ingestão no worker. Upload pode concluir com validação técnica pendente: objeto fica em quarentena e nenhuma geração é liberada até aprovação. Todo ID é resolvido dentro do owner/projeto; UUID não substitui autorização.

Idempotency-Key é vinculada a owner, rota e hash do payload, com restrição única no banco: repetição idêntica retorna o mesmo recurso/job; reutilização com payload diferente retorna 409. Não gravar nem transportar segredos nessa chave.

## 14. Segurança e privacidade

- Default: instalação local de um operador, portas Web/API somente em loopback. IdentityProvider local cria um principal estável e usa sessão protegida configurada fora do Git; todas as consultas filtram owner. Validar Host/Origin, cookies HttpOnly/SameSite e CSRF conforme sessão mesmo em loopback. Acesso público/multiusuário depende de autenticação real, TLS e testes de isolamento antes de liberar portas.
- Vídeos, transcrições, imagens de faces e edições permanecem locais. Ollama local é o default; sem telemetria de conteúdo. Face tracking não cria identidade biométrica persistente nem envia frames para análise externa.
- Adaptador externo começa desativado. Só processa conteúdo público/fictício autorizado e não confidencial, com política explícita de dados. Consentimento genérico não autoriza enviar informações pessoais/internas. Transcrições/frames brutos privados não entram em prompts externos.
- Limites iniciais propostos: 2 GiB, 2 horas e 4K por fonte; configuráveis e sujeitos a teste do equipamento. Enforce bytes reais, duração, streams e recursos; não copiar o limite de 100 GiB do Cutstorm.
- Extensão/MIME/signatura/probe devem concordar. Allowlist inicial MP4/MOV/WebM com container validado. Rejeitar executáveis, playlists e manifests que referenciem recursos externos; FFmpeg/ffprobe trabalham só com mídia local e protocolos estritamente necessários.
- Não usar shell=True nem strings executáveis. subprocess com lista de argumentos; templates próprios de filtros; numerais/enums limitados. Não permitir flags, filtergraph, fontes, caminhos ou tags de legenda arbitrários fornecidos pelo usuário.
- Storage valida chave gerada, resolve caminho dentro da raiz e rejeita traversal/symlinks que escapem dela. Nomes enviados servem somente como rótulos sanitizados, sem compor paths.
- Importação: HTTPS/porta 443, hosts administrativamente permitidos, sem userinfo/URLs assinadas com credenciais, sem localhost/IPs privados/reservados/link-local/metadata. Resolver A/AAAA; rejeitar qualquer destino proibido; conectar ao endereço aprovado preservando TLS/Host e impedir nova resolução não validada. Revalidar cada redirect; limitar redirects/bytes/tempo e bloquear proxies implícitos. Cobrir DNS rebinding/IPv6 nos testes e aplicar restrição de egress no deployment.
- O usuário confirma direitos; isso registra declaração, não prova de titularidade. Sem DRM, paywalls, cookies importados, scraping autenticado ou conteúdo privado. Página YouTube/TikTok/Instagram não equivale a URL direta suportada. Novos adaptadores requerem análise de autorização e termos.
- Logs registram IDs, etapa, duração/recursos e códigos de erro. Não registrar texto transcrito, nomes pessoais, URL completa, querystrings, headers, credenciais ou stderr integral do FFmpeg. Tracebacks detalhados ficam limitados e sanitizados.
- `.env`/mídia/cache/modelos fora do Git; `.env.example` só com nomes e valores fictícios/vazios. Não gerar segredos em documentação. Containers sem root, limites de CPU/RAM/disco e dependências fixadas.
- Retenção/limpeza serão configuráveis e explícitas; preservar fontes e versões. Exclusão de dados requer comando/autorização do usuário, inclusive antes de adicionar limpeza automática. Rate limiting fica para evolução; quotas de upload/jobs e bind local são mínimos desde a fase 1.

## 15. Licenças e rastreabilidade

PrimeClip e Cutstorm têm MIT verificável; Auto-Editor tem Unlicense. AI Clipper e ClippingBot declaram MIT no README, mas não possuem texto LICENSE/COPYING no snapshot consultado: não incorporar código até resolver a autorização documental. A decisão inicial é usar conceitos dos cinco e implementar módulos originais.

Se alguma adaptação MIT for aprovada no futuro, manter os avisos completos exigidos e registrar repositório, SHA, arquivos e mudanças em THIRD_PARTY_NOTICES. Dependências, pesos de modelos, fontes e binários têm licenças próprias. FFmpeg varia com opções de build; libx264 habilita componentes GPL. Não concluir automaticamente que a licença do processo se aplica ao backend; auditar a distribuição concreta do binário/container e suas obrigações. Fonte: [licenciamento oficial do FFmpeg](https://ffmpeg.org/legal.html).

## 16. Validação, observabilidade e limites

Testes por fase: unidade dos algoritmos/contratos, integração real de mídia curta e infraestrutura, e E2E quando houver Web. Fixtures próprias/sintéticas; mocks para custo, sem chamá-los de validação do Whisper real. Ao menos uma execução real de FFmpeg desde a fase 1; execução ASR real pequena na fase 2; pipeline completo real ao concluir fase 4/8.

Medir duração de etapa, fila/lease, retries, throughput de frames, pico de RAM, bytes armazenados e falhas por categoria. Progresso e eventos auditáveis são básicos; dashboards/tracing detalhado chegam na fase 8. Desempenho, precisão de reframe e qualidade de seleção permanecem hipóteses até benchmark com corpus autorizado, incluindo PT-BR.

Riscos principais: custo de CPU/modelos, mídia/VFR difícil, captions divergentes no preview, heurísticas de score sem calibração, faces múltiplas e perda de assunto, falhas de filas/processos e licenças de artefatos. O [plano](IMPLEMENTATION_PLAN.md) define testes e gates correspondentes. Nenhuma funcionalidade descrita aqui foi declarada pronta.
