# AI VIDEO CLIP STUDIO — Pesquisa dos repositórios

Data da pesquisa: 02/10/2026. Escopo: os cinco repositórios públicos indicados pelo usuário, seus READMEs, estrutura, manifestos, licenças e componentes relevantes. As conclusões distinguem fatos observados, inferências estáticas e decisões propostas.

## 1. Método, versões e limites

As branches públicas foram resolvidas pela API do GitHub e a leitura relevante foi fixada nos SHAs abaixo. GitHub/raw e API pública foram consultados sem autenticação e sem transmitir arquivos locais. Código foi lido em memória: não houve clone, execução, instalação, cópia para o projeto ou importação dos módulos pesquisados. Não foram acessadas pastas pessoais.

| Repositório | Revisão examinada | Data do commit (UTC) | Licença observada |
| --- | --- | --- | --- |
| [PrimeClip][P0] | `40826a400cfc3148aefc6265cc3d92acdd72cf0e` | 2026-06-22T03:09:23Z | MIT, arquivo LICENSE presente |
| [AI Clipper][A0] | `5173cf41c99ac2800a65df13ca90bddc8053c7f7` | 2026-06-02T20:01:42Z | MIT declarada no README; documentação incompleta |
| [ClippingBot][B0] | `47eb921b9f5b69ca6e53ab3881600e3f63f54af5` | 2026-03-29T04:23:14Z | MIT declarada no README; documentação incompleta |
| [Cutstorm][C0] | `e39a25c961468d120688607c4f6de3aeab6c5209` | 2026-05-07T08:04:59Z | MIT, arquivo LICENSE presente |
| [Auto-Editor][E0] | `6512833d6cebc41f7ef45bd4e311e51be08c116b` | 2026-10-02T00:53:07Z | Unlicense, arquivo LICENSE presente |

São snapshots para rastreabilidade, não compromisso de que HEAD futuro manterá esses comportamentos. Dependências transitivas, assets e modelos não receberam auditoria completa. Bugs apontados são riscos inferidos pela leitura, sem reprodução em runtime. A presença de testes nos projetos não comprova que eles passam.

## 2. Matriz de componentes

“Referência” significa estudar o conceito e escrever implementação própria. “Adaptável” significa candidato técnico para revisão futura, sem incorporação nesta entrega. O MVP inicial usará módulos originais. Na coluna licença, “MIT incompleta” indica declaração no README sem LICENSE/COPYING no snapshot.

| REPOSITÓRIO | COMPONENTE | UTILIDADE | COMO SERÁ USADO | LICENÇA | RISCO |
| --- | --- | --- | --- | --- | --- |
| PrimeClip | [Pipeline][P3] | Sequência áudio→ASR→cenas→seleção→render | Principal referência da ordem; nova coordenação Celery | MIT | Fluxo desktop; resultado completed pode ocultar falhas de clips |
| PrimeClip | [Transcriber][P4] | faster-whisper e palavras temporizadas | Contrato próprio; adaptador tecnicamente adaptável | MIT | auto vira CPU; custo/modelo e alinhamento precisam de teste |
| PrimeClip | [LLM registry][P5] | Ollama e APIs compatíveis | Referência para LLMProvider com schema e fallback | MIT | Stub Gemini; provedores remotos enviam transcrição |
| PrimeClip | [Face tracking/crop][P6] | IoU, persistência e suavização | Referência para detector e CropTrack originais | MIT | Maior face não identifica locutor; crop final pode ficar estático |
| PrimeClip | [Captions][P7] | Agrupar palavras, SRT/ASS, estilos | Adaptável; primeira versão original em ASS | MIT | ASS básico não demonstra highlight contínuo por palavra |
| PrimeClip | [Renderer][P8] | Filtros FFmpeg e MP4 | Referência para FFmpegRunner seguro | MIT | Motion não consumido; distribuição FFmpeg/libx264 separada |
| PrimeClip | [Jobs/storage/DB][P9] | Compreender ciclo local | Referência; substituir por jobs duráveis e isolamento | MIT | Memória, SQLite, cancelamento global e colisão de saídas |
| AI Clipper | [Scoring][A3] | Features de hook, fala, áudio, cenas | Referência conceitual para ClipScoringEngine original | MIT incompleta | Pesos fixos, viés inglês e ausência de calibração |
| AI Clipper | [Seleção][A3] | Candidatos e sinais de mudança de assunto | Referência; nova seleção por interseção de intervalos | MIT incompleta | Dedup por distância dos inícios preserva sobreposição |
| AI Clipper | [Corte/ASS][A4] | Crop, FFmpeg e legendas | Apenas referência de responsabilidades | MIT incompleta | Licença incompleta e acoplamento ao fluxo Flask |
| AI Clipper | [Ollama][A5] | Texto de postagem e hashtags | Referência secundária; fora do MVP | MIT incompleta | Não confundir caption social com legenda sincronizada |
| ClippingBot | [Transcriber/segmenter][B3] | Fronteiras de frases e setup/payoff | Interfaces e algoritmos próprios | MIT incompleta | PT-BR exige avaliação; excesso de heurísticas |
| ClippingBot | [Scorer][B4] | Pesos por plataforma e motivos | Referência para métricas explicáveis versionadas | MIT incompleta | Ranking relativo dificulta comparação; bônus inconsistentes |
| ClippingBot | [Reframer][B5] | Tracking e crop suavizado | Referência; implementação OpenCV própria | MIT incompleta | Atividade facial não comprova quem fala |
| ClippingBot | [Filler remover][B6] | Pausas, repetições e hesitações | Conceito separado; opcional e desligado por padrão | MIT incompleta | Risco de sentido alterado e captions fora de sincronia |
| ClippingBot | [Captioner][B7] | ASS estático/animado | Referência de estilos e tempo | MIT incompleta | Remapeamento temporal precisa ser centralizado |
| ClippingBot | [Vision analyzer][B8] | Frames e análise via Ollama | Referência para VisionAnalyzer local opcional | MIT incompleta | Endereço configurável pode enviar frames; cv2 faltante no manifesto |
| ClippingBot | [Música/B-roll][B9] | Mix/ducking e inserções | Música autorizada no editor; B-roll para evolução posterior | MIT incompleta | Biblioteca vazia; Pexels externo e integração não demonstrada |
| Cutstorm | [Editor/estado][C3] | Preview, estilos, trim, undo e autosave | Referência UX; componentes MIT adaptáveis após PoC | MIT | Vite→Next; estado local e JSON não dão isolamento multiusuário |
| Cutstorm | [Overlay/render HTML][C4] | Compartilhar captions de preview/export | Referência; ASS primeiro, HTML como alternativa futura | MIT | Chromium/Playwright, screenshots e sandbox aumentam custo |
| Cutstorm | [Transcrição][C5] | Cache, VAD e alinhamento WhisperX | Referência; faster-whisper simples primeiro | MIT | Tempos sintetizados são estimativas; WhisperX amplia dependências |
| Cutstorm | [Silence][C6] | Padding e remapeamento editorial | Referência do mapa de tempo; usar áudio/VAD também | MIT | Lacunas ASR não comprovam silêncio acústico |
| Cutstorm | [Docker/jobs][C7] | Self-hosted e export local | Referência; separar Web/API/worker | MIT | Container único, jobs em memória, novos uploads cancelam outros |
| Auto-Editor | [Análise de áudio][E3] | Níveis por janela/canal e atividade | Referência para AudioAnalyzer/PacingEngine originais | Unlicense | Nível de áudio não distingue fala, música e emoção |
| Auto-Editor | [Margens/smoothing][E4] | Preservar contexto antes/depois de fala | Implementação Python própria configurável | Unlicense | Limiares agressivos cortam respiração/pausas intencionais |
| Auto-Editor | [Motion/timeline][E5] | Movimento e fonte→timeline editada | Referência para sinais visuais e EditDecisionList | Unlicense | Nim/FFmpeg nativos; não é módulo Python plugável |

## 3. PrimeClip

### Arquitetura e dependências verificadas

O projeto usa React/Vite/Tauri 2 e Rust/keyring no desktop. O backend FastAPI opera como sidecar local, com SQLModel/SQLite e artefatos JSON em disco. O manifesto Python exige >=3.12 e inclui Pydantic, httpx, SDKs de LLM, json-repair, faster-whisper, OpenCV, MediaPipe, NumPy, aiofiles e yt-dlp. Há uv.lock; não foi revisado integralmente. Não se encontrou Redis/Celery/Postgres no manifesto, nem Compose/Alembic na árvore inspecionada. Fontes: [README][P1], [Python][P2], [desktop][P10], [configuração][P11].

### Funcionamento útil

O pipeline possui serviços de extração, ASR, cenas, candidatos via LLM, tracking, captions e FFmpeg. O transcriber preserva palavras/timestamps; o registry oferece Ollama, Claude, OpenAI, OpenRouter e custom. Gemini aparece como stub encaminhado ao custom. Há fallback heurístico de densidade de fala. Isso informa contratos, sem comprovar qualidade semântica ou seleção de melhores momentos. Fontes: [pipeline][P3], [Whisper][P4], [registry][P5], [fallback][P12].

Tracking MediaPipe/BlazeFace usa associação por IoU e suavização. Crop por maior área não equivale a detectar o locutor. Caption chunker e ASS são referências úteis; o builder básico trabalha por grupos de texto. Fontes: [tracker][P6], [crop][P13], [captioner][P7], [ASS][P14].

### Conflitos e riscos de integração

- Pipeline constrói RenderRequest sem output_path, obrigatório no schema, e tenta preencher depois em model_copy. Inferência: validação pode falhar antes do render. Exceções por clip não impedem o job de terminar completed. [Construção, L256][P3L256], [schema, L16][P15], [conclusão, L308][P3L308].
- Trajetória de crop é agregada pela mediana; renderer lê primeiro keyframe. MotionPlan é passado mas não consumido no render examinado. Não tomar nomes “dynamic/motion” como prova de movimento no MP4. [Crop no pipeline, L229][P3L229], [renderer, L24][P8L24].
- JobRunner usa asyncio.create_task e registro em memória; cancel chama kill_all do registro FFmpeg, com possível efeito em outros jobs. [Runner][P9], [processos][P16].
- Engine SQLite usa check_same_thread e migrações PRAGMA/ALTER específicas; trocar DATABASE_URL não adapta os modelos para usuários/projetos/ownership. [Repository][P17], [modelos][P18].
- Upload lê arquivo inteiro; rota de caminho local e saídas por video_id/índice não são contratos seguros para Web concorrente. [Upload][P19], [storage][P20].
- Smoke test do pipeline verifica completed/100% com mocks; não exige MP4 real. [Teste][P21].

### Licença e decisão

MIT verificada, copyright 2026 PrimeClip Contributors. Se código substancial for incorporado, manter copyright e texto de permissão. Decisão atual: referência principal do pipeline; implementação própria de contratos, jobs, storage, dados e segurança. Transcrição/chunking/ASS são candidatos adaptáveis após testes e registro de origem. [LICENSE][PL].

## 4. AI Clipper

### Arquitetura e dependências

Aplicação Flask com templates/JavaScript; jobs em memória e JSON. requirements declara versões mínimas abertas, incluindo faster-whisper, ferramentas de vídeo/áudio, OpenCV e dependências de navegador/autenticação; não importar o manifesto inteiro. Não há lockfile observado na árvore. A transcrição força CPU/int8; compatibilidade de instalação com Python 3.12 não foi testada. [README][A1], [requirements][A2], [main][A6], [config][A7].

### Scoring efetivo

core/analyzer.py usa constantes: entusiasmo 20%, energia 20%, densidade de fala 15%, hook 15%, cenas 10%, maiúsculas/gritos 10% e perguntas/curiosidade 10%. O resultado normalizado vira inteiro 1–100; seleção pode adicionar até 10 pontos por mudança de tópico. Esses valores descrevem o código, não evidência de correlação com engajamento. [Analyzer][A3].

Candidatos ficam aproximadamente em 47 segundos, com ajuste de borda; fallback utiliza transcrição. Dedup compara distância entre inícios, com limite entre 5 e 15 segundos, sem analisar toda a sobreposição. O README apresenta YAML como configuração, mas nos módulos de entrada/configuração examinados não foi localizada leitura efetiva desse arquivo para os pesos. [Analyzer][A3], [config.py][A7], [config.yaml][A8].

Cutter/ASS e tracking são úteis como decomposição. Ollama produz captions de postagem e hashtags; isso é função diferente de legenda sincronizada. Downloader yt-dlp não será incorporado ao importador restrito inicial. [Cutter][A4], [ASS][A9], [Ollama][A5], [downloader][A10].

### Licença e decisão

README declara MIT, mas a árvore completa do SHA não possui LICENSE/COPYING com texto e titular. O link LICENSE não pôde ser obtido. Classificação: **MIT declarada; documentação de licença incompleta**. Resolver isso antes de copiar código. Decisão atual: somente referência de features, scoring e seleção; não adaptar módulos. [README][A1], [árvore][A0].

## 5. ClippingBot

### Arquitetura e modularidade

Streamlit com páginas, estado de sessão, caches/JSON e seletor local Tkinter. core/ contém transcriber, segmenter, scorer, clipper, reframer, filler_remover, captioner, vision_analyzer e módulos de música/B-roll. Esta separação é uma referência forte para os contratos próprios. Manifesto com mínimos abertos, sem lock observado; cv2 é importado incondicionalmente no VisionAnalyzer, mas OpenCV não consta em requirements. [README][B1], [requirements][B2], [batch][B10], [vision][B8].

### Seleção e score reais

Transcriber usa faster-whisper, VAD e palavras; segmenter trabalha com frases, durações e contexto setup/payoff. Pesos gerais no YAML: hook 22%, completude 22%, palavras-chave 15%, energia 14%, ritmo 12%, intensidade vocal 10%, movimento 0% e dinâmica da fala 5%. **A execução consulta pesos por plataforma**: TikTok usa 30%, 18%, 14%, 14%, 10%, 10%, 0% e 4%, respectivamente. Há bônus adicionais. Não citar apenas os pesos gerais como comportamento efetivo. [Transcriber][B3], [segmenter][B11], [YAML][B12], [scorer][B4].

Ranking relativo combina 50% do total original, 30% de normalização min–max e 20% de ajuste baseado em z-score. O nome percentile não corresponde a percentil estatístico. Na segunda passagem do segmenter, alguns bônus atualizam candidate.score, enquanto relative scoring usa scores.total: há risco de perder parte do ajuste. São inferências estáticas, sem execução comparativa. [Relative scoring][B13], [segmenter][B11].

Padrões linguísticos são majoritariamente ingleses; avaliação PT-BR é necessária. Alegação de ganho de 5–10% por LLM no README não veio acompanhada de benchmark/corpus verificável nesta leitura. Não repetir esse número como resultado do nosso projeto. [Patterns][B14], [README][B1].

### Componentes e ressalvas

- Reframer: MediaPipe, IoU, atividade facial, energia e suavização. Isso não prova diarização ou escolha correta do falante. [Reframer][B5].
- FillerRemover corta pausas/repetições/expressões inglesas via FFmpeg. Batch chama essa etapa antes de captions e reutiliza palavras originais sem remapeamento temporal visível: risco de dessincronização. [Filler][B6], [ordem do batch][B10].
- Captioner gera ASS estático/animado e burn-in. Estudar agrupamento e sincronização; desenvolver renderer de captions próprio. [Captioner][B7].
- VisionAnalyzer extrai frames e envia base64 ao host Ollama configurado; desligado no YAML. Local por default não impede configuração remota. [Vision][B8], [YAML][B12].
- B-roll usa Pexels, mas não foram encontradas chamadas nas três páginas batch/results/editor examinadas. Módulo existente não comprova integração no fluxo. MusicMatcher faz seleção/mix/ducking; metadata da biblioteca está vazia. [B-roll][B15], [música][B9], [metadata][B16].
- Retry descrito como exponencial usa retry_delay*(attempt+1), que é linear. [Clipper][B17].

### Licença e decisão

README declara MIT; a árvore completa do SHA não contém LICENSE/COPYING com texto e atribuição. Mesma classificação de documentação incompleta do AI Clipper. Usar somente conceitos, sem copiar os módulos; solicitar esclarecimento antes de futura adaptação. [README][B1], [árvore][B0].

## 6. Cutstorm

### Stack e modelo operacional

Frontend React 18.3, Vite 5.4, TypeScript 5.5, Zustand 4.5 e zundo 2.3. Backend Python >=3.11, FastAPI/Pydantic, faster-whisper, WhisperX, Playwright e yt-dlp. Docker usa build Node 20 e runtime Python 3.11 com FFmpeg/Chromium/fontes; um container e volume ./data:/data. Metadados/edições ficam em arquivos locais; tasks e conexões WebSocket em memória. [README][C1], [frontend][C2], [Python][C8], [Dockerfile][C9], [Compose][C7].

README declara upload/URL, transcrição/alinhamento local, editor, estilos, trim/crop, MP4/GIF e progresso. Itens de roadmap desmarcados incluem batch URLs, cookies, diarização, SRT/VTT e WebM/ProRes. Escolha automática de clips com IA e colaboração são fora do escopo do projeto. Essas declarações não foram verificadas por execução. [README][C1].

### Editor e captions

VideoPreview e RenderPage compartilham SubtitleOverlay. Playwright controla tempo/estado, captura PNG transparente e envia frames para FFmpeg, reutilizando screenshots estáveis. É uma alternativa interessante de equivalência visual, mas exige navegador e tem URL interna fixa. CSS/ASS mais simples será nossa primeira opção, com proxy MP4 para preview fiel. [RenderPage][C4], [overlay][C10], [renderer][C11].

Estado editorial usa localStorage, Zustand, autosave debounced e JSON. Adaptar para ClipRevision, controle de concorrência e ownership no PostgreSQL. Transcrição usa cache/locks e WhisperX, com fallback de tempos sintetizados; identificar esses tempos como estimativa. [Store][C3], [autosave][C12], [transcrição][C5].

### Conflitos reais

- Novo upload cancela transcrições de outros vídeos, comportamento incompatível com projetos simultâneos. Export aguarda thread dentro da requisição e usa outputs/{video_id}.mp4. [main.py, L583][C13], [main.py][C14].
- asyncio.create_task/to_thread e mapa global de tasks não formam fila durável. Reinício pode marcar trabalho como stale, sem retomada. WS global impede distribuição transparente entre processos. [main][C14], [WS][C15].
- Silence calcula lacunas entre palavras, padding e remapeamento. Não mede energia acústica diretamente. [silence.py][C6].
- Compose usa large-v3/CPU/int8 e limite de 100 GiB; README lista tiny/2 GiB. Validar configurações reais. [Compose][C7], [README][C1].
- Validação de URL examinada usa esquema/hostname textual, sem resolução DNS e revalidação de redirects. Chromium inicia com --no-sandbox. Dependências Python mínimas abertas não substituem lock e isolamento. [main][C14], [renderer][C11], [pyproject][C8].

### Licença e decisão

MIT, copyright 2026 Sergei Vorniches. Editor, estilos e overlay são candidatos adaptáveis com avisos preservados, se uma PoC justificar. Nesta arquitetura, usar referência UX e criar editor Next.js próprio; substituir persistência, jobs, importação e modelo de export. Fontes/modelos exigem verificação individual; o build consulta Google Fonts. [LICENSE][CL], [manifesto de fontes][C16].

## 7. Auto-Editor

### Versão atual e dependências

O snapshot atual é uma aplicação CLI em **Nim**, não um módulo Python. ae.nimble exige Nim >=2.2.2 e nimcrypto 0.7.3; build gerencia FFmpeg e codecs nativos, com perfis/flags. A estrutura contém src/analyze, render, exports, imports, lib e timeline. Isso evita planejar uma integração Python baseada em versões históricas do projeto. [README][E1], [ae.nimble][E2], [árvore src][E6].

### Pacing útil

audio.nim decodifica/re-amostra e calcula níveis de pico absoluto normalizado por janelas/canais, preservando a relação temporal. motion.nim compara atividade visual em frames. edit.nim interpreta métodos/limiares e combina máscaras de atividade. Isso pode orientar sinais objetivos, mas pico de áudio não é VAD nem garantia de fala. [Áudio][E3], [motion][E5], [edit][E7].

conductor.nim converte margens para a timebase, aplica mutMargin e smoothing à máscara keep/cut e reconstrói rótulos. timeline.nim organiza intervalos-fonte, efeitos e posições de saída. Nosso PacingEngine fará implementação própria em Python com VAD, energia, mínimos de pausa e margens; remoção configurável e preservação do mapa de tempo. [Conductor][E4], [timeline][E8].

### Licença e decisão

LICENSE é Unlicense. O README distingue o código deste repositório dos assets proprietários dos produtos Web/desktop e alerta para licenças de binários distribuídos. A árvore também contém avisos próprios de componentes em src/vendor, que precisam de revisão individual antes de incorporar/distribuir. Não transferir automaticamente a licença principal para dependências vendorizadas, binários ou codecs. Decisão inicial: referência conceitual, sem empacotar executável Nim ou produtos proprietários. [LICENSE][EL], [README][E1], [árvore src][E6].

## 8. Conflitos entre abordagens e resolução proposta

| Conflito | Resolução no nosso projeto |
| --- | --- |
| Tauri/Flask/Streamlit/Vite versus Next.js Web | UI própria; componentes de cliente e API com contratos explícitos |
| SQLite/JSON/session state versus PostgreSQL | Entidades relacionais, FKs, migrations e ownership desde o início |
| asyncio/thread/dicionários versus jobs demorados | Celery+Redis, estado PostgreSQL, outbox, leases e artefatos idempotentes |
| Pontuação por keywords/LLM/normalização relativa | ClipScoringEngine normalizado, pesos versionados, cobertura e motivos; sem promessa de viralidade |
| Cut por silêncio acústico versus lacunas ASR | PacingEngine combina energia/VAD/palavras; remoção opcional |
| Corte de fillers antes de captions sem mapa central | EditDecisionList fonte→saída remapeia todas as modalidades |
| Tracking calculado versus crop efetivamente renderizado | CropTrack persistido e teste real de consumo de keyframes |
| ASS versus HTML/Chromium | ASS no MVP, preview aproximado mais proxy renderizado; HTML sob PoC futura |
| Download genérico yt-dlp versus URLs autorizadas | Upload e HTTPS direto allowlisted; adaptadores por fonte, sem bypass |
| Assets/licenças diferentes | Código original; notices em adaptações futuras e revisão de modelos/fontes/binários |
| Auto-Editor Nim versus worker Python | Reimplementar conceitos de ritmo; não tornar Nim dependência inicial |

## 9. Política de reutilização

**Nesta entrega:** somente documentação original. **No MVP inicial:** dependências como bibliotecas, com versões e licenças próprias verificadas; nenhum módulo dos cinco será copiado por padrão.

**Possível adaptação futura:** PrimeClip (contratos/transcriber/chunker/ASS) e Cutstorm (componentes editoriais/overlay), mediante teste, decisão explícita e preservação da licença MIT. Auto-Editor permite estudo/adaptação do source sob Unlicense, mas a implementação Python própria mantém a stack simples. **Incorporação pendente de licença:** AI Clipper e ClippingBot; não tratar “MIT” no README como documentação completa das atribuições.

Ao incorporar código de terceiros: registrar origem/SHA/arquivos/mudanças; manter avisos integrais requeridos; conferir licenças transitivas e de modelos/fontes/mídia; preparar THIRD_PARTY_NOTICES. A licença final do nosso código original ainda não foi escolhida. FFmpeg/libx264 e imagens de container merecem auditoria da distribuição concreta; ver [documentação oficial](https://ffmpeg.org/legal.html).

## 10. O que foi e não foi validado

- Verificado: acesso aos cinco repositórios públicos; identificação dos commits; leitura de READMEs, árvore, manifestos e licenças disponíveis; inspeção estática de componentes listados.
- Inferido: riscos de concorrência, render/crop, remapeamento de captions e divergências entre configuração/documentação. Devem ser reproduzidos antes de adaptar módulos.
- Não executado: testes dos repositórios, instalação, FFmpeg, Whisper, Docker, benchmark, análise jurídica definitiva ou avaliação empírica de qualidade/engajamento.
- Pendente para implementação: locks, compatibilidade Python 3.12, licença de cada asset/modelo, testes PT-BR, reframe/tempo/score e segurança de importação.

A arquitetura proposta está em [ARCHITECTURE.md](ARCHITECTURE.md); a ordem de fases e critérios verificáveis estão em [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

## Fontes primárias fixadas

Os links das seções apontam para arquivos no commit examinado; não para uma branch mutável. Abaixo estão os identificadores usados para manter o documento legível.

[P0]: https://github.com/lucianodiisouza/PrimeClip/tree/40826a400cfc3148aefc6265cc3d92acdd72cf0e
[P1]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/README.md
[P2]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/pyproject.toml
[P3]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/pipelines/clip_pipeline.py
[P3L256]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/pipelines/clip_pipeline.py#L256
[P3L308]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/pipelines/clip_pipeline.py#L308
[P3L229]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/pipelines/clip_pipeline.py#L229
[P4]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/transcription/whisper.py
[P5]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/providers/registry.py
[P6]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/face_tracking/mediapipe_tracker.py
[P7]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/captions/chunker.py
[P8]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/render/ffmpeg_renderer.py
[P8L24]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/render/ffmpeg_renderer.py#L24
[P9]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/jobs/runner.py
[P10]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/apps/desktop/package.json
[P11]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/config.py
[P12]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/providers/json_utils.py
[P13]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/vertical_crop/dynamic_crop.py
[P14]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/services/captions/ass_builder.py
[P15]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/schemas/render.py#L16
[P16]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/infra/ffmpeg_process.py
[P17]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/db/repository.py
[P18]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/db/models.py
[P19]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/api/routes/upload.py
[P20]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/app/infra/storage.py
[P21]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/backend/tests/integration/test_pipeline.py
[PL]: https://github.com/lucianodiisouza/PrimeClip/blob/40826a400cfc3148aefc6265cc3d92acdd72cf0e/LICENSE
[A0]: https://github.com/Kusdev00/ai-clipper/tree/5173cf41c99ac2800a65df13ca90bddc8053c7f7
[A1]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/README.md
[A2]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/requirements.txt
[A3]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/analyzer.py
[A4]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/cutter.py
[A5]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/ollama_client.py
[A6]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/main.py
[A7]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/config.py
[A8]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/config.yaml
[A9]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/ass_subtitles.py
[A10]: https://github.com/Kusdev00/ai-clipper/blob/5173cf41c99ac2800a65df13ca90bddc8053c7f7/core/downloader.py
[B0]: https://github.com/tayfunkorkmaz/ClippingBot/tree/47eb921b9f5b69ca6e53ab3881600e3f63f54af5
[B1]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/README.md
[B2]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/requirements.txt
[B3]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/transcriber.py
[B4]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/scorer.py
[B5]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/reframer.py
[B6]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/filler_remover.py
[B7]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/captioner.py
[B8]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/vision_analyzer.py
[B9]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/music_matcher.py
[B10]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/pages/1_batch.py
[B11]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/segmenter.py
[B12]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/config.yaml
[B13]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/scorer.py#L1320
[B14]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/patterns.py
[B15]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/broll_inserter.py
[B16]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/music/metadata.json
[B17]: https://github.com/tayfunkorkmaz/ClippingBot/blob/47eb921b9f5b69ca6e53ab3881600e3f63f54af5/core/clipper.py
[C0]: https://github.com/vorniches/cutstorm/tree/e39a25c961468d120688607c4f6de3aeab6c5209
[C1]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/README.md
[C2]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/frontend/package.json
[C3]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/frontend/src/store.ts
[C4]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/frontend/src/components/RenderPage.tsx
[C5]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/transcribe.py
[C6]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/silence.py
[C7]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/docker-compose.yml
[C8]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/pyproject.toml
[C9]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/Dockerfile
[C10]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/frontend/src/components/SubtitleOverlay.tsx
[C11]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/renderer.py
[C12]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/frontend/src/autosave.ts
[C13]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/main.py#L583
[C14]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/main.py
[C15]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/backend/app/ws.py
[C16]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/fonts/manifest.json
[CL]: https://github.com/vorniches/cutstorm/blob/e39a25c961468d120688607c4f6de3aeab6c5209/LICENSE
[E0]: https://github.com/WyattBlue/auto-editor/tree/6512833d6cebc41f7ef45bd4e311e51be08c116b
[E1]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/README.md
[E2]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/ae.nimble
[E3]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/src/analyze/audio.nim
[E4]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/src/conductor.nim
[E5]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/src/analyze/motion.nim
[E6]: https://github.com/WyattBlue/auto-editor/tree/6512833d6cebc41f7ef45bd4e311e51be08c116b/src
[E7]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/src/edit.nim
[E8]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/src/timeline.nim
[EL]: https://github.com/WyattBlue/auto-editor/blob/6512833d6cebc41f7ef45bd4e311e51be08c116b/LICENSE
