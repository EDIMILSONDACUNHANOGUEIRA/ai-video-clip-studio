# worker-gpu (Fase 4)

Data: 07/10/2026. Serviço opcional (perfil `gpu`) que executa na placa NVIDIA as três operações
profissionais que hoje rodam na CPU: segmentação **SAM2**, restauração **Real-ESRGAN** e embeddings
**OpenCLIP**. A interpolação RIFE continua na CPU (usa binário Vulkan, não CUDA).

## Como funciona

1. O provedor de cada operação (no worker `cpu`) pergunta ao `EditingEngineRouter` se a GPU está
   habilitada (`STUDIO_GPU_OFFLOAD_ENABLED=true`), online (heartbeat do `worker_gpu`) e pronta para
   aquela operação, com o **mesmo modelo** (SHA-256 igual).
2. Se sim, envia um pedido tipado pela fila `gpu` (só a amostra e o hash do modelo esperado; nunca
   caminhos ou comandos) e espera o resultado numa lista curta do Redis.
3. O `worker_gpu` monta a entrada do mesmo processo filho verificado da CPU a partir dos **seus**
   modelos montados, com `device="cuda"`, e devolve exatamente a saída que a CPU produziria.
4. O provedor valida o resultado com o mesmo código da CPU (hashes, dimensões, contagens). Qualquer
   falha — GPU desligada, timeout, modelo diferente, resultado inválido — faz a operação rodar na CPU
   como antes, e o relatório registra `engine` e `fallback_reason`.

| Situação | Onde roda |
| --- | --- |
| `STUDIO_GPU_OFFLOAD_ENABLED=false` (padrão) | CPU, exatamente como antes |
| Habilitado, `worker_gpu` online e pronto | GPU |
| Habilitado, mas offline / sem CUDA / modelo diferente / erro / resultado inválido | CPU |

## Segurança

- O `worker_gpu` não recebe senha do banco, token da API nem acesso ao storage; usa só o Redis.
- Só três módulos filhos podem rodar, escolhidos pelo nome da operação; os caminhos de modelo vêm
  das montagens somente-leitura do próprio contêiner.
- Rede interna, sistema de arquivos só-leitura, `cap_drop: ALL`, usuário 10001.

## Imagem e dependências

- `requirements-cuda.lock`: PyTorch 2.8.0 e torchvision 0.23.0 para CUDA 12.8 (com hash). É a
  primeira camada, idêntica à da imagem do ComfyUI, então o Docker guarda PyTorch/CUDA uma vez só.
- `requirements-gpu.lock` (72 pacotes): OpenCLIP, timm, dependências do SAM2, OpenCV headless, Celery.
- Teste estático: tudo o que o papel `gpu` e os processos filhos importam está nesses locks.

## Testado

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

## Ligar

```env
STUDIO_GPU_OFFLOAD_ENABLED=true
```

e iniciar com o perfil `gpu` (o inicializador faz isso quando a variável está ligada). A GPU do
notebook (6 GB) atende SAM2 tiny, Real-ESRGAN x4 e OpenCLIP ViT-B/32 com folga.
