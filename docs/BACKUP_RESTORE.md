# Backup e restauração locais

O helper `scripts/backup_local.py` cria um backup consistente de PostgreSQL e mídia, com a aplicação temporariamente pausada. Exige jobs concluídos ou falhos **e ausência de escritores pendentes**: uma geração `COMPLETED` ainda pode ter edições automáticas ativas. Não aceita `auto_edit_status` em `waiting_generation`, `queued` ou `editing`, nenhum `job_steps` em `RUNNING` e nenhum token ativo de tentativa, inclusive em jobs terminais. Aguarde a conclusão e a confirmação de parada dos escritores. Não apaga volumes, não sobrescreve backups e não inclui `.env`, senhas, tokens ou modelos. Backup contém mídia/transcrições e deve permanecer privado em disco protegido; não envie ao Git, chat ou serviços externos.

## Criar backup

Na raiz do projeto, com PostgreSQL e API iniciados:

```powershell
.venv\Scripts\python scripts/backup_local.py backup --project-name ai-video-clip-studio --directory ./backups/backup-novo
```

Use o nome real da sua instalação e um diretório novo a cada execução. Se Docker não estiver no PATH, informe `--docker` com o caminho local do executável. A pasta `backups/` está excluída do Git/contexto de build. Em Windows, mantenha as ACLs restritas à sua conta; permissões POSIX 0700 não substituem ACLs do host.

Antes de pausar a aplicação, o helper resolve a imagem auxiliar para um ID local `sha256`. Por padrão, usa a imagem do container API. Se esse container ainda estiver ativo, mas sua imagem tiver sido removida do catálogo local, informe `--helper-image` com outra imagem local que contenha Python e permita execução pelo usuário `10001:10001`. Essa opção vale somente para `backup`. Os containers auxiliares usam `--pull=never`; a operação não baixa imagens. Desde 06/10/2026 eles também usam `--rm` e `--log-driver none`: o `media.tar` passa pelo stdout e, antes da correção, o log `json-file` de cada auxiliar guardava uma cópia inteira do arquivo (~50 GB acumulados em contêineres parados). Se a imagem escolhida estiver ausente, falha antes de parar os serviços.

Também antes da pausa, o helper lê o volume de mídia sem alterá-lo e estima o tamanho de `media.tar`, incluindo cabeçalhos e preenchimento. Exige espaço livre no disco de destino para essa estimativa mais uma reserva de **1 GiB**. Se o espaço for insuficiente, interrompe a operação antes de criar o diretório do backup ou parar os serviços; a pasta pai pode ter sido criada. A reserva não substitui a verificação de crescimento do banco ou de outros processos que consumam espaço durante a exportação.

O helper fecha gateway/Web e confirma ausência de jobs/edições/tentativas ativas. Se o gate recusar ou a consulta falhar, reabre somente gateway/Web; os workers continuam executando. Com o gate aprovado, para normalmente o sidecar Ollama **antes do worker** e os três workers/API, depois repete a consulta para detectar trabalho admitido durante a pausa. Somente então exporta `database.dump` em formato custom e `media.tar`, e escreve `manifest.json`. A consulta usa `to_jsonb(job)->>'auto_edit_status'`, mantendo compatibilidade com bancos anteriores à migração `0005`, sem aquela coluna.

O manifesto contém SHA-256 dos dois arquivos e de cada objeto, além de contagens/checksums por tabela. Registra `api_image_id` da API original e `backup_helper_image_id` da imagem auxiliar efetivamente usada, que podem ser diferentes. A retomada usa comandos sequenciais: API, worker, Ollama, demais workers, Web e gateway; apenas os serviços que estavam ativos e tiveram pausa solicitada são iniciados. Ollama volta depois do worker que fornece seu namespace de rede. Falha preserva arquivos parciais para diagnóstico; tente novamente em outro diretório. A operação supõe que não há ferramentas externas escrevendo diretamente no banco/volume durante o backup.

Os comandos deste documento executam o **script atual no host**, e não uma cópia instalada dentro da imagem API. O ajuste final de proteção de escritores e ordenação do sidecar foi validado no host com **16 testes aprovados**, incluindo SQL PostgreSQL em transação somente leitura com 11 cenários fictícios e compatibilidade sem a coluna de autoedição. Nove testes existentes passaram antes da mudança; as regressões operacionais foram reproduzidas antes da correção. Ruff e formato passaram. Essa validação usou mocks para pausa/export/retomada; não criou outro backup real nem interrompeu serviços de produção.

Redis não é copiado: com todos os jobs terminais, não há comandos em andamento necessários para a restauração. Esse procedimento não oferece backup de jobs ativos ou de uma fila de produção. Arquivos rejeitados/interrompidos também permanecem no volume e são preservados, quando presentes.

O volume `studio_upload_tmp` guarda apenas o spool multipart, separado dos objetos já reservados no storage. Ele não é incluído no backup. Aguarde uploads e jobs terminarem antes da operação; a restauração não retoma uploads interrompidos. Temporários órfãos são preservados no volume original e não devem ser removidos sem autorização.

Um snapshot que contenha somente `database.dump`, mesmo após restauração e comparação das tabelas em uma cópia isolada, protege apenas o banco. Ele não recupera vídeos, exports ou outros objetos do volume de mídia e não equivale ao backup completo descrito aqui. Arquivos `media.tar` parciais sem manifesto validado também não comprovam um backup completo.

## Restaurar sem substituir a instalação

Use o mesmo `.env` privado preservado separadamente, especialmente `STUDIO_LOCAL_USER_ID`, para o operador continuar tendo acesso aos projetos. Para restaurar os dados, a imagem de `backup_helper_image_id` deve estar disponível no mesmo Docker Engine. Manifestos anteriores sem esse campo continuam compatíveis: usam `api_image_id` como imagem auxiliar. A disponibilidade local é verificada antes de criar os recursos de destino, e o helper não baixa essa imagem. Código, modelos e imagens não são incorporados ao backup de dados; preserve separadamente as imagens da aplicação correspondentes à instalação original.

```powershell
.venv\Scripts\python scripts/backup_local.py restore --project-name ai-video-clip-studio-restore-novo --directory ./backups/backup-novo
```

O destino deve ser totalmente novo, sem containers ou volumes desse projeto, e seu nome deve começar com `ai-video-clip-studio-restore-`. O helper verifica hashes antes de criar recursos, inicia só PostgreSQL, exige banco vazio, restaura a mídia com escrita exclusiva e verifica o conteúdo de todas as tabelas. Paths absolutos, traversal, links e arquivos especiais no tar são recusados. Nenhuma opção `drop`, `clean`, `truncate`, `down` ou remoção é usada. Falha deixa o destino preservado para diagnóstico; uma nova tentativa deve usar outro projeto.

Após sucesso, apenas PostgreSQL está em execução. Para conferir o aplicativo restaurado, configure as imagens locais de API/worker/Web do backup em um override Compose e inicie esses serviços sem gateway. Confirme autenticação, projetos, revisões e downloads Range na rede privada. A instância principal pode continuar em 3000/8000; não inicie outro gateway nessas portas simultaneamente. Para substituir a instalação principal, prepare uma troca revisável e obtenha autorização antes de alterar destinos ou remover qualquer dado.

Um teste anterior desta entrega restaurou 74 objetos com SHA-256 idêntico e todas as tabelas equivalentes. A aplicação restaurada abriu 4 projetos, 3 clips e 5 exports MP4 das revisões, com Range 206, e foi parada preservando seus volumes. Essa evidência se refere àquele backup completo, não comprova que um snapshot posterior somente do banco inclua a mídia. É evidência de restauração local no mesmo Engine; recuperação em outro equipamento, criptografia automática, agenda de backups e recuperação contínua no tempo não foram executadas. Modelo ASR, `.env` e imagens devem ter preservação local separada.
