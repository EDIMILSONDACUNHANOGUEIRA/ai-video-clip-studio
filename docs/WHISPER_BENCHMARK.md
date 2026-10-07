# Benchmark de transcrição: faster-whisper atual × WhisperX

Data: 06/10/2026. Escopo: decidir se o WhisperX deve substituir ou complementar o ASR atual
(faster-whisper) em precisão, timestamps por palavra e sincronia de legendas.

## Decisão

**WhisperX não foi adotado.** O ASR atual continua sendo o faster-whisper, sem alteração.

- A medição mostra que o maior limitador da legenda hoje é o **texto** (WER 0,44 no modelo
  `tiny`), não o alinhamento: o início das palavras reconhecidas já cai, em mediana, a 99 ms
  do instante real, e 87% ficam a até 200 ms.
- O alinhamento forçado do WhisperX (wav2vec2) refina timestamps, mas não corrige palavras erradas.
  Ele também traz PyTorch, um modelo de alinhamento por idioma e, para diarização, os pesos do
  pyannote. Isso contraria a regra de não instalar modelos pesados sem benefício medido.
- O WhisperX **não foi instalado nem executado** nesta máquina; nenhum peso foi baixado.

Próximo passo recomendado: medir um modelo faster-whisper maior (`small` ou `medium`) com a mesma
fixture e o mesmo script. Só se o alinhamento continuar sendo o gargalo depois disso vale testar o
WhisperX, com autorização para baixar ~1–2 GB (PyTorch CPU e modelo de alinhamento pt-BR).

## Fixture de referência

| Item | Valor |
| --- | --- |
| Conteúdo | Texto fictício em pt-BR sobre edição de vídeo, 75 palavras, 41,6 s |
| Voz | Windows SAPI “Microsoft Maria Desktop”, 16 kHz mono PCM |
| Referência de tempo | Instante de início de cada palavra informado pelo próprio sintetizador (`SpeakProgress`) |
| SHA-256 do WAV | `344d55ddd1eb50e9245f84a9c78b71b845c04a950ef9a5b0fb0594a320f1d9d5` |
| Gerador | `registro-local` (pasta nova, nunca sobrescreve) |

A fala sintética é limpa e de um único falante. Ela não representa ruído, sotaques, sobreposição
de vozes ou música de fundo; os números abaixo são uma linha de base, não a qualidade em vídeos reais.

## Resultado medido — faster-whisper (produção)

Executado com a classe de produção `FasterWhisperTranscriber`, no contêiner de testes sem rede
(`--network none`), 2 CPUs e 3 GiB, modelo `tiny` int8 (o mesmo configurado em `STUDIO_ASR_MODEL_PATH`).

| Métrica | Valor |
| --- | --- |
| WER / CER | 0,4375 / 0,2754 |
| Palavras reconhecidas / casadas com a referência | 88 / 53 |
| Erro de início de palavra (casadas) | média 107,6 ms · mediana 99,0 ms · p90 201 ms |
| Palavras a até 100 ms / 200 ms | 52,8% / 86,8% |
| Tempo / fator de tempo real | 6,77 s / 0,163 |
| Memória máxima (processo filho do ASR) | ~312 MiB |
| WhisperX instalado na imagem | não |

Evidência: `registro-local` (inclui o texto
reconhecido) e o script `registro-local`.

## Métricas e critério para uma futura comparação

Comparar no mesmo áudio, com versões fixadas e sem rede:

- WER/CER contra a referência (`workers/advanced/audio/asr_benchmark.py`);
- erro de início de palavra contra o tempo do sintetizador ou anotação humana;
- DER somente com diarização anotada (pyannote continua dependendo dos pesos do proprietário);
- tempo relativo à duração, RSS e VRAM.

Critério de adoção: só substituir ou complementar o ASR se a melhoria for significativa em
timestamps **e** não piorar o WER, com custo aceitável em CPU. Nunca alterar transcrição ou
timestamps só para melhorar uma métrica.
