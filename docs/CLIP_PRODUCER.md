# Produtor local de cortes

Ative “Selecionar cortes por tópicos com o Ollama local” no painel de envio.
A opção é independente da edição automática posterior e está desmarcada por padrão.
A API aceita `clip_producer: true` nas solicitações de análise ou geração de cortes.
Requisições padrão mantêm sua configuração anterior, inclusive a chave de idempotência.

O produtor percorre todas as unidades temporais observadas da transcrição, sem amostrar
128 pontos de partida. Mudanças lexicais e pausas sugerem fronteiras; limites de duração
e contexto dividem temas extensos em blocos adjacentes. O Ollama nomeia os temas e avalia
gancho nos primeiros três segundos, pico emocional textual, início e fim independentes,
frase citável, conclusão/virada e potencial de retenção. Sem alinhamento por palavra, a
nota do gancho de três segundos fica indisponível: tempos internos não são inventados.
O bloco final curto ou um segmento ASR indivisível fora da duração solicitada é reportado,
mas não se transforma em um corte inelegível.

O score combina 65% da avaliação determinística existente (incluindo os sinais de áudio
efetivamente medidos) com 35% da média das rubricas disponíveis. Esses pesos são uma
decisão editorial, sem calibração como probabilidade. A cobertura continua descrevendo
os sinais determinísticos disponíveis. A seleção prioriza temas distintos e impede
qualquer sobreposição entre os cortes. Título, gancho, hashtags e justificativas são
sugestões; não alteram a fala, a legenda ou os tempos da fonte e não garantem viralização.

Utiliza somente o Ollama em loopback com modelo local GGUF verificado pelo protocolo
existente. Reutiliza `STUDIO_DIRECTOR_OLLAMA_MODEL` quando o Director está habilitado,
ou a configuração de scoring com `STUDIO_LLM_PROVIDER=ollama`. Não instala modelos.
`STUDIO_CLIP_PRODUCER_ENABLED=false` desliga o produtor no servidor.
`STUDIO_CLIP_PRODUCER_TIMEOUT_SECONDS` limita a análise completa (padrão: 600 segundos;
máximo: 1800), respeitando também o prazo restante do job. Cada requisição tem limite
de 180 segundos; a saída é restrita a 1024 tokens e o contexto a 4096 tokens.

Resultados só são aplicados após validar todos os blocos elegíveis. Timeout, resposta
inválida, excesso de 512 blocos ou modelo indisponível preservam integralmente a seleção
anterior e registram `producer.status=FALLBACK`. Cancelamento propaga a interrupção.
O painel informa quando houve seleção por regras. O relatório de análise contém os
blocos, a cobertura temporal e o estado do produtor; dados de projetos permanecem locais.
