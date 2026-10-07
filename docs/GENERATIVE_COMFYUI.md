# ComfyUI e vídeo generativo (Fase 4)

Data: 07/10/2026. Serviço opcional (perfil `comfy`): o **ComfyUI v0.39.0** isolado e um worker
`generative` que transforma um quadro do clipe em B-roll gerado por IA. Sem os pesos dos modelos
instalados, tudo fica indisponível com o motivo explicado, e o editor continua com o B-roll tradicional
(busca no Pexels ou recursos locais).

## O que existe

| Provedor | Papel | Licença dos pesos | Uso comercial | Estado no Studio |
| --- | --- | --- | --- | --- |
| Wan 2.2 TI2V 5B | imagem → vídeo | Apache-2.0 | permitido | fluxo aprovado, nós nativos |
| Wan 2.1 VACE 1.3B | referência → vídeo | Apache-2.0 | permitido | fluxo aprovado, nós nativos |
| LTX-Video 2B | imagem → vídeo | licença própria da Lightricks | condicional (porte da empresa) | fluxo aprovado, nós nativos |
| FramePack | imagem → vídeo | Tencent Hunyuan Community License | restrito (não vale na UE, no Reino Unido e na Coreia do Sul) | só catálogo: exige nós extras não instalados |
| Wan-Move | controle de movimento | a confirmar no repositório | condicional | só catálogo: exige nós extras não instalados |

As notas de licença são um ponto de partida para quem administra a instalação, não parecer jurídico.
Cada provedor fica desligado até entrar em `STUDIO_GENERATIVE_PROVIDERS`, e cada geração pede que a
pessoa confirme que leu a licença.

## Segurança

- **Workflows aprovados no servidor:** os grafos do ComfyUI são montados em código
  (`workers/generative/workflows.py`). O usuário envia só provedor, descrição em texto simples (até
  300 caracteres, sem marcação), duração (2–4 s) e o instante do clipe. Modelos, nós, resolução, passos
  e sampler são fixos.
- **Contrato com a versão real:** antes de liberar um provedor, o worker confere no `/object_info` do
  ComfyUI que todos os nós e entradas usados existem e que todas as entradas obrigatórias foram
  preenchidas; se não, o motivo é `COMFY_WORKFLOW_INCOMPATIBLE`.
- **ComfyUI isolado:** `--offline`, `--disable-api-nodes`, `--disable-partner-nodes`,
  `--disable-all-custom-nodes`, `--disable-metadata`, sem ComfyUI-Manager, rede interna sem internet,
  sem portas publicadas, modelos somente-leitura, estado gravável só em `/tmp`. Código-fonte baixado do
  GitHub e conferido por SHA-256; dependências com hash.
- **Cliente:** URL fixa da configuração, sem redirecionamentos nem proxy, respostas e vídeo com limite
  de tamanho, nomes de arquivo validados.
- O resultado passa pela normalização normal de recursos (1080×1920, 4 s, metadados removidos,
  decodificação completa) e vira um `EXTERNAL_ASSET` com proveniência (`generated`, provedor, licença,
  descrição, seed, modelos). Só entra no vídeo se a pessoa posicionar.
- O job roda no papel `generative`, nunca no worker de download (o único com internet).

## Modelos (Fase 5)

Os arquivos esperados estão no catálogo (`workers/generative/catalog.py`) e ficam em
`<pasta de modelos>/comfy/<pasta>` (montado em `/models/comfy`). Tamanhos conferidos no Hugging Face:
Wan 2.2 TI2V 5B ≈ 10,0 GB + VAE 1,4 GB; VACE 1.3B ≈ 4,3 GB + VAE 0,25 GB; codificador de texto UMT5 fp8
≈ 6,7 GB. Nada é baixado automaticamente: a instalação é feita pelo painel Modelos, com confirmação,
fontes fixadas e SHA-256 conferido ([MODELS.md](MODELS.md)).

## Testado

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

