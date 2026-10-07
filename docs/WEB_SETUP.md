# Interface Web — fases 5 e 6

A interface original usa Next.js, React, TypeScript e Tailwind. O painel começa vazio e exibe somente projetos, jobs e cortes retornados pela API autenticada.

A atualização de 03/10/2026 acrescenta importação de links, SSE com recuperação e player com Zustand. Consulte [DOWNLOAD_AND_ARCHITECTURE.md](DOWNLOAD_AND_ARCHITECTURE.md) para código, testes e limites atuais; as evidências abaixo documentam as fases anteriores.

## Executar

Use Node.js 24.19 e pnpm 11.25.0. API, worker, banco, fila e modelo ASR local precisam estar preparados. Na pasta `apps/web`:

```powershell
$env:NEXT_TELEMETRY_DISABLED = '1'
$env:STUDIO_API_URL = 'http://127.0.0.1:8000/'
pnpm install --frozen-lockfile --ignore-scripts
pnpm typecheck
pnpm test
pnpm build
pnpm start
```

Acesse `http://127.0.0.1:3000`. O comando `pnpm start` escuta somente em loopback, como a execução E2E. A API deve aceitar as origens `http://127.0.0.1:3000` e `http://localhost:3000` e o host usado pelo proxy. `STUDIO_API_URL` é exclusiva do servidor; não use `NEXT_PUBLIC_` nem Bearer automático. Para cache fora do projeto, defina `STUDIO_PNPM_STORE_DIR` e `STUDIO_PNPM_CACHE_DIR` antes da instalação. Nesta tarefa, usa-se `registro-local`. Scripts de dependências ficam desativados.

Compose usa `infra/docker/web.Dockerfile`, upstream `http://api:8000/` e gateway com porta 3000 publicada somente em loopback. A imagem final usa saída standalone e UID/GID 10001. Não há download de fontes nem otimização dinâmica de imagens. Build e execução Docker foram comprovados na validação de PHASE8_STATUS.md (registro operacional local).

## Sessão e processamento

O token aparece somente no formulário de entrada, é descartado após a resposta e não entra em localStorage, sessionStorage, bundle ou variável pública. O backend emite `studio_session` assinado e HttpOnly; encerrar sessão remove esse cookie.

O proxy `/api/backend/[...path]` permite Host `localhost:3000`/`127.0.0.1:3000`, origens locais e uma lista explícita de rotas. O upstream deve usar HTTP/HTTPS em `localhost`, `127.0.0.1` ou `api`, sem credenciais na URL, query, fragmento ou caminho adicional. Redirects são recusados. Uploads e mídia passam como streams; Range e o cookie de sessão são preservados. Authorization do cliente não é encaminhado. A API mantém os limites de upload e a autorização por proprietário.

Crie um projeto, escolha plataforma/duração/estilo e envie um vídeo próprio/autorizado após marcar a declaração. “Gerar cortes” cria job `pipeline: clips` com idempotência. Jobs/resultados vêm do banco a cada 2,5 s; recarregar recupera o estado, sem guardar jobs no navegador. Cards exibem MP4, Clip Score, cobertura e motivos heurísticos. O score pertence à seleção original, não prevê viralização e não é recalculado após editar.

## Editor

O editor ajusta início/fim na fonte, estilo/posição/tamanho de legendas, crop, zoom e volume. Aceita música WAV/MP3 autorizada, volume/offset/ducking e remoção opcional de pausas de baixa energia com margens de proteção de fala. Caption x/y respeitam 0.1–0.9; centro do crop aceita 0–1. O preview reproduz o MP4 salvo: alterações só aparecem depois de salvar/renderizar. Não existe simulação de um novo trim fora do MP4 existente.

Salvar envia `expected_revision` e cria uma nova revisão. Conflito 409 mantém o formulário e exige recarregar a versão atual. Revisões anteriores podem ser abertas e servir de base para outra revisão; a escrita compara com a versão atual conhecida. Renderização usa outro job idempotente e preserva os arquivos antigos.

Legendas originais mantêm os tempos ASR observados. Editar texto carrega palavras ou segmentos da transcrição real, sem interpolação. Um trim descarta legendas manuais parcialmente fora do intervalo, preservando os tempos das demais. “Sem legendas” envia lista vazia; “Usar transcrição original” envia null. A API normaliza custom captions como manuais. Tempos devem permanecer ordenados.

## Testes e privacidade

`pnpm test` verifica proxy, sessão, upload autorizado, estado vazio, revisão e conflito; `pnpm typecheck` e `pnpm build` verificam compilação. E2E exige stack real isolada, banco/fila descartáveis, worker/modelo reais e MP4 fictício. Não use dados ou credenciais de produção.

```powershell
$env:STUDIO_WEB_E2E = '1'
$env:STUDIO_WEB_E2E_URL = 'http://127.0.0.1:3000'
# Defina STUDIO_WEB_E2E_TOKEN de forma privada no processo.
# STUDIO_WEB_E2E_VIDEO: caminho absoluto do MP4 fictício.
# STUDIO_WEB_E2E_MUSIC: caminho absoluto de WAV/MP3 fictício para validar música e pausas.
# PLAYWRIGHT_BROWSERS_PATH: cache de browsers em diretório de trabalho.
pnpm exec playwright install chromium
pnpm test:e2e
```

O teste verifica login, upload, geração real, Range 206, salvar/reabrir, rerender e preservação dos MP4 v1/v2/v3. Com fixture de música, valida rejeição de áudio inválido, autorização, preview/Range, volume/offset/ducking e documento/metadata de pacing/EDL. Sem opt-in é explicitamente pulado; isso não conta como validação. Trace, vídeo e screenshots automáticos ficam desligados. `STUDIO_WEB_E2E_SCREENSHOT` permite uma captura opcional apenas do dashboard depois da conclusão e do login, em caminho absoluto novo autorizado, sem token visível.

Referências primárias consultadas: [Next Route Handlers](https://nextjs.org/docs/app/api-reference/file-conventions/route), [configuração pnpm](https://pnpm.io/settings) e metadados públicos do npm. Nenhum código dessas fontes foi incorporado.

## Evidência atual — 03/10/2026

66 testes em quatro arquivos passaram, assim como typecheck e build de produção. Um E2E real passou em aproximadamente 1,2 minuto contra os seis serviços Docker/Linux, usando ASR tiny, FFmpeg 5.1.9, música sintética e worker prefork. Comprovou reprodução e Range de vídeo/música, revisões v1/v2/v3, metadados de música/EDL e persistência após reload. As imagens API/worker/Web/gateway foram construídas; a Web usa filesystem readonly. Veja PHASE8_STATUS.md (registro operacional local).

## Evidência histórica — 02/10/2026

Os registros abaixo preservam o cenário 0.2.0 anterior; a nota de Docker não executado descreve somente aquela etapa.

- **35 testes de frontend aprovados**, em três arquivos: UI, proxy e validação de revisões. Cobrem token descartado, ausência de armazenamento do token, estado vazio real, upload autorizado, propriedades do projeto, conflito sem perder o formulário, margens de legendas, estados ativos da ASR, detalhe durável do job de render, bloqueio de hosts/origens/rotas/redirects e streaming Range.
- **TypeScript aprovado**: `pnpm typecheck`, com geração dos tipos de rotas e `tsc --noEmit`.
- **Build de produção aprovado**: `pnpm build`, com Next.js 16.3.8, React 19.3.0, Tailwind 4.3.3, TypeScript 7.0.2, Node.js 24.19.0 e pnpm 11.25.0.
- **Um E2E real aprovado em 28,0 s** contra a stack local isolada com PostgreSQL, Redis, API, Celery, Next, ASR local e FFmpeg. O cenário usou MP4 fictício com fala sintética, criou projeto/upload/cortes, comprovou reprodução dos MP4 original e v2 pelo avanço de `currentTime`, conferiu Range 206, salvou/reabriu revisão e confirmou a disponibilidade do MP4 v1 depois do rerender.

Chromium do Playwright foi instalado no cache `registro-local`. A captura opcional aconteceu depois do login e da conclusão, com scroll no topo e mídia pronta; traces, gravação de vídeo e capturas automáticas permaneceram desativados. A stack de testes foi encerrada preservando os dados sintéticos.

Essa evidência cobre o cenário desktop executado e os critérios acima. A imagem Docker Web não foi construída nem executada neste ambiente. Compatibilidade com outros browsers, teste de viewport móvel, carga de múltiplos operadores e operação de produção ainda não foram comprovados. O preview continua sendo o MP4 salvo; novas alterações dependem da renderização.

Depois desse E2E, foi ajustado somente o rótulo da etapa `DONE` para “Finalizado”. Os 35 testes de frontend, typecheck e build passaram novamente. A captura preserva o fluxo comprovado antes dessa alteração de texto; a stack não foi repetida por esse ajuste.
