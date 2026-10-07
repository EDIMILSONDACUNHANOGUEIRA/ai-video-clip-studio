# Avaliação opcional por IA local

A fase 7 está desativada por padrão. O aplicativo continua usando o score determinístico quando o provider é `None`, o serviço está ausente, o modelo não foi preparado, há timeout ou a resposta é inválida. Nenhum modelo LLM foi instalado ou baixado nesta implementação. Não foi executada uma inferência Ollama real; a validação disponível cobre os adaptadores e o protocolo em servidor fictício local.

## Confidencialidade e transporte

Os adaptadores aceitam somente URLs HTTP/HTTPS com IP numérico de loopback. `localhost` é normalizado para `127.0.0.1` antes de usar o transporte, evitando depender de resolução DNS. `::1` e endereços IPv4 de loopback são permitidos. URLs com credenciais, query, fragmento ou caminhos inesperados são rejeitadas. Nomes como `ollama`, `host.docker.internal`, domínios externos e endereços de LAN não são autorizados pelo módulo.

`OpenAICompatibleProvider` também define o contrato para um destino remoto, mas qualquer URL externa resulta em `LLM_EXTERNAL_DISABLED` antes de serializar candidatos ou criar um cliente HTTP. Não há chave de API, envio externo, assinatura paga ou opção de consentimento que desative esse bloqueio. A regra de confidencialidade do projeto permanece obrigatória.

HTTPX usa `trust_env=False`, portanto não herda proxies ou configurações HTTP do ambiente, conforme a [documentação primária](https://www.python-httpx.org/environment_variables/). Redirects estão desativados e respostas 3xx falham explicitamente. Não há logs de prompts, transcrições, respostas brutas ou erros de terceiros. Os erros e estados de fallback têm códigos fixos `LLM_*`.

Os únicos dados enviados ao serviço **local** são IDs dos candidatos, intervalos em microssegundos e seus trechos de texto. Não são enviados arquivos de vídeo/áudio, paths de armazenamento, nomes de arquivos, credenciais, IDs de usuário ou dados do banco. O texto de mídia pessoal continua sendo confidencial, mesmo dentro da máquina.

## Ollama e modelos cloud

Loopback não comprova, sozinho, que um servidor local não encaminha dados. O [Ollama documenta o uso de modelos cloud](https://docs.ollama.com/cloud), inclusive através da [API compatível no servidor local](https://docs.ollama.com/api/openai-compatibility). Antes de habilitar avaliação de mídia pessoal, o administrador deve manter o serviço com inferência local e sem encaminhamento externo.

No servidor Ollama, use o modo local conforme a [FAQ oficial](https://docs.ollama.com/faq): `OLLAMA_NO_CLOUD=1` no processo **do servidor** ou `disable_ollama_cloud=true` na configuração do servidor. O aplicativo não instala, inicia, altera nem configura esse serviço automaticamente.

O adaptador bloqueia nomes contendo `cloud` antes de qualquer conexão. Faz `POST /api/show` somente com o nome configurado do modelo, sem texto de candidatos, exige formato local `gguf` e rejeita `remote_model`, `remote_host` ou indicação de cloud. Esses campos existem no [contrato oficial de resposta](https://github.com/ollama/ollama/blob/main/api/types.go). A resposta de chat também é conferida. As verificações não substituem o controle do administrador sobre um proxy local ou a configuração de rede do serviço.

Em Compose, o hostname de outro contêiner não passa no guard de loopback. Uma instalação opcional precisa oferecer o serviço no mesmo namespace de rede do worker, sem portas públicas, com modelo previamente preparado e cloud desabilitado. O módulo não adiciona exceções para hosts internos nem realiza downloads automáticos.

## Uso e contratos

```python
from workers.llm import OllamaProvider, enrich_analysis

# Somente depois de configurar e verificar um servidor/modelo estritamente local.
provider = OllamaProvider("http://127.0.0.1:11434")
enriched = enrich_analysis(
    analysis,
    provider=provider,
    model="nome-do-modelo-local-ja-preparado",
    timeout_seconds=15,
)
```

`OpenAICompatibleProvider("http://127.0.0.1:11434/v1")` implementa o protocolo JSON compatível local. O administrador deve assegurar inferência offline nesse servidor; adaptadores genéricos não possuem uma prova universal de que o serviço não seja um proxy. A interface síncrona é usada no worker; a partir de um event loop, execute-a em thread, sem bloquear o loop. A ativação e os Settings pertencem ao orquestrador.

Ollama usa [`/api/chat`](https://docs.ollama.com/api/chat), `stream=False`, schema no campo `format`, temperatura zero, `think=False` e orçamento de geração. O compatível usa `/v1/chat/completions`, `response_format=json_schema` e `finish_reason='stop'`. Respostas são validadas localmente com Pydantic, seguindo o mecanismo de [structured outputs do Ollama](https://docs.ollama.com/capabilities/structured-outputs).

Cada avaliação deve conter exatamente os IDs requisitados, sem IDs repetidos, desconhecidos ou ausentes. Campos extras são rejeitados. O schema contém `candidate_id`, `hook`, `semantic`, `coherence`, `suggested_hook` opcional e de uma a três razões. Os três valores numéricos precisam ser finitos e estar em `0..1`; não são probabilidades calibradas ou previsões de viralização. Sugestões e razões são texto não confiável e não podem ser interpretadas como comandos, HTML ou instruções de ferramenta. O módulo não executa tools nem reescreve a fonte.

## Score e fallback integral

O enriquecimento modifica **somente** `metrics.semantic`. Os sinais determinísticos originais de hook, speech, audio, visual e standalone são mantidos exatamente. Os julgamentos de hook/coherence do LLM ficam em metadados e explicações; não substituem esses sinais nem criam outras contribuições de IA no score.

O perfil nominal versionado `local-llm-clip-score-v1` soma 1:

| Métrica | Peso nominal | Origem |
|---|---:|---|
| hook | 0,20 | Determinística |
| speech | 0,15 | Determinística |
| audio | 0,10 | Determinística |
| visual | 0,10 | Determinística |
| semantic | 0,20 | Julgamento IA local válido |
| standalone | 0,25 | Determinística |

Com sinais determinísticos ausentes, somente seus pesos observados são normalizados para 0,80; semantic conserva peso efetivo 0,20. O score é `round(100 * (0.80 * média_determinística_observada + 0.20 * semantic))`. `effective_weights` registra a redistribuição, `coverage` registra a soma nominal dos sinais presentes e `llm.missing_metrics` lista ausências. Na ausência completa de sinais determinísticos, nenhum score baseado apenas em IA é criado: a análise original é preservada.

Todos os lotes precisam ser válidos antes de qualquer score ser publicado. Se um lote falha, retorna a cópia integral dos candidatos da fase 3, com os mesmos scores, pesos, métricas, razões e flags de seleção. Apenas `analysis.llm` indica DISABLED/FALLBACK e seu código; nenhum resultado parcial substitui o baseline.

Quando aplicado, cada candidato registra baseline, ID, modelo configurado, provider, versão, motivos da IA e `is_ai_evaluation=true`. As razões determinísticas originais são preservadas e as razões da IA recebem identificação explícita. O texto reconhecido e os intervalos nunca são alterados.

`selection_recomputed=False` é explícito. O orquestrador deve refazer a seleção apenas depois de um enriquecimento aplicado, usando a duração total e o limite de clips reais. O módulo não infere duração total a partir do último candidato nem altera os critérios de overlap/diversidade.

## Limites e validação realizada

São aceitos até 384 candidatos, no máximo oito por lote, até 4 KiB UTF8 por candidato e 12 KiB de contexto JSON por lote. Textos excedentes não são truncados silenciosamente: ocorre fallback integral. A geração é limitada a 1.024 tokens, com contexto Ollama configurado para 16.384 tokens; a contagem exata de tokens depende do tokenizer do modelo e não é inventada. A resposta HTTP é limitada a 128 KiB; compressão de resposta não é aceita. Razões têm até 240 caracteres e hooks sugeridos até 160.

O prazo padrão de 15 segundos cobre a avaliação de todos os lotes; cada chamada recebe somente o tempo restante. Os adaptadores aplicam também timeout total assíncrono, sem retry automático. Serviço lento, sem modelo, sem schema compatível ou com saída incompleta preserva o perfil determinístico.

```powershell
python -m pytest tests/unit/test_llm.py tests/integration/test_llm_local.py
```

A validação utiliza exclusivamente dados fictícios. Os testes unitários comparam o score antes/depois, preservação de sinais, limites 80/20 com métricas ausentes, fallback sem sinais, schema, IDs e bloqueio remoto antes do transporte. A integração inicia somente seu próprio servidor HTTP em `127.0.0.1` com porta efêmera, sem logs de conteúdo, testa ambos os formatos de protocolo, proxies herdados ignorados, cloud, redirect, limite de saída e timeout. Esse servidor devolve respostas fictícias: **não é uma inferência LLM real**.

Em 02/10/2026, a execução conjunta desses testes terminou com **42 aprovados** e um aviso de depreciação do Starlette. `ruff check` e `ruff format --check` também passaram nos seis arquivos Python desta fase. Nenhum modelo Ollama foi instalado ou executado nesta validação.
