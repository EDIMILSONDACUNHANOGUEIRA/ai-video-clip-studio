# Planos e retenção — Parte D

## Comportamento e ativação

O modo local mantém os arquivos e a renderização histórica. Comercial, pagamentos e retenção
entram desligados por padrão; nenhuma política é aplicada retroativamente aos vídeos existentes.
Não há preço inventado ou chave de produção no código. A preparação local não faz cobrança real.

Em uma implantação de contas segura, `STUDIO_COMMERCIAL_ENABLED=true` ativa as regras comerciais.
Free admite três fontes distintas para geração de cortes nos últimos 30 dias. Reprocessar ou editar
a mesma fonte admitida nesse período não gasta uma quarta unidade; trabalho admitido que falha
também conta, para limitar abuso. Essa admissão acontece sob o mesmo bloqueio da conta que as demais
cotas. Admin ignora cotas de plano. Limites técnicos de tamanho, segurança e execução continuam.
A decisão de marca d'água é produzida pelo servidor, não pelo formulário do usuário.

Pro e Studio usam os limites configurados nas tabelas existentes `plans` e `user_quotas`. O preço é
um Price ID do provedor, configurado pelo operador depois da escolha do dono. Uma alteração manual
de plano não modifica uma assinatura paga ativa; a troca precisa passar pelo fluxo de cobrança.

## Stripe exclusivamente em teste

Ativação adicional: `STUDIO_BILLING_ENABLED=true`, `STUDIO_STRIPE_TEST_SECRET_KEY` com uma chave
`sk_test_`, `STUDIO_STRIPE_WEBHOOK_SECRET`, `STUDIO_STRIPE_PRO_PRICE_ID`,
`STUDIO_STRIPE_STUDIO_PRICE_ID` e `STUDIO_PUBLIC_BASE_URL`. Secrets entram somente no `.env` privado
ou no gerenciador de segredos. Chaves live e respostas `livemode=true` são recusadas.

O painel `/planos` abre Checkout hospedado. O aplicativo nunca recebe cartão ou CVV e não envia o
e-mail da conta na criação do cliente: o vínculo é um identificador opaco interno. A versão REST
é fixada em `2025-02-24.acacia`; isso inclui o parâmetro `coupon` na criação de promotion codes.
Não instalar uma SDK adicional nem alterar os arquivos de lock é necessário.

Rotas autenticadas:

- `GET /v1/billing`: configuração pública do plano e estado da própria assinatura.
- `POST /v1/billing/checkout`: plano permitido, UUID de comando e cupom opcional vinculado ao cliente.
- `POST /v1/billing/portal`: gerenciador hospedado do próprio cliente.
- `POST /v1/billing/cancel`: cancela a renovação; mantém o período já pago até o término.
- `POST /v1/billing/change`: troca um item, faturando a diferença com alteração pendente caso não paga.

O redirecionamento de sucesso não concede plano pago. `POST /v1/billing/webhook` é a única exceção de
autenticação/Origin/CSRF da cobrança: valida HMAC-SHA256 do corpo original, tolerância de 300 segundos,
modo teste, tamanho máximo e ID de evento. Um evento processado tem ID único. Falhas de conciliação
revertem a transação e ficam disponíveis para a nova tentativa do provedor.

Sob o bloqueio da conta, a conciliação lê a assinatura, a última fatura e a cobrança diretamente do
provedor. Eventos atrasados não restauram o plano antigo. Só assinatura ativa, fatura paga, período
vigente e preço reconhecido concedem plano pago. Falha de pagamento, trial não pago, cancelamento
efetivo, período vencido ou estorno integral da cobrança corrente revogam essa concessão.
Estorno parcial é registrado no financeiro e preserva o serviço ainda pago. Um reembolso de ciclo
antigo não derruba automaticamente uma nova mensalidade paga. Valores financeiros são inteiros em
centavos e separados por moeda; eventos cumulativos de reembolso entram apenas pela diferença.

Dois checkouts simultâneos da mesma conta são serializados. Um checkout aberto é reutilizado, e uma
assinatura nova após cancelamento só substitui o vínculo antigo a partir do checkout pago e verificado.
Excluir uma conta exige confirmar antes o cancelamento da assinatura de teste; erros não devem
deixar uma cobrança órfã sem vínculo de propriedade. Um checkout aberto também é encerrado antes
da exclusão. Se ele acabou de ser concluído, a nova assinatura confirmada precisa ser cancelada;
uma corrida ou falha nessa confirmação mantém a conta disponível para uma nova tentativa.
O frontend reutiliza o UUID do mesmo comando após erro de resposta. Clientes externos também
precisam preservar esse UUID ao repetir uma ação cujo resultado não foi recebido.
O período pago não é prolongado indefinidamente
se um webhook faltar: a admissão usa a data de término já confirmada.

Cupons de retorno são criados em teste: desconto limitado, `duration=once`, cliente específico,
`max_redemptions=1`, expiração definida e comandos idempotentes. O checkout confere esse vínculo e
aplica `discounts[0][promotion_code]`; um código apresentado visualmente não basta.
As ações autenticadas de cobrança são limitadas a dez solicitações por conta/hora; se o Redis não
conseguir conferir esse limite em cloud, a ação é recusada. O webhook assinado não usa esse contador.

Referências primárias: [Checkout](https://docs.stripe.com/api/checkout/sessions/create),
[webhooks](https://docs.stripe.com/webhooks),
[troca de assinatura](https://docs.stripe.com/api/subscriptions/update),
[expiração de Checkout](https://docs.stripe.com/api/checkout/sessions/expire),
[promotion codes](https://docs.stripe.com/api/promotion_codes/create),
[testes oficiais](https://docs.stripe.com/testing).
Pix não foi forçado em uma assinatura recorrente: habilitação de método depende de suporte do
provedor ao fluxo escolhido. A integração preparada usa cartão em Checkout de teste.

## Retenção opt-in para objetos novos

`STUDIO_RETENTION_ENABLED=true` registra os objetos novos na mesma transação da publicação;
fontes expiram em 48 horas e artefatos em 7 dias. Cada registro contém dono, projeto, recurso, chave
imutável, hash, tamanho e vencimento. Reiniciar a aplicação não registra ou expira acervos anteriores.
Para fontes, o marcador interno `new_publication=True` só é fornecido no primeiro upload concluído
ou na primeira publicação do download. Validar novamente ou renderizar uma fonte histórica depois
de ativar a política preserva essa fonte; somente os novos resultados recebem prazo.

`STUDIO_RETENTION_DELETE_ENABLED` também começa falso. A manutenção informa o que expirou; remoção
efetiva exige essa configuração explícita e execução habilitada. Nenhuma exclusão foi aplicada aos
vídeos do operador para desenvolver esta etapa.

Antes de remover um objeto, a rotina confere propriedade, chave, tamanho, SHA-256 e ausência de jobs
em andamento ou lease de exportação. Objetos modificados são preservados para investigação.
Um original expirado é marcado indisponível; seus cortes sobrevivem até o prazo próprio. O registro
do banco conserva os valores históricos, e armazenamento já removido deixa de contar na cota.
Arquivos ausentes por uma tentativa anterior não tornam o retry destrutivo.

A aplicação executa manutenção periódica quando o dispatcher está habilitado. Também existe:

```text
python -m backend.cli.commercial_daily            # somente relatório
python -m backend.cli.commercial_daily --execute  # respeita switches explícitos
```

O agendamento externo diário deve usar a segunda forma apenas depois da ativação pelo operador.
Até 24 horas antes do vencimento, o aviso transacional em português entra na fila de e-mail;
envio recusado pelo broker pode ser tentado novamente. Caixa de entrada real depende do serviço
de e-mail configurado. Como o job não toca os arquivos existentes, ligar o agendamento isolado não
gera uma migração silenciosa do acervo.

`GET /v1/retention` mostra apenas recursos da conta, sem chaves de armazenamento. O botão "baixar
tudo" prepara `POST /v1/retention/projects/{id}/bundle`, aplicando limites de 500 objetos e 2 GiB por
padrão. A resposta oferece um link assinado de 60 segundos. `GET /v1/retention/bundles/{token}` exige
a mesma sessão proprietária e transmite ZIP64 em blocos de 64 KiB; não cria arquivo temporário nem
acumula todos os vídeos na memória do navegador. Exportações recebem lease de seis minutos, e o
stream tem orçamento de cinco minutos. Um hash divergente interrompe o arquivo ZIP incompleto.
Preparar e baixar o pacote têm contadores separados de seis solicitações por conta/hora, com recusa
quando o Redis não está disponível em cloud. Downloads já assinados também conferem a expiração.

## Armazenamento de nuvem

Downloads administrativos usam uma rota dedicada com justificativa e auditoria, além de URL
assinada que dura no máximo 300 segundos. Revogar o papel ou desativar a conta invalida as sessões
antigas pelo `session_epoch`. A URL já emitida é uma capacidade temporária: não existe revogação
individual imediata dela, especialmente no S3; sua concessão termina no prazo curto configurado.
No armazenamento local, o download ainda exige a sessão do proprietário indicado na assinatura.

O exemplo `retention-lifecycle.example.json` começa desativado e limita sua abrangência a um novo
prefixo reservado. Não aplicar uma expiração global no bucket nem reutilizar esse prefixo para
objetos históricos. O app mantém a decisão de vencimento no banco e não envia esta configuração
a nenhum provedor durante a preparação local.

O exemplo é uma defesa futura de limpeza de órfãos, com folga em relação aos prazos do aplicativo:
o banco encerra acesso em 48 h/7 d, respeitando jobs em andamento; a regra de bucket é mais longa.
A implantação precisa preparar esse prefixo/objetos elegíveis e garantir que não haja trabalho
retido além da folga antes de ativar o lifecycle. Sem isso, manter a regra desativada e usar a
manutenção com fencing no banco. S3 expira por calendário do serviço, não com precisão de 48 horas.

## Validação e pendências

Os testes cobrem chaves live, assinatura alterada/velha/futura, repetição, eventos fora de ordem,
vínculos entre contas, conciliação paga/falha/estorno, múltiplos itens, limites de resposta,
checkouts simultâneos, cupom por cliente, cancelamento antes da exclusão, período vencido,
retenção dry-run, aviso, jobs ativos, hashes, ZIP, links e tentativa de acesso por outra conta.
Há teste de concorrência com PostgreSQL real e teste visual do painel.

Os testes do provider usam transporte HTTP simulado sem cobrança. O fluxo com cartões oficiais em
Stripe Sandbox, Portal habilitado e webhook real depende das chaves de teste e dos Price IDs ainda
não fornecidos; não foi executado e não se confunde com a suíte offline. A publicação final depende
de domínio/hospedagem, escolhidos pelo dono depois desta preparação local.
