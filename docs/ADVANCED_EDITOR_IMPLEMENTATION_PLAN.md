# Plano de implementação do editor avançado

Atualização: 2026-10-06. Objetivo: evoluir o aplicativo atual, preservando funcionalidades, fontes, revisões, segurança e testes existentes. **O pedido posterior do proprietário autorizou a continuidade das fases 2 a 5.** A restrição original de implementar somente a Fase 1 pertence ao ciclo de 04/10/2026 e foi substituída por esse pedido. O histórico de pesquisa e do aceite da Fase 1 permanece preservado.


## 1. Fase 0: inventário e decisões

| Entrega | Estado desta atividade | Critério |
| --- | --- | --- |
| Mapear módulos existentes e fronteiras de confiança | Analisado no código | [Arquitetura](ADVANCED_EDITOR_ARCHITECTURE.md), com reutilização e limites explícitos. |
| Pesquisar os 11 repositórios e separar código/pesos | Consultadas fontes oficiais | [Pesquisa](ADVANCED_EDITOR_RESEARCH.md), incluindo gates e pendências de checkpoints futuros. |
| Definir escopo e validação por fase | Atualizado pelo pedido posterior | Fase 1 instalada; fases 2–5 com suíte global/builds/prontidão/aceite editorial/preservação física isolados aprovados, aguardando instalação principal. |
| Benchmark local | Execuções reais limitadas registradas pela equipe | Benchmark (registro operacional local), com ambiente/versão/hash, histórico e limitações. Não foi medida qualidade estética geral. |

A licença do aplicativo continua adiada por decisão do proprietário. Não publicar código, imagens, pesos ou mídia como consequência desta evolução.

## 2. Fase 1: visual leve, B-roll semântico e layout

### 2.1. Contratos e módulos

| Bloco | Arquivos da implementação auditada | Condição de conclusão |
| --- | --- | --- |
| Configuração opcional | `backend/core/settings.py`, `.env.example`, `docker-compose.vision.yml`, `docker/Dockerfile.worker` | Defaults seguros, SHA obrigatório, guard no host false e rede interna verificada. |
| Suplemento CPU | `requirements-vision.in`, `requirements-vision.lock`, `requirements-mediapipe.lock` | Build isolado reproduzível; imports/ABI/Tasks reais e ausência de OpenCV concorrente. |
| Preparação de pesos | `scripts/prepare_visual_models.py` | Apenas três artifacts públicos fixados; diretório novo, tamanhos/SHA e manifesto completo. |
| Semântica visual | `workers/semantic/{indexer,providers,runtime}.py`, `backend/schemas/semantic_visual.py` | Ranking real offline, cache íntegro, fallback e limites comprovados. |
| Landmarks | `workers/ai_editor/{landmarks,landmark_worker}.py`, `backend/schemas/landmarks.py` | Até oito JPEGs, geometria/timestamps válidos, processo 30 s/RSS 1 GiB e fallback. |
| Layout | `workers/ai_editor/subject_layout.py`, `backend/schemas/editing.py` | Opção false por padrão; manual priority e projeção usando crop real. |
| Integração | `workers/assets/editing.py`, `workers/ai_editor/{visual_context,understanding}.py`, `workers/tasks/{ai_editing,editorial}.py`, `workers/rendering/clips.py` | Catálogo próprio, plano/replay íntegros, render e Reviewer com evidência. |

Esses arquivos existem no checkout auditado e foram exercitados pelos gates registrados abaixo. O aceite funcional isolado e o rollout principal passaram, com identidade do código executado verificada separadamente. Não recriar Director, Registry, EDL, Storage ou Reviewer para integrar bibliotecas novas.

### 2.2. Sequência de entrega

1. Registrar baseline dos testes e invariantes de origem/revisão antes de validar o bloco novo. Preservar mídia e alterações existentes.
2. Fixar versões CPU e artifacts: OpenCLIP ViT-B-32 safetensors, BlazeFace Short Range e Pose Lite, com licença/card, revisão, SHA e tamanho. Nenhum modelo é baixado dentro de uma task editorial.
3. Validar o suplemento em imagem de teste. Não alterar `.env` privado nem instalar bibliotecas futuras. Isolar rede do worker visual, mantendo importações externas no fluxo já separado de downloads.
4. Exercitar SemanticMediaIndexer com assets fictícios próprios. Filtrar por projeto/licença/autorização/tema lexical antes do ranking de até 32; não ampliar busca ou tornar score uma probabilidade. Persistir cache pelo Storage, por projeto/conteúdo/modelo SHA.
5. Exercitar MediaPipe Tasks local com até oito JPEGs, subprocesso limitado e guard. Ausência de modelo/guard/dependência deve resultar em fallback explícito, sem esconder perda de lease ou cancelamento.
6. Validar opt-in de layout com crop final e prioridade manual. A posição global evita somente regiões observadas e usa bounds de texto estimados; revisão visual é obrigatória.
7. Executar a suíte apropriada e E2E isolado: upload/importação, edição com Ollama textual real, ações permitidas, render, legendas, artifacts e Reviewer. Não exigir uma sugestão que o modelo possa legitimamente omitir.
8. Medir cold/warm/cache, memória e benefício, preservando evidências. Somente depois decidir habilitação no app principal e documentar limitações remanescentes.

### 2.3. Matriz de regressão e aceite

| Cenário | Resultado esperado | Tipo de validação |
| --- | --- | --- |
| Defaults/desativado/modelo ausente | Comportamento lexical/Haar existente, hash legado e fonte preservados. | Unidade e integração com fixtures. |
| SHA incorreto, symlink/junction, arquivo inválido | Modelo não carregado; razão fixa, sem conteúdo de credenciais/logs de terceiros. | Testes negativos antes da inferência. |
| Cache de projeto/modelo/conteúdo diferente | Não reutilizar vetores; checksum/dimensão/norma validados. | Unidade e Storage real isolado. |
| Catálogo de outro projeto/sem autorização/sem evidência lexical | Asset ausente do request e incapaz de chegar ao render. | API/DB/compilador e teste de ownership. |
| Mais de 32 candidatos ou mais de oito frames | Limite enforced; não executar carga ilimitada. | Unidade e processo. |
| Índices originais esparsos/segmento sem frame | Não mudar referência; sem score visual válido quando não há evidência. | Grounding e compilação. |
| Timeout/RSS/dependência indisponível | Filho encerrado, fallback identificado, edição normal preservada. | Processo com fake limitado e probe real isolado. |
| Cancelamento/deadline/lease expirado | Interrupção propagada; nenhuma melhoria opcional ignora o estado do job. | Integração de jobs. |
| Host sem guard ou worker com egress | MediaPipe Tasks bloqueado ou gate de implantação reprovado. | Configuração e teste de rede/DNS no container. |
| Crop/fit/zoom/keyframes/pixels pares | Caixas projetadas conforme o render efetivo; coordenadas finitas. | Testes geométricos e inspeção de frames. |
| Posição manual/sem posição livre | Escolha manual ou estilo original mantidos com razão. | Unidade e UI. |
| Replay e nova revisão | Fonte/transcrição/checksums anteriores intactos; resultado não usa catálogo novo silenciosamente. | Integração de plano/artifacts e E2E. |
| Ollama + render real | Resposta canônica válida, ações executadas verificáveis, legenda e saída técnica aprovadas. | E2E fictício; arquivos e screenshot preservados. |

Mocks comprovam contrato e falhas controladas, mas não substituem modelos reais offline, FFmpeg real, compatibilidade da wheel e inspeção visual. A contagem de testes e os tempos só entram no relatório após execução.

### 2.4. Benchmark e estado de aceite da Fase 1

| Medição | Método planejado | Estado nesta documentação |
| --- | --- | --- |
| Cold start e inferência | Ambiente/CPU/container fixados, pesos SHA, execução isolada, tempo de load e de processamento separados. | Medidos em cenários limitados: duas imagens e oito crops públicos; MediaPipe em imagem repetida. |
| Cache quente | Repetir o mesmo projeto/mídia/modelo sem trocar conteúdo; medir hits, extração e latência total. | Nove hits e zero chamadas ao provider no cenário medido; limpeza automática ainda pendente. |
| RAM/RSS | Peak do filho e do container, incluindo startup; registrar encerramentos por limite. | Medido com escopo/intervalo explícitos; nenhuma OOM no diagnóstico de oito crops. |
| Qualidade de B-roll | Catálogo fictício com temas compatíveis/incompatíveis; comparação lexical versus ranking, sem medir “probabilidade”. | Integração real com catálogo de um item passou; superioridade estética/ranking maior não avaliada. |
| Layout | Pessoas em posições diversas, fit/crop, posição manual e movimentos entre amostras; inspecionar pixels finais. | Tasks em fotografia pública e testes geométricos/pixels passaram; E2E sem pessoas validou `no_subject_evidence`. Movimento diversificado continua pendente. |
| Privacidade | Inspecionar isolamento do worker e identidade de pesos locais, sem mídia externa. | Probes sem rede; auditorias E2E e principal confirmaram worker somente interno, modelos/rootfs readonly, 2 CPU/3 GiB e três modelos com SHA válido. |

Não usar resultados de celular/GPU publicados pelos mantenedores como medições do computador do usuário. O relatório ADVANCED_FEATURE_BENCHMARK.md (registro operacional local) registra dataset público/fictício, versão, hash, configuração, medições e falhas anteriores preservadas.

Gates concluídos: Linux pós-correções **1203 aprovados/5 skips/1 warning**, frontend **228 em 17 arquivos**, gate posterior de pesos/render/unidade/integração **54 aprovados/1 warning**. Contagens se sobrepõem e não devem ser somadas. Correções de contexto frozen foram testadas também com providers explicitamente simulados; a inferência real e o E2E são evidências separadas.

O E2E real (registro local não incluído) passou em **100,655 s**, revisão **7→8**, categoria educational/intensidade professional, Ollama `applied`, oito amostras OpenCLIP e catálogo próprio de um item. MediaPipe recebeu oito amostras e retornou zero boxes na fonte abstrata sem pessoas; o layout manteve posição com `no_subject_evidence`. A saída teve 13 cues, `color_grade`, visual próprio, normalização +2,319 dB e omissão segura de redução de ruído por `no_protected_gap`; música anterior preservada, sem nova seleção automática. O MP4 passou decode completo e revisão técnica.

A auditoria independente do E2E (registro local não incluído) aprovou SHA de **26 objetos físicos**, preservando fonte, revisões 1–7, assets e música, e conferiu o isolamento do worker. Limpeza de embeddings não registrados como `MediaArtifact` e avaliação visual em movimento são limitações remanescentes, sem exclusão automática.


## 3. Fases 2–5 autorizadas: implementação e gates atuais

| Fase | Bloco implementado | Estado e limites antes da instalação final |
| --- | --- | --- |
| 2 — áudio e falantes | `SpeakerAnalysisService`, DeepFilterNet/`VoiceEnhancementAgent` e métricas de referência ASR. | DeepFilterNet real e 31 testes Windows/Linux aprovados. Community-1 aguarda pesos autorizados do proprietário e inferência real; desativado. Associação rosto/voz e comparação real WhisperX continuam pendentes. |
| 3 — cor e interoperabilidade | `ColorPipelineAgent`/OCIO e `TimelineAdapter`/OTIO; perfil Rec.709 de exibição. | 33 testes por plataforma, bindings reais, LUT/pixels e round-trip a 30000/1001 aprovados. Adapters externos/ACES e reprodução universal de efeitos não são prometidos. |
| 4 — qualidade e apresentação | QualityAgent, ThumbnailAgent e ProfessionalQualityGate. | 29 testes, incluindo quatro FFmpeg reais. PASS/WARNING/FAIL técnico, até oito miniaturas reais; sem estética humana ou eficácia de thumbnails. |
| 5 — derivados limitados | ByteTrack amostrado, SAM2 em um frame/ROI, Real-ESRGAN em um frame e RIFE em prévia curta. | SAM2/ByteTrack 30 testes; restauração 35 Linux/32 Windows com dois skips; inferências reais 128/256; RIFE CPU e prévia 60 fps reais aprovados. Não restaurar/segmentar/interpolar todo o vídeo por padrão. |

WhisperX permanece somente em avaliação de métricas/contrato; a comparação real com faster-whisper não foi executada. Antes de propor substituição, medir WER/CER com referência, erro de alinhamento por palavra, DER quando houver diarização anotada, sobreposição, idioma, tempo relativo à duração, RSS/VRAM e revisão auditiva. Comparar o mesmo material e versões fixadas; não modificar timestamps ou transcrição apenas para melhorar métrica.

## 4. Rastreabilidade das 28 melhorias do prompt

As prioridades numeradas abaixo cobrem o pedido completo. “Base existente” indica reaproveitamento de uma implementação atual, não conclusão de toda a melhoria solicitada.

| Nº | Melhoria | Destino e estado planejado |
| --- | --- | --- |
| 1 | B-roll semântico / SemanticMediaIndexer | Fase 1 autorizada, escopo próprio/lexical e ranking limitado. |
| 2 | Face/corpo/safe zones / layout | Fase 1 autorizada, amostras esparsas e posição global pós-crop. |
| 3 | Diarização e falante ativo | Contrato da Fase 2 pronto; pesos/inferência real pendentes. Associação visual/áudio não comprovada. |
| 4 | WhisperX versus faster-whisper | Linha de base real medida (WER 0,44 no `tiny`, mediana de 99 ms no início das palavras). WhisperX não adotado nem instalado; ver [WHISPER_BENCHMARK.md](WHISPER_BENCHMARK.md). |
| 5 | Enhancement de voz | DeepFilterNet real opcional, voice stem antes da mixagem; fonte, canais e número de amostras preservados. |
| 6 | Tracking de objetos | ByteTrack sobre detecções já disponíveis, até oito amostras; IDs anônimos, sem tracking contínuo. |
| 7 | Segmentação | SAM2 real em CPU: um frame com ROI explícita, máscara/overlay derivados. |
| 8 | Cor profissional | OCIO/Rec.709 de exibição e LUT interna validados; ACES/LUTs externas continuam condicionais. |
| 9 | Timeline interoperável | OTIO nativo com round-trip validado; EDL/FCPXML/AAF por adapters ainda não comprovados. |
| 10 | Upscale/restauração | Real-ESRGAN em frame de até 256→1024 pixels; consistência temporal não avaliada. |
| 11 | Interpolação de frames | RIFE CPU em prévia de até 0,5 segundo/256 pixels/60 fps; MP4 principal permanece 30 fps. |
| 12 | QualityAgent | Métricas/recomendações implementadas; falha técnica distinta de aviso cosmético. |
| 13 | ThumbnailAgent | Até oito frames reais ranqueados por heurística, sem geração de imagem, título/CTA automático ou promessa de cliques. |
| 14 | SmartCaptions | Implementado (opt-in por revisão): quebra por pausa/pontuação, até 2 linhas, área segura, palavras-chave, emoji opcional, por falante, posição dinâmica e estilo Clean. Ver backlog (registro operacional local). |
| 15 | SmartZoom | Implementado: `SmartZoomPlanner` por ênfase/energia/rosto/cenas, espaçamento ≥ 6 s, 4/min e rampa suave. |
| 16 | SmartCut | Implementado: fim de frase, respiração, cenas e `STUDIO_CUT_SAFE_MARGIN_MS`; sugestão manual e opção na edição com IA. |
| 17 | Sincronização musical por categoria | Implementado para gameplay/vlog/produto: desliza a música para os eventos; nunca move cortes de fala. |
| 18 | AssetLibrary ampliada | Implementado: biblioteca unificada com origem, licença, autor, tags, duração, resolução, orientação e hash. |
| 19 | BrandKit | Implementado: cores, fonte empacotada, logo, marca d’água, lower third e intro/outro (cópia adicional). |
| 20 | EditingTemplates por categoria | Implementado: 11 templates documentados e cor de template opcional. |
| 21 | Variações A/B | Implementado: 2–3 prévias com planos próprios e comparação; sem duplicar a fonte nem publicar revisão. |
| 22 | Locks por elemento | Implementado: cenas, áudio, legendas, enquadramento e B-roll respeitados pela IA. |
| 23 | Reedição por cena | Implementado: 8 intenções, plano mantido fora da cena; render do MP4 inteiro (sem render parcial). |
| 24 | Preview 360p/540p | Implementado: prévia rápida com revisão técnica, sem publicar revisão. |
| 25 | ProfessionalQualityGate | Ampliado: QualityGate editorial + congelados, duplicados (FPS real), loudness aproximada e sobreposição; PASS/WARNING/FAIL sem bloquear por estética. |
| 26 | EditHistory | Implementado: ação/agente/motivo/valores por revisão; undo/redo criam novas revisões. |
| 27 | Exclusão preservadora | Ampliado: categorias amigáveis, espaço liberado, cache semântico, Brand Kit protegido e exclusão de vários projetos. |
| 28 | Painel de espaço e limpeza | Ampliado: categorias, ordenação, limpeza de cache confirmada e seleção múltipla; temporários seguem pelo terminal. |

Os itens 14–28 foram implementados e validados em 06/10/2026 (ver PROFESSIONAL_EDITOR_BACKLOG.md (registro operacional local)). Pendências reais: pesos do pyannote, validação em GPU, avaliação estética humana e render parcial por cena.

## 5. Flags e critérios de habilitação

| Feature | Default requerido/proposto | Situação |
| --- | --- | --- |
| OpenCLIP | false | Fase 1; modelo local/SHA e suplemento necessários. |
| MediaPipe | true, com guard offline false no host | Fase 1; Tasks não executa sem guard/modelos válidos. |
| Subject-aware layout | false | Fase 1; opt-in e posição manual prioritária. |
| Diarização | false | Contrato implementado; pesos autorizados e gate real pendentes. |
| DeepFilterNet | false | Adapter real validado; também exige opt-in da revisão e isolamento áudio. |
| ByteTrack | false | Adapter amostrado validado; opt-in e guard offline. |
| SAM2 | false | Adapter CPU validado; opt-in, ROI, bundle local/SHA e guard offline. |
| OCIO | Perfil ausente na revisão | Binding opcional; somente perfil explícito altera a cor. |
| OTIO | Exportação explícita | Binding opcional; validação de importação não altera revisão. |
| Real-ESRGAN | false | Adapter CPU validado; opt-in e somente imagem derivada. |
| RIFE | false | Caminho CPU validado; opt-in e somente prévia curta. |
| Quality/miniaturas | Opt-in da revisão false | Serviços permitidos por padrão, sem execução adicional quando não selecionados. |

Cada feature precisa de escolha explícita, limites de entrada/processo, procedência/licença do artifact, capability check, motivo de omissão, replay imutável e teste de fallback. Não inferir licença específica dos pesos da licença do código. A falta de GPU ou modelo nunca deve bloquear a edição básica.

## 6. Relatório final exigido por fase

Registrar: problema analisado; comportamento anterior e impacto da mudança; arquivos e dependências alterados; comandos/testes realmente executados; resultados com evidência; benchmark real ou indicação de pendência; limites conhecidos; condições de habilitação; próxima fase autorizável.

Os gates E2E/preservação/instalação citados na seção 2 pertencem à Fase 1. Para o novo código das fases 2–5, passaram os gates de módulo, integração e suíte global Python (**1.393 aprovados, oito skips**), frontend (**344 testes em 19 arquivos**), TypeScript, builds finais, prontidão isolada e aceite editorial real pela UI. A instalação isolada preservou fingerprints de **19 tabelas**; a auditoria conferiu 167 arquivos Python, 11 arquivos de modelo/binário, 38 arquivos SAM2 e nove serviços operacionais. O job educativo real terminou em 152,244 s; os exports/OTIO e 68 objetos anteriores por HTTP/SHA foram conferidos. A auditoria física posterior confirmou **90 objetos**, dez revisões antigas, manual 11/atual 12 e dez jobs anteriores, sem escrita DB/storage. Quality permaneceu WARNING pelo último cue 16,667 ms além do vídeo codificado, sem alterar o gate. **A instalação principal foi concluída em 06/10/2026 às 08:14**, com as 19 tabelas idênticas antes/depois e auditoria de prontidão OK; evidência em `registro-local` (installation.json, before/after e runtime-main-recheck). As evidências estão em PROFESSIONAL_PHASES_DELIVERY.md (registro operacional local). Pesos Community-1, comparação real WhisperX e avaliação humana continuam pendências próprias, mesmo se o rollout técnico passar.
