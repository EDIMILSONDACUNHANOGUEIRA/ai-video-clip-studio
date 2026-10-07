# Autonomia editorial local opcional


As opções novas começam desativadas. O pedido sem essas opções conserva a serialização histórica de `EditingOptions`, inclusive quando o objeto está dentro de outro pedido. Valores novos `false` são omitidos; valores `true` ficam registrados no plano.

| Opção | Comportamento permitido |
| --- | --- |
| `creative_presets` | A mesma resposta do Director pode escolher `color_grade` suave; algumas categorias também permitem `vignette`. A intensidade é fixa em 0,15. |
| `local_visual_assets` | A mesma resposta pode escolher o ID de uma imagem ou vídeo próprio, autorizado e normalizado, pertencente ao projeto atual. |
| `normalize_audio` | Solicita normalização conservadora a partir da voz medida. Volume manual tem prioridade; evidência insuficiente preserva o áudio. |
| `reduce_noise` | Solicita redução leve de ruído somente com fala alinhada e uma janela segura sem fala, medida no áudio. |
| `auto_music` | Solicita seleção local de música própria autorizada, com medições e etiquetas declaradas. Música manual tem prioridade. |

## Contrato do Director

Continua existindo uma única inferência por plano, com no máximo duas sugestões ao todo. `creative_preset` recebe apenas nome fixo, índice original do segmento e motivo. `visual_asset` recebe apenas ID elegível, índice e motivo. Caminhos, URLs, filtros, comandos, ganhos e tempos fornecidos pelo modelo são rejeitados. A categoria e as regras de cortes existentes permanecem inalteradas.

O catálogo canônico tem no máximo quatro candidatos, com ID, tipo, tópico curado e índices elegíveis. No transporte Ollama, o ID é representado por `catalog_index` de um snapshot validado; a resposta é restaurada no servidor para o ID canônico e revalidada. A correspondência entre tópico e segmento usa a transcrição original e o agente lexical existente; não comprova que a imagem representa um fato narrado. Títulos privados, caminhos de armazenamento e URLs não entram no catálogo enviado ao modelo local.

Cada tipo novo permite no máximo uma ação, por até dois segundos e até um quarto da duração retida. As decisões usam tempos derivados pelo servidor, ficam dentro de um segmento original e não atravessam pausas removidas. O Tool Registry converte essas decisões em controles declarativos para o compilador existente de presets/recursos.

## Prioridade, revisão e replay

Escolhas manuais de imagens ou presets desativam a seleção automática daquele mesmo tipo na nova direção. Ao revisar um plano salvo, escolhas manuais marcam as decisões automáticas correspondentes como desativadas antes da compilação. Isso conserva o limite de três controles manuais e evita falha por sobreposição ou saturação com uma seleção automática adicional.

O plano salva ID, checksum, tipo, tópico e duração normalizada do recurso escolhido. O replay usa esse snapshot e não consulta outro modelo para escolher um substituto. A resolução verifica novamente projeto, autorização, licença, bytes e metadados; qualquer divergência impede a aplicação do recurso. O Reviewer compara controles, intervalos, checksum e presets compilados antes de aprovar a revisão técnica. As escolhas continuam editáveis/desativáveis na lista de decisões da interface.

A revisão técnica verifica integridade e limites de execução. Relevância do recurso, qualidade estética e interpretação editorial continuam exigindo revisão humana. Estas opções não baixam modelos nem buscam arquivos em serviços externos.

## Validação local

`tests/unit/test_local_editor_autonomy.py` cobre serialização histórica/nested, opt-ins estritos, chamada única, grounding, ID/segmento, propriedade/licença, injeção, budgets, snapshot no replay, mutação pós-compilação, grammar restrita e preparação real do worker com três escolhas manuais concorrentes. `apps/web/tests/auto-edit-options-ui.test.tsx` verifica payload, defaults, bloqueio durante jobs e renovação de idempotência para os cinco controles novos.

Os testes unitários usam dados fictícios e não executam inferência nem download. A aceitação com Ollama e a instalação das imagens são etapas separadas.

O teste da revisão fictícia 5 concluiu o job com música/áudio medidos, mas o modelo atingiu timeout120 e não escolheu presets/visuais novos; o aceite completo foi recusado. Após a otimização de transporte, 153 testes focados e um probe único real de 37,159584 s produziram duas sugestões válidas, sem jobs ou render. Esse resultado do provider não aprova o caminho completo da UI nem instala a alteração no principal. [Método/evidências e próximos gates](DIRECTOR_CPU_BUDGET.md).
