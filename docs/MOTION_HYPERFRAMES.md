# HyperFrames no worker-motion (Fase 3)

Data: 07/10/2026. O HyperFrames deixou de ser só um benchmark isolado
(EDITOR_ENGINE_BENCHMARK.md (registro operacional local)) e passou a renderizar, num serviço
próprio e opcional, a versão **animada** do lower third do Brand Kit. O FFmpeg continua sendo o
renderer do vídeo e o fallback de tudo: se o HyperFrames não estiver disponível, falhar ou demorar,
o render usa o lower third estático de antes, sem erro para o usuário.

## Quando é usado

| Situação | Engine do lower third |
| --- | --- |
| Brand Kit sem lower third, ou lower third “Estático (FFmpeg)” (padrão) | FFmpeg/ASS, exatamente como antes |
| “Animado (HyperFrames)”, `STUDIO_MOTION_ENABLED=true` e worker com heartbeat | HyperFrames |
| Mesmo lower third já renderizado antes | HyperFrames, reutilizando o overlay guardado (mesmo com o worker desligado) |
| Animado, mas worker desligado/sem heartbeat, timeout, erro ou overlay inválido | FFmpeg/ASS, com o motivo no relatório do render |

O relatório do render (`brand.lower_third_engine`) registra `requested`, `engine`, `cached` e, no
fallback, `fallback_reason` (`MOTION_DISABLED`, `MOTION_OFFLINE`, `MOTION_TIMEOUT`,
`MOTION_RENDER_FAILED`, `MOTION_OVERLAY_INVALID`…). A escolha fica no `EditingEngineRouter`
(`workers/engines/router.py`), que só decide a engine; cortes, legendas e efeitos continuam nos
providers existentes.

## Fluxo

1. O render (worker `cpu`) monta um `MotionRequest` tipado: template `lower-third-v1`, título,
   subtítulo, cores `#RRGGBB` e duração (2–6 s). Nada de HTML, caminho, chave ou comando.
2. A chave do overlay é o SHA-256 do pedido (`motion/lower-third-v1/<sha>.mov`). Se já existir no
   storage, é usada direto.
3. Senão, publica `studio.motion.render` (fila `motion`, expira junto com a espera) e espera o
   resultado numa lista do Redis por até `STUDIO_MOTION_WAIT_SECONDS` (limitado a metade do tempo
   de render restante).
4. O `worker_motion` valida o pedido de novo, preenche o template fixo, roda a CLI fixada do
   HyperFrames (sequência PNG RGBA), empacota em MOV (codec PNG, com alfa), confere formato, número
   de quadros, primeiro quadro vazio e área visível limitada, e grava no storage com a chave que ele
   mesmo calcula.
5. O FFmpeg sobrepõe o overlay acima da marca d’água e abaixo das legendas, a partir de t=0; depois
   do último quadro o vídeo segue sem alteração. O lower third ASS não é desenhado nesse caso.

## Segurança

- Templates fixos dentro da imagem; texto e cores entram como variáveis tipadas do HyperFrames
  (`--variables-file --strict-variables`) e são escritos com `textContent`. As durações são números
  validados substituídos no template.
- Linha de comando fixa, sem shell; ambiente mínimo (nenhuma variável `STUDIO_*`), telemetria,
  checagem de atualização, download de skills e de navegador desligados.
- O contêiner não recebe credenciais do banco nem o token da API, roda como usuário 10001, sistema
  de arquivos só-leitura, `cap_drop: ALL`, rede interna sem internet.
- A chave de storage é derivada pelo próprio worker; quem pede não escolhe onde se grava.

## Runtime fixado e licenças

| Componente | Versão | Origem / verificação | Licença |
| --- | --- | --- | --- |
| HyperFrames CLI | 0.8.117 | npm, `package-lock.json` com `integrity`; `npm ci --ignore-scripts` | Apache-2.0 |
| chrome-headless-shell | 152.0.7977.30 (a versão que o HyperFrames 0.8.117 gerencia) | Chrome for Testing, SHA-256 `1b150320…d55221` | licenças do Chromium |
| FFmpeg | do Debian bookworm | apt | LGPL/GPL (como nos demais workers) |
| Fontes | DejaVu Sans (as mesmas das legendas) | `workers/captions/fonts` | licença DejaVu |

**O GSAP não é usado nem instalado.** O template anima só com CSS (`@keyframes`), que o HyperFrames
controla quadro a quadro; o composition usa `data-no-timeline`. Isso evita as condições da licença
“standard no-charge” do GSAP.

## Desempenho medido (CPU, 2 núcleos, sem GPU)

| Lower third | Render + empacotamento + verificação | Tamanho do overlay |
| --- | --- | --- |
| 4 s, título e subtítulo | 15,7 s | 2,9 MB |
| 2 s, título curto | 9,6 s | 0,6 MB |

Imagem `worker-motion`: 1,67 GB. Sem render em andamento, o serviço fica só com o processo do Celery.

## Configuração

```env
STUDIO_MOTION_ENABLED=true            # liga o perfil "motion" no inicializador
STUDIO_MOTION_WAIT_SECONDS=120        # quanto o render espera pelo overlay
STUDIO_MOTION_RENDER_TIMEOUT_SECONDS=180
```

O `worker_motion` precisa de `/tmp` com mais de 1 GiB livre (o HyperFrames recusa renderizar abaixo
disso; o uso real fica em poucos MB) e `/dev/shm` de 512 MB para o Chromium; o compose já define
os dois.

## Testes executados

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

