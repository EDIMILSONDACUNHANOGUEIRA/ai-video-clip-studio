# Controles de importação por link

`STUDIO_VIDEO_IMPORTS_ENABLED=false` desativa a admissão de novas importações na
API e faz o worker recusar downloads ainda na fila com `VIDEO_IMPORTS_DISABLED`.
O padrão `true` preserva o comportamento existente. A variável está no Compose
e deve ser aplicada à API e ao download_worker ao atualizar a configuração.

A flag é lida na inicialização dos serviços; não interrompe instantaneamente um
processo que já começou com a configuração anterior. Para downloads em andamento,
use Cancelar no painel de jobs. Checkpoints e heartbeat invalidam a execução;
o monitor encerra seu grupo de subprocessos e o fencing impede a publicação.

O transporte exclusivo aceita HTTPS na porta 443, rejeita todos os endereços
privados/loopback/link-local resolvidos e repete a validação em cada redirect.
A conexão usa o IP já validado, com TLS verificando o hostname. O runner não
carrega plugins, configurações pessoais, file URLs nem componentes remotos.

O prazo total inclui extração, JavaScript e merge. Há limites de bytes recebidos,
arquivos temporários, duração declarada e tamanho final. Vídeos importados seguem
em quarentena até a preparação validar a mídia. Esses controles não substituem
uma política de egress e cotas da infraestrutura em uma implantação cloud.
