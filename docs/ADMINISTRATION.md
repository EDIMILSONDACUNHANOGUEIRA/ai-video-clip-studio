# Administração auditada

A preparação comercial usa contas confirmadas no modo cloud. `STUDIO_ADMINISTRATION_ENABLED`
é falso por padrão; o operador local e seus projetos permanecem no fluxo atual.
O acesso é `/administracao`, com autenticação, papel `admin` confirmado e checagem no servidor
em cada operação. Uma conta comum continua recebendo 404 ao acessar projetos de outra conta.

O painel oferece usuários, criação de contas não confirmadas, bloqueio, papel, concessão de
plano/limites, configuração de planos, projetos e cortes, download temporário e campanhas.
Inspeções de outra conta exigem justificativa, com registro da pessoa operadora e ação.
Senhas, credenciais, corpos de webhooks e tokens de download não entram na auditoria.
O último administrador confirmado/ativo não pode ser removido, nem pode bloquear seu próprio
acesso. Alterações de papel/bloqueio invalidam sessões por epoch. A concessão manual não substitui
uma assinatura gerenciada pelo provedor: use o fluxo de cobrança correspondente.

As consultas paginam usuários e auditoria com limite máximo de 100. A inspeção de projetos/cortes
é limitada; não se trata de uma API para varrer ou exportar toda a base. URLs de download exigem
auditoria e uma sessão do administrador que as solicitou e respeitam expiração da mídia.

Métricas financeiras conservam moeda e centavos. MRR usa assinaturas pagas ativas com período
vigente; testes gratuitos, contratos vencidos e valores desconhecidos não viram receita.
Reembolsos são deltas conciliados para evitar dupla contagem. Custos de CPU/GPU exigem estimativas
do operador e, quando ausentes, aparecem indisponíveis. Churn usa a coorte de assinaturas existente
no início do mês e encerramentos confirmados; sem histórico suficiente, não exibe percentual.
Visitas são eventos consentidos por dia; não representam todos os visitantes do site.

As funcionalidades não configuram domínio, SMTP, CAPTCHA, preço Stripe nem hospedagem.
Esses valores precisam ser definidos pelo proprietário antes de ativar o modo cloud.
