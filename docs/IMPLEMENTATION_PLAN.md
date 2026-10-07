# AI VIDEO CLIP STUDIO — Plano incremental de implementação

Data: 02/10/2026. Registro histórico do planejamento inicial. A implementação atual está na versão 0.3.0; acompanhe estado e evidências em MVP_STATUS.md (registro operacional local).

> Este plano preserva a proposta e os critérios originais. As linhas de implementação previstas não são declarações de funcionalidades validadas; consulte o relatório atual para evidências e pendências.

Base: [arquitetura proposta](ARCHITECTURE.md) e [pesquisa dos cinco repositórios](REPOSITORY_RESEARCH.md). O plano mantém as oito fases indicadas. Testes, segurança mínima, migrations e um ambiente Docker de desenvolvimento entram junto com cada funcionalidade; a fase 8 consolida e amplia esses elementos. Antecipar esses itens evita acumular risco até o final e está registrado explicitamente nesta proposta.

## 1. Escopo inicial e critérios de trabalho

Objetivo do MVP: mídia própria/autorizada → processamento local → candidatos explicáveis → clips verticais legendados → revisão simples → MP4 para download. Não haverá publicação automática nas redes, importação privada/autenticada, bypass de DRM, biblioteca musical externa, B-roll automático, colaboração ou editor com múltiplas faixas.

O modo inicial é self-hosted de um operador, com portas somente em loopback e mídia privada local. Entidades possuem owner desde a fase 1; disponibilização pública/multiusuário exige autenticação e autorização verificadas. Upload vem primeiro; importação de URL direta HTTPS em hosts administrativamente permitidos é incremento 1B, com proteção SSRF antes de habilitar.

Antes de cada fase:

1. Apresentar o comportamento existente, o escopo da mudança, os arquivos previstos, decisões e impactos.
2. Registrar baseline de testes/resultados disponíveis. Para código novo, informar que não existe resultado anterior comparável.
3. Confirmar que a implementação da fase está dentro da autorização do usuário; mudanças relevantes de arquitetura/regras são apresentadas antes de executar.
4. Preservar arquivos/alterações existentes; qualquer incorporação de terceiros recebe revisão de licença e notices.

Depois de cada fase:

1. Executar os testes pertinentes e registrar comando, ambiente, resultado e skipped/falhas.
2. Comparar com baseline; mudanças de score/duração/tempo/crop precisam de exemplos verificáveis e explicação.
3. Listar arquivos criados/modificados, limitações e pendências; não declarar integração real quando só houver mocks.
4. Atualizar docs e decisão arquitetural quando necessário. Não publicar, excluir ou sobrescrever entregas por iniciativa própria.

Não há estimativas de desempenho/tempo de desenvolvimento ou resultados profissionais inventados. Tempos e consumo serão medidos no equipamento real.

## 2. Sequência resumida

| Fase | Entrega verificável | Dependência | Gate para concluir |
| --- | --- | --- | --- |
| 0 — atual | Pesquisa, arquitetura e plano | Requisitos e fontes públicas | Documentos coerentes, links/revisões e limites registrados |
| 1 | Upload, API, dados, storage, fila, worker, FFmpeg e jobs | Autorização para iniciar MVP | Upload e job duráveis; FFmpeg real produz artefato; falhas isoladas |
| 2 | Transcrição local com palavras/timestamps | 1 | Transcrição armazenada e ao menos um ASR real pequeno |
| 3 | Cenas, segmentação, Clip Score e seleção | 2 | Score explicável/reprodutível; intervalos válidos e seleção diversa |
| 4 | Corte, 9:16, reframe, captions e render | 3 | MP4 real verificável, trajeto consumido e sync editorial |
| 5 | Dashboard Web, upload, progresso, preview/export | 4 | Fluxo Web completo com API/worker reais e E2E |
| 6 | Editor visual simples/versionado | 5 | Editar, salvar e rerenderizar preservando export anterior |
| 7 | Ollama/LLMProvider e semântica opcional | 3–6 | Local funciona; ausência de LLM mantém seleção; políticas de dados |
| 8 | Suite final, Docker, observabilidade e otimização | 1–7 | Pipeline integrado, instalação limpa, recuperação e documentação |

## 3. Fase 1 — Fundação, upload e jobs

### O que será modificado

- Criar pacotes Python 3.12/FastAPI/Pydantic e contratos centrais, SQLAlchemy/Alembic e PostgreSQL.
- Modelar User/Project/Video/ProcessingJob/JobStep/JobEvent/OutboxEvent/MediaArtifact. Sem modelar dezenas de tabelas sem uso imediato.
- Implementar LocalStorageProvider com chaves opacas, integridade, quarentena, streaming e isolamento por projeto/execução/tentativa.
- Criar upload validado, probe e limites; endpoints de projeto/job/artefato/health, principal/sessão local protegidos e filtro de owner.
- Configurar Redis/Celery, dispatcher de outbox, checkpoints, leases, tentativas limitadas e progresso durável. Sem processar vídeo dentro da requisição.
- FFmpegRunner/ffprobe com argumentos seguros, timeout, supervisão de subprocessos e erros sanitizados. Primeira tarefa real: extrair áudio e produzir proxy/trecho técnico, sem anunciar seleção por IA.
- Criar Compose de desenvolvimento com api/worker/postgres/redis e Dockerfiles API/worker. Web será adicionada na fase 5. .gitignore/.env.example sem segredos; locks e log básico desde o início.

Arquivos previstos: `pyproject.toml`, lock, `backend/api/`, `core/`, `models/`, `schemas/`, `services/`, `migrations/`, `workers/tasks/`, `workers/rendering/`, `storage/`, `docker/`, `docker-compose.yml`, `.gitignore`, `.env.example`, `README.md`, `tests/unit/` e `tests/integration/`.

### Testes e aceite

- Unidade: nomes/traversal, limites/MIME/container, contratos, transições inválidas, Idempotency-Key com mesmo/diferente payload, sanitização e timeout/morte só do processo daquele job.
- Integração API/DB/storage: upload permitido/rejeitado/oversize/corrompido, ownership, migrations, resposta de geração sem aguardar processamento e artefato autorizado.
- Integração Redis/worker: broker indisponível mantém outbox; confirmação perdida/duplicata não publica duas versões; restart/lease vencida; falha de um job não cancela outro; checkpoint/pointer condicionado ao token atual.
- **Integração real de vídeo:** gerar fixture sintética curta com FFmpeg (padrão visual e áudio sintético), subir pela API, executar tarefa Celery, extrair áudio/proxy e inspecionar arquivo com ffprobe e decodificação. O teste exige FFmpeg real e registra dimensões/duração/streams. Sem simular render nesta evidência.
- Nenhum segredo ou mídia em Git/log. Não afirmar suporte público multiusuário com autenticação incompleta.

Limitação ao concluir: existe ingestão/fila/processamento técnico, ainda sem clips inteligentes. Testes de endpoints usam cliente HTTP antes da UI. Próximo passo: fase 2.

### Incremento 1B — Importação autorizada por URL

Upload fica utilizável antes deste incremento. Implementar SourceImporter para **URL direta HTTPS** de mídia em hosts permitidos, declarando autorização. Importação e validação ficam no worker e usam os mesmos limites de upload.

Testar hosts/portas/esquemas proibidos, userinfo/query de credenciais, redirects, DNS rebinding, A/AAAA privados/reservados, IPv6, loopback, metadata cloud, response maior que Content-Length, MIME falso, timeout e playlist. Requisições conectam ao IP aprovado mantendo TLS/Host e não re-resolvem sem validação. Testes de política podem usar resolver/transport fixtures; teste real de mídia local da fase 1 continua independente. Ambiente de integração pode autorizar endpoint controlado somente no perfil de teste, sem relaxar política de produção.

Não usar yt-dlp genérico no início. URLs de páginas YouTube/TikTok/Instagram serão rejeitadas com explicação; qualquer suporte futuro requer adaptador específico e análise de permissão/termos.

## 4. Fase 2 — faster-whisper e persistência da transcrição

### O que será modificado

- Implementar Transcriber/FasterWhisperTranscriber e modelo carregado dentro do processo de worker.
- CPU/int8 como perfil inicial proposto, modelo/cache local configurável; GPU como perfil posterior, sem prometer compatibilidade antes de teste.
- Adicionar Transcript/TranscriptSegment/TranscriptWord, migrations e consulta autorizada.
- Guardar texto, idioma, palavras/start/end, probabilidades originais quando disponíveis, qualidade dos timestamps, versão/checksum do modelo e configuração.
- Canonicalizar tempo de áudio/vídeo/ASR com offsets de streams; consumir o gerador de resultados realmente no worker; gravar incremental/checkpoint conforme contrato.
- Gerenciar ausência de áudio/fala, erro de modelo e recursos insuficientes. Download inicial de pesos é preparação explícita, sem envio de conteúdo; após cache, suportar operação offline.

Arquivos previstos: `workers/transcription/`, contratos de transcrição, modelos/schemas/migration, serviços/rota de transcrição, fixtures e testes.

### Testes e aceite

- Unidade com fake transcriber: palavras opcionais, confidence ausente, idioma, duração, intervalos inválidos e materialização/consumo dos resultados.
- Integração PostgreSQL: ordem dos segmentos/palavras, nulabilidade, reprocessamento versionado e retomada.
- **ASR real pequeno:** áudio de fala fictícia própria ou fixture com redistribuição autorizada, referência textual anotada e modelo local. Registrar modelo/hardware/tempo; verificar texto reconhecido plausível e timestamps monotônicos dentro da mídia. Não exigir transcript idêntico caractere a caractere nem inventar WER.
- Áudio sem fala, sem stream, canal/offset diferentes, modelo indisponível e timeout. Teste caro pode ter marker separado; skipped não vale como aprovado.

Limitação: ASR pode errar, principalmente ruído/sobreposição. Diarização/WhisperX não serão requisitos iniciais. Próximo passo: fase 3.

## 5. Fase 3 — Cenas, segmentação, ClipScoringEngine e seleção

### O que será modificado

- SceneDetector OpenCV com frames amostrados e limiares versionados; AudioAnalyzer com energia/VAD e VisionAnalyzer determinístico simples.
- Segmenter por palavras/frases/pausas, ajustando fronteiras com cenas sem mutilar falas. Perfis de 15–30/30–60/60–90/automático.
- ClipScoringEngine conforme arquitetura: normalização/pesos/cobertura/motivos persistidos; sem LLM obrigatório.
- ClipSelector com interseção real de intervalos, limites de quantidade e diversidade temporal/temática disponível.
- Adicionar Scene/ClipCandidate/Clip e dados de score. Preparar PacingEngine para sugestões; nenhuma remoção automática neste estágio.

Arquivos previstos: `workers/scene_detection/`, `workers/scoring/`, `workers/pacing/`, contratos/schemas/migrations, rotas de candidatos e testes.

### Testes e aceite

- Segmentação: bordas de palavra/frase, clipe no início/fim, vídeo curto demais, ausência de fala, cena no meio de frase e durações solicitadas.
- Score: limites 0–100, pesos válidos/soma, métricas ausentes, coverage, motivos compatíveis com sinal, invariância a repetição e desempates determinísticos. Fixtures com pergunta, informação, pausa, áudio saturado e excesso de movimento; sem assert que imite apenas a fórmula.
- Seleção: evitar sobreposição de intervalos longos mesmo com inícios distantes, selecionar diversidade e não inventar candidatos elegíveis.
- Integração real de cenas/áudio em vídeo sintético com mudança conhecida; persistência e pipeline até candidatos. Comparação manual documentada de exemplos PT-BR autorizados, sem tratar avaliação subjetiva como benchmark conclusivo.

Limitação: score é heurístico; sem garantia de viralização ou compreensão semântica. Gameplay recebe perfil/aviso próprios se incluído, sem promessa de reconhecer eventos do jogo. Próximo passo: fase 4.

## 6. Fase 4 — Corte, reframe, captions e MP4

### O que será modificado

- Clipper e EditDecisionList para intervalos contínuos; validar/remapear tempo após pacing configurável.
- FaceDetector/Tracker OpenCV com licença de modelo verificada; CropTrack suavizado, reset por cena e fallback explícito.
- Render de trajeto completo, saída 9:16 1080x1920, zoom/crop limitados e formato MP4 compatível com download/preview.
- Captioner com agrupamento, estilos Minimal/Bold/Podcast/Dynamic/Karaoke, ASS/libass e fonte livre com licença arquivada.
- RenderJob por clip/revisão/tentativa, artefatos únicos e validação antes de marcar COMPLETED. Falhas parciais explicadas.
- Efeitos iniciais limitados aos presets de texto e zoom controlado. Pacing/fillers permanecem opt-in; não gerar música/B-roll externos.

Arquivos previstos: `workers/rendering/`, `workers/reframing/`, `workers/captions/`, `workers/pacing/`, modelos de revisões/renders, artefatos, fontes/notices e testes.

### Testes e aceite

- Unidade: remapeamento EDL, offsets contíguos, bordas que cortam palavras, acentos/tags ASS, limites de estilo, crop dentro da imagem, suavização e perda de face.
- Fixtures de tracking: pessoa/face se deslocando, rosto ausente, múltiplos rostos e mudança de cena; diferença de detecção real versus trajeto sintético marcada no relatório.
- FFmpeg real: dimensão 9:16, codecs/streams, áudio presente/sincronizado, burn-in visível e timestamps no clip. Decodificar e inspecionar frames, não verificar só a existência do arquivo.
- Teste de consumo de keyframes: objeto/ROI sintético em movimento deve seguir a trajetória renderizada; teste de detector facial real separado com fixture licenciada/autorizada.
- VFR, rotação, SAR e áudio iniciado com offset; remoção de pausa altera captions no tempo correto. Arquivo sem palavra temporizada não anuncia karaoke exato.
- **Pipeline real pequeno completo:** upload→Celery→FFmpeg→faster-whisper→segmentação/score→crop/captions→MP4, sem API paga. Fixture de fala autorizada com duração elegível (por exemplo, 20–40 segundos); validar artefato final e relatório. Os números são parâmetros de teste propostos, não resultados medidos.

Limitação: crop por face não comprova locutor; efeitos/captions avançados e performance precisam de avaliação visual. Próximo passo: fase 5.

## 7. Fase 5 — Frontend, dashboard, progresso e preview

### O que será modificado

- Criar Next.js/React/TypeScript/Tailwind, cliente tipado da API e fluxo Dashboard→Novo projeto→configurações→geração.
- Upload e URL suportada/autorizada com mensagens claras; presets de plataforma/duração/estilo.
- Progresso por polling, retries de conexão e estado durável; distinguir erro de rede de job FAILED. SSE somente se trouxer benefício demonstrado.
- Cards com preview, intervalo-fonte/duração, Clip Score/cobertura/motivos e botões editar/render/export.
- Stream/Range de artefatos autorizados e downloads. Dockerfile web e serviço web no Compose.

Arquivos previstos: `apps/web/`, componentes/rotas/cliente/estilos, lock frontend, `docker/Dockerfile.web`, Compose e testes E2E.

### Testes e aceite

- Typecheck/build/lint e testes dos fluxos de validação/erro relevantes.
- E2E de upload→job→clips com backend/worker reais e fixture pequena; teste rápido com API fake separado.
- Recarregar página durante processamento, backend reiniciado, job já concluído, zero candidatos, falha parcial, progresso sem dados e download/Range.
- UX/acessibilidade básica: teclado, foco, labels, mensagens, layout responsivo e PT-BR. Nenhuma API key no bundle ou localStorage.

Limitação: preview de legendas CSS pode diferir do render; oferecer proxy MP4 para revisar pixels finais. Próximo passo: fase 6.

## 8. Fase 6 — Editor visual simples

### O que será modificado

- Player e timeline de um clip, início/fim, edição de texto/tempos, fonte/tamanho/posição/estilo, crop/zoom e volume.
- Música somente por upload autorizado opcional; mix/ducking configurável, com origem registrada.
- ClipRevision imutável para render, rascunho/autosave versionado, conflitos 409 e export_id único. Preservar renders anteriores.
- Preview rápido e comando de proxy/render; recalcular duração/mapa/captions/crop quando o trecho mudar.
- Waveform e múltiplas faixas permanecem evoluções futuras. Score mostrado como score da seleção original após edição, com aviso de que não foi recalculado.

Arquivos previstos: componentes do editor em `apps/web/`, schemas/serviços/endpoints de revisões, rendering/captions/reframe e testes.

### Testes e aceite

- Unidade dos limites e EDL; edits de caption sem permitir tags/paths/HTML arbitrários.
- Integração de duas edições concorrentes, revisão salva versus render solicitado, timeout/rerender e preservação do export anterior.
- E2E: ajustar trim/caption/crop/volume, salvar, reabrir, renderizar e baixar artefato novo.
- Comparação visual real de frames e áudio: captions alinhadas após trim/pacing; acentos, quebras, highlight, crop e música autorizada. Informar tolerância temporal escolhida a partir de FPS/timebase, não validação por aparência apenas.

Limitação: editor de um clip sem recursos de NLE profissional. Próximo passo: fase 7.

## 9. Fase 7 — Ollama/LLMProvider e análise semântica

### O que será modificado

- Interface LLMProvider e adaptadores Ollama local/OpenAI-compatible; endpoints administrativamente configurados, sem URL arbitrária do usuário.
- Saída Pydantic/JSON com coerência, hook, curiosidade, contexto/conclusão, motivos e referência ao candidato. IA não escolhe caminhos/commands nem altera timestamps sem limites determinísticos.
- Timeout, budgets de tokens/contexto, retries limitados e cache local versionado. Prompt e modelo/revisão registrados sem conteúdo sensível em logs.
- Incorporar peso semântico proposto (20%) mantendo sinais objetivos; comparar seleção anterior/nova antes de mudar defaults.
- API externa desativada por padrão; somente dados públicos/fictícios permitidos pela política. Dados pessoais/privados/internos não serão enviados. Ollama local e fallback devem atender uso sem API paga.

Arquivos previstos: provedores/contratos/schemas, etapa semântica, scoring/configuração, settings/.env.example sem valores reais e testes.

### Testes e aceite

- Unidade com fake LLM: JSON inválido, schema incompleto, score fora da faixa, timeout, prompt injection transcrita, alteração de intervalos e fallback.
- Integração real com Ollama/local e conteúdo fictício: schema válido e pipeline continua; registrar modelo/hardware, sem atribuir qualidade antes de comparação.
- API compatível testada com servidor mock/local de protocolo. Chamadas pagas/exteriores não são requisito da suite e não demonstram integração externa real.
- Teste de política impede encaminhar conteúdo privado/credenciais/frames a host remoto; verificar logs e rede no cenário controlado.
- Comparar corpus anotado autorizado, scores/motivos e sobreposição antes/depois. Não usar percentual de melhoria inventado nem concluir viralidade.

Limitação: LLM pode alucinar; modelo local tem custo e qualidade variável. Falta de Ollama/modelo mantém seleção determinística com configuração/coverage explícitas. Próximo passo: fase 8.

## 10. Fase 8 — Consolidação, observabilidade e otimização

### O que será modificado

- Consolidar suite unitária/integração/E2E e automação local/CI; fixtures públicas fictícias/licenciadas separadas de mídia privada.
- Completar Dockerfiles/Compose, healthchecks, migrations/setup, perfis CPU/GPU opcionais, locks/digests e containers sem root.
- Métricas por fase, fila/leases, retries, RAM, bytes, throughput e duração de render; logs estruturados sanitizados e runbook de falhas.
- Documentar instalação/cache de modelos/offline, backup/restore, storage, política de dados, suporte de URL, contratos e limitações.
- Auditar dependências, fontes, modelos, FFmpeg/build/codecs e notices para futura publicação do código. Licença do projeto original precisa de decisão do usuário.
- Otimizar somente após baseline: sampling, threads, modelos/cache, proxy e concorrência. Não mudar pesos, seleção, sync ou presets silenciosamente.

Arquivos previstos: testes/CI/scripts, Docker/Compose, observabilidade, README/docs, THIRD_PARTY_NOTICES se aplicável e componentes cuja otimização foi justificada.

### Testes e aceite

- Instalação limpa e pipeline real completo em CPU, com upload, transcrição, seleção, 9:16, captions, edição e export. Ollama real em perfil separado; GPU só pode ser declarado suportado depois de execução no hardware correspondente.
- Falhas: Redis indisponível/reiniciado, crash/timeout/OOM controlado do worker, mensagem duplicada, disco cheio, mídia corrompida, job parcial, lease expirada e artefato órfão não publicado. Reprocessamento preserva versões.
- Checks de isolamento/autorização, SSRF/traversal/injection, secrets e uploads. Não publicar em rede externa antes de autenticação/TLS/rate limiting e validação correspondente.
- Regressão do corpus PT-BR autorizado: limites, métricas ausentes, duração, sync, crops e motivos. Benchmark registra ambiente/configuração/medidas, separando fatos e avaliação humana.
- Backup/restore de PostgreSQL e mídia em ambiente de teste. Remoção/limpeza automática só após política explicitamente autorizada; não excluir fontes reais nos testes.

Conclusão do MVP exige evidência de execução, documentação de falhas/limites e artefatos verificáveis. Não considerar “testes unitários passam” equivalente ao pipeline completo funcionando.

## 11. Provas de conceito e decisões pendentes

| Questão | Fase de resolução | Evidência necessária |
| --- | --- | --- |
| Python 3.12 e versões de dependências | 1–2 | Instalação/locks e testes reais nos containers |
| Limites de vídeo/modelo CPU | 1–2/8 | RAM/tempo/disco medidos no equipamento; defaults ajustados com explicação |
| Licença de detector facial/fonte/modelos | 2/4 | Texto, origem, checksum e condições de distribuição |
| Render de crop variável | 4 | Keyframes consumidos, movimento suave e benchmark |
| CSS versus ASS | 4–6 | Comparação de frames; proxy renderizado para fidelidade |
| Calibração PT-BR e gameplay | 3/7/8 | Corpus autorizado, avaliações/limitações documentadas |
| Autenticação para exposição pública | Antes de acesso externo | Isolamento de usuários, sessões, TLS/CSRF/rate limiting |
| Licença do nosso código e incorporação de terceiros | Antes de publicar | Decisão do usuário e notices/obrigações verificadas |
| S3/Supabase, B-roll e publicação em redes | Depois do MVP | Solicitação específica e arquitetura dos adaptadores |

## 12. Checklist desta entrega de planejamento

Requisitos atendidos: cinco repositórios examinados; README/estrutura/dependências/licenças disponíveis; matriz com utilidade/uso/licença/risco; conflitos e política de reuso; escolha explicada Celery/Dramatiq; arquitetura modular, dados/jobs/storage/LLM/segurança; plano com oito fases, testes e critérios de aceite.

**Arquivos criados:** ARCHITECTURE.md, REPOSITORY_RESEARCH.md e IMPLEMENTATION_PLAN.md. **Não criado:** código da aplicação, migrations executáveis, dependências instaladas, banco, fila, containers ou frontend. Validação documental será registrada no relatório da entrega; testes do aplicativo e dos repositórios não foram executados.

Esta seção registra somente a entrega documental original. O aplicativo foi implementado depois; a fase de conclusão atual é a fase 8 descrita em MVP_STATUS.md (registro operacional local).
