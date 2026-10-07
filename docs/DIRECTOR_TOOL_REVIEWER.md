# DirectorAgent → Tool Registry → ReviewerAgent

Este documento preserva o histórico da implementação inicial. A evolução posterior acrescentou compreensão visual/áudio, agentes especializados, efeitos, revisão com correções e exclusão com a migração 0004. O estado atual, os testes e as limitações estão em PROFESSIONAL_EDITOR_DELIVERY.md (registro operacional local); os números e a ausência de migração citados abaixo se referem à etapa inicial.

Implementação de 03/10/2026 sobre o editor existente. Esta etapa foi priorizada antes dos testes com vídeo pessoal e da inferência real com Ollama. O teste de vídeos longos foi dispensado pelo proprietário.

## Análise e impacto

O AIEditingDirector já produzia planos com categoria, perfil, evidências, regras e LLM local opcional. O compilador já validava esses planos e os projetava para a EDL de saída; o renderer verificava FFprobe e decode. Faltavam ferramentas registradas explicitamente, auditoria de cada chamada e um revisor independente que bloqueasse a publicação.

A implementação reutiliza esses módulos. O novo fluxo mantém o formato de plano v1, os controles do usuário, os limites de efeitos e as regras de pontuação. A mudança de comportamento é a recusa de uma edição cujo resultado técnico seja inconsistente: o job falha e a revisão anterior permanece disponível. A ferramenta de backup, o banco, as migrações e as configurações privadas não precisaram ser modificados.

## Fluxo

~~~mermaid
flowchart TD
    A[Transcrição e evidências locais] --> D[DirectorAgent]
    D --> P[Plano validado e chamadas tipadas]
    P --> T[Tool Registry: compilar ações permitidas]
    T --> R[ReviewerAgent: conferir compilação]
    R -->|Aprovada| F[FFmpeg existente: render, FFprobe e decode]
    F --> V[ReviewerAgent: conferir resultado]
    V -->|Aprovado| C[Publicação com lease e nova revisão]
    R -->|Inconsistente| E[Job falha; versão anterior preservada]
    V -->|Inconsistente| E
~~~

O DirectorAgent especializa o diretor atual. Cada ToolCall contém somente o nome de uma ação permitida e o índice de uma decisão já validada; não recebe comandos, URLs, caminhos ou código executável. A lista deve cobrir todas as decisões, na ordem, sem duplicação ou troca de ferramenta.

O ToolRegistry possui handlers explícitos e um mapa imutável. Todas as chamadas são revalidadas antes da primeira execução. O compilador continua responsável por confrontar a proposta com as evidências canônicas e opções, calcular a EDL e entregar os resultados tipados ao renderer. O registro executa a projeção dos efeitos, resolve SFX pela biblioteca autorizada e registra cada ação aplicada ou omitida. Captions e remoções de pausa são consumidas pelos módulos de legendas e pela EDL existentes.

| Ferramenta | Execução |
| --- | --- |
| caption | Legendas da transcrição ou edição manual existente |
| caption_emphasis | Destaque de uma palavra com alinhamento observado |
| zoom | Zoom limitado, projetado do tempo da fonte para a saída |
| pause_removal | Remoção conservadora dos intervalos aprovados na EDL |
| transition | Fade discreto já suportado pelo renderer |
| sound_effect | Som local/autorizado; ausência é uma omissão explícita |

B-roll, imagens e músicas continuam usando os resolvedores existentes, com ownership, checksum e consentimento aplicados anteriormente. Não foram convertidos em buscas arbitrárias do LLM nem em novas ferramentas de rede. Uma ferramenta adicional exige implementação, contrato e revisão do código.

## Revisão e publicação

O ReviewerAgent é um revisor determinístico com duas etapas:

- **Compilação:** identidade da fonte, evidências canônicas, categoria/perfil, mapa fonte→saída, cobertura das decisões, omissões manuais, efeitos correspondentes às chamadas e limites de sons/visuais.
- **Render:** igualdade da EDL, duração codificada dentro da tolerância existente de 70 ms, 1080×1920, H.264 a 30 fps, presença de áudio/AAC e alinhamento dos destaques que o módulo de legendas informa ter aplicado.

O renderer continua inspecionando e decodificando o arquivo de verdade. O revisor confere os resultados desse componente confiável antes que qualquer novo plano, render ou revisão seja entregue à publicação. Não se trata de uma avaliação estética ou de uma garantia de qualidade semântica da transcrição.

Uma reprovação usa AI_REVIEW_COMPILATION_REJECTED ou AI_REVIEW_RENDER_REJECTED, com mensagem fixa sem dados de mídia. Não há replanejamento infinito, retry de modelo, chamada paga ou publicação parcial. Cancelamento, prazo, heartbeat, fencing e a transação de publicação existentes continuam no worker. Temporários de tentativas recusadas seguem a política de preservação e manutenção local.

O relatório de cada nova edição contém workflow.version=director-tools-reviewer-v1, compilation_review e render_review; compilation.tools contém o nome, índice e status de cada chamada. A finalização corrige o status de captions/destaques ausentes para omitted, em vez de alegar que foram aplicados. Os registros não incluem caminhos, credenciais, prompts ou respostas brutas adicionais. O plano existente continua privado e pode conter evidência textual.

No painel **Editar com IA**, uma edição aprovada exibe **Revisão técnica aprovada**. Relatórios antigos sem workflow continuam legíveis e não recebem esse selo retroativamente. O replay de um plano antigo gera chamadas para o registro e passa pelas revisões atuais, sem executar outro LLM nem alterar o artefato de plano anterior.

## Uso interno

~~~python
from workers.ai_editor import DirectorAgent, ReviewerAgent
from workers.ai_editor.compiler import compile_edit

directed = DirectorAgent.from_settings(settings).direct(context, options)
compiled = compile_edit(
    directed.plan, context, options,
    tool_calls=directed.calls,
    library=authorized_local_library,
)
review = ReviewerAgent().review_compilation(
    directed.plan, context, options, compiled,
)
# O worker resolve os recursos, renderiza e exige review_render
# antes da publicação transacional. Não executar dentro da API HTTP.
~~~

## Arquivos

Criados:

- backend/schemas/agents.py
- workers/ai_editor/agents.py
- workers/ai_editor/registry.py
- workers/ai_editor/reviewer.py
- tests/unit/test_editor_agents.py
- docs/DIRECTOR_TOOL_REVIEWER.md

Alterados:

- workers/ai_editor/__init__.py e compiler.py
- workers/tasks/ai_editing.py e editorial.py
- backend/services/jobs.py
- apps/web/lib/types.ts e components/ai-editing-panel.tsx
- apps/web/tests/ai-editing-ui.test.tsx
- tests/integration/test_ai_edit_real.py e test_mvp_pipeline.py
- README.md e docs/AI_EDITOR_IMPLEMENTATION_PLAN.md

Não houve migração ou alteração de dependências. Nenhum ZIP foi criado.

## Validação executada

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

