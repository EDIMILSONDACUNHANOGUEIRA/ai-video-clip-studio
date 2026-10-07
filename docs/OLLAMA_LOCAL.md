# Ollama local no Director


Atualização de 04/10/2026: o orçamento editorial padrão passou de 60 para 120 segundos, limitado também pela análise e pelo prazo global. O transporte agora usa tabelas sem perda de evidência. O scoring conserva seus limites. Veja [DIRECTOR_CPU_BUDGET.md](DIRECTOR_CPU_BUDGET.md); o novo teste de inferência na aplicação está registrado separadamente em EDITOR_APPLICATION_ACCEPTANCE.md (registro operacional local). Medições históricas de 60 segundos abaixo pertencem à configuração anterior.

**Instalação confirmada do núcleo anterior:** o ambiente principal usa Director 120/256/2. Podcast e gameplay concluíram reedições com Ollama `applied`; controles independentes validaram legendas, zooms, SFX e cor. O modelo continua textual. A ampliação de presets/visuais próprios, música/áudio está na instalação fictícia; a revisão 5 concluiu música/áudio, porém usou timeout/fallback e não aprovou o cenário completo. A otimização posterior do provider passou em 153 testes focados e retornou duas sugestões válidas em probe único real de 37,159584 s, sem job/render. Novo build/aceite completo e rollout principal dessa otimização permanecem pendentes. [Evidências e limites](DIRECTOR_CPU_BUDGET.md).

O Director pode usar `llama3.2:1b` para propor decisões limitadas de zoom/destaque e, quando explicitamente habilitados, presets suaves e recursos visuais próprios elegíveis. O Tool Registry valida e compila as ferramentas permitidas; o renderer executa a edição e o Reviewer verifica o resultado antes de publicar uma revisão. Seleção de música e tratamento de áudio usam agentes/regras medidos, não interpretação do áudio pelo Llama. Ollama não executa comandos nem substitui essas etapas.

## Registro da continuação anterior

O runtime oficial Ollama **0.35.1** foi baixado, verificado por SHA-256 e preparado em uma imagem local somente com as bibliotecas CPU e seus notices. O modelo **`llama3.2:1b`** está instalado localmente: os cinco blobs tiveram tamanho e SHA-256 conferidos, e o provider verificou formato GGUF e ausência de configuração cloud.

Dois testes reais, com contexto fictício pequeno, produziram planos válidos (`llm_status: applied`): **Natural em 28,45 s** e **Profissional em 25,36 s**. Um teste com o serviço indisponível confirmou o fallback para o plano por regras locais. Esses tempos são observações desta máquina, não uma garantia de desempenho.

A regressão após a compactação do contexto teve **802 testes Python aprovados em Docker/Linux**, em **402,42 s**. Após mudar o deadline padrão para 60 s, **161 testes focados e Ruff passaram**; a suíte de 802 foi executada antes dessa última mudança de configuração. Os **134 testes frontend**, TypeScript e builds de produção também passaram; não houve alteração de frontend depois dessa validação. As imagens finais foram reconstruídas e instaladas com migração `0005_auto_edit_workflow`, nove serviços disponíveis, preservação do conteúdo e checks de Range/autenticação. Os quatro containers Python tiveram os hashes de Settings/Director/provider e os limites 60/256/2 conferidos; scoring semântico permaneceu desabilitado. Veja PROFESSIONAL_EDITOR_DELIVERY.md (registro operacional local).

O teste inicial do **DirectorAgent completo com contexto ampliado** excedeu o antigo deadline de 45 s e usou fallback; seu MP4 sintético foi tecnicamente válido. A serialização do contexto/prompt foi compactada preservando as medições, e o deadline padrão passou para **60 s**. No teste final isolado, o Director respondeu `applied` em **45,045 s**; as duas decisões do modelo (`zoom` e `caption_emphasis`) foram executadas pelo Tool Registry. O Reviewer aprovou compilação e render. O MP4 de **20 s, 1080×1920, H.264/AAC, 30 fps** passou em decode completo, três frames e verificação do tom de 440 Hz; o hash da fonte ficou idêntico antes/depois.

O diagnóstico do Ollama atribuiu aproximadamente **20,167 s** ao carregamento, **17,018 s** ao prefill de 821 tokens e **7,597 s** à geração de 92 tokens. O teste usou padrão visual e tom sintéticos, com texto/alinhamento de legenda fictícios; não acessou banco ou mídia de produção. Ele valida o caminho técnico com o modelo real, sem medir precisão ASR, qualidade estética humana ou desempenho de vídeos reais. Evidência local do fluxo completo (registro local não incluído).

O teste foi repetido **com o mesmo ID de imagem do worker instalado, sem montar código-fonte externo** e com configuração por `from_settings`. O Director respondeu `applied` em **50,782 s**, executou as duas decisões do modelo, passou nas duas revisões técnicas e exportou o mesmo MP4 validado de 20 s, preservando hash da fonte, decode/frames e áudio. Essa repetição comprova o caminho nos binários instalados, em helper sintético isolado; não criou edição no banco pessoal. Evidência local da imagem instalada (registro local não incluído).

## Limites e privacidade

- O modelo instalado é **textual**. Ele recebe transcrição, palavras alinhadas e características medidas; não interpreta pixels nem acompanha pessoas/objetos. O pipeline conserva medições locais de frames/áudio. Um modelo multimodal futuro exige instalação autorizada e validação própria.
- O Director usa por padrão deadline de **120 s**, **256 tokens de saída** e **duas threads CPU**. O pedido limita a resposta a duas sugestões e motivos curtos; o schema restringe segmentos, palavras e escalas ao contexto/perfil permitido. A validação final continua obrigatória.
- Falha de rede local, timeout, modelo ausente, contexto excessivo ou resposta inválida acionam as regras determinísticas. Esse fallback preserva o plano conservador; não é apresentado como resposta bem-sucedida do modelo.
- O endpoint aceita somente loopback numérico. Redirecionamentos, URLs externas e modelos cloud são bloqueados antes de enviar o contexto. O serviço usa `OLLAMA_NO_CLOUD=1`, modelo montado somente para leitura e nenhuma porta Ollama publicada no host.
- O modelo é descarregado após a resposta (`keep_alive: 0s`). A configuração Docker reserva até 4 GiB de memória e duas CPUs para o serviço; isso não inclui a memória necessária para os outros serviços.
- A configuração do Director **não ativa o scoring semântico**. Regras, pesos e comportamento do Clip Score permanecem independentes.
- Pesos, mídia, backups e `.env` ficam fora do código e do contexto de build. O download autorizado do runtime/modelo público não envia vídeo ou transcrição. O aplicativo não baixa novos modelos automaticamente.

## Preparar uma instalação nova

Os passos seguintes são administrativos e opcionais. Na máquina já preparada, use `Iniciar-Studio.ps1`; não repita downloads nem substitua o diretório de modelos existente. Nunca copie tokens para comandos, documentação ou logs.

### 1. Preparar a imagem CPU

O [release oficial 0.35.1](https://github.com/ollama/ollama/releases/tag/v0.35.1) fornece `ollama-linux-amd64.tar.zst`. O arquivo usado nesta entrega tem **1.439.658.961 bytes** e SHA-256:

```text
9fcd79ac4575b2bd31b992eee18b1000c8ad126b451627c8f8cd091714cfbb10
```

Antes de extrair, compare tamanho e hash em um diretório novo. A extração precisa suportar Zstandard, rejeitar caminhos que saiam do destino e preservar os notices. O contexto CPU preparado deve conter `bin/ollama`, `lib/ollama/llama-server`, as bibliotecas CPU em `lib/ollama` e seus arquivos de licença. Não inclua subdiretórios CUDA/ROCm, mídia ou `.env`. A preparação desta entrega conservou **47 arquivos, 85.099.282 bytes**; o pacote original continua preservado fora do projeto.

Na raiz do projeto, forneça o caminho absoluto do contexto verificado:

```powershell
$ollamaCpuContext = 'C:\caminho\runtime-verificado\cpu'
docker build --build-context "ollama_cpu=$ollamaCpuContext" `
  --file docker/Dockerfile.ollama-cpu --tag studio-ollama-cpu:0.35.1 .
```

O Dockerfile usa somente esse contexto nomeado para copiar o runtime, uma base Python fixada por digest e usuário sem privilégios. A imagem completa oficial, fixada em `docker-compose.yml`, continua sendo alternativa; ocupa mais espaço e também não inclui os pesos.

### 2. Preparar somente o modelo autorizado

O [modelo Llama 3.2 1B](https://ollama.com/library/llama3.2:1b) usado nesta entrega ocupa **1.321.098.329 bytes** com seus metadados. Verifique espaço para o download, imagem, pesos e backups antes de começar. O arquivo compactado do runtime também ocupa cerca de 1,44 GB enquanto for preservado.

Para uma instalação nova, o exemplo abaixo exige um diretório de modelos ainda inexistente. O container temporário recebe somente esse diretório; não recebe `.env`, banco ou mídia do aplicativo. A rede é necessária apenas para baixar o modelo público; nenhuma porta é publicada.

```powershell
$modelDirectory = Join-Path (Get-Location).Path 'models-cache\ollama'
if (Test-Path -LiteralPath $modelDirectory) {
  throw 'Diretório existente: preserve-o e confira o modelo instalado antes de prosseguir.'
}
New-Item -ItemType Directory -Path $modelDirectory | Out-Null
docker run --detach --name studio-ollama-prepare `
  --read-only --tmpfs /tmp:size=256m,mode=1777 `
  --cap-drop ALL --security-opt no-new-privileges:true `
  --env OLLAMA_NO_CLOUD=1 --env OLLAMA_HOST=127.0.0.1:11434 `
  --env OLLAMA_MODELS=/models/ollama `
  --mount "type=bind,source=$modelDirectory,target=/models/ollama" `
  studio-ollama-cpu:0.35.1 serve
```

Depois de confirmar que o servidor responde ao comando `list`, baixe apenas o modelo escolhido:

```powershell
docker exec studio-ollama-prepare ollama list
docker exec studio-ollama-prepare ollama pull llama3.2:1b
docker exec studio-ollama-prepare ollama show llama3.2:1b
docker stop studio-ollama-prepare
```

Não execute `pull` dentro do serviço principal: seu diretório é somente leitura. Preserve o container de preparação até conferir o resultado; nenhuma limpeza é aplicada pelos comandos acima. Em uma repetição, use um nome novo em vez de remover um container existente automaticamente.

Os nomes `blobs/sha256-...` permitem conferir o hash de cada blob local contra o próprio nome e seus tamanhos contra o manifesto. O blob GGUF verificado nesta entrega tem **1.321.082.688 bytes** e SHA-256:

```text
74701a8c35f6c8d9a4b91f3f3497643001d63e0c7a84e085bed452548fa88d45
```

A tag de modelo pode evoluir no registry. Uma divergência exige revisar a nova versão; não a declare equivalente à verificada aqui. O provider também verifica metadados locais antes de enviar qualquer contexto.

### 3. Configurar o Director e iniciar

Edite somente estas opções no `.env` privado, preservando credenciais e demais configurações:

```dotenv
STUDIO_DIRECTOR_OLLAMA_ENABLED=true
STUDIO_DIRECTOR_OLLAMA_MODEL=llama3.2:1b
STUDIO_DIRECTOR_TIMEOUT_SECONDS=120
STUDIO_DIRECTOR_OUTPUT_TOKENS=256
STUDIO_DIRECTOR_CPU_THREADS=2
STUDIO_OLLAMA_IMAGE=studio-ollama-cpu:0.35.1
STUDIO_OLLAMA_MODELS_HOST_PATH=./models-cache/ollama
```

Não altere `STUDIO_LLM_PROVIDER` para habilitar apenas o Director. O iniciador reconhece a opção acima, confere a imagem/diretório de modelos e seleciona o perfil Compose `llm` sem download automático:

```powershell
.\Iniciar-Studio.ps1
.\Iniciar-Studio.ps1 -CheckOnly
```

O sidecar Ollama compartilha o namespace de rede do worker para usar `127.0.0.1:11434`. Uma atualização que recrie o worker deve parar normalmente o sidecar antes e recriá-lo junto ao novo worker. Não mantenha um sidecar ligado ao namespace antigo.

O [helper de backup no host](BACKUP_RESTORE.md) inclui essa ordem na pausa/retomada: para Ollama antes do worker e inicia o worker antes do sidecar. Ele recusa edições automáticas ativas, steps `RUNNING` e tokens de tentativas ainda sem confirmação de parada, mesmo se o job-base estiver `COMPLETED` ou `FAILED`. A correção passou em 16 testes isolados e SQL PostgreSQL somente leitura; nenhum backup real adicional ou parada de serviços foi executado nessa validação.

## Usar e conferir o resultado

Na geração de cortes, marque a opção de edição automática e escolha a intensidade; ela vem desmarcada por padrão. O coordenador cria uma revisão por vez após concluir os cortes originais, preservando a revisão inicial. O painel distingue geração concluída de edições ainda ativas e permite cancelar as próximas edições. Um resultado parcial mantém os exports originais disponíveis. Também é possível editar um corte individual em “Editar com IA”.

`GET /v1/ai-editor/runtime` exige autenticação e retorna **configuração mais evidência da última edição concluída do operador**. `configuration_status: configured` indica que uma tentativa está habilitada; não confirma servidor/modelo disponível. A API não faz probe no loopback do worker. `service_status: not_checked` é intencional; o worker confirma o serviço durante cada edição.

O painel mostra “Ollama configurado · confirmação ao editar” antes dessa evidência. Após uma edição concluída, `last_completed_edit.llm_status` diferencia `applied`, `fallback` e `disabled`, e informa o modelo/modo visual. Um plano histórico sem os novos metadados não é promovido artificialmente a evidência. A disponibilidade do histórico pode ser temporariamente desconhecida sem bloquear o Studio.

## Licenças e engines futuras

O projeto permanece **privado e sem licença pública escolhida**. Runtime, modelo e dependências conservam suas próprias licenças/notices. Os pesos Llama usam a licença própria da família Llama; não passam a ser MIT por estarem no aplicativo. Distribuição futura exige revisar essas condições separadamente.

O renderer local **HyperFrames 0.8.117** passou em um experimento sintético isolado: checks de lint/runtime/layout/contraste, export MP4 de cinco segundos, decode completo e inspeção de cinco frames. Ele ainda não integra os jobs/render do aplicativo e é distinto do serviço comercial **hyperframe.ai**. O experimento não é uma comparação equivalente com o baseline FFmpeg; o passo de análise de movimento do CLI estava desativado. Remotion, WhisperX e SAM2 também exigem benchmark e integração próprios; não são anunciados como executores instalados desta edição. Veja EDITOR_ENGINE_BENCHMARK.md (registro operacional local).
