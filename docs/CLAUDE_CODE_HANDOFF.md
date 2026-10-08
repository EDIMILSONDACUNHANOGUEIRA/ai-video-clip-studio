# Integração das melhorias do editor

Base: os commits `8322826`, `441d695` e `c02f7a1` do Claude foram mantidos.
As mudanças posteriores foram implementadas em branches de trabalho isoladas.

## Recursos

- Fontes: licença OFL incluída no pacote Python, verificação por hash e teste com
  libass real nos quatro estilos novos. Seletor de fonte e prévia representativa
  no editor usam os mesmos arquivos verificados.
- Saída: 9:16, 4:5, 1:1 e 16:9; fundo desfocado e composição dividida do mesmo vídeo.
  Dimensões propagadas para legendas, efeitos, branding e revisão técnica.
- Produtor: opt-in, transcrição completa por blocos/tópicos, sete rubricas editoriais,
  áudio medido, diversidade de temas, ausência de sobreposição e sugestões de título,
  gancho e hashtags. Falha do Ollama preserva atomicamente a seleção determinística.
- Pacotes: onze categorias, snapshot na fila e controles manuais prioritários;
  idempotência distingue escolhas explícitas e não depende da versão do catálogo.
- Rosto: MediaPipe com pesos locais verificados e inferência isolada em lotes de oito
  quadros, Haar como alternativa e associação anônima ByteTrack. A escolha inicial
  considera persistência para evitar falsos positivos; perda mantém a espera de 2,5 s.
- Download: destinos HTTPS públicos com IP fixado após validação, limites e
  cancelamento existentes; nova flag `STUDIO_VIDEO_IMPORTS_ENABLED` na API/worker.

## Compatibilidade e operação

Pacotes, produtor e formatos novos exigem escolha explícita. O modelo tiny de
transcrição foi preservado. Pyannote continua dependente dos pesos locais a serem
fornecidos pelo operador. Nenhuma credencial, vídeo, transcrição ou evidência
privada de teste acompanha o código.

O teste comparativo do render padrão 9:16 usa hash do MP4 antes/depois. Os testes de
fontes decodificam o vídeo e verificam a seleção real do libass. Os testes dos pacotes
incluem ajustes manuais, revisões, flags falsas e retry após mudança de versão.

Revisão do download: inspeção estática do transporte, runner e callers não encontrou
vulnerabilidade confirmada no escopo. Isso não comprova egress de uma instalação
cloud nem substitui análise das dependências. A flag é lida ao iniciar os serviços;
downloads já em execução continuam sujeitos ao cancelamento individual.

Ollama com 1B foi exercitado localmente em transcrição fictícia com produtor aplicado.
Rubricas expressam potencial editorial; não há garantia de qualidade ou viralização.
Associe a revisão visual humana à prévia, especialmente em oclusões/cruzamentos e
vídeos longos, cujo teto de 64 quadros reduz a frequência do rastreamento.

## Validação da versão consolidada

- Suite inicial do backend: 1.634 testes unitários aprovados; um teste PostgreSQL opt-in foi omitido
  nessa execução. PostgreSQL real e modo cloud foram testados separadamente.
- Frontend: 557 testes aprovados e TypeScript sem erros; build de produção concluído.
- Mídia: 46 testes com FFmpeg real aprovados. O MP4 padrão 9:16 implícito e explícito
  manteve o mesmo SHA-256. Rastreamento também foi exercitado em vídeo local de
  pessoa gesticulando e em fixture pública; essas mídias privadas não são versionadas.
- Regressões finais: 122 testes de jobs, importações, pacotes, edição, modo cloud e
  PostgreSQL real aprovados. Ruff dos módulos envolvidos aprovado.
- API leve: catálogo de onze pacotes e templates respondeu sem NumPy/SciPy instalados.
- Navegador: login, cookie HttpOnly, seleção de pacote, fontes, desktop e celular
  aprovados, sem erros de página nem overflow horizontal no cenário testado.
- Stack isolada: geração e revisão automática de podcast e gameplay concluídas,
  quatro MP4s H.264/AAC decodificados integralmente. Ajustes manuais 1:1 e 4:5,
  fontes e dimensões das legendas foram preservados.

O Director aplicou a resposta real do Ollama no podcast. No gameplay, o modelo 1B
atingiu o timeout de 180 segundos e a edição foi concluída pela alternativa
determinística; isso não comprova inferência bem-sucedida para todas as categorias.
Propostas de destaque sem palavra alinhada foram recusadas. A fixture sintética não
contém pessoas e não serve para comprovar posicionamento semântico de legendas.
Os onze pacotes têm cobertura de contratos; somente dois foram exercitados ponta a
ponta nessa rodada. Não há promessa de qualidade estética automática.

## Revisão técnica dos novos formatos

A inspeção visual encontrou uma validação antiga que ainda exigia 1080×1920 nas
saídas quadradas e 4:5. O gate final agora usa o formato configurado; o pipeline
profissional recebe o canvas solicitado. Dimensões incorretas continuam causando
FAIL. Relatórios anteriores são preservados, e a correção vale para novos renders.

Validação adicional: 85 testes unitários e 19 testes com FFmpeg real aprovados,
incluindo os quatro formatos, prévias e revisão profissional. Novas revisões dos
clips fictícios de podcast e gameplay passaram no gate final e na revisão
profissional em 1080×1080 e 1080×1350. Os hashes de todos os 26 artefatos anteriores
e as quatro revisões anteriores permaneceram idênticos. A associação de rostos
também passou nos três testes após a formatação dos arquivos novos.
