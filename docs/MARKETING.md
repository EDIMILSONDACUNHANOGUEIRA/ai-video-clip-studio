# Campanhas e consentimento

`STUDIO_MARKETING_ENABLED=false` é o padrão. A execução exige cloud, preparação comercial,
cobrança Stripe de teste e e-mails configurados. Nenhuma campanha ou consentimento é criado
automaticamente durante migrações. A conta escolhe separadamente receber ofertas e permitir
estatísticas; ambos começam desmarcados. E-mails de segurança da conta são independentes.

Campanhas usam assunto/texto limitado, sem HTML, links externos ou expressões. Somente
`{discount}`, `{code}` e `{expires}` são substituídos. O administrador precisa justificar
criação/alteração. Os padrões são 14 dias sem atividade, 30% de desconto e validade de 7 dias.
O cupom é de uso único, vinculado ao cliente confirmado e desconta uma vez. Isso é preparação
em modo de teste, não autorização para cobrar valores reais ou enviar mensagens externas.

A atividade operacional registra no máximo uma atualização em cinco minutos, por interação
ou retorno à página visível. Não coleta movimentos do player, IP, navegador ou histórico de
teclas. As visitas opcionais usam identificador aleatório transformado por HMAC diário;
nenhum evento é registrado após revogação do consentimento no servidor.

Links de oferta e descadastro carregam capacidades com propósito separado no fragmento.
O navegador remove o fragmento e envia POST com Origin verificado. Eles não aparecem nas
queries ou em logs do servidor. Um link de descadastro continua funcionando após expirar a
oferta. Uma mensagem já enfileirada pode estar em trânsito quando o consentimento é revogado.

Uma oferta durável por campanha/conta protege contra execução simultânea e repetições de
criação do cupom. O broker e o SMTP usam entrega ao menos uma vez: a janela de falha entre
aceitar uma mensagem e confirmar a transação pode duplicar uma mensagem. Não há garantia
de envio exatamente uma vez. O painel distingue enfileirada de recebida: não há prova de entrega
na caixa postal nem rastreamento invisível de abertura. Abertura significa visitar a página
da oferta; clique exige ação explícita. Conversão exige resgate confirmado pelo provedor,
cliente correspondente e consentimento de estatísticas ainda vigente.

A exportação da conta inclui preferências, atividade, ofertas e resumo da assinatura, sem
capacidades ou senhas. Na exclusão confirmada, cobranças e checkouts pendentes devem ser
encerrados antes de desativar a conta; falhas do provedor preservam a conta para nova tentativa.
A purga remove ofertas, preferências, atividade e vínculo de cobrança. Deltas financeiros
sem vínculo pessoal e registros de uso anônimos permanecem separados.
