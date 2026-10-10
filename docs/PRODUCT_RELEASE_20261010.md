# Validação da entrega — 10 de outubro de 2026

Esta entrega reúne a edição por momentos, a administração e os recursos comerciais opcionais sobre a base de contas, isolamento e importação de links. A instalação local foi atualizada preservando suas configurações privadas e seus dados existentes.

## Comportamento entregue

- DirectorAgent, registro de ferramentas e ReviewerAgent trabalham com planos tipados, limites de operações, bloqueios do usuário e histórico de revisões.
- A edição por momentos acrescenta sugestões por categoria e efeitos com timestamps: zoom, replay, transições, palavras em destaque, reações, progresso e bipe. Os controles começam desligados e permitem revisar as decisões.
- O modelo textual local orienta decisões com a transcrição e as evidências disponíveis. A inferência visual exige um modelo de visão próprio; não é atribuída ao Llama textual.
- O modo cloud oferece administração de contas, planos, cotas, auditoria e downloads de suporte com justificativa. O modo local continua disponível.
- Cobrança de teste, exportação ZIP, campanhas com consentimentos separados e retenção são opcionais. Objetos históricos não recebem expiração retroativa.
- A API carrega sem as dependências pesadas de inferência. Os serviços têm reinício automático, filas separadas e limites de recursos.

Detalhes de configuração: [edição](MOMENT_EDITING.md), [administração](ADMINISTRATION.md), [cobrança e retenção](COMMERCIAL.md), [campanhas](MARKETING.md).

## Verificações executadas

Os grupos abaixo se sobrepõem; seus totais não devem ser somados.

| Verificação | Resultado observado |
| --- | --- |
| Suíte unitária Python em imagem local, sem rede | 1.846 testes passaram; 1 teste opcional de backup PostgreSQL foi ignorado |
| Suíte frontend | 684 testes passaram em 43 suítes |
| TypeScript e build de produção Next.js | Sem erros; build concluído |
| Ruff e diferenças Git | Verificações concluídas sem erros |
| PostgreSQL: concorrência comercial e campanhas | 6 testes passaram em banco fictício isolado |
| Momentos com FFmpeg real | 25 testes passaram; renderizações de gameplay, podcast e vlog verificadas |
| Navegador Chrome em HTTPS, contas fictícias | 15 verificações passaram, incluindo administração, consentimentos e descadastro |
| Ollama Director com `llama3.2:1b` real | Duas decisões válidas aplicadas em 37,35 segundos; MP4 aprovado pela revisão técnica |
| API HTTPS → outbox → Celery → MP4 | Um job concluído em 81,87 segundos; nova revisão com duas legendas, efeitos de podcast e um SFX confirmado no áudio; download e versão anterior conferidos |
| RIFE local existente | Dois frames intermediários gerados em uma prévia curta |
| Avaliação de momentos pelo Ollama | A chamada excedeu o orçamento de 15 segundos; nenhuma avaliação parcial foi aplicada e o fallback funcionou |
| Preservação da instalação | Colunas e dados históricos e arquivos de mídia existentes conferidos por hashes e preservados após a migração |
| Aplicativo instalado | Web respondeu HTTP 200, API retornou `ready`, login local e listagem de projetos funcionaram |

As verificações de mídia mediram alterações de pixels, presença de legendas e frequência de efeitos sonoros em fontes fictícias. No teste pela API, podcast foi escolhido explicitamente e o Director aplicou dois destaques; os demais efeitos vieram do catálogo e das regras dessa categoria. A revisão é técnica e não certifica qualidade estética ou precisão de todas as decisões semânticas. A transcrição sintética usada em testes de edição não comprova reconhecimento de fala nem classificação automática de categoria.

## Configurações e integrações pendentes

- Hospedagem, domínio e preços dependem da escolha do operador. A entrega está preparada e validada localmente.
- Stripe e CAPTCHA foram verificados por contratos/fixtures locais; pagamentos e provedores externos reais não foram executados nesta validação. E-mails de teste foram enviados apenas ao Mailpit.
- Pyannote aguarda pesos locais autorizados. A visão dos momentos permanece desativada até configuração e validação de um modelo próprio.
- Um orçamento curto pode acionar fallback do Ollama. O registro de execução distingue decisões aplicadas de sugestões heurísticas e falhas de inferência.
- Cobrança, campanhas, administração e retenção permanecem desligadas por padrão; nenhuma expiração ou exclusão de mídia existente foi executada nesta entrega.

O repositório contém código, testes, documentação, recursos incorporados e avisos de licença. Credenciais, configurações da instalação, vídeos do operador, pesos de modelos, bancos, backups e evidências privadas permanecem fora do Git. O projeto é privado e sua licença própria ainda não foi definida.
