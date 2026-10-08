# Pacotes por categoria

Os onze pacotes são opcionais. `GET /v1/editor/category-packages` descreve fontes,
legendas, formato, enquadramento, duração, ritmo, zoom e música. A configuração
resolvida é salva no job antes do envio ao worker (`category-packages-v1`).

Use `category_package: {category: "podcast", overrides: {font_family: "Anton"}}`
no POST de geração de cortes. Os campos são validados. Ajustes explícitos de
legenda/formato/enquadramento e `auto_edit_options` têm prioridade. A duração
vale somente para esse job; o projeto não é modificado. A remoção de pausas,
efeitos sonoros e transições continuam dependendo dos controles e da revisão.

Música automática seleciona somente arquivos próprios autorizados. Sem um recurso
elegível, o som original é preservado. Split usa duas composições do mesmo vídeo.
Os pacotes não garantem que efeitos sejam aplicados em cenas inelegíveis.
