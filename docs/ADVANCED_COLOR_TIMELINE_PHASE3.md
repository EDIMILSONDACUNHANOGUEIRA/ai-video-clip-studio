# Fase 3 — OpenColorIO e OpenTimelineIO

Implementação local CPU concluída em 2026-10-04. A instalação nos serviços e o
fluxo de renderização/interface são integrados pelo coordenador desta entrega.
Este documento registra somente os testes já executados dos módulos e APIs.

## Cor

`backend.schemas.color.ColorProfile` define um espaço explicitamente declarado:
SDR, primárias Rec.709, RGB em faixa completa, transferência de display BT.1886
gamma 2.4. Não infere que qualquer arquivo de entrada já use essa transferência.
Não transforma automaticamente material HDR/PQ/HLG, câmera log ou ACES.

O processador real OpenColorIO 2.6.0 transforma uma cópia dos pixels. O preset
`neutral`, exposição zero e saturação 1 preserva os valores. Nos demais casos,
converte para luz linear por gamma 2.4, aplica exposição/saturação/ganhos fixos,
limita SDR e retorna à transferência de display. Controles: exposição entre -1 e
1 stop; saturação entre 0,5 e 1,5; presets `neutral`, `warm`, `cool`, `cinematic`.

`bake_color_cube(profile)` gera uma LUT 33³ em memória, com SHA-256 calculável.
O renderizador pode gravar esses bytes em um arquivo novo de seu workspace e
aplicar `lut3d=file=<arquivo-controlado>:interp=trilinear` antes das legendas.
Nenhum pedido aceita caminho, comando, URL de LUT, configuração OCIO ou programa.
O LUT de preview e exportação deriva do mesmo processador, com cache limitado a
16 perfis. Não há download durante o processamento.

A comparação real com FFmpeg usou 16 pixels RGB float32 sintéticos (faixa
0,1–0,85), LUT33, exposição 0,15, saturação 0,95 e preset warm. O erro máximo
observado em Windows com interpolação trilinear foi 0,000403; o teste exige
menos de 0,0015 e também passou em Linux. A LUT interpolada é uma aproximação,
não um processamento OCIO exato por pixel. O teste preservou o SHA da fonte.
O modo tetrahedral do FFmpeg 9 Windows utilizado apresentou divergência e não
foi selecionado. A medição não estabelece precisão para todas as combinações
de entrada nem comprova qualidade estética de uma edição.

APIs autenticadas:

- `GET /v1/editor/color/runtime`: disponibilidade real e versão do binding.
- `POST /v1/editor/color/preview`: `{profile, pixels}`; até 64 pixels RGB [0,1].
- `POST /v1/editor/color/cube`: `{profile}`; download da LUT gerada internamente.

Sem binding, preview/cube devolvem erro 503 explícito. O coordenador mantém o
renderizador anterior quando a opção não está selecionada.

## Timeline

`canonical_from_edl` consome a EDL efetivamente produzida pelo renderizador:
até 64 intervalos, em microsegundos inteiros, saída contínua, fonte ordenada,
sem speed changes. Não recalcula pausas nem altera os intervalos.

`export_otio` usa o binding real OpenTimelineIO 0.18.1 e sua serialização nativa.
Cada trecho vira um Clip em V1, com `RationalTime` na taxa racional especificada.
Tempos exatos permanecem também nos metadados `clip_studio`. A taxa 30000/1001
não é arredondada para 30; frames fracionários mantêm limites em microsegundos.
Para o renderizador atual (saída fixa 30 fps), a API declara 30/1, salvo metadado
`output_fps_rational` válido explícito no artefato.

Referências de mídia são relativas e lógicas: `studio-media/<video-uuid>`.
Não contêm caminhos de armazenamento, tokens ou links externos. Ao abrir em
outro editor, é necessário relinkar manualmente a mídia própria. O `.otio` não
embute os vídeos. A revisão, crop, configurações de legendas e mixagem de áudio
permanecem como metadados do aplicativo; isso não promete reprodução visual
idêntica dos efeitos em qualquer editor externo. A importação não executa esses
metadados. Payloads internos `__ai_edit`, prompts e caminhos são omitidos.

APIs autenticadas e limitadas ao dono do projeto:

- `GET /v1/clips/{clip_id}/timeline.otio?revision=N`: exporta a EDL do render
  concluído da revisão. Se não há render, exporta somente o intervalo linear e
  registra `NO_RENDER_EDL_LINEAR_INTERVAL_EXPORTED`; não inventa remoções.
- `POST /v1/clips/{clip_id}/timeline/validate`: `{otio_json}` valida a proposta
  de intercâmbio e retorna `mutation: false`. Não grava revisão nem dispara job.
- `GET /v1/editor/timeline/runtime`: disponibilidade, versão e política.

A validação aceita somente o perfil nativo gerado pelo app: um track V1, até 64
Clips da mesma fonte, ranges positivos sem reordenação, microsegundos coerentes
com os `RationalTime`. Rejeita URI/caminho externo inclusive em referência de
mídia inativa, dono diferente, efeitos/adapters desconhecidos, comandos extras,
duplicação de chaves JSON, NaN/infinito e divergências de tempo. O documento é
limitado a 2 MB, profundidade 16 e 20 mil nós. A desserialização usa somente core:
nenhum adapter, hook, plugin ou media linker é executado para importar.

## Dependências e licenças

`requirements-editor.in` e `requirements-editor.lock` isolam os dois bindings
opcionais; não atualizam NumPy, ASR, OpenCLIP ou MediaPipe. SHA-256 dos wheels
oficiais CPython 3.12 Linux x86_64/Windows amd64 foram verificados antes do teste.
OpenColorIO usa BSD-3-Clause e OpenTimelineIO Apache-2.0. Nenhum peso de modelo,
configuração ACES/LUT de terceiro ou adapter adicional foi baixado nesta fase.
LUTs externas, configurações e adapters futuros exigem licenças/validação próprias.

## Validação executada

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

## Fontes oficiais

- [OpenColorIO — transforms Python](https://opencolorio.readthedocs.io/en/latest/api/transforms.html)
- [OpenColorIO — CPU processor](https://opencolorio.readthedocs.io/en/v2.6.0/api/processors.html)
- [OpenColorIO 2.6.0 — publicação/wheels oficiais](https://pypi.org/project/opencolorio/2.6.0/)
- [OpenColorIO — licença](https://github.com/AcademySoftwareFoundation/OpenColorIO/blob/main/LICENSE)
- [OpenTimelineIO — documentação](https://opentimelineio.readthedocs.io/en/latest/)
- [OpenTimelineIO — especificação nativa](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/main/docs/tutorials/otio-serialized-schema.md)
- [OpenTimelineIO 0.18.1 — publicação/wheels oficiais](https://pypi.org/project/opentimelineio/0.18.1/)
- [OpenTimelineIO — licença](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/main/LICENSE.txt)
