# AI Editor — fase 2: exportação com FFmpeg

## Comportamento e impacto

Antes: o diretor Python gerava propostas; o renderer trabalhava com revisões
manuais e o mapa fonte→saída existente. Agora uma solicitação explícita gera o
plano no worker, compila as decisões e publica **uma nova revisão** somente
depois de verificar o MP4. A geração comum de clips mantém seu comportamento.
Score e razões da seleção original não são recalculados por esta edição.

Alterações de resultados limitam-se à nova exportação solicitada: zoom temporal
até 1,25; cor de destaque durante palavras alinhadas; pausas removidas apenas
com medições PCM e proteções; transições visuais curtas; sons opcionais e música
já autorizada com o limite do perfil. Remoção de pausas, transições e sons vêm
desativados por padrão. Pausas narrativas continuam protegidas. Legendas manuais
da revisão base são preservadas; destaque incompatível é ignorado e relatado.

## Fluxo e arquivos

1. `backend/api/editorial.py`: recebe `AIEditRequest`, valida propriedade,
   flag, intervalo de até 120 s e revisão esperada. `JobService.create` preserva
   quotas, idempotência e outbox. Nenhum FFmpeg/LLM roda na requisição HTTP.
2. `workers/tasks/ai_editing.py`: carrega transcrição, cenas e PCM originais
   autorizados; usa o diretor local e cria IDs estáveis por job para a revisão
   e o plano. Na nova renderização da mesma revisão, relê o plano pelo checksum,
   sem chamar novamente o LLM.
3. `workers/ai_editor/compiler.py`: revalida contratos, identidade, preset,
   referências e alinhamento. Reaplica regras de pausa contra a fonte confiável.
   Compila intervalos retidos e projeta **todos os efeitos** para tempos de saída.
   Usuários/LLM não fornecem comandos, filtros ou caminhos de mídia.
4. `workers/rendering/clips.py` e `effects.py`: reutilizam crop, concat A/V,
   música/ducking, prazo total, progressos e decode. Zoom é aplicado depois da
   projeção e antes das legendas. Transições atravessam preto na mudança de cena,
   com até 300 ms, sem sobreposição de fala ou alteração da duração.
5. `workers/captions/renderer.py`: divide eventos ASS nos limites do destaque
   e colore somente a palavra correspondente ao alinhamento real. Texto continua
   escapado. SRT/VTT preservam texto simples e sincronização; não inventam tempos.
6. `workers/ai_editor/sounds.py` e `assets/sfx/`: catálogo local opcional com
   licença/origem/autoria declaradas, WAV curto, limites de tamanho e checksum.
   O renderer usa uma cópia verificada de cada som dentro da tentativa. Mistura
   com volume baixo, atraso em amostras e limiter. Veja [catálogo](../assets/sfx/README.md).
7. `backend/services/editorial.py`: na transação final protegida pelo lease,
   compara a revisão atual, grava `ClipRevision` e associa `RenderJob` ao MP4.
   O artefato JSON `AI_EDIT_PLAN` contém proposta, explicações e efeitos aplicados
   ou ignorados. Falha/conflito não promove revisão nem publica artefatos no banco.

```mermaid
flowchart LR
    API[POST ai-edits] --> Outbox[Job e outbox]
    Outbox --> Worker[Celery gpu_heavy]
    Worker --> Fonte[Transcrição, cenas e PCM]
    Fonte --> Plano[Diretor e plano validado]
    Plano --> Mapa[Compilador fonte para saída]
    Mapa --> Render[FFmpeg e decode]
    Render --> CAS[Publicação com revisão e lease]
    CAS --> Nova[Nova revisão, MP4 e relatório JSON]
```

Não há novas tabelas, migrations ou dependências. `studio.rendering` continua na
fila `gpu_heavy`; FFmpeg foi testado em CPU. O nome da fila não garante CUDA.

## Usar a API na sessão autenticada

O botão de produto será implementado na fase 5. Nesta fase a chamada está
disponível pela API e pelo proxy protegido do Next.js. Exemplo de código cliente
na mesma sessão do Studio, depois de obter o clip atual:

```typescript
const response = await fetch(`/api/backend/v1/clips/${clip.id}/ai-edits`, {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "Idempotency-Key": crypto.randomUUID(),
  },
  body: JSON.stringify({
    expected_revision: clip.revision,
    options: {
      category: "educational", // Omitir para detecção automática.
      intensity: "dynamic",   // soft | dynamic | high
      captions: true,
      caption_emphasis: true,
      zoom: true,
      remove_pauses: false,
      transitions: true,
      sound_effects: false,
    },
  }),
});
if (!response.ok) throw new Error("Não foi possível iniciar a edição.");
const job = await response.json(); // 202: { id, status, scope: "render" }
```

Reutilize a mesma chave e o mesmo corpo em retries de transporte. Novo pedido
editorial usa uma chave nova. A idempotência também funciona depois da conclusão
do job, mesmo quando a revisão atual já avançou. Mudança de payload retorna 409.
Um pedido novo sobre revisão obsoleta retorna `REVISION_CONFLICT`.

Use o SSE existente `/v1/projects/{project_id}/events/stream` para acompanhar o
job e `GET /v1/jobs/{id}` para o snapshot. Ao concluir, releia `GET /v1/clips/{id}`:
`ai_edit.content_url` aponta para o JSON autenticado; os MP4 continuam em
`artifacts[].content_url` com Range. O documento enviado a PATCH exclui campos
internos do plano, mantendo compatibilidade com o editor manual.

`POST /v1/clips/{id}/renders?revision=N` reaplica o plano salvo dessa revisão.
Uma edição manual posterior cria uma revisão comum; as revisões de IA anteriores
permanecem disponíveis. Se um som faltar ou mudar de checksum no replay, ele será
ignorado no novo render e registrado nos metadados; o relatório original e o MP4
original permanecem preservados.

## Configuração local e Docker

`STUDIO_AI_EDITOR_ENABLED=false` bloqueia novas solicitações e execução de planos.
O Compose encaminha a flag para API/workers. O catálogo vazio permite exportação
normal sem sons. Em Python local, `STUDIO_SFX_LIBRARY_ROOT` define a pasta; no
Docker, `STUDIO_SFX_LIBRARY_HOST_PATH` define a pasta do host montada somente para
leitura em `/app/assets/sfx` no worker de renderização. O padrão é `./assets/sfx`.

Recrie as imagens para usar o código novo. Aguarde o término dos jobs antes de
atualizar os workers. O iniciador existente aceita `-Build`, detecta o projeto
Docker já usado e preserva a instalação. Não remova volumes nem redefina `.env`.

```powershell
.\Iniciar-Studio.ps1 -CheckOnly
.\Iniciar-Studio.ps1 -Build
```

Não há upload de transcrição/mídia para serviços externos. LLM continua opcional
e local; desativado usa regras determinísticas. Pexels, Freesound, ElevenLabs,
Remotion e publicação não foram adicionados. A licença do projeto segue indefinida
e o código permanece privado. Normalização acústica é recomendação do plano;
não foi acrescentada normalização automática de loudness nesta fase.

## Validação

Comparação anterior: 536 testes Python no Linux e 480 aprovados/um symlink
ignorado no Windows na fase 1. O teste existente de pipeline foi estendido com
ASR real, plano, revisão nova, música, replay e checksums das versões anteriores.

Testes novos cobrem referências adulteradas, ações desativadas, proteção narrativa,
projeção temporal, catálogo sem autorização/checksum inválido, texto ASS escapado,
idempotência, conflitos durante publicação e relatório de efeitos ignorados.
Renders sintéticos com/sem áudio medem pixels de zoom/destaque/transição, presença
do tom sonoro no tempo projetado, duração, formato, áudio AAC e decode completo.

Resultados efetivamente executados em 03/10/2026:

- **566 testes Python aprovados no Docker/Linux**, sem skips, incluindo fila
  Celery, faster-whisper local, novo plano/revisão/render/replay e FFmpeg 5.1.9.
- **510 aprovados e um skip no Windows**, incluindo os novos renders em FFmpeg
  9.0.2. O skip exige criação de symlinks no Windows; não foi contado como validado.
- **81 testes frontend aprovados**; TypeScript e build de produção Next.js aprovados.
- Ruff em backend/workers/tests/scripts/storage aprovado; formatação dos arquivos
  Python alterados aprovada. Uma divergência anterior de formatação em
  `scripts/backup_local.py` foi preservada fora do escopo.
- `docker compose config --quiet` e os quatro testes de contratos/setup aprovados
  após conectar a flag e a montagem do catálogo. Não houve novas dependências.
- Instalação local atualizada depois de confirmar jobs/filas/workers ociosos.
  Imagens de produção reconstruídas para API, workers e Web, com PostgreSQL,
  Redis e volumes preservados. Verificações HTTP antes/depois passaram: readiness,
  autenticação, sessão HttpOnly, catálogo existente, MP4 Range e logout. Os totais
  de projetos/vídeos/clips/jobs permaneceram iguais. A nova rota foi confirmada
  no schema e no proxy; requests inválidos não criaram jobs na instalação real.

Evidência da suíte Linux: `registro-local`
no workspace de desenvolvimento; logs de execução e mídia de teste não fazem
parte do código distribuído. A validação usa banco novo, schemas/filas exclusivos
e mídia fictícia, sem fixtures no banco pessoal da instalação.

Comandos reproduzíveis (use bancos/filas descartáveis para testes opt-in):

```powershell
.venv\Scripts\python -m pytest tests/unit tests/integration/test_llm_local.py -q
.venv\Scripts\python -m pytest tests/integration/test_ai_edit_real.py -q
.venv\Scripts\python -m ruff check backend workers tests scripts storage
```

No frontend: `pnpm test` e `pnpm typecheck`. FFmpeg/ffprobe reais precisam estar
no PATH ou em `STUDIO_FFMPEG_PATH`/`STUDIO_FFPROBE_PATH`. Não some contagens de
execuções de escopos distintos. Inferência LLM real, instalação em outra máquina
e avaliação de qualidade editorial com dataset não foram realizadas.

Referência técnica usada: [filtros oficiais do FFmpeg](https://ffmpeg.org/ffmpeg-filters.html)
(`zoompan`, `fade`, `adelay`, `amix`). Compatibilidade é confirmada pelos renders
efetivamente executados, não apenas pela documentação.

Próxima fase prevista no objetivo original: **fase 3, B-roll/imagens com Pexels,
cache e licença/origem**. Sua integração não faz parte desta entrega.
