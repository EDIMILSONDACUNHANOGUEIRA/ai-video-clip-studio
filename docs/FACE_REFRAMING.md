# Enquadramento por rosto

O renderer recebe o detector MediaPipe já configurado no worker, com pesos
locais verificados por SHA-256 e isolamento de rede explicitamente atestado.
Não baixa modelos. A inferência ocorre em processos isolados de até oito imagens,
com os mesmos limites de tempo, memória e protocolo do módulo de visão existente.
Até 64 amostras do trecho são analisadas. Falhas do detector usam o Haar verificado.

ByteTrack associa caixas de rosto entre amostras. O rosto escolhido não é trocado
por outro maior enquanto a associação anterior puder ser mantida. Só observações
medidas movem o corte; previsões do Kalman não são tratadas como detecção. Ao perder
o rosto, o enquadramento espera 2,5 segundos e retorna lentamente ao centro. Um corte
de cena reinicia a associação. Sem SciPy, usa a preferência por área e proximidade.

São associações anônimas de amostras, não reconhecimento de identidade. Cruzamentos,
oclusões e intervalos longos entre amostras podem perder a associação. Nos trechos
longos, o teto de 64 amostras reduz a frequência; a prévia deve ser revisada.
