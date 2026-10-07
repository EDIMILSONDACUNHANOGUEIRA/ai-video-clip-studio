# Fase 4 — revisão medida e miniaturas de frames reais

## Implementação e impacto

`workers/advanced/quality.py` fornece `ProfessionalQualityGate` e o adaptador de
orquestração `QualityAgent`. Eles inspecionam o export local já autorizado pelo
projeto. Nenhuma decisão editorial, intervalo, fonte, legenda ou asset é alterado.

O contrato público `ProfessionalQualityReport` contém checks, medidas,
recomendações e limitações. Não contém caminhos internos, texto transcrito,
captions integrais ou bytes de mídia. O consumidor pode apresentar o relatório
e registrar um JSON em storage pelo fluxo transacional normal de artefatos.

- `FAIL`: arquivo/checksum inválido, impossibilidade de decodificar dentro do
  orçamento, mudança de conteúdo durante a revisão ou divergência de
  duração/resolução/áudio/geometria em relação ao export solicitado. A raiz do
  pipeline decide impedir a publicação de uma revisão que falhou tecnicamente.
- `WARNING`: amostras escuras, áudio saturado, legendas possivelmente rápidas,
  intervalos de captions suspeitos ou checagem complementar indisponível. Não
  bloqueia um export tecnicamente válido e não provoca correção automática.
- `PASS`: as verificações disponíveis não detectaram divergência. Não é uma
  avaliação humana da edição ou uma garantia de ausência de erros entre amostras.

Quando habilitada, a revisão acrescenta decode e amostragem ao tempo do job.
O chamador fornece `FFmpegRunner` com o orçamento e CPU apropriados e `check`
para cancelamento/lease. `MediaAbort` é propagado; nunca vira aprovação.

## Métricas e critérios explícitos

| Check | Método | Critério e interpretação |
| --- | --- | --- |
| Decode | FFmpeg `-xerror`, todos os streams selecionados | Decode completo com orçamento; falha técnica é `FAIL` |
| Duração | ffprobe versus duração esperada | Tolerância absoluta de 70 ms, igual ao renderer existente |
| Resolução/geometria | Dimensões codificadas, SAR e rotação | Resolução solicitada; pixels quadrados e rotação residual zero quando uma resolução foi exigida |
| Presença de áudio | Metadados do stream versus bool esperado | Não exige áudio quando o chamador declarou fonte silenciosa |
| Frames quase pretos | Até 8 frames reais; grayscale 128×128 | Amostra quase preta quando pelo menos 98% dos pixels têm valor ≤8/255; gera aviso, pois o escuro pode ser intencional |
| Áudio saturado | Até 3 janelas de até 8 s, PCM s16 mono 8 kHz | Aviso quando fração de amostras com `abs(sample) >= 32760` excede 0,5%; pico amostral não é true peak e não mede LUFS |
| Intervalos de legenda | Cues versus timeline de saída | Conta intervals inválidos/fora da duração, sem reescrever texto |
| Leitura de legenda | Caracteres de texto normalizado por segundo | Aviso acima de 22 caracteres/s ou duração abaixo de 300 ms; heurística, dependente da fala/idioma/estilo |
| Posição declarada | Coordenadas da âncora | Aviso fora da margem de 10%; não mede a extensão dos glifos |

Impossibilidade de revisão visual/áudio complementar resulta em aviso explícito.
A ausência de erro não comprova sincronismo semântico de legenda, qualidade
estética, ausência contínua de frames pretos ou ausência de pico entre amostras.

## ThumbnailAgent

`workers/advanced/thumbnails.py` usa **o vídeo exportado real**. O chamador
fornece seu SHA256 autorizado e uma pasta de tentativa privada já existente.
O serviço confirma o hash antes e depois da extração. Não faz download, upload,
geração de imagem, reconhecimento de identidade ou substituição de conteúdo.

São extraídos até 8 JPEGs, priorizando até 8 timestamps relevantes na timeline
de saída e completando o orçamento com cobertura uniforme. Os tempos fornecidos
na timeline fonte devem ser convertidos pelo EDL antes de chamar o serviço.

O ranking de candidatos é uma heurística documentada:

```text
exposição = max(0, 1 - 2*abs(luma_média - 0.5))
contraste_normalizado = min(1, desvio_padrão_da_luma/0.25)
arestas_normalizadas = min(1, diferença_média_de_pixels_adjacentes/0.18)
score = (0.30*exposição + 0.35*contraste_normalizado + 0.35*arestas_normalizadas)
        * (1 - fração_de_pixels_quase_pretos)
```

`score` não mede atratividade, relevância de produto, expressão facial ou chance
de clique. Empates usam timestamp crescente. O relatório declara
`generated_content=false` e `aesthetic_quality_assessed=false`. Candidatos
escuros permanecem reais e geram aviso; não são substituídos por conteúdo inventado.

`ThumbnailBatch.report` é público. `ThumbnailBatch.artifacts` contém somente
o contrato privado `candidate_index`, `path: Path`, `sha256` necessário à
transação de storage. O chamador associa cada artefato ao candidato pelo índice
e pode registrar todos ou somente os índices selecionados (até 4).
`public_report()` nunca serializa paths privados. Arquivos existentes são
recusados antes da extração e nunca sobrescritos. Cancelamento preserva a fonte
e qualquer arquivo de tentativa já produzido; a rotina não exclui arquivos.

## Validação executada

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

