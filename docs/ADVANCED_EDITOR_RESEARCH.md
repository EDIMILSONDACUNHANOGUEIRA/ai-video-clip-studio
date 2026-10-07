# Pesquisa de componentes para o editor avançado

Consulta inicial às fontes oficiais: 2026-10-04. Estado de implementação atualizado em 2026-10-06. O escopo original autorizava somente a Fase 1; **o pedido posterior do proprietário autorizou continuar as fases 2–5**. A matriz original abaixo preserva as decisões da pesquisa inicial. Listar um componente não equivale a aceitar termos de acesso, fornecer informações pessoais ou declarar instalação final.

O aplicativo continua privado e sua licença permanece por decidir. A licença do repositório, a licença de um checkpoint, os termos de acesso e as licenças dos dados/arquivos importados são elementos distintos. Preservar atribuições e notices dos componentes não muda automaticamente a licença do código próprio.

## 0. Decisões atuais após a autorização das fases 2–5

| Componente | Decisão implementada e evidência | Limite remanescente |
| --- | --- | --- |
| DeepFilterNet | CLI Rust oficial 0.5.6/DeepFilterNet3 ONNX; inferência real Windows/Linux, mantendo NumPy/Torch do app. | Opt-in sobre voice stem; fixture sintética não mede MOS nem benefício geral. |
| Pyannote | `SpeakerAnalysisService` e manifesto local estritos, rótulos anônimos, fallback explícito. | Proprietário fornecerá Community-1 autorizado depois; desligado, sem inferência real/aceite do gate nesta entrega. |
| WhisperX | Métricas WER/CER com referência e contrato de avaliação. | Sem comparação ASR real nem substituição de faster-whisper/timestamps. |
| OCIO/OTIO | Bindings reais 2.6.0/0.18.1, perfil Rec.709, LUT própria, timeline OTIO nativa com validação sem mutação. | Sem ACES/LUT de terceiro, adapters universais ou equivalência visual dos efeitos em outros editores. |
| Quality/miniaturas | Decode/métricas/avisos e frames extraídos do export real, com preservação de SHA. | Não mede estética humana, sincronismo semântico completo ou chance de clique. |
| ByteTrack/SAM2 | Associação amostrada sem novo detector; SAM2.1 tiny real em CPU para um frame com ROI. | Não identifica pessoas, não mantém tracking contínuo nem propaga máscara pelo vídeo. |
| Real-ESRGAN | Arquitetura RRDB mínima Apache-2.0, Torch CPU existente, checkpoint oficial SHA fixo e frame até 256→1024. | Sem enhancement facial implícito ou restauração temporal; licença específica dos pesos não inferida do código. |
| RIFE | Binário oficial ncnn com seleção CPU `-g -1`, modelo `rife-v4.6` local fixo e prévia de até 0,5 segundo/256 pixels/60 fps. | CPU real passou mesmo com avisos de inicialização Vulkan; não comprova GPU/Vulkan ou interpolação de vídeo inteiro. |

As decisões foram validadas por gates específicos, detalhados em
PROFESSIONAL_PHASES_DELIVERY.md (registro operacional local) e
ADVANCED_FEATURE_BENCHMARK.md (registro operacional local). Suíte global final
(1.393 aprovados, oito skips), frontend (344 testes), builds e auditoria de
instalação isolada e aceite editorial real pela UI passaram. A auditoria física
conferiu 90 objetos preservados. Atualização/prontidão principal ainda está pendente. Quality WARNING foi
preservado no aceite, sem certificar estética. O estado de configuração mostrado pelo endpoint de runtime não
comprova aplicação de uma inferência; isso pertence ao relatório do export.

## 1. Matriz de decisão inicial — histórico de 04/10/2026

A coluna “Decisão” abaixo registra o plano original; a seção 0 prevalece sobre
as referências a fases futuras ou somente planejadas. Licenças e termos de
código/checkpoint continuam separados.

| REPOSITÓRIO | FINALIDADE | LICENÇA | DEPENDÊNCIAS | GPU NECESSÁRIA? | COMO SERÁ USADO | RISCO | DECISÃO |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [OpenCLIP](https://github.com/mlfoundations/open_clip) | Embeddings imagem/texto para ordenar B-roll. | Código [MIT](https://github.com/mlfoundations/open_clip/blob/main/LICENSE). Checkpoint selecionado LAION ViT-B-32: [card com MIT](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K); conferir revisão exata. | PyTorch, torchvision, timm, Pillow, safetensors; suplemento CPU separado. | Não no escopo limitado; tempo e RAM locais ainda precisam de medição. | Fase 1: ViT-B-32 local, SHA, até 32 assets próprios previamente elegíveis, catálogo final até quatro. | Taxonomia/idioma, falsos matches, custo de startup e RAM; similaridade não é probabilidade. O card recomenda avaliação e limita o uso pretendido. | Adotar experimental e opcional, default desligado; nenhum download implícito. |
| [MediaPipe](https://github.com/google-ai-edge/mediapipe) | Face/cabeça/corpo e evidência para layout. | Código [Apache-2.0](https://github.com/google-ai-edge/mediapipe/blob/master/LICENSE). Pesos BlazeFace e BlazePose: Apache-2.0 nos cards oficiais abaixo. | Wheel MediaPipe Tasks, NumPy, cv2 e bibliotecas auxiliares; modelos `.tflite`/`.task`. | Não para BlazeFace e Pose Lite em CPU. | Fase 1: até oito JPEGs locais, caixas normalizadas; legenda global depois do crop real. | Telemetria/contatos previstos no aviso; ABI, oclusão e amostragem esparsa. Pose Lite não identifica falantes. | Adotar Tasks somente com rede isolada, SHA e processo limitado; guard host desligado e layout opt-in. |
| [pyannote.audio](https://github.com/pyannote/pyannote-audio) | Diarização temporal de falantes. | Código [MIT](https://github.com/pyannote/pyannote-audio/blob/develop/LICENSE). Pesos [community-1: CC-BY-4.0](https://huggingface.co/pyannote/speaker-diarization-community-1), acesso condicionado. | PyTorch, áudio, resampling e componentes da versão escolhida; verificar torchcodec/torchaudio. | CPU possível; GPU pode reduzir latência. | Fase 2: `SpeakerAnalysisService`; rótulos anônimos e alinhamento com palavras. | Gate pede aceite e informações de contato; não preencher automaticamente. Sobreposição/confusão de falantes e conflito de versões. | Pesquisa apenas; sem download ou aceite. ActiveSpeaker exige associação visual separada. |
| [WhisperX](https://github.com/m-bain/whisperX) | Alinhamento de palavras e integração de diarização. | Código atual [BSD-2-Clause](https://github.com/m-bain/whisperX/blob/main/LICENSE). Pesos ASR, alinhamento, VAD e diarização têm licenças próprias; não há uma licença única para todo o pipeline. | faster-whisper/CTranslate2, PyTorch, torchaudio, modelos de alinhamento por idioma; pyannote opcional. | Modo CPU disponível; caminho CUDA depende da combinação fixada. | Fase 2: benchmark comparativo com faster-whisper existente antes de propor substituição. | Pesos múltiplos, gates, português, alinhamento incorreto, custo e compatibilidade CUDA. | Não substituir ASR agora; adotar somente com ganho demonstrado e contratos/timestamps preservados. |
| [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) | Enhancement de voz com modelo especializado. | Código [MIT ou Apache-2.0](https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE). Confirmar licença/notices do checkpoint escolhido separadamente; não generalizar a declaração sobre código. | Runtime Rust/48 kHz ou implementação Python com Torch/torchaudio; libsndfile conforme pacote. | CPU é caminho candidato; GPU não é requisito universal. | Fase 2: `VoiceEnhancementAgent`, opt-in, preservando voz limpa e arquivo original. | Alteração de timbre, fala cortada, música removida e resampling; comparação auditiva obrigatória. | Pesquisa/benchmark primeiro; flag futura false. |
| [OpenColorIO](https://github.com/AcademySoftwareFoundation/OpenColorIO) | Pipeline de cor com transformações explícitas. | Código [BSD-3-Clause](https://github.com/AcademySoftwareFoundation/OpenColorIO/blob/main/LICENSE). Não há pesos; LUTs, configs e ACES precisam de licença/proveniência própria. | C++/bindings Python, configuração OCIO; shaders opcionais. | Não para transformações CPU; GPU é otimização opcional. | Fase 3: `ColorPipelineAgent`, baseline Rec.709 e LUT validada; ACES opcional. | Tags de entrada erradas, dupla transformação, gamma/range e diferença preview/render. | Planejar integração conservadora; não alterar cor silenciosamente. |
| [OpenTimelineIO](https://github.com/AcademySoftwareFoundation/OpenTimelineIO) | Intercâmbio de timeline e metadados. | Código [Apache-2.0](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/main/LICENSE.txt). Sem pesos; adapters/plugins têm termos e dependências próprios. | Python/C++, native OTIO; adapters não nativos separados na linha atual. | Não. | Fase 3: `TimelineAdapter` sobre a EDL atual, OTIO nativo primeiro; avaliar EDL/FCPXML/AAF individualmente. | Frames fracionários, arredondamento, mídia ausente, efeito não representável e plugins não confiáveis. | Planejar roundtrip seguro; nenhum suporte universal presumido. |
| [ByteTrack](https://github.com/FoundationVision/ByteTrack) | Associar detecções em tracks temporais. | Tracker [MIT](https://github.com/FoundationVision/ByteTrack/blob/main/LICENSE). Detector/checkpoints/datasets associados precisam de revisão própria. | Detector, PyTorch/OpenCV, scipy/lap, pycocotools/cython_bbox conforme implementação. | Associação pode ser CPU; custo principal depende do detector. | Fase 5: `ObjectTrackingService` para callouts/blur com IDs temporários. | Repo/deps antigos, wheels Python 3.12/NumPy 2, troca de IDs e oclusão. Não faz detecção sozinho. | Opcional futuro; não baixar detector implicitamente. |
| [SAM 2](https://github.com/facebookresearch/sam2) | Segmentação de imagens/vídeo guiada. | [Apache-2.0](https://github.com/facebookresearch/sam2/blob/main/LICENSE) para código e checkpoints, declarado pelo projeto; assets da demo têm termos adicionais. | PyTorch/torchvision compatíveis e extensões CUDA conforme versão. | GPU é o caminho prático a avaliar para vídeo; não obrigar CPU a executar modelo pesado. | Fase 5: `SegmentationAgent`, somente objeto e intervalo autorizados, com orçamento explícito. | VRAM, propagação incorreta de máscara, runtime de vídeo e resolução. | Desligado; sem GPU/modelo/benefício validado, omitir com razão. |
| [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) | Upscale/restauração opcional. | Código [BSD-3-Clause](https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE). Conferir termos do checkpoint/conversão exatos; não inferir a licença de todo peso derivado. | PyTorch/BasicSR, OpenCV/Pillow; alternativa ncnn/Vulkan separada; GFPGAN opcional. | CPU pode funcionar, mas GPU é candidata para vídeo em tempo viável. | Fase 5: `UpscaleAgent`, resolução/intervalo selecionados e benchmark em tiles. | Textura inventada, halos, flicker temporal e memória; enhancement de face não será ativado implicitamente. | Condicional à qualidade e hardware medidos; default false. |
| [Practical-RIFE](https://github.com/hzwer/Practical-RIFE) | Interpolação de frames/slow motion. | Código [MIT](https://github.com/hzwer/Practical-RIFE/blob/main/LICENSE); modelos disponibilizados no [README oficial](https://github.com/hzwer/Practical-RIFE#trained-model) seguem MIT conforme declaração do projeto. | PyTorch, NumPy, OpenCV e FFmpeg; CUDA conforme runtime. | GPU é candidata para desempenho; custo CPU precisa de benchmark. | Fase 5: `FrameInterpolationAgent`, apenas slow motion/FPS solicitado e cenas adequadas. | Ghosting, cortes misturados, frames sintéticos e dessincronização de áudio/legendas. | Não aplicar a todo vídeo; default false e fallback sem interpolação. |

## 2. Pontos de licença e uso que afetam a decisão

### OpenCLIP

O checkpoint escolhido é LAION `CLIP-ViT-B-32-laion2B-s34B-b79K`, em safetensors e revisão fixada. O card indica MIT, treinamento em inglês e uso que exige avaliação do domínio; sua recomendação de pesquisa não deve ser convertida em uma licença “não comercial” inexistente. A proposta é ordenar um catálogo próprio e restrito, com prompts curados e sem identificar pessoas. [Card do checkpoint](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K).

Arquitetura, configuração de ativação e preprocessamento devem corresponder ao peso; não intercambiar pesos OpenAI/LAION ou variantes QuickGELU só porque têm dimensão parecida. [Documentação OpenCLIP](https://github.com/mlfoundations/open_clip).

### MediaPipe

Os cards de [BlazeFace Short Range](https://storage.googleapis.com/mediapipe-assets/MediaPipe%20BlazeFace%20Model%20Card%20%28Short%20Range%29.pdf) e [BlazePose GHUM](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20BlazePose%20GHUM%203D.pdf) identificam Apache-2.0. BlazeFace é sensível a escala/orientação; Pose Lite foi projetado para uma pessoa em condições específicas, e não habilita reconhecimento de identidade.

O aviso de privacidade prevê métricas de uso e contatos com servidores, embora os inputs sejam processados localmente. A solução adotada é isolamento de rede verificável, e não uma promessa baseada no termo “on-device”. Não expor a inferência a rede externa nem enviar metadados da aplicação. [Aviso oficial do MediaPipe](https://developers.google.com/edge/mediapipe/legal/tos).

### Pesos, preparação e gates pendentes

O community-1 do pyannote é CC-BY-4.0 e exige aceitar condições de acesso com informações de contato. Não usar credenciais pessoais, preencher o gate ou aceitar termos automaticamente. O proprietário escolheu fornecer a cópia local autorizada posteriormente. Antes de habilitar, registrar versão/SHA/atribuição e passar inferência offline real, mantendo download e credenciais fora dos jobs. [Card oficial community-1](https://huggingface.co/pyannote/speaker-diarization-community-1).

DeepFilterNet3, SAM2.1 tiny, RealESRGAN x4plus e RIFE v4.6 já possuem artefatos locais selecionados e checksums registrados nas evidências das respectivas fases. ByteTrack reutiliza detecções disponíveis, sem baixar outro detector. WhisperX ainda não tem comparação real preparada. Manter nos manifestos artifact, revisão, SHA, licença/notices identificados e eventual exigência de acesso. Onde não foi identificada licença específica de peso, registrar a ausência sem inferi-la da licença do código. A licença do código não resolve sozinha os direitos de datasets, modelos de terceiros, música ou mídia do usuário.

## 3. Compatibilidade com o projeto

O projeto usa Python 3.12, FastAPI/Pydantic 2, Celery, faster-whisper, NumPy 2 e OpenCV headless. A estratégia é acrescentar suplementos de dependências por feature, sem substituir o lock base por um ambiente monolítico de todos os repositórios.

| Área | Risco concreto | Gate necessário |
| --- | --- | --- |
| OpenCLIP CPU | Par Torch/Torchvision, ABI, preprocessamento e pesos locais; Torch não deve trazer CUDA por engano. | Lock/hash CPU, import e inferência real offline no Linux alvo. |
| MediaPipe/cv2 | Dependência declarada pode sugerir outra distribuição OpenCV; duas wheels podem disputar `cv2`. | A instalação sem deps automáticas deve testar ABI e Tasks reais com headless; registrar desvios de metadata. |
| NumPy 2/Python 3.12 | Extensões antigas podem assumir APIs removidas ou não oferecer wheel. | Instalar somente versão fixada num ambiente isolado; sem downgrade silencioso do app. |
| Áudio futuro | Pyannote/WhisperX/DeepFilter podem exigir versões incompatíveis de Torch, torchaudio e codecs. | Provar compatibilidade ou usar worker/subprocesso dedicado com contrato estreito. |
| CUDA/GPU | CUDA driver, wheel e memória variam com equipamento e modelo. | Não instalar stack CUDA de todos os componentes; benchmark por feature e fallback obrigatório. |
| Timeline/cor | Adapters e LUTs externos carregam suas próprias permissões e semânticas. | Whitelist, paths resolvidos por servidor, limites e roundtrip antes de importar projetos externos. |

O suplemento visual fixa OpenCLIP 3.3.0, Torch 2.8.0+cpu, Torchvision 0.23.0+cpu e MediaPipe 1.0.1. A instalação da Fase 1 foi verificada separadamente; esses pins por si só não comprovam instalação das fases 2–5. Os suplementos de áudio/editor/tracking/segmentação/restauração mantêm a base. A restauração usa RRDB mínima sem instalar BasicSR completo, GFPGAN ou outra pilha ABI. Novas versões exigem revisão das fontes oficiais e teste no ambiente alvo antes de substituir as versões verificadas.

## 4. Estado de benchmark e próximos estudos

Esta atualização documental não repetiu as inferências da equipe. O projeto já executou benchmarks próprios e gates reais de OpenCLIP, MediaPipe, DeepFilterNet, OCIO/OTIO, qualidade/miniaturas, SAM2, Real-ESRGAN e RIFE, com resultados registrados no benchmark (registro operacional local). Diarização Community-1, comparação WhisperX versus faster-whisper, MOS e avaliação estética humana continuam sem resultado real. Números publicados pelos mantenedores em outro hardware não devem ser apresentados como medições deste projeto.

O plano exige separar cold start, cache quente, latência, RSS, VRAM quando houver, qualidade e benefício editorial. WhisperX só deve disputar a implementação existente depois de uma comparação reproduzível em português, com métricas de transcrição/alinhamento e custo. Modelos de imagem devem demonstrar benefício em vídeo, incluindo coerência temporal, em vez de apenas uma imagem mais nítida.

Arquitetura, limites e confiança estão em [ADVANCED_EDITOR_ARCHITECTURE.md](ADVANCED_EDITOR_ARCHITECTURE.md). Critérios de aceite e etapas posteriores estão em [ADVANCED_EDITOR_IMPLEMENTATION_PLAN.md](ADVANCED_EDITOR_IMPLEMENTATION_PLAN.md).
