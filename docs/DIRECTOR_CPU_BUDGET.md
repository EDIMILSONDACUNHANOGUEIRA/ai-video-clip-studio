# Orçamento CPU e transporte do Director


A aceitação isolada com fala fictícia concluiu os renders, mas o Ollama caiu em `LLM_TIMEOUT` no limite anterior de 60 segundos. Uma medição sem inferência reconstruída dos artefatos originais do teste encontrou 5.922 bytes no request do corte podcast: 4 segmentos e 49 palavras. O transporte com tabelas de palavras e frames mede 4.257 bytes, redução de 28,12%. São bytes UTF-8; essa medida não comprova redução equivalente em tokens ou tempo de inferência.

Somente `_structured_messages()` compacta uma cópia para o transporte: `columns` nomeia os campos de cada linha em `rows`. O texto completo de cada segmento, texto literal das palavras, índices originais esparsos, flags de alinhamento, valores de brilho, rostos, motivos e tempos visuais permanecem disponíveis. Tabelas só substituem listas quando economizam bytes; campos desconhecidos ou valores nulos explícitos são preservados sem conversão. Não há arredondamento, seleção de palavras-chave ou truncamento. O request canônico continua alimentando a grammar de saída, as regras e a validação das referências; o Understanding salvo permanece intacto. O limite de contexto de 12 KiB continua verificado antes da compactação.

`STUDIO_DIRECTOR_TIMEOUT_SECONDS` passa a ter padrão **120 segundos**, teto **180 segundos**. Na tarefa de edição o orçamento efetivo continua sendo o menor entre essa configuração, o limite de análise e o prazo restante do job; análise mantém seu padrão de 120 segundos e o job mantém 3.600 segundos. Aumentar o teto configurável não amplia esses limites nem o lease. O prazo do provider só aceita até 180 segundos para saída estruturada de edição; avaliação semântica/scoring permanece limitada a 60 segundos. Configurações privadas existentes não são sobrescritas; um valor explícito anterior continua valendo.

O contexto Ollama permanece em 16.384 tokens, com 256 tokens máximos de resposta, duas threads quando configuradas e `keep_alive=0s`. Reduzir o contexto sem contagem real de tokens pode truncar o prompt; manter essas opções evita comprometer transcrições completas. Os checks locais/cloud, bloqueio de rede externa e redirects e fallback determinístico continuam aplicados.

Os testes cobrem reconstrução exata do transporte, imutabilidade, índices esparsos, alinhamento parcial, texto completo que difere das palavras, metadados desconhecidos, contexto excessivo, budgets 120/180/181 e scoring acima de 60 rejeitado. O resultado real do modelo após a atualização deve ser registrado separadamente; esta medição não executou inferência nem usou projetos pessoais.

## Catálogo indexado e probe real — 04/10/2026

Após o timeout de 120 s na tentativa da revisão fictícia 5, o transporte Ollama passou a representar os até quatro recursos do catálogo por `catalog_index`. O snapshot do servidor valida IDs únicos, tipo/tópico e índices elegíveis; somente um ordinal desse snapshot pode ser convertido de volta no ID canônico. A resposta restaurada continua passando pelo schema Pydantic, grounding e budgets originais. O plano salvo e a interface conservam o ID/checksum reais; não recebem ordinais reutilizáveis entre pedidos.

O provider também remove definições inalcançáveis da grammar após restringir as alternativas permitidas. A medição desse caso encontrou grammar de **1.231 bytes**, cerca de **56,4% menor** que a anterior. O contexto canônico permaneceu em **6.233 bytes**; o request de transporte mediu **4.533 bytes**. Nenhuma transcrição foi truncada, nenhuma segunda inferência foi acrescentada e os limites continuam 120 s / 256 tokens / duas threads / contexto 16.384 / `keep_alive=0s`.

Um **probe único real** com `llama3.2:1b`, contexto fictício e provider de fonte somente leitura retornou duas sugestões válidas — `creative_preset` e `visual_asset` — em **37,159584 s**. Houve uma chamada `/api/chat`, nenhum retry e nenhum job criado; o request canônico ficou intacto. O tempo é uma observação, não uma comparação controlada nem prova de que a redução da grammar causou a diferença frente ao timeout anterior.

**153 testes focados e Ruff passaram** após essa alteração. A suíte completa posterior passou em **1088 testes Linux, um skip e um aviso, 267,72 s**; o skip PostgreSQL opt-in foi executado separadamente no host. Log da suíte (registro local não incluído). Build e aceite instalado da interface são gates separados ainda pendentes neste registro. O probe valida transporte/restauração/saída do modelo; não renderiza nem comprova execução das duas sugestões ou atualização do ambiente principal.

Evidências: resultado do probe (registro local não incluído), resposta canônica restaurada (registro local não incluído) e resposta no transporte (registro local não incluído).
