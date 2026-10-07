# Fase 2 — áudio e falantes locais

Data da implementação: 2026-10-04. O pedido atual autoriza as próximas fases; o antigo limite de implementar apenas a Fase 1 não se aplica a esta entrega. Esta documentação cobre os novos adapters de áudio. Integração do produto, interface, exportação e rollout têm gates próprios, registrados pela equipe principal.

## O que mudou e o que permanece canônico

`VoiceEnhancementAgent` oferece DeepFilterNet3 opcional sobre WAV **derivado** da voz da timeline, antes de música e efeitos. O original, a transcrição e as revisões anteriores permanecem referências; o resultado aprovado deve ser registrado como um novo artifact da revisão. A melhoria tem opt-in próprio e não substitui silenciosamente o filtro conservador existente. Volume manual, ausência de evidência de fala e silêncio produzem omissão explícita.

`SpeakerAnalysisService` oferece diarização pyannote local, gerando `speaker_00`, `speaker_01` etc. São agrupamentos anônimos por arquivo, sem identidade e sem garantia de correspondência entre arquivos. `map_speakers_to_words` retorna um overlay de índices, preservando palavras/timestamps originais; só associa uma palavra quando um único turno cobre pelo menos 80% dela. Fronteiras e sobreposições continuam desconhecidas.

**Falante ativo visual não está demonstrado**: uma caixa de rosto e uma região de fala não provam que pertencem à mesma pessoa. O contrato devolve `face_voice_association_available=false`; não move o crop para um rosto com essa hipótese. Avaliar associação audiovisual precisa de material e modelo próprios.

## Runtime DeepFilterNet

Foi adotado o [binário Rust oficial 0.5.6](https://github.com/Rikorose/DeepFilterNet/releases/tag/v0.5.6) com [DeepFilterNet3 ONNX](https://github.com/Rikorose/DeepFilterNet/tree/978576a/models). Isso elimina conflito entre o pacote Python legado DeepFilterNet e o suplemento existente Torch 2.8/NumPy 2/Python 3.12. O [README oficial](https://github.com/Rikorose/DeepFilterNet/blob/v0.5.6/README.md) descreve o runtime sem dependências Python; a [implementação do CLI](https://github.com/Rikorose/DeepFilterNet/blob/v0.5.6/libDF/src/bin/enhance_wav.rs) foi consultada para duração, stereo e compensação de atraso.

| Artifact público preparado | Bytes | SHA-256 |
| --- | ---: | --- |
| Linux x86_64 musl 0.5.6 | 36.417.296 | `70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da` |
| Windows x86_64 0.5.6 | 26.912.256 | `75e11fa16445f560cb6b021521ddb89e89270d13b83089705d98776f58fd7915` |
| DeepFilterNet3 ONNX, revisão `978576a` | 7.983.136 | `c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616` |

Binários, modelo e três arquivos de licença foram preparados em um diretório novo de `work`, com manifesto. Os digests dos binários foram medidos após download oficial HTTPS; a release não disponibilizou digest independente nesse metadata. Verificação local por digest detecta alteração após preparo, não comprova assinatura do mantenedor.

O [repositório informa licença dupla MIT/Apache-2.0](https://github.com/Rikorose/DeepFilterNet/blob/v0.5.6/LICENSE). Código e arquivo de pesos são rastreados separadamente no manifesto; esse checkpoint consta no diretório `models` do mesmo repositório, sem model card/licença adicional identificada para o archive. Não houve redistribuição/públicação e a licença do aplicativo não foi alterada.

Limites:

- Entrada gerada PCM16/48 kHz, mono ou stereo, até 120 segundos. Nenhum URL/path vem do Llama.
- Modelo/binário locais, digests conhecidos e mounts readonly; nenhuma task baixa modelos.
- Atenuação limitada a 12 dB, sem pós-filtro, preservando os dois canais. O filtro pode mudar percepção da voz; revisão auditiva permanece necessária.
- CLI remove 1.440 amostras de atraso nesse modelo. O adapter acrescenta esse flush e alinhamento de hop no final, usa `--compensate-delay` e recorta exatamente o número original de amostras. Não muda velocidade, timestamps, duração ou taxa.
- Processo próprio: até 60 segundos por default, máximo configurável 120; monitor de RSS de 768 MiB, output bounded, cancelamento/deadline propagados. Rede do container deve ser isolada. Variáveis de ambiente não atestam isolamento.
- Valida PCM/quantidade de frames/canais/checksums e rejects clipping/supressão global excessiva/amplificação excessiva. Isso é proteção técnica, não medida de qualidade perceptual.
- Resultado inválido retorna `(None, report)`; fonte original é utilizada. O processo filho próprio é encerrado, sem interferir em outros jobs. Arquivos de tentativa ficam preservados no diretório temporário do caller; nenhum cleanup de mídia/backups é feito por esses adapters.

## Contrato de integração

```python
agent = VoiceEnhancementAgent.from_settings(settings)
enhanced_path, report = agent.enhance(
    generated_voice_wav, new_revision_wav,
    work_directory=private_attempt_directory,
    speech_present=True,     # Evidência medida/canônica; não suposição de categoria.
    manual_audio=False,      # Caller preserva áudio/volume manual e locks.
    check=job_guard,         # Lease, cancelamento e orçamento global propagam.
)
```

O retorno `Path` fica no servidor; `VoiceEnhancementReport` contém hashes/metadados e razões fixas, sem caminho executável, PCM, token ou diagnóstico de biblioteca. O caller só usa `enhanced_path` quando `report.applied`, persiste como artifact novo e remixa música/SFX depois. Nunca aplicar DeepFilter ao vídeo completo que já inclui a trilha musical. Replay deve materializar o artifact da revisão ou usar fallback identificado, sem substituir origem.

Configurações esperadas: `deepfilter_enabled=False`, `audio_offline_verified=False`, `deepfilter_binary_path`, `deepfilter_binary_sha256`, `deepfilter_model_path`, `deepfilter_model_sha256`, `audio_analysis_timeout_seconds=60`. `requirements-audio.lock` fixa apenas psutil 7.2.2 para o monitor, alinhado ao suplemento visual.

## Pyannote preparado, pesos pendentes

A [model card Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) informa **CC-BY-4.0**, suporte local/offline, e exige aceitar condições que compartilham informações de contato. Não foram aceitos termos, preenchidos dados, usados tokens ou contornadas restrições. O proprietário escolheu concluir a integração e fornecer os pesos posteriormente. Portanto **inferência real de diarização não foi executada** nesta entrega.

O [código pyannote.audio é MIT](https://github.com/pyannote/pyannote-audio). PyPI 4.0.7 consultado exige Torch/torchaudio >=2.8 e torchcodec >=0.7; a família é compatível em metadata com o suplemento CPU, mas wheels/FFmpeg/pipeline ainda precisam de gate real depois do pack fornecido. Não instalar o ambiente inteiro no worker principal somente para esconder ausência de pesos.

Pack esperado: diretório local readonly de Community-1 com `config.yaml` original, subfolders segmentation/embedding/plda e todos os arquivos. `studio-audio-manifest.json` lista paths relativos, bytes e SHA de **todos** os arquivos, provider `pyannote-community-1`, versão 1 e licença `CC-BY-4.0`; o SHA do próprio manifesto é fixado na configuração. Symlinks/junctions, traversal, arquivos extras ou checksum incorreto são rejeitados.

Após receber os pesos e confirmar origem/licença, é possível produzir somente o manifesto local, sem download/credenciais:

```powershell
python -m workers.advanced.audio.prepare --directory "CAMINHO_ABSOLUTO_DO_PACK_FORNECIDO"
```

O utilitário cria metadata nova e rejeita manifesto existente. O digest não autentica procedência nem concede licença. Um pack produzido deve passar inferência offline real e benchmark antes de habilitar diarização.

`SpeakerAnalysisService.from_settings` espera `diarization_enabled=False`, `audio_offline_verified=False`, `pyannote_model_directory`, `pyannote_model_manifest_sha256`, `audio_analysis_timeout_seconds`. `analyze(generated_48k_wav, source_start_us=canonical_offset, work_directory=private_dir, check=job_guard)` retorna `SpeakerAnalysis`. Sem pack retorna `PYANNOTE_LOCAL_WEIGHTS_REQUIRED`, sem inventar turnos ou nomes.

O child verifica manifesto novamente, bloqueia sockets antes dos imports, exige classe `pyannote.audio.pipelines.SpeakerDiarization`, rejeita preprocessors/device/credenciais/custom models, aceita só `$model/subfolder` local e usa CPU/batch 1. São até 120 s de áudio, 16 labels e 1.000 turnos; RSS até 2 GiB e deadline global prevalecem. [Telemetria pyannote](https://github.com/pyannote/pyannote-audio/blob/4.0.7/src/pyannote/audio/telemetry/metrics.py) é desativada sem gravar configuração, e rede de infraestrutura continua obrigatória.

## WhisperX: ASR atual preservado

[WhisperX atual](https://github.com/m-bain/whisperX/blob/main/pyproject.toml) usa código BSD-2-Clause, Torch/torchaudio ~2.8, pyannote >=4, NumPy >=2.1 e torchcodec. Seu VAD/default envolve modelos que exigem preparação/acesso; alinhadores têm licenças e idiomas separados. Nenhuma transcrição ou timestamp foi substituído e nenhum ganho de WhisperX foi declarado sem executar comparação.

`asr_benchmark.reference_errors` fornece WER/CER com referência independente, NFC/casefold e pontuação removida, preservando acentos. Testes exercitam deleção/inserção e referência vazia. A comparação real WhisperX versus faster-whisper ainda exige ambiente/weights públicos locais comprovados, WER/CER/alinhamento pt-BR, tempo/RSS e revisão. O ASR faster-whisper atual continua operando. Estes testes de métricas não são benchmark de modelos.

## Testes e medição real

Os testes de contrato usam saídas **explicitamente simuladas** para testar diarização/overlay/model pack e pipeline. Não representam accuracy/DER nem inferência pyannote real. Testes de processo e DeepFilterNet usam execução efetiva.

Benchmark em fala **sintética pt-BR**, referência conhecida, ruído Gaussian seeded e stereo com ganhos distintos: 32,9041875 s, 1.579.401 frames a 48 kHz. Fonte e número exato de frames/canais preservados.

| Execução real | Tempo total do child/monitor | RTF total | RSS máximo amostrado |
| --- | ---: | ---: | ---: |
| Windows x86_64, Rust 0.5.6 | 5,250 s | 0,1596 | 75.251.712 bytes |
| Linux x86_64, 1 CPU/1 GiB, network=none/rootfs+models readonly | 8,258659 s | 0,2510 | 75.063.296 bytes |

SNR de MSE global versus referência sintética, sem deslocar/reescalar saída: **10,63977 → 18,80404 dB** em ambos runtimes. O resultado mede esse material e ruído; não equivale a MOS, inteligibilidade geral, benefício em qualquer gravação ou revisão auditiva. Nenhuma mídia pessoal foi utilizada. Windows/Linux produzem hashes PCM distintos apesar de RMS/SNR próximos; não presumir igualdade binária entre plataformas.

Evidências preservadas: `registro-local` e `registro-local`. O primeiro gate passou com 23 testes, incluindo inferência real procedural. Depois das validações de config/model class/ASR reference, o **gate final passou com 31 testes/1 warning no Windows (1,39 s) e os mesmos 31/1 warning no Linux (2,53 s)**, incluindo runtime DeepFilterNet real nas duas plataformas. Ruff passou. As contagens se sobrepõem; não somar. Warning de Starlette/httpx permanece; no gate final o cache do pytest foi desativado porque o checkout/mount é readonly. Essas execuções de adapter não substituem E2E do produto e rollout.

Pendências materiais: pesos e execução real Community-1, validação audiovisual de falante ativo, benchmark real WhisperX, qualidade auditiva com conjuntos mais diversos e aceitação integrada da exportação. O aplicativo não promete identificar pessoas, restaurar áudio perdido ou remover qualquer ruído sem artefatos.
