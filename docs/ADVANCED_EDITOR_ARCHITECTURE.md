# Arquitetura do editor avançado com IA local

Data da análise: 2026-10-04. Escopo autorizado: Fase 1 do novo plano de evolução. As fases seguintes são propostas, sem autorização implícita para instalar bibliotecas, baixar pesos ou alterar fluxos.

Este documento resulta da leitura do código atual e de fontes oficiais, seguida de testes e auditorias reais. A **Fase 1 está instalada e verificada no aplicativo principal**, com identidade de código/imagens/pesos e preservação persistente conferidas. Medições, gates pós-correções, E2E fictício aprovado e auditoria principal estão em ADVANCED_FEATURE_BENCHMARK.md (registro operacional local). As fases seguintes permanecem somente planejadas.

## 1. Princípios preservados

- O vídeo original, a transcrição de origem, os índices das palavras e os timestamps permanecem referências canônicas. Novas edições geram revisões e artifacts próprios.
- O Llama/Ollama continua como diretor textual. Recebe transcrição, perfil editorial, evidências geométricas e similaridades; não recebe acesso ao filesystem e não produz comandos FFmpeg, shell, URLs ou paths executáveis.
- O plano tipado passa por grounding, limites de intensidade, compilação, Tool Registry e Reviewer. Identificadores de assets são resolvidos pelo servidor, com autorização do projeto e checksum.
- Opções novas desativadas preservam a serialização e os hashes do comportamento legado. Posicionamento manual, assets manuais e revisões anteriores têm prioridade sobre sugestões opcionais.
- Cancelamento, perda de lease e deadline global interrompem o trabalho. Indisponibilidade de uma melhoria opcional gera fallback identificado; não transforma interrupções obrigatórias em sucesso.
- Nenhum recurso novo envia imagens, vídeo, transcrição, embeddings ou credenciais a serviços externos. Preparação explícita de pesos públicos é separada da inferência.

## 2. Mapa do código existente

| Responsabilidade | Módulos auditados | Reutilização e limite atual |
| --- | --- | --- |
| Interface e API | `apps/web/components/editor.tsx`, `upload-panel.tsx`, `job-panel.tsx`; `backend/api/` | Upload, edição, jobs e revisão existentes continuam como entrada do produto. |
| Jobs duráveis | `backend/services/jobs.py`, `workers/queue.py`, `workers/celery_app.py` | Outbox, lease e filas existentes. Importação de assets precisa de consumidor da fila `downloads`; processamento editorial usa os workers já definidos. |
| Storage e identidade | `storage/base.py`, `storage/local.py`, `backend/models/entities.py` | Chaves opacas, escrita de artifacts, isolamento por projeto e SHA-256. O contrato permite futura materialização remota verificada. |
| Transcrição | `workers/transcription/` | Faster-whisper local, execução limitada e timestamps por palavra. Não substituir por WhisperX nesta fase. |
| Áudio, cenas e ritmo | `workers/pacing/`, `workers/scoring/` | Evidência de energia, pausas, cenas e ritmo. BPM/onsets não equivalem a sincronização automática de cortes. |
| Compreensão e direção | `workers/ai_editor/context.py`, `visual_context.py`, `understanding.py`, `director.py` | Contexto de origem, amostragem visual limitada, evidência e plano. Informação ausente continua declarada como ausente. |
| Agentes e validação | `specialized.py`, `asset_agents.py`, `rules.py`, `compiler.py`, `registry.py`, `reviewer.py` | Ações restritas, prioridade manual, limites de duração, assets próprios e revisão técnica. |
| Música e áudio opcional | `workers/ai_editor/music_selection.py`, `audio_processing.py` | Seleção por catálogo autorizado e evidência medida; normalização e redução conservadora já são distintas de um futuro modelo de enhancement. |
| Render | `workers/tasks/ai_editing.py`, `editorial.py`; `workers/rendering/`, `workers/reframing/`, `workers/captions/` | EDL interna, crop, efeitos, mixagem, legendas e render FFmpeg. Reframing existente continua como fallback. |

O Reviewer atual valida execução e propriedades técnicas. Sua existência não comprova avaliação estética completa, detecção de todos os objetos, diarização ou interoperabilidade com qualquer editor profissional.

## 3. Fluxo da Fase 1

```mermaid
flowchart TD
    V[Vídeo original preservado] --> A[Transcrição, áudio e cenas existentes]
    V --> F[Até 8 frames amostrados]
    F --> M[MediaPipe local, guard de rede e limites]
    F --> C[OpenCLIP local opcional]
    P[Assets próprios do projeto] --> E[Filtro de autorização, tema lexical e SHA]
    E --> R[Até 32 candidatos: ranking OpenCLIP]
    C --> R
    A --> U[VideoUnderstanding tipado]
    M --> U
    C --> U
    R --> D[Director textual: catálogo limitado]
    U --> D
    D --> PL[EditingPlan validado]
    PL --> SA[Agentes especializados]
    SA --> TR[Tool Registry e compilador]
    TR --> T[Timeline interna e crop efetivo]
    T --> L[Layout opcional após o crop]
    L --> FF[FFmpeg e legendas]
    FF --> RV[Reviewer e nova revisão]
```

A ordem conceitual separa decisões editoriais e execução. No código, parte da especialização e compilação prepara o documento antes do render; a decisão de layout precisa ocorrer depois que o crop real foi resolvido.

## 4. SemanticMediaIndexer: ranking sem ampliar autorização

Módulos da Fase 1 auditados: `workers/semantic/indexer.py`, `providers.py`, `runtime.py`, `backend/schemas/semantic_visual.py` e a integração em `workers/assets/editing.py`.

1. O catálogo parte de assets normalizados do mesmo projeto, com `provider=local`, `license=owned`, autorização declarada, tipo imagem/vídeo e checksum verificado. O tema precisa ter evidência lexical na transcrição original. A consulta é limitada; não percorre livremente todos os projetos ou todos os arquivos.
2. Com a opção semântica habilitada, até 32 candidatos já elegíveis são comparados. Sem ela, mantém-se o catálogo lexical existente de até quatro assets.
3. O modelo é **OpenCLIP ViT-B-32**, com pesos locais `.safetensors`, SHA-256 obrigatório e preprocessamento versionado. O runtime não baixa modelos e não carrega código remoto do Hub.
4. A evidência usa até oito frames de origem e um preview limitado por candidato. Os prompts dos temas são curados; não usam filenames ou consultas arbitrárias. Os temas iniciais são tecnologia, data center, IA, educação, natureza, negócios e jogos.
5. O ranking calcula a média entre o cosseno asset/tema e o maior cosseno asset/frame observado dentro de um segmento lexicalmente elegível. É uma **similaridade de embeddings**, não probabilidade, confiança calibrada, reconhecimento de produto ou comprovação de que uma imagem descreve uma frase.
6. O índice devolve até quatro assets, preservando IDs, checksums e índices de segmentos elegíveis. O Director continua limitado ao contrato existente de sugestões; ranking não obriga inserir B-roll.

O código exige evidência positiva para registrar score semântico. Candidatos sem score podem continuar no catálogo lexical limitado; essa presença não é anunciada como aprovação visual. Se não há evidência positiva, o modelo está ausente, o cache é inválido ou a execução opcional falha, o catálogo lexical original é preservado com razão registrada.

O transporte OpenCLIP para o processo filho usa `TemporaryFile` privado como stdin, com EOF definido, em vez de depender de retry de escrita parcial em pipe. No Linux a permissão é 0600; o container de validação usa tmpfs transitório. Payload limitado, SHA, deadline, cancelamento e monitoramento RSS permanecem obrigatórios. Um teste real com oito crops públicos passou após essa correção; ele valida transporte e inferência, não qualidade estética. O MediaPipe mantém seu writer em thread separado. Diagnóstico anterior e repetição estão no benchmark (registro operacional local).

O contexto editorial é imutável. Ao incorporar evidência visual opcional, a task reconstrói e valida o contexto, sem atribuir diretamente a campos frozen. Testes de fluxo habilitado/fallback com providers simulados verificam essa integração e não devem ser descritos como inferência real.

### Cache pelo Storage

O cache passa pelo `StorageProvider`, em namespace do projeto. A identidade inclui UUID do projeto, hash do conteúdo do frame ou prompt, modelo, SHA dos pesos, preprocessamento, tipo e versão do cache. O asset de origem também passa por verificação física de SHA antes de extrair o preview.

Os registros validam dimensões, valores finitos, normalização e checksum do vetor. Não contêm nomes pessoais, paths do modelo, transcrição completa ou tokens. Uma entrada de outro projeto, outro conteúdo ou outro modelo não pode ser reutilizada. Escrita é imutável; conflito ou corrupção gera fallback, sem apagar evidência existente.

Cache reduz repetição de embeddings já calculados, mas não estabelece garantia de aceleração: startup, leitura de pesos, extração e cache frio devem ser medidos separadamente.

## 5. VisualLandmarkService: geometria local limitada

Módulos auditados: `workers/ai_editor/landmarks.py`, `landmark_worker.py`, `backend/schemas/landmarks.py` e integração em `visual_context.py`.

O serviço usa MediaPipe Tasks com **BlazeFace Short Range** e **Pose Landmarker Lite**, ambos locais e verificados por SHA. Consome até oito JPEGs, cada um com no máximo 180.000 bytes, e produz caixas normalizadas de face, cabeça e corpo, com timestamps de origem. Não gera identidade de pessoas, nome do falante, OCR, máscara de produto ou rastreamento contínuo.

| Limite | MediaPipe | OpenCLIP |
| --- | --- | --- |
| Processo | Filho, `shell=False`, entrada/saída limitadas | Filho, `shell=False`, saída limitada e execução offline |
| Tempo máximo configurável | Até 30 s, também limitado pelo tempo restante | Até 30 s, também limitado pelo tempo restante |
| RSS monitorado do filho | 1 GiB | 1,5 GiB |
| CPU | Configuração inicial de dois threads | Até dois threads, batches limitados |
| Amostras | Até oito JPEGs de origem | Até oito frames de origem e até 32 previews de candidatos |
| Falha opcional | Evidência Haar existente ou ausência explícita | Catálogo lexical existente |

Os limites são mecanismos de contenção do código, não tempos ou consumo observados em benchmark. RSS não mede toda a memória do container. O overlay visual define worker de 3 GiB e duas CPUs, e a validação real precisa incluir ASR, processos filhos e margem do sistema.

### Privacidade e guard offline

O aviso oficial do MediaPipe informa processamento dos inputs no dispositivo, mas também prevê contatos com servidores e envio de métricas. Portanto, “local” sozinho não comprova ausência de comunicação. [Termos e aviso de privacidade do MediaPipe](https://developers.google.com/edge/mediapipe/legal/tos).

O default `visual_offline_verified=False` bloqueia o backend MediaPipe Tasks no host antes da importação. A declaração só é válida depois de verificar isolamento real. No overlay `docker-compose.vision.yml`, o worker usa apenas `studio_private`, rede interna da configuração base, com modelos montados readonly. Não anexar redes de acesso externo ou downloads a esse worker. Variáveis de telemetria do Hugging Face não desativam nem comprovam o comportamento do MediaPipe.

Essa atestação de configuração é necessária, mas precisa de teste de egress/DNS no ambiente final. Não registrar dados pessoais para obter acesso a modelos, nem enviar mídia para validar inferência.

## 6. SubjectAwareLayoutAgent: legenda após o crop real

`workers/ai_editor/subject_layout.py` acrescenta a opção **`subject_aware_layout=False`**, desativada por padrão. A integração em `workers/rendering/clips.py` e `workers/tasks/editorial.py` calcula uma posição global de legenda a partir do crop/fit efetivamente resolvido, incluindo zoom, clamping, pixels pares e keyframes.

- Posição manual explícita ou coordenadas diferentes do padrão têm prioridade. A melhoria não desloca essa escolha.
- Caixas são projetadas do espaço da fonte para o espaço exibido. O agente tenta preservar a posição atual e, se necessário, avalia posições verticais discretas, com margem segura de 6%.
- A decisão considera conjuntamente as regiões amostradas para escolher uma posição estável; não anima legendas seguindo uma pessoa quadro a quadro.
- O envelope de texto é uma estimativa conservadora de até duas linhas. Não corresponde à medição final dos pixels rasterizados de cada frase.
- Sem crop resolvido, evidência útil ou posição disponível, preserva-se o estilo original e registra-se a razão.

As razões e avisos incluem evidência esparsa e limites estimados. Não há garantia de evitar toda sobreposição entre amostras, durante movimentos rápidos ou com legendas maiores. Evitar textos já impressos, produtos, interfaces de jogos e PiP continua fora da Fase 1. A aparência precisa de revisão visual no vídeo renderizado.

## 7. Configuração e preparação

| Configuração | Default | Condição de uso |
| --- | --- | --- |
| `STUDIO_OPENCLIP_ENABLED` | `false` | Dependências opcionais, arquivo local e SHA válidos. |
| `STUDIO_MEDIAPIPE_ENABLED` | `true` | Tasks só executa com modelos/SHA e guard offline válido; o default não autoriza rede externa. |
| `STUDIO_VISUAL_OFFLINE_VERIFIED` | `false` no host | Atestar apenas ambiente realmente isolado. |
| `STUDIO_VISUAL_ANALYSIS_TIMEOUT_SECONDS` | `30` | Nunca amplia o deadline global. |
| `STUDIO_VISUAL_CPU_THREADS` | `2` | OpenCLIP aplica limite próprio de dois threads. |
| `EditingOptions.subject_aware_layout` | `false` | Opt-in editorial; prioridade manual permanece. |

`requirements-vision.in`/`.lock` e `requirements-mediapipe.lock` separam o suplemento visual do lock base. O código auditado fixa OpenCLIP 3.3.0, Torch 2.8.0+cpu, Torchvision 0.23.0+cpu e MediaPipe 1.0.1. O Dockerfile só instala o suplemento com `STUDIO_INSTALL_VISION_DEPS=true`.

A wheel MediaPipe é instalada sem dependências automáticas para reutilizar `cv2` headless existente. Imports e inferência real de Face Detector/Pose Landmarker passaram no container CPU após incluir `libegl1` e `libgles2`. Há uma exceção conhecida na metadata de distribuição detectada por `pip check`: a distribuição OpenCV solicitada pelo pacote não é instalada, e o runtime usa a API `cv2` do headless já existente. Isso é uma decisão explícita de compatibilidade, não prova de que toda API MediaPipe funciona nem uma afirmação de `pip check` inteiramente limpo. Não instalar simultaneamente distribuições OpenCV concorrentes no mesmo namespace.

`scripts/prepare_visual_models.py` prepara somente três pesos públicos fixados, em diretório novo, com tamanho/SHA e manifesto completo. Arquivo parcial não é modelo confiável. Download não ocorre no processamento de jobs e não equivale a licença do aplicativo.

### Preparação e inicialização explícitas

Comandos de referência, executados na raiz do projeto; os nomes em maiúsculas são placeholders e devem ser substituídos. Preparação faz download dos três pesos públicos para um **diretório novo**. O segundo comando faz build/atualização da instalação selecionada, portanto deve suceder aos gates de validação isolada.

```powershell
python scripts/prepare_visual_models.py --download --destination "NOVO_DIRETORIO_DE_MODELOS"
python scripts/start_local.py --visual-models "DIRETORIO_PREPARADO" --build --project-name "PROJETO_LOCAL_EXISTENTE"
```

O launcher verifica manifesto, tamanho e SHA, e transmite a identidade dos pesos em memória para a configuração do worker. Não é necessário inserir tokens, hashes pessoais ou credenciais nos comandos. A inicialização visual não habilita OpenCLIP automaticamente: `STUDIO_OPENCLIP_ENABLED` continua `false` por padrão. Para optar pelo ranking semântico nessa execução, após a validação isolada:

```powershell
$env:STUDIO_OPENCLIP_ENABLED = "true"
python scripts/start_local.py --visual-models "DIRETORIO_PREPARADO" --build --project-name "PROJETO_LOCAL_EXISTENTE"
```

Operação verificada em `Iniciar-Studio.ps1` e `scripts/start_local.py`: a inicialização normal do wrapper usa `up --no-build --no-recreate` e preserva a configuração visual dos **containers existentes**. Para rebuild ou recriação com os modelos, usar o comando Python acima com `--visual-models` e `STUDIO_OPENCLIP_ENABLED=true`. O wrapper PowerShell `-Build` sozinho não transmite `--visual-models` e pode recriar o worker sem o overlay visual. Essa observação não altera os launchers; containers ausentes/recriados precisam da configuração visual explícita.

Na interface, marcar **“Posicionar legendas considerando pessoas”** para ativar `subject_aware_layout`; a escolha manual continua prioritária. Seleção automática de catálogo próprio depende também da opção **“Imagens e B-roll próprios”**. Disponibilidade do analisador não obriga uma sugestão do Llama nem ativa todas as opções editoriais.

As probes de modelos foram feitas em containers isolados sem GPU, com rede `none`, duas CPUs e 3 GiB. O E2E posterior passou no stack fictício local. O rollout principal também passou auditoria independente: worker somente em rede Docker interna, modelos/rootfs readonly e os mesmos limites de recursos, com OpenCLIP/MediaPipe/guard habilitados explicitamente. O default OpenCLIP do código permanece false. Não anexar rede externa ao worker para solucionar ausência de modelo ou dependência.

## 8. Decisões, testes e evolução

O contrato de confiança segue: autorização e evidência original → resultado limitado do analisador → schema → plano → validação de ação → resolução do artifact → render → Reviewer. Embedding, caixa ou texto do LLM não substitui autorização.

A aceitação requer testes de fallback, hash legado, isolamento de projeto, cache corrupto, SHA errado, limites de processo, cancelamento/lease, manual priority, projeção por crop real e E2E com mídia fictícia. A suíte Linux pós-correções passou com 1203 testes, o frontend com 228, e o E2E real revisão 7→8 passou em 100,655 s. Ollama aplicou o perfil educational/professional com 13 cues, `color_grade`, visual próprio e áudio medido; o MP4 passou decode completo. OpenCLIP forneceu oito amostras e catálogo próprio de um item. MediaPipe não encontrou regiões na fonte abstrata sem pessoas, e o layout preservou a posição com `no_subject_evidence`.

Uma auditoria independente verificou SHA de 26 objetos físicos, preservando fonte, revisões 1–7, assets e música, além de rede interna/modelos readonly/rootfs readonly do worker. Evidências: browser-result.json (registro local não incluído) e independent-preservation-and-isolation.json (registro local não incluído).


As execuções com fotografia pública são estáticas; o E2E sem pessoas valida integração e ausência de evidência, não layout/tracking em movimento. Os testes de fluxo com mocks continuam explicitamente simulados. Qualidade estética geral, catálogo maior e ciclo de limpeza do cache semântico permanecem limitações documentadas. Consulte o benchmark (registro operacional local) para a sequência histórica e os limites de cada gate.

Próximas fases: diarização/voz; cor/interoperabilidade; Quality/Thumbnail/QualityGate; tracking/segmentação/upscale/interpolação opcionais. Elas reutilizam os contratos acima e permanecem no plano de [implementação](ADVANCED_EDITOR_IMPLEMENTATION_PLAN.md). A [pesquisa de repositórios e licenças](ADVANCED_EDITOR_RESEARCH.md) registra as decisões e pendências específicas.
