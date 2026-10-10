# Edição por momentos e categoria

O catálogo de momentos é uma opção de cada edição com IA. O campo `options.moment_editing` ausente ou `null` mantém a serialização, o hash da solicitação e o render anterior. Ativar o catálogo apenas revela os controles: todos os efeitos novos continuam desligados até a escolha do usuário. O botão de sugestões aplica um conjunto por categoria e preserva textos e cor escolhidos manualmente.

## Evidências e decisões

`MomentDetector` examina todas as janelas PCM e todos os segmentos da transcrição canônica disponíveis na fonte, antes de projetar os momentos para o trecho editado. Energia alta e baixa são medições; “risada”, “grito”, “punchline” e “ação de gameplay” são interpretações com proveniência e confiança. Não há um classificador acústico de risadas nem reconhecimento do jogo. Uma ação sugerida por áudio/cena não comprova que houve uma jogada importante.

O Ollama local pode avaliar a ênfase de até oito frases existentes, distribuídas entre o início e o final das frases candidatas para caber no orçamento de resposta existente. A leitura de PCM e transcrição continua cobrindo a fonte completa; a avaliação do modelo cobre somente essa amostra e registra a proveniência de cada item. Os IDs e a resposta inteira são validados: erro, timeout ou frase inventada preservam atomicamente as classificações heurísticas anteriores. A avaliação é subjetiva e não representa uma probabilidade de viralizar. Mudanças de falante só são aceitas a partir de resultados do `pyannote_local`; sem pesos autorizados, o recurso informa indisponibilidade.

`compile_moment_timeline` aplica opções, categoria, bloqueios e mapa de cortes. Só usa texto de segmentos que sobrepõem o momento na fonte. Nunca executa expressões, comandos, caminhos ou nomes de ferramentas sugeridos por um modelo. A timeline tem no máximo 24 operações, até quatro segundos por acento e 120 segundos finais. Áudio bloqueado impede alteração de velocidade, replay, onda e bipe; legendas bloqueadas preservam os textos. Cor manual já configurada tem prioridade sobre o preset de momentos.

| Categoria | Sugestão opcional |
| --- | --- |
| Gameplay | Zoom de ênfase, flash/tremida breves, replay de um pico e composição com quadro completo para preservar o HUD |
| Podcast/entrevista | Gancho, palavras-chave, zoom discreto, progresso e onda sonora; duas regiões anônimas podem ser empilhadas |
| Vlog | Reações originais, zoom, palavras, chamada final e transição chicote |
| Demais categorias | Gancho, palavras/progresso ou chamada final, com intensidade e opções explícitas |

Os enquadramentos de webcam e duas pessoas são hipóteses de amostras. Não há associação comprovada entre rosto e voz nem identificação do falante ativo. Recortes manuais e bloqueados têm prioridade. O modo gameplay com webcam conserva a imagem inteira na região inferior, em vez de reconhecer individualmente os elementos do HUD.

## Render e relatório

FFmpeg produz zoom, tremida, flash, transições fechadas, variação de velocidade, congelamento com texto, replay, gancho, progresso, chamada final, repetição da abertura, palavras-chave, figurinhas, bipe e onda sonora. As figurinhas são desenhadas proceduralmente pelo projeto. Acentos sonoros do editor anterior continuam limitados ao catálogo local autorizado e conferido por SHA-256. Bipes são tons locais e exigem timestamps `asr_word`; palavras sem alinhamento não são censuradas por adivinhação.

Replay e loop aumentam a duração. Um mapa explícito retima áudio, vídeo e sidecars SRT/VTT/ASS juntos. A animação relativa de karaoke no ASS exportado precisa de revisão quando a velocidade muda; a legenda já queimada acompanha o quadro. Congelamento congela a imagem mantendo o áudio do trecho, um efeito editorial que precisa de revisão humana.

O Reviewer confere limites, opções, mapa, operações executadas/omitidas, áudio, duração e formato antes da publicação. Zooms ancorados em PCM só passam se forem exatamente os zooms recalculados das medições confiáveis; um valor alterado é rejeitado. Esses controles verificam integridade técnica, sem declarar avaliação estética ou correspondência semântica perfeita.

O plano baixável contém `moment_analysis`, `moment_timeline`, `moment_vision`, `moment_layout_report` e, após renderizar, `moment_render`. A tela distingue propostas de efeitos aplicados, avaliação real do Ollama de regras locais e interpolação aplicada de fallback.

## Modelos opcionais existentes

RIFE só é chamado quando replay e interpolação foram solicitados e o bundle local existente passou pela verificação de binário/modelos. O replay interpolável tem até um segundo e resolução máxima de 640 px. Saídas maiores mantêm sua resolução e usam quadros originais. Pares com grande mudança visual não são interpolados. Falha ou falta de pesos não inicia download nem muda a duração. O relatório informa o motivo e só marca aplicação quando realmente houve midpoint produzido.

O adaptador visual dos momentos começa desligado. Para habilitá-lo, configure `STUDIO_MOMENT_VISION_ENABLED`, `STUDIO_MOMENT_VISION_MODEL`, `STUDIO_MOMENT_VISION_MODEL_SHA256` e `STUDIO_MOMENT_VISION_TIMEOUT_SECONDS`, além da autorização de GPU existente. Exige GPU disponível, modelo local GGUF com capacidade de visão e digest exato em `/api/tags`. Não descobre substitutos nem baixa pesos. Título deve estar ancorado na fala; B-roll só pode referenciar IDs próprios do catálogo dessa solicitação; índice de frame deve existir. Saída do modelo é uma sugestão submetida à validação e aos controles do editor.

`llama3.2:1b` é o modelo textual encontrado no ambiente de validação. Sua resposta não constitui uma inferência visual. A integração visual e seus recusadores podem ser validados por testes de contrato sem afirmar que pesos visuais ou GPU foram instalados.

## Validação reproduzível

`tests/unit/test_moment_editing.py`, `test_moment_adapters.py` e `test_moment_provider.py` verificam proveniência, ausência de efeito quando desligado, projeção, bloqueios, rejeição de modelos/IDs/títulos não confiáveis, conservação de cortes de cena e limites. Os testes de protocolo conferem prompts e gramáticas específicos para cada esquema, sem modificar a mensagem padrão do editor anterior. Os casos de provider fictício verificam o contrato; não representam inferência real.

`tests/integration/test_moment_editing_real.py` usa fontes sintéticas e FFmpeg real. Compara pixels decodificados, glifos, sidecars e frequências PCM, verifica saída 1000 Hz durante o bipe e 440 Hz depois, duração, formatos, imutabilidade da fonte e aplicação específica para gameplay, podcast e vlog. Um caso de midpoint fictício verifica a ligação real do grafo RIFE; o caso com pesos existentes deve ser reportado separadamente.

```powershell
python -m pytest tests/unit/test_moment_editing.py tests/unit/test_moment_adapters.py -q
python -m pytest tests/integration/test_moment_editing_real.py -q
```

É necessário usar o runtime do worker com FFmpeg, NumPy, OpenCV e Pillow. Suíte pulada por dependência ausente não conta como validação. Preços, campanhas, retenção e marca comercial não são ativados por este catálogo.
