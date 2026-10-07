# AI Editor: recursos opcionais e painel de edição

Continuação autorizada em 03/10/2026. Este documento descreve o estado atual;
os documentos das fases 1 e 2 preservam os resultados históricos.

## Fases implementadas

- **3 — Pexels:** busca assíncrona de B-roll/imagens por tema público,
  importação escolhida pelo usuário, normalização local e cache imutável por
  projeto/provedor/ID/tipo/tema/licença/versão, com SHA-256 e origem.
  Busca de vídeo sem resultado tenta imagem do mesmo tema; sem recurso elegível
  a edição continua disponível sem imagens externas.
- **4 — Freesound:** busca de previews com licença CC0 ou CC BY 3.0/4.0.
  Não importa originais que exigem OAuth; recusa NC e licença desconhecida.
  Normaliza WAV mono/48 kHz/16 bits, até dois segundos.
  A biblioteca local autorizada tem prioridade, depois o som selecionado do
  projeto; som indisponível é omitido pelo compilador.
- **5 — Painel:** categoria/intensidade e controles, progresso por SSE,
  resultado no player existente, plano/justificativas e estados aplicada/omitida.
  Revisão manual permite desligar decisões de um plano salvo e escolher recursos
  locais para outra revisão. MP4s anteriores permanecem disponíveis.
- **6 — Remotion:** avaliação concluída e integração adiada; justificativa em
  [REMOTION_DECISION.md](REMOTION_DECISION.md). Não há dependência ou flag morta.
- **7 — ElevenLabs:** adaptador de SFX com prompt público fixo, geração de um
  segundo, flag/chave, confirmação administrativa de direitos e consentimento
  de cobrança por solicitação. Desativado por padrão; nenhum serviço pago é
  necessário para usar o editor.

## Uso pela interface

1. Importe um vídeo autorizado e gere um corte.
2. Abra **Editar** e o painel **Editar com IA**. Salve alterações manuais primeiro;
   edite um intervalo de até 120 segundos.
3. Escolha categoria (ou detecção automática), intensidade e efeitos. O perfil
   determina o estilo de legenda; o editor manual continua oferecendo seus estilos.
4. Opcionalmente abra **Adicionar imagens, B-roll ou sons**. Escolha um tema
   público, autorize a consulta, busque, confira origem/licença e importe.
   A prévia é servida do cache local; o navegador não carrega thumbnails remotos.
5. Selecione recursos importados. Visuais duram até quatro segundos, no máximo
   três, sem sobreposição e cobrindo no máximo 25% do corte. A interface insere
   até dois segundos na posição escolhida da fonte. O backend aplica limites
   novamente e recusa intervalos que atravessam pausas removidas.
6. Clique **Editar com IA**, acompanhe o progresso e veja o novo MP4.
7. Abra **Revisar este plano manualmente**, desmarque decisões e clique
   **Aplicar revisão do plano** para gerar outra revisão. A lista mostra tempos
   da fonte; o compilador projeta os efeitos para a saída após cortes de pausa.
8. Exporte o MP4 e, se precisar, baixe o plano privado com os créditos.

Revisão manual muda efeitos e recursos, sem recalcular o Clip Score ou inventar
tempos de fala. Não aceita JSON livre de efeitos, filtros, caminhos ou comandos.
Se mudar categoria/intensidade/controles, desative a revisão do plano e gere
uma nova proposta. Salvar uma revisão pelo editor manual mantém o comportamento
anterior: ela não herda automaticamente o plano de IA.

## Configuração opcional

No **.env privado**, habilite apenas o provedor desejado e preencha sua chave.
Não cole chaves no frontend, em documentação, commits ou conversas.

| Configuração | Padrão |
| --- | --- |
| STUDIO_PEXELS_ENABLED / STUDIO_PEXELS_API_KEY | false / vazio |
| STUDIO_FREESOUND_ENABLED / STUDIO_FREESOUND_API_KEY | false / vazio |
| STUDIO_ELEVENLABS_ENABLED / STUDIO_ELEVENLABS_API_KEY | false / vazio |
| STUDIO_ELEVENLABS_LICENSE_CONFIRMED | false |
| STUDIO_ASSET_MAX_BYTES | 32 MiB por recurso |
| STUDIO_ASSET_CACHE_MAX_ITEMS | 40 recursos por projeto |
| STUDIO_ASSET_CACHE_MAX_BYTES | 256 MiB publicados por projeto |
| STUDIO_ASSET_TIMEOUT_SECONDS | 60 s por operação de rede/normalização |

Recrie os serviços pela instalação existente após configurar: flags/limites
chegam à API e aos workers; **as chaves chegam somente ao download_worker**.
O renderizador permanece na rede privada, sem consultar provedores durante
edição ou replay. O arquivo .env existente não foi preenchido automaticamente.

O limite de recursos não é um coletor de lixo: tentativas sem publicação podem
reter arquivos locais. Não removemos arquivos, recursos antigos ou volumes
automaticamente. Planeje limpeza autorizada/backups para uso prolongado.

## API e filas

- GET /v1/asset-providers: flags autenticadas, sem chaves.
- GET /v1/projects/{project_id}/assets: cache autorizado e proveniência.
- POST /v1/clips/{clip_id}/asset-jobs: search, import ou generate; retorna
  id/status/scope. Exige Idempotency-Key e autenticação/CSRF como as demais escritas.
- GET /v1/jobs/{id}: progresso e artefatos. ASSET_SEARCH contém candidatos;
  EXTERNAL_ASSET contém mídia normalizada; ASSET_RESULT referencia um cache hit.
- POST /v1/clips/{clip_id}/ai-edits: adiciona source_plan_id,
  disabled_decisions, visual_assets e sound_asset_ids aos controles da fase 2.
  Conflito de revisão retorna 409; a revisão só é publicada após render validado.

O usuário seleciona um ID de candidato em um artefato de busca do seu projeto,
sem fornecer URL livre. A tarefa studio.assets usa a fila downloads, com
claim/heartbeat/fencing/outbox. Jobs de assets não mudam duração/status da fonte.
Downloads usam HTTPS com hosts exatos, DNS público validado e IP fixado.
Cada redirect é revalidado; requests com credenciais ou cobrança não redirecionam.
Há limites de bytes, tamanho de JSON e tempo; erros publicados não contêm chaves,
URLs privadas, comandos ou mensagens brutas do provedor.

Previews sonoros precisam apresentar assinatura MP3 antes de gravação ou decode;
o FFmpeg recebe explicitamente esse formato. Conteúdo de playlist disfarçado de
áudio é recusado. Publicações novas usam chaves curtas baseadas no token único
da tentativa; o projeto autorizado é verificado no banco. Isso reduz problemas
com caminhos nativos do Windows, preservando as chaves de arquivos existentes.

## Arquivos e compatibilidade

A comparação com o pacote da fase 2 encontrou **19 arquivos criados, 21
modificados, 184 preservados e nenhum removido**. O script de backup permaneceu
igual. Não há dependências novas, migração de banco ou alteração no Clip Score.

| Área | Arquivos criados |
| --- | --- |
| API/contratos | backend/api/assets.py; backend/schemas/assets.py |
| Recursos externos | workers/assets/__init__.py; workers/assets/transport.py; workers/assets/providers.py; workers/assets/media.py; workers/assets/editing.py; workers/tasks/assets.py |
| Render | workers/rendering/visuals.py |
| Interface | apps/web/components/ai-editing-panel.tsx; apps/web/components/asset-panel.tsx; apps/web/components/use-async-job.ts; apps/web/lib/ai-editing.ts |
| Testes | tests/unit/test_assets.py; tests/unit/test_ai_asset_editing.py; tests/integration/test_assets_real.py; apps/web/tests/ai-editing-ui.test.tsx |
| Documentação | docs/AI_EDITOR_PHASES3_7.md; docs/REMOTION_DECISION.md |

| Área | Arquivos modificados |
| --- | --- |
| Configuração | .env.example; docker-compose.yml; backend/core/settings.py |
| API/contratos/jobs | backend/api/main.py; backend/api/editorial.py; backend/schemas/editing.py; backend/services/jobs.py |
| Workers/render | workers/queue.py; workers/tasks/ingest.py; workers/tasks/ai_editing.py; workers/tasks/editorial.py; workers/ai_editor/compiler.py; workers/rendering/clips.py |
| Interface | apps/web/components/editor.tsx; apps/web/lib/types.ts; apps/web/lib/proxy.ts; apps/web/app/globals.css |
| Testes | tests/integration/test_mvp_pipeline.py; apps/web/tests/ui.test.tsx |
| Documentação | README.md; docs/AI_EDITOR_IMPLEMENTATION_PLAN.md |

Dados enviados são apenas os temas fixos do catálogo e parâmetros públicos.
Não derivamos queries da transcrição, título do projeto, pessoas ou vídeo.
Visuais são ilustrações escolhidas, não evidência de fatos narrados.

## Custos, direitos e limites reais

Pexels exige observância da licença e das regras da API. Autor, origem, licença,
hash e versão da normalização ficam no cache/plano; a interface credita Pexels.
Freesound utiliza somente previews elegíveis e mantém atribuição. Confira os
direitos do conteúdo específico antes de publicação; metadados de API não
substituem a revisão editorial.

ElevenLabs utiliza a conta configurada e pode consumir créditos. Não estimamos
preço fixo. A confirmação administrativa deve corresponder ao plano e aos
direitos de uso atuais; a geração não verifica automaticamente a assinatura.
O plano gratuito tem restrições comerciais e os termos limitam a exploração
comercial de SFX isolados. O app usa cache privado para composição de vídeos,
sem marketplace ou publicação automática de sons.

Antes do POST pago, o worker salva paid_request_started. Recuperação após
crash/lease expirado não repete a cobrança; sem resultado confirmado, o job
falha com ASSET_PAID_RESULT_UNCERTAIN. Consulte a conta antes de pedir outra
geração. Não há retry automático da requisição paga.

Fontes oficiais consultadas em 03/10/2026:

- [Pexels API](https://www.pexels.com/api/documentation/) e [licença](https://www.pexels.com/license/)
- [Freesound recursos](https://freesound.org/docs/api/resources_apiv2.html) e [autenticação](https://freesound.org/docs/api/authentication.html)
- [ElevenLabs SFX](https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert)
- [ElevenLabs direitos](https://help.elevenlabs.io/hc/en-us/articles/13313564601361-Can-I-publish-the-content-I-generate-on-the-platform)
  e [política de uso](https://elevenlabs.io/use-policy)

Não fizemos downloads de provedores reais nem geração paga. As chaves não foram
configuradas. Protocolo testado com respostas fictícias não comprova
disponibilidade, quotas ou direitos de uma conta real. Hosts de CDN fora da
allowlist são recusados até revisão explícita.

## Validação

Resultados finais executados em 03/10/2026:

| Verificação | Resultado |
| --- | --- |
| Python completo em Docker/Linux | 620 aprovados, nenhum ignorado |
| Windows: unidades, protocolo LLM local e integrações AI/assets FFmpeg | 564 aprovados; um symlink ignorado por permissão |
| Frontend Vitest | 85 aprovados |
| TypeScript e build Web de produção | Aprovados |
| Ruff check do projeto e format dos 24 arquivos Python alterados | Aprovados |
| Chromium na UI de produção com respostas fictícias interceptadas | Nova revisão, revisão manual, provedor desativado e layout móvel aprovados; nenhum erro de página |
| Instalação local atualizada | API/Web/gateway/banco/fila disponíveis; workers em execução |
| Leituras/requisições recusadas pela API local | Autenticação, flags sem chaves, URL/query livre recusadas, limites de visuais e revisão de plano conferidos |
| Comparação antes/depois da instalação | Contagens de projetos, vídeos, clips e jobs preservadas; todos os MP4s anteriores consultados passaram HTTP Range |

A suíte Linux usa um banco novo, schemas/filas isolados, modelo ASR local e fala
fictícia. O E2E real estendido cobre importação de imagem, normalização, overlay,
revisão manual e replay pelo cache, preservando checksums de fontes e exports
anteriores. HTTP dos provedores usa fixtures; FFmpeg, ASR, PostgreSQL e Celery
são reais. Os quatro testes de mídia dos recursos externos também executaram
com FFmpeg 9 no Windows e FFmpeg 5 no Linux: assinatura/formato, dimensões,
decode, overlay por pixels, duração e preservação do áudio da fonte.

A execução Windows com um diretório temporário longo reproduziu WinError 206
na publicação de recursos. As chaves novas foram encurtadas e a regressão
com o mesmo comprimento de diretório passou. Os arquivos antigos não foram
renomeados. A suíte em Docker foi repetida com essa correção e passou inteira.

As contagens têm escopos diferentes e não devem ser somadas. O aviso restante
da suíte Python é de depreciação do transporte httpx no TestClient do Starlette;
ele não foi tratado como falha nem usado para justificar mudança de dependências.

Evidências locais fora do pacote de fonte: comparação por SHA-256, relatório
sanitizado da suíte Linux, snapshots de API, comparação de contagens pessoais e
screenshots de fixtures desktop/mobile. Os testes da interface não criaram
projetos, jobs ou revisões no banco pessoal. A atualização não recriou banco,
Redis ou volumes; não removeu containers antigos, originais ou versões.

Nenhuma integração externa real, inferência LLM real ou instalação do ZIP em
outra máquina foi apresentada como validada. As opções externas permanecem
desativadas. O projeto continua privado e sua licença permanece indefinida.
