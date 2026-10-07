# Fase 5 — associação amostrada ByteTrack e máscara SAM2 local

## Implementação e impacto

`SampledTrackingService` associa as detecções geométricas já existentes no contrato
`LandmarkBatch`: até oito frames ordenados e oito regiões por frame. Usa o
algoritmo ByteTrack de associação em duas etapas, com Kalman e SciPy. Não inclui
outro detector, identidade, reconhecimento facial ou embeddings biométricos.

As caixas publicadas são as observações da amostra. Predições Kalman só orientam
a associação. Amostras sem detecções não recebem caixas extrapoladas. Um intervalo
maior que um segundo ou troca do tipo de região face/body reinicia a associação.
IDs são anônimos e remapeados por relatório. Ausência de confidence permanece
`score=null`; o valor fixo 0,6 serve apenas para o algoritmo e gera aviso explícito.
O relatório declara `continuous_tracking=false`.

`SubjectSegmentationService.segment(jpeg, region, time_us=..., check=...)` executa
SAM2.1 Hiera tiny real em CPU para **um único frame JPEG e uma ROI explicitamente
fornecida**. Retorna relatório, máscara PNG e overlay PNG como derivados separados.
Não modifica o frame recebido, arquivo fonte, export principal ou EDL. Não
propaga máscaras para o restante do vídeo e não substitui o sujeito automaticamente.

O relatório contém horário, ROI normalizada, dimensões, proporção de pixels na
máscara e SHA256 da amostra, peso, máscara e overlay. `predicted_iou` é uma previsão
do modelo, não uma medida de acurácia contra anotação humana. Uma saída disponível
exige todas essas evidências; falha retorna indisponibilidade sem PNGs.

## Orçamento e controles

- JPEG de no máximo 180.000 bytes, até 1280×1280, com ROI dentro da imagem.
- CPU com duas threads por padrão; CUDA desabilitada para esse adapter.
- Inferência em subprocess separado, timeout padrão de 30 segundos e RSS amostrado
  do processo filho limitado a 2048 MiB. Limites configuráveis: 1–4 threads,
  até 60 segundos e 512–3072 MiB. A medição de RSS não é o consumo integral do host.
- Protocolo JSON com saída de até 4 MiB. PNGs/hashes/dimensões e proveniência são
  conferidos pelo processo pai antes da entrega.
- Cancelamento/lease pelo callback `check`: exceções propagam e o filho é encerrado
  e coletado. Timeout, memória, saída excessiva ou erro não aprovam derivados.
- Nenhum download na inferência. O worker bloqueia connect/connect_ex/sendto,
  resolução DNS e create_connection; também define flags offline. O gate real
  adicional foi executado em contêiner com `--network none`.

Os arquivos Python/YAML da fonte SAM2 são verificados integralmente antes da
importação, usando o manifesto com checksum confiável e revisão fixada. Arquivos
extras, links, mudanças de código, checksum divergente e bundle incompleto são
recusados. O checkpoint é verificado antes de carregar e usa `weights_only=True`
na implementação upstream. Produção deve manter os mounts de código/modelos RO.

## Configuração e dependências

ByteTrack usa `advanced_tracking_enabled` e `advanced_offline_verified`.
SAM2 usa `sam2_enabled`, `sam2_model_path`, `sam2_model_sha256`, `sam2_source_root`,
`sam2_source_manifest_sha256`, `sam2_offline_guard`, `sam2_timeout_seconds`,
`sam2_threads` e `sam2_max_memory_mb`.

Exemplo de mount do bundle completo local em `/models/sam2:ro`:

```text
sam2_model_path=/models/sam2/sam2.1_hiera_tiny.pt
sam2_model_sha256=7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69
sam2_source_root=/models/sam2/source
sam2_source_manifest_sha256=2351eca049dd08bd4c4d93c553192d1411d814ee8877227795dcad85f3f66994
```

`requirements-segmentation.lock` é um suplemento de `requirements-vision.lock`:
Hydra 1.3.2, OmegaConf 2.3.0, antlr4 runtime 4.9.3, iopath 0.1.10, portalocker 3.2.0
e SciPy 1.18.1. Torch/torchvision CPU, NumPy, Pillow, psutil, PyYAML, packaging e
tqdm vêm do ambiente visual existente. `requirements-tracking.lock` fixa SciPy
para o adapter sem carregar SAM2. Os hashes dos sete arquivos Linux/Windows
existentes foram conferidos contra `dependency-manifest.json`, sem novo download.

Fonte SAM2 fixada em `facebookresearch/sam2` commit
`2b90b9f5ceec907a1c18123530e92e794ad901a4`; fonte/licenças estão no bundle local
`registro-local`. O peso de 156.008.466 bytes veio
do repositório oficial `facebook/sam2.1-hiera-tiny`, revisão
`de431c4043854a71d8101e17995dfe596bf101a5`. Código upstream SAM2 inclui LICENSE
Apache-2.0 e LICENSE_cctorch. ByteTrack adaptado mantém MIT e NOTICE no pacote.

## Validação efetivamente executada em 5 de outubro de 2026

O gate executou **30 testes, todos aprovados, sem skips, em 35,56 segundos** na
imagem local `studio-vision-test-phase1:20261004-a7f2` com suplementos instalados
offline de artefatos já existentes. Contêiner limitado a duas CPUs e 3 GiB, rede
`none`, filesystem base somente leitura, projeto/pesos/fixture RO e resultados
em pasta nova. O serviço principal não foi reiniciado por este gate.

Os testes incluem matemática ByteTrack real (associação de confiança alta e baixa,
observação sem confiança, amostra vazia, gaps e atribuição parcial SciPy), contratos
e checksum da fonte. Limites de memória/saída e cancelamento foram testados com
subprocess simulado, explicitamente identificado como tal. A integração executou
SAM2.1 tiny real em CPU e um timeout de subprocess real.

| Medição de SAM2 real | Resultado |
| --- | --- |
| Amostra pública | 512×512; SHA256 da fixture `88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5` |
| ROI explícita | x=0,30; y=0,04; width=0,35; height=0,42 |
| Subprocess | 14,233230 s |
| Chamada completa, incluindo verificações | 16,568419 s |
| Pico de RSS amostrado do filho | 985.739.264 bytes, aproximadamente 940 MiB |
| Fração de pixels na máscara | 0,0692863 |
| Predicted IoU do modelo | 0,8580445; sem ground truth para acurácia |
| Fonte/peso/manifesto antes e depois | Checksums preservados |

Os PNGs foram decodificados nos testes: máscara binária com dimensões corretas,
overlay diferente dentro da máscara e idêntico ao JPEG fora dela. A inspeção visual
do overlay confirmou a região de cabeça solicitada, sem certificar contorno perfeito.

Evidência local: `registro-local`, com
`tests.log`, `junit.xml`, `installation.log`, `sam2-cpu-evidence.json`,
`sam2-mask.png` e `sam2-overlay.png`. Máscara SHA256:
`095b835e34ff95a24b6b9d80149c5a99f8e9a4a057f4c614f656407b517db18a`;
overlay SHA256: `1f6bc0264dd4256a431148611a1c3bfd8226e15e0816afa46ae5a736bd78e522`.

Ruff passou para adapters, schema e testes novos. A primeira tentativa de coleta
na `.venv` Windows não chegou aos testes por ACL em dependência anyio; isso não
é contado como validação. O gate Linux acima é o resultado executado. O único
aviso da suíte foi de depreciação Starlette/httpx, sem falha dos testes.

## Limites demonstrados

Este gate comprova adapter real, protocolo, preservação da fixture e limites de
execução. Não comprova acurácia geral, identidade, rastreamento contínuo, movimento
entre frames ou propagação SAM2 pelo vídeo. Nenhum benchmark GPU/Vulkan foi
executado nesta fase. A utilização no pipeline/API e apresentação dos derivados
dependem da integração do chamador e seus artefatos transacionais.
