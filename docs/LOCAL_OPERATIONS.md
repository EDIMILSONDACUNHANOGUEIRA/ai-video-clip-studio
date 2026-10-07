# Acesso, recuperação e armazenamento local

Esta etapa melhora a operação do Studio nesta máquina: orientações de primeiro acesso, diagnóstico de conexão, recuperação da interface e acompanhamento do armazenamento. A seleção de cortes, o Clip Score, o processamento de mídia e as revisões existentes mantêm suas regras.

## Entrar e recuperar a conexão

1. Na raiz do aplicativo, execute `.\Iniciar-Studio.ps1`.
2. Abra o Studio em `http://127.0.0.1:3000`.
3. No primeiro acesso, abra o arquivo privado `.env` da instalação e copie somente o valor de `STUDIO_LOCAL_API_TOKEN` para o campo **Token local**. Não compartilhe nem versione esse valor.

O próprio formulário explica esses passos em **Como acessar pela primeira vez**. O token é descartado do estado do formulário após o envio; a sessão usa o cookie existente.

**Verificar serviços** consulta uma rota fixa de readiness da API. O resultado informa somente se API, banco e fila estão disponíveis; não garante que um worker tenha terminado uma tarefa. A consulta tem timeout, ocorre por ação do usuário e não transmite o token nem expõe a resposta interna do backend.

Uma falha temporária de conexão não equivale a uma sessão expirada. **Tentar novamente** refaz as consultas de leitura e conserva os dados já carregados e a edição aberta. Uma resposta 401 continua levando ao login e limpando o estado privado da interface. Quando a criação da sessão funciona, mas a consulta seguinte falha, é possível tentar novamente sem reenviar o token. Nenhuma escrita ou geração é repetida automaticamente por essa recuperação.

## Conferir espaço

Depois de entrar, use **Espaço** na barra superior. O painel mostra:

| Medida | Significado |
| --- | --- |
| Mídia registrada nos projetos | Soma dos tamanhos registrados no banco para fontes, músicas, exports e recursos dos projetos do operador |
| Arquivos locais medidos | Soma dos tamanhos lógicos dos arquivos encontrados no volume de mídia desta instalação |
| Temporários de processamento | Parte da medição local situada em `attempts/`; não significa que tudo possa ser removido |
| Espaço livre no disco do armazenamento | Espaço disponível no sistema de arquivos que contém o volume de mídia; em Docker, pode ser o disco virtual Linux |

O total registrado e o total local têm escopos diferentes. Uma diferença entre eles não identifica lixo: arquivos de tentativas e checkpoints podem ser necessários. Os valores não representam o tamanho das imagens Docker, do PostgreSQL ou dos modelos guardados fora do volume de mídia.

A consulta física é limitada a 50 mil entradas, dois segundos e 16 níveis. Links, junctions e entradas especiais não são seguidos. Quando a medição é parcial, o painel informa que os números locais são um mínimo observado. **Atualizar espaço** refaz a leitura. Nenhum nome de arquivo, chave de armazenamento ou conteúdo de mídia é devolvido por esse diagnóstico.

`GET /v1/storage/usage` exige autenticação. As linhas de projetos são filtradas pelo proprietário; os totais físicos e a indicação de jobs ativos descrevem a instalação local. Este recurso não transforma o MVP em um serviço público para múltiplos operadores.

## Preparar uma limpeza de temporários

Não há limpeza automática nem endpoint de exclusão no navegador. A ferramenta de terminal prepara uma prévia privada, e a aplicação depende de uma segunda ação explícita do operador.

Na pasta do aplicativo, com o Studio iniciado:

```powershell
.\Limpar-Temporarios.ps1
```

Se houver mais de uma instalação, selecione o projeto Compose existente:

```powershell
.\Limpar-Temporarios.ps1 -ProjectName ai-video-clip-studio
```

A prévia é criada com nome único em `backups/cleanup-plan-...json`, fora do versionamento. O terminal informa a quantidade e os bytes elegíveis, sem remover arquivos. Confira o arquivo local antes de decidir; ele contém referências internas e checksums e deve permanecer privado.

São elegíveis somente arquivos regulares, com uma única referência no sistema de arquivos, dentro do formato conhecido `attempts/<uuid>/workspace/`, modificados há mais de sete dias e sem referência em vídeos, músicas, artefatos ou caminhos de checkpoints. Links e junctions são recusados. Diretórios, originais, objetos publicados, recursos externos em cache, banco, configuração e modelos não são removidos. Referências a diretórios de checkpoints protegem seus descendentes. Qualquer job ainda ativo bloqueia a manutenção.

Somente se você decidir aplicar a prévia, use o caminho exato que o comando anterior informou:

```powershell
.\Limpar-Temporarios.ps1 -Apply -Plan "backups\cleanup-plan-AAAAmmdd-HHMMSS-identificador.json"
```

Esse é um exemplo de nome; substitua pelo arquivo real. O comando exige um terminal interativo e a digitação da frase de confirmação exibida. Não aplique um plano antigo ou de outra instalação.

Antes da exclusão, o procedimento verifica a instalação e a ausência de jobs ativos, pausa os serviços de aplicação que estavam rodando, mantém PostgreSQL e Redis e recalcula o plano. A identidade do volume, os caminhos, tamanhos, datas, inodes e hashes precisam corresponder à prévia. Uma diferença interrompe a operação e exige uma nova prévia. Depois, somente os arquivos exatos validados são removidos; não há remoção recursiva de pastas. O procedimento solicita a retomada apenas dos serviços que estavam ativos.

A exclusão não tem rollback: uma falha durante a aplicação pode deixar uma limpeza parcial. Nesse caso, confira os serviços, inicie o Studio novamente se necessário e gere outra prévia. Consulte também [BACKUP_RESTORE.md](BACKUP_RESTORE.md) para preparar um backup independente antes de uma manutenção que você queira executar.

## Arquivos da implementação

- API: `backend/api/storage.py` e registro em `backend/api/main.py`.
- Medição e plano: `storage/inventory.py` e `storage/maintenance.py`.
- Terminal: `scripts/cleanup_local.py` e `Limpar-Temporarios.ps1`; o script original de backup foi preservado.
- Interface: `storage-panel.tsx`, `connection-help.tsx`, `login.tsx`, `studio.tsx`, estilos e helpers em `apps/web`.
- Diagnóstico Web: `apps/web/app/api/status/route.ts` e a validação de upstream em `apps/web/lib/proxy.ts`.
- Regressão: `tests/unit/test_storage_operations.py`, `operations-ui.test.tsx` e `operations-proxy.test.ts`.

## Validação de 03/10/2026

- Python: **635 testes aprovados em Docker/Linux**, incluindo PostgreSQL, Redis/Celery, ASR local, mídia sintética e FFmpeg. **578 aprovados e dois skips no Windows**, onde a criação de links não estava permitida. Os escopos são diferentes; não some as contagens.
- Frontend: **97 testes aprovados**, verificação TypeScript e build de produção aprovados. Imagens API e Web construídas.
- Ruff aprovado e sintaxe do wrapper PowerShell conferida. O Chromium verificou primeiro acesso, reconexão após uma falha, descarte do token, painel de espaço e viewport de 390 pixels, usando respostas fictícias e sem erros de página.
- API, Web e gateway da instalação existente foram atualizados e passaram pelos healthchecks. Consultas reais confirmaram readiness, autenticação, correspondência dos projetos e totais, preservação dos registros anteriores e acesso aos exports com HTTP Range. O diagnóstico HTTP não oferece limpeza.
- A prévia real da instalação encontrou **zero arquivos elegíveis** pelo critério de sete dias; nenhum arquivo de mídia foi removido. A comparação de fontes identificou 13 arquivos novos, sete modificados, 217 preservados e nenhuma remoção. Nenhum ZIP foi criado.
- As exclusões foram exercitadas somente em diretórios fictícios dos testes. A aplicação de limpeza no volume pessoal depende de uma decisão explícita do operador.

Inferência real com Ollama, chamadas reais aos provedores opcionais, avaliação da qualidade com vídeos pessoais e instalação em uma segunda máquina continuam fora desta validação. Nenhum novo ZIP é necessário para usar esta atualização.
