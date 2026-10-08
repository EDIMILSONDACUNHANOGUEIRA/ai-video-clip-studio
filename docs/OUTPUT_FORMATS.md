# Formatos de saída e layouts

A geração de cortes e cada revisão oferecem 9:16, 4:5, 1:1 e 16:9. As saídas são,
respectivamente, 1080×1920, 1080×1350, 1080×1080 e 1920×1080. O formato padrão é
9:16. Campos padrão são omitidos da configuração e das revisões para preservar
os documentos antigos e a idempotência.

`fit` mantém o vídeo inteiro sobre fundo preto. `fit_blur` mantém a mesma imagem
nítida no centro e preenche o fundo com uma cópia desfocada. `split` mostra o
recorte que acompanha o rosto no painel superior e a fonte inteira no inferior.
Este layout usa uma única fonte; não fabrica uma gravação de tela separada.
Na ausência de rosto detectável, o painel superior usa o centro da fonte.

Legendas ASS, medições das legendas inteligentes, projeção de pessoas, zoom,
marca d'água, B-roll e export com intro/outro recebem as dimensões escolhidas.
Recursos visuais autorizados continuam armazenados na forma vertical canônica;
durante o render, os outros formatos os ajustam com preservação da proporção.
Overlays animados legados são redimensionados para o novo canvas. A prévia usa
o mesmo grafo e redimensiona apenas a saída, mantendo a proporção e pixels pares.

Os testes reais usam material sintético, decodificam as saídas, verificam áudio,
duração, fontes, pixel do fundo/centro e integridade da origem. A comparação
de migração do formato padrão também é executada contra um MP4 anterior à mudança,
sem depender apenas de igualdade entre duas renderizações do código novo.
