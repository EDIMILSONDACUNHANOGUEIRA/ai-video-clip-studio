# Transcrição local e procedência do modelo

A fase 2 usa `FasterWhisperTranscriber` com CPU, `int8`, quatro threads por padrão e um processo separado por transcrição. O modelo precisa estar preparado localmente. A inferência passa `local_files_only=True`; os arquivos de tokenizer também são obrigatórios. O Faster Whisper retorna um generator, que é consumido integralmente pelo processo filho antes do resultado final. Esses comportamentos são sustentados pelo [código oficial da versão 1.2.1](https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py).

O backend local não faz chamadas de transcrição externas. O subprocesso recebe somente paths locais e parâmetros necessários pelo stdin, sem credenciais do aplicativo, tokens HF, proxies ou dados de banco. Configurações offline, desativação de telemetry e de tokens implícitos são explícitas. O ambiente offline não substitui um isolamento de rede do sistema; em implantação, o worker deve continuar usando a rede interna do Compose.

## Download explícito

Na raiz do projeto, com o runtime e as dependências instalados:

```powershell
python scripts/prepare_asr.py --download --destination ../../registro-local
```

O destino deve ser novo. O script baixa aproximadamente 78 MB exclusivamente de URLs públicas fixadas, sem header Authorization ou cache HF. Não lê, envia ou consulta áudio. Arquivos são criados com exclusividade e os hashes são conferidos; o manifesto só é gravado depois de todos os downloads válidos. Falhas preservam o diretório parcial para inspeção. Para outra tentativa, escolha outro destino novo; o script não remove nem sobrescreve o anterior.

Em Unix, diretório novo usa 0700 e arquivos usam 0600. No Windows, o diretório herda a ACL do workspace, pois o 0700 especial do Python pode bloquear outro processo com token restrito. Configure a pasta escolhida para leitura somente pelo operador/worker apropriado. Para contêineres, conceda leitura ao UID do worker e monte o modelo como somente leitura; não coloque os pesos na imagem ou no Git.

## Revisão e hashes

Modelo multilíngue: `Systran/faster-whisper-tiny`; revisão imutável `d90ca5fe260221311c53c58e660288d3deb8d356`. O tiny permite uma demonstração com recursos moderados; sua qualidade precisa de avaliação em português e nos domínios reais antes de uso profissional. Não há promessa de precisão ou benchmark próprio.

Os tamanhos e o hash LFS dos pesos foram conferidos na [API pública da revisão HF](https://huggingface.co/api/models/Systran/faster-whisper-tiny/revision/d90ca5fe260221311c53c58e660288d3deb8d356?blobs=true). Os demais SHA256 foram calculados sobre o conteúdo público da mesma revisão em 02/10/2026.

| Arquivo | Bytes | SHA256 |
|---|---:|---|
| model.bin | 75.538.270 | dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1 |
| config.json | 2.249 | a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8 |
| tokenizer.json | 2.203.239 | fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab |
| vocabulary.txt | 459.861 | 34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913 |
| README.md | 1.991 | 29fb8444a02c1f133ab7e538525aa478ff68845964f21cf42500842b0e4a7b20 |
| LICENSE.openai-whisper | 1.063 | b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d |

`manifest.json` registra ID, revisão, licença, fontes, momento da preparação e hashes. A inferência confere o manifesto e todos os arquivos antes de carregar o modelo, rejeitando arquivos ausentes, modificados e symlinks de arquivos. O JSON da transcrição conserva ID, revisão, hash dos pesos, hash do manifesto, versões reais das bibliotecas e configurações de inferência.

## Licença

O [model card fixado](https://huggingface.co/Systran/faster-whisper-tiny/raw/d90ca5fe260221311c53c58e660288d3deb8d356/README.md) declara MIT. O [README original do Whisper](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/README.md) aplica MIT ao código e aos pesos. A licença original preservada pelo script vem deste [arquivo imutável](https://raw.githubusercontent.com/openai/whisper/86098128c0b4f24f0e2aa2994de830614b474227/LICENSE).

O [Faster Whisper também usa MIT](https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/LICENSE). Ao redistribuir os componentes ou porções substanciais, conserve seus avisos de copyright e de permissão. As dependências transitivas mantêm suas próprias licenças; o lock não substitui os respectivos avisos. A licença do software/modelo não concede direitos sobre mídias de terceiros.

## Contrato e timestamps

```python
from pathlib import Path
from workers.transcription import FasterWhisperTranscriber

transcriber = FasterWhisperTranscriber(Path("/models/tiny"), timeout_seconds=300, cpu_threads=4)
result = transcriber.transcribe(
    Path("/media/audio.wav"),
    source_origin_us=0,
    source_duration_us=30_000_000,
    language=None,
    progress=lambda event: None,
)
```

A entrada é WAV PCM16 mono de 16 kHz, até 512 MiB e quatro horas. O processo lê PCM local com `wave` e entrega amostras NumPy float32 ao ASR, sem URLs ou decoder PyAV; isso também evita a incompatibilidade observada entre Faster Whisper 1.2.1 e `av.open(metadata_errors=...)` removido no PyAV 19. `source_duration_us` é a duração do vídeo canônico, e `source_origin_us` é a posição da amostra zero do WAV nesse vídeo; offsets negativos são aceitos. O exemplo acima é ilustrativo, sem transcrição ou timestamps de palavras inventados.

O resultado contém:

- `status`: `COMPLETED` ou `NO_SPEECH`, texto e idioma. A probabilidade de idioma fica nula quando ele é forçado ou quando não há fala no trecho canônico.
- `segments`: ordinal a partir de zero, `start_us`, `end_us`, texto original, `avg_logprob`, `no_speech_prob` e `words`.
- `words`: ordinal por segmento, texto retornado pelo ASR, tempos reais do alinhamento ASR, `probability` nullable e `timestamp_source='asr_word'`.
- `timeline`: `source_origin_us`, `source_duration_us`, `audio_duration_us`, unidade microseconds e base canonical_video.
- `model`: procedência, hashes, bibliotecas e configurações.
- `quality`: ausência de timestamps, ajustes de tolerância, clipping e descarte de intervalos fora do vídeo.

Os segundos retornados pelo ASR são convertidos para microssegundos com arredondamento half-even. Segmentos e palavras devem estar ordenados e não sobrepostos. Ajustes de ordenação e de limites do WAV aceitam no máximo 20 ms; erros maiores falham com `ASR_TIMESTAMPS_INVALID`, sem correção silenciosa. Intervalos são então deslocados pelo offset e intersectados com `0..source_duration_us`. Esse clipping canônico é registrado explicitamente. Texto de segmento é preservado, podendo conter parte do áudio clipado; `segment_text_may_include_clipped_audio` sinaliza esse caso.

Palavras com timestamps ausentes ou duração zero não recebem interpolação: são omitidas de `words`, permanecem no texto do segmento e entram em contadores de qualidade. Pontuações inválidas/não finitas ficam nulas. `avg_logprob`, `no_speech_prob` e probabilidades de palavras/idioma não representam confiança calibrada, precisão medida ou garantia de sincronização. Não há diarização ou alinhador externo nesta implementação.

## Limites e cancelamento

Inferência usa beam size 5, temperatura 0, VAD, silêncio mínimo 500 ms, speech pad 200 ms e `condition_on_previous_text=False`. O VAD e os limiares podem reduzir alucinações, mas não garantem reconhecimento correto. A saída fica limitada a 5.000 segmentos, 100.000 palavras, 2.000.000 caracteres e 16 MiB no protocolo completo.

O timeout inclui carregamento, verificação dos arquivos e materialização dos segmentos. Callbacks recebem somente `stage='transcription'` e `processed_us`, inclusive durante esperas, sem texto. `MediaAbort`, por exemplo por lease perdido, encerra somente o processo filho criado por essa chamada e é propagado ao orquestrador. Outros cancelamentos e erros usam mensagens fixas e códigos `ASR_*`; stderr de bibliotecas não é publicado ou persistido em logs.

## Validação

```powershell
python -m pytest tests/unit/test_transcription.py
$env:STUDIO_TEST_ASR_MODEL_DIR = "<diretorio-local-preparado>"
$env:STUDIO_TEST_ASR_AUDIO_PATH = "<fala-ficticia-local-WAV-PCM16-mono-16kHz>"
python -m pytest -m asr_real tests/integration/test_asr_real.py
```

Sem ambas as variáveis explícitas, a integração fica skipped e não baixa modelos. Os testes unitários usam objetos fictícios de contrato; os testes de timeout/cancelamento executam subprocessos Python reais. A integração carrega o modelo real, exige palavras com alinhamento ASR, testa offset/ordenação, compara checksum da fala e verifica `NO_SPEECH` com silêncio gerado no próprio teste. A fixture de demonstração foi sintetizada localmente com Windows SAPI e contém somente uma explicação fictícia sobre pipelines e testes.

Em 02/10/2026, foram executados 26 testes unitários e os dois testes reais de ASR no runtime Windows/Python 3.12: **28 aprovados**. Os testes reais usaram somente o tiny verificado e a fala fictícia local de 32,9 segundos. Esses resultados verificam execução e contrato; não medem precisão em uma coleção de vídeos reais. Ruff também foi executado e aprovado.
