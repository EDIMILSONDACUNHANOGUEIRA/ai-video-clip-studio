# Decisão da fase 6: manter FFmpeg e ASS

Data: 03/10/2026. Decisão: não instalar Remotion nesta entrega.

O renderer existente já entrega legendas alinhadas, destaque de palavras, zoom,
transições discretas, música, SFX e recursos visuais locais com duração verificável.
O requisito atual não inclui gráficos complexos cuja implementação em React
compense um segundo renderer e um processo Chromium.

Adicionar Remotion exigiria validar uma versão compatível com Next 16, React 19
e Node 24, isolar o navegador, medir memória e latência, bloquear rede durante o
render e revisar licença e telemetria. Nenhuma compatibilidade ou vantagem de
desempenho foi demonstrada por PoC; não apresentamos essa integração como pronta.

A licença do projeto Remotion tem condições próprias para uso comercial; não é
equivalente a escolher MIT para este aplicativo. A documentação oficial separa
licenciamento e telemetria:

- https://www.remotion.dev/docs/license
- https://github.com/remotion-dev/remotion/blob/main/LICENSE.md

Reavaliar quando houver necessidade concreta de infográficos animados, títulos
com composição complexa ou templates React reutilizáveis. A futura PoC deve usar
assets sintéticos locais e comparar pixels, duração, sincronismo, tempo e memória
com o renderer atual. O LLM continuará limitado a efeitos tipados, sem executar
componentes, JavaScript ou filtros gerados livremente.

O código do aplicativo permanece privado; nenhuma licença foi atribuída ao projeto.
