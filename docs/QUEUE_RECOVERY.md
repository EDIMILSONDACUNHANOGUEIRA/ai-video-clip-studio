# Fila, retomada e pedidos repetidos

A instalação local usa um worker com concorrência 1. Enquanto um vídeo é
processado, os outros pedidos aguardam na fila. O tamanho e a duração da mídia,
a quantidade de cortes e os recursos disponíveis afetam o tempo necessário.

Se o Docker ou o worker parar durante uma tentativa, seu prazo de atividade
pode expirar. O banco registra `LEASE_EXPIRED` e recoloca o pedido na fila
quando ainda existem tentativas disponíveis. Isso não equivale a uma falha
definitiva. O worker continua usando as proteções existentes contra entregas
duplicadas e publicação por uma tentativa vencida.

## Comportamento da interface

- Um pedido aguardando nova tentativa aparece como **Na fila para retomar**.
  O percentual preservado é identificado como o último progresso registrado;
  ele não significa que a tentativa nova já começou.
- Uma interrupção recuperável recebe uma mensagem informativa. Falhas
  definitivas continuam exibindo o alerta e o código de diagnóstico.
- **Gerar cortes** fica desabilitado enquanto o vídeo selecionado já possui
  uma geração na fila ou em andamento. O bloqueio é recuperado dos jobs ao
  abrir o projeto e também preserva o reconhecimento de um pedido recém-criado
  caso uma consulta anterior retorne dados ainda desatualizados.
- Outros vídeos e novas renderizações do editor não são confundidos com uma
  geração ativa do vídeo selecionado. Após conclusão ou falha definitiva,
  uma nova geração pode ser solicitada.

Essas proteções pertencem à interface desta instalação. Elas não introduzem
deduplicação adicional na API, nem cancelam pedidos existentes. Configurações,
limites, seleção de trechos, cálculos de score e regras de retry permanecem
como estavam.

## Validação executada em 2026-10-03

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

