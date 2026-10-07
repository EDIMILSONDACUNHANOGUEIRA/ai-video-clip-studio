# Modelos, cache e gerenciador de modelos (Fase 5)

Data: 07/10/2026. Os pesos dos modelos nunca entram nas imagens Docker: ficam numa pasta de modelos
no disco (montada como `/models`) e os caches descartáveis ficam em volumes próprios (`/cache`). O
painel **Modelos** (botão no topo da tela) mostra o que está instalado e permite instalar, verificar,
desinstalar e limpar cache, sempre com confirmação.

## Pasta de modelos (`/models`)

Uma pasta só, definida por `STUDIO_MODELS_HOST_PATH` (padrão `./models-cache`):

```
models-cache/
  whisper/tiny/   transcrição (a pasta antiga tiny/ continua aceita)
  ollama/         modelos do Ollama (gerenciados pelo próprio Ollama)
  visual/         OpenCLIP + MediaPipe (rosto e pose)
  sam2/           SAM 2.1 tiny (pesos + código-fonte verificado)
  realesrgan/     Real-ESRGAN x4plus
  rife/           RIFE v4.6 (ncnn)
  deepfilter/     DeepFilterNet 3
  comfy/          pesos do ComfyUI (diffusion_models, text_encoders, vae, checkpoints)
  .staging/       downloads em andamento do gerenciador (mesmo disco, para a troca ser atômica)
```

- Só o serviço `model_manager` grava nessa pasta. Os workers e o ComfyUI a veem **somente leitura**,
  cada um apenas nas subpastas de que precisa.
- Em nuvem, a mesma pasta vira um volume por pool de workers montado em `/models`, com os caminhos
  apontando para as mesmas subpastas.

## Caches (`/cache`)

Um volume por serviço, para um serviço não conseguir escrever no cache de outro:

| Volume | Serviço | Conteúdo |
| --- | --- | --- |
| `studio_cache_gpu` | `worker_gpu` | kernels CUDA e Triton, cache do Hugging Face (offline) |
| `studio_cache_comfy` | `comfy` | o mesmo para o ComfyUI |
| `studio_cache_models` | `model_manager` | registros de verificação por SHA-256 |

O cache semântico, as prévias e os recursos baixados continuam no armazenamento de mídia (no bucket,
em nuvem) e são limpos pelo painel **Espaço**. A transcrição não usa cache. O gerenciador limpa as
áreas acima e os downloads interrompidos, apagando só arquivos comuns com mais de 10 minutos.

## Catálogo

`workers/model_manager/catalog.py` é a única lista do que pode ser instalado. Cada arquivo tem
tamanho, SHA-256 e fonte oficial fixados; as identidades são as mesmas que os runtimes já conferem
(um teste garante isso).

| Modelo | Tamanho | Licença | Uso comercial | Onde roda | VRAM (estimativa) |
| --- | --- | --- | --- | --- | --- |
| Whisper tiny | 78 MB | MIT | permitido | CPU | — |
| OpenCLIP ViT-B/32 | 605 MB | MIT | permitido | CPU ou GPU | 1 GB |
| MediaPipe rosto e pose | 6 MB | Apache-2.0 | permitido | CPU | — |
| SAM 2.1 tiny | 157 MB | Apache-2.0 | permitido | CPU ou GPU | 1 GB |
| Real-ESRGAN x4plus | 67 MB | BSD-3-Clause | permitido | CPU ou GPU | 1,5 GB |
| RIFE v4.6 | 21 MB | MIT | permitido | CPU | — |
| DeepFilterNet 3 | 44 MB | MIT/Apache-2.0 | permitido | CPU | — |
| Wan 2.2 TI2V 5B | 18,1 GB | Apache-2.0 | permitido | ComfyUI | 8 GB |
| Wan 2.1 VACE 1.3B | 11,3 GB | Apache-2.0 | permitido | ComfyUI | 8 GB |
| LTX-Video 2B | 16,1 GB | licença própria | condicional | ComfyUI | ver catálogo |
| FramePack, Wan-Move | — | ver catálogo | restrito/condicional | ComfyUI | só catálogo (exigem nós extras) |
| pyannote | — | termos no Hugging Face | condicional | — | o Studio não aceita termos por você |
| LLM do Ollama | conforme o modelo | conforme o modelo | — | Ollama | gerenciado pelo Ollama |

O Wan 2.2 e o VACE dividem o codificador de texto UMT5 (6,7 GB): ele é baixado uma vez e só sai do
disco quando nenhum dos dois o usa mais.

## Como cada ação funciona

- **Instalar**: o painel mostra o tamanho, a licença e o espaço livre; a pessoa marca que leu a
  licença e confirma. O `model_manager` baixa só das fontes do catálogo, por HTTPS, sem proxy do
  ambiente, e cada redirecionamento precisa ficar em `huggingface.co`, `hf.co`, `github.com`,
  `githubusercontent.com` ou `storage.googleapis.com`. Cada arquivo vai para `.staging/`, é conferido
  (tamanho e SHA-256) e só então entra no lugar final, sem nunca substituir um arquivo existente. Se
  já houver um arquivo do modelo, ele é conferido antes; se for diferente, nada é alterado. Do pacote
  do RIFE (431 MB) são lidos só os quatro arquivos necessários, por faixas de bytes (cerca de 20 MB).
- **Verificar**: calcula o SHA-256 do que está no disco e grava o resultado para o painel.
- **Desinstalar**: gera uma prévia (arquivos, tamanho, espaço liberado e o que fica por ser usado por
  outro modelo) e exige digitar o identificador do modelo. O worker só remove se os arquivos ainda forem
  exatamente os da prévia. Nunca remove pastas inteiras nem atalhos. Fica bloqueado para o modelo da
  transcrição e para modelos usados por um recurso ligado (ou quando não dá para confirmar o uso).
- **Limpar cache**: a pessoa escolhe as áreas e confirma.
- **Último uso**: cada modelo marca quando rodou (no máximo uma escrita por minuto, sem nunca atrasar
  ou derrubar uma edição).
- Uma tarefa por vez; cancelar interrompe o download e apaga só os arquivos temporários dela.

## Unificar as pastas atuais

As instalações antigas usam pastas separadas em `registro-local`. Para trazê-las para a pasta de modelos sem
copiar nem apagar nada:

```powershell
python scripts/migrate_models_layout.py           # prévia: confere o SHA-256 de cada arquivo
python scripts/migrate_models_layout.py --apply   # cria ligações físicas e atualiza config/
```

As ligações físicas ocupam o mesmo espaço em disco (não duplicam). A configuração anterior fica em
`config/*.before-models-layout`; voltar é restaurar esses dois arquivos.

## Segurança

- O `model_manager` não tem senha do banco, token da API nem acesso à mídia; usa só o Redis.
- A API nunca toca nos arquivos de modelo; ela lê o inventário publicado pelo worker.
- Identificadores, áreas de cache e confirmações passam por schemas; caminhos vêm só do catálogo.

## Testado

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

