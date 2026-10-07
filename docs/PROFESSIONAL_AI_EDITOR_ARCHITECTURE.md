# Arquitetura do editor profissional com IA

## Estado inicial verificado

O aplicativo já possui ingest de upload/URL, isolamento de download, FastAPI, Celery com filas por carga, ledger de jobs e leases, SSE, autenticação local, storage abstrato, faster-whisper, análise de cenas/áudio, Clip Score, EDL, captions, face/motion reframe, mixagem com ducking, bibliotecas autorizadas, provedores opcionais, versões de clips e painel de espaço. Não recriar esses módulos.

A primeira implementação DirectorAgent → ToolRegistry → ReviewerAgent está em `workers/ai_editor`, integrada ao worker editorial. A regressão Linux dessa base executou 659 testes. Esses testes não demonstram qualidade estética ou Llama real.

## Fluxo final proposto

```mermaid
flowchart TD
    V[Vídeo local validado] --> U[VideoUnderstandingAgent + VisualContextBuilder]
    U --> D[DirectorAgent / Ollama local ou fallback]
    D --> P[EditingPlan Pydantic]
    P --> A[Agentes especializados reutilizando módulos atuais]
    A --> T[EditingToolRegistry + EffectsRegistry]
    T --> E[EDL e camadas com tempo canônico]
    E --> F[FFmpeg]
    F --> R[ReviewerAgent]
    R -->|aprovado| X[Publicação atômica de nova versão]
    R -->|corrigível e orçamento disponível| C[CorrectionPlan tipado, máximo 2 correções]
    C --> T
```

## Contratos e reutilização

| Responsabilidade | Módulo existente | Evolução |
| --- | --- | --- |
| Conteúdo | `workers/ai_editor/context.py`, ASR, análise de cenas/áudio | Contexto de compreensão validado; timestamps e ausências explícitas |
| Frames/rostos/movimento | `workers/reframing/tracking.py`, FFmpegRunner | Seleção limitada; reaproveitar detector verificado, sem identidade biométrica |
| Direção | `workers/ai_editor/director.py`, `workers/llm/providers.py` | Contexto visual estruturado e visão local quando disponível |
| Cortes/ritmo | scoring/selection, `workers/pacing` | ClipAgent e PacingAgent; preservar significado e não mudar Clip Score sem justificativa |
| Legendas | `workers/captions` | CaptionAgent preserva alinhamento e presets; sem inventar timestamps |
| Reframe | `workers/reframing` | ReframeAgent; speakers/objetos dependem de sinais disponíveis |
| Áudio/música | renderer, MusicAsset e ducking | AudioAgent/MusicAgent; volume conservador e autorização |
| Assets | `workers/assets`, `workers/ai_editor/sounds.py` | Broll/Image/SoundEffect agentes; seleção local prioritária, proveniência |
| Efeitos | `workers/rendering/effects.py` e ToolRegistry | Catálogo fixo, schema e disponibilidade; nenhum filtro livre |
| Revisão | `workers/ai_editor/reviewer.py` | Checks técnicos + conteúdo mensurável; correções limitadas |
| Exclusão | storage seguro, ownership, cancelamento/leases | Prévia calculada no servidor, confirmação e execução após fim dos escritores |
| UI | painel IA/decisões e Espaço existentes | Capacidades reais, quatro modos e exclusão com prévia |

## Arquivos previstos

Fase 2: `backend/schemas/understanding.py`, `backend/schemas/agents.py`, `workers/ai_editor/understanding.py`, `workers/ai_editor/visual_context.py`, `workers/ai_editor/agents.py`, `workers/ai_editor/director.py`, `workers/llm/providers.py`, `workers/tasks/ai_editing.py`, schemas/configuração e testes de protocolo/análise.

Fases 3–5: agentes especializados e catálogo em `workers/ai_editor`, schemas de ferramentas/efeitos e adaptadores do renderer; ampliar controles e decisões no painel IA. Fase 6: harness e relatório de benchmark, sem trocar dependência antes de evidência. Fase 7: schemas de issues/correções, review de mídia e loop editorial. Fase 8: serviço/API de prévia/exclusão, testes de propriedade/refcount/path/concorrência e painel Espaço.

## Impacto e limites

A análise visual aumenta CPU/latência; limitar frames e resolução e respeitar deadline/cancelamento. A análise textual pode omitir sinais por limite de contexto, de forma explícita. Não inferir objetos, speakers, emoções ou embeddings quando não medidos. Um detector de rosto não é speaker identification.

Planos salvos/revisões existentes continuam reproduzíveis. Novas capacidades devem ser versionadas e revalidadas. O Clip Score atual permanece inalterado. Separar configuração do Director se necessário para não habilitar silenciosamente avaliação semântica de scoring.

Assets opcionais não recebem dados privados automaticamente. Ausência de modelo, rede ou asset tem fallback registrado. Remotion/WhisperX/SAM2 não são requisitos obrigatórios. Exclusão não aceita paths do frontend, não apaga bibliotecas compartilhadas e não corre paralela a escritores ativos. Testes de exclusão usam storage e DB isolados; não removem mídias pessoais.

## Critério de conclusão

Cada fase precisa de testes executados e registro de limitações. Testes com fakes demonstram contratos; render real demonstra pixels/áudio; teste Ollama real demonstra inferência local; qualidade editorial requer vídeo autorizado e revisão humana. Não confundir esses quatro níveis de evidência.
