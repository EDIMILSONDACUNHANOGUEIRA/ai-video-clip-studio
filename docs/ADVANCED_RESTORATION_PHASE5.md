# Restauração offline de um frame com RealESRGAN

O adaptador `workers.advanced.restoration.RealESRGANOffline` aplica o checkpoint
RealESRGAN x4plus a um único PNG/JPEG RGB de 8 bits, entre 16 e 256 pixels por
dimensão. O resultado é um PNG novo com escala exata de quatro vezes. O nome
`RealESRGANRestoration` permanece como alias para compatibilidade.

Esta fase fornece uma imagem derivada para prévia. Não representa restauração
temporal de vídeo, melhoria de identidade facial nem recuperação comprovada de
detalhes factuais. Os campos `factual_detail_recovery_verified` e
`temporal_consistency_verified` ficam sempre em `false`.

## Contrato e configuração

```python
adapter = RealESRGANOffline.from_settings(settings)
reason = adapter.readiness()
output, report = adapter.enhance(
    source_png_or_jpeg,
    new_png_destination,
    work_directory=private_existing_directory,
    check=check_job_lease_and_cancellation,
)
```

`output` é `Path` apenas quando a inferência e a validação de saída passam. Na
indisponibilidade, o adaptador retorna `None` e um relatório sem saída aprimorada.
Falhas de contrato de entrada e cancelamento propagam para o chamador.

| Configuração | Padrão/condição |
|---|---|
| `realesrgan_enabled` | `false`, ativação explícita |
| `advanced_offline_verified` | deve estar ativo após verificar isolamento |
| `realesrgan_model_path` | arquivo local absoluto, montado somente para leitura |
| `realesrgan_model_sha256` | checksum fixo abaixo |
| `restoration_timeout_seconds` | 120 segundos; intervalo permitido `(0, 120]` |

Não existe download no caminho de inferência. Credenciais não são encaminhadas
ao subprocesso. O worker bloqueia chamadas de conexão em Python; a validação real
foi feita adicionalmente em Docker com `--network none`.

## Artefatos, dependências e licenças

O modelo oficial é `RealESRGAN_x4plus.pth`, 67.040.989 bytes, obtido no
[release v0.1.0](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.1.0).
Seu SHA-256 é:

```text
4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1
```

A arquitetura RRDB vendorizada foi adaptada de BasicSR v1.4.2, commit
`651835a1b9d38dbbdaf45750f56906be2364f01a`. A atribuição e as mudanças constam em
`restoration_rrdb.py`; a licença Apache-2.0 está em
`RESTORATION-BASICSR-LICENSE-APACHE2.txt`. O código do projeto Real-ESRGAN possui
[licença BSD-3-Clause](https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE).
Uma cópia consta em `RESTORATION-REALESRGAN-LICENSE-BSD3.txt`.
Não foi identificada uma licença específica dos pesos nas fontes verificadas.
A licença do código não foi estendida automaticamente aos pesos; não há nesta
fase afirmação de autorização para redistribuir o checkpoint.

Torch 2.8.0+cpu e psutil 7.2.2 já existem no worker visual Linux validado. NumPy e
OpenCV usam o ambiente base. `requirements-restoration.lock` é um suplemento
opcional extraído dos pins e hashes de `requirements-vision.lock`, incluindo as
dependências transitivas declaradas pelo Torch. Deve ser usado junto com
`requirements.lock`; o worker visual existente já contém esse conjunto.
A distribuição `+cpu` requer o índice de wheels CPU do PyTorch na preparação do
ambiente. Nenhuma dependência foi instalada no `.venv` compartilhado durante
esta retomada. Não são necessários BasicSR completo, GFPGAN, facexlib ou Vulkan.
Uma comparação por metadados confirmou que os 11 pins do suplemento são
idênticos às versões já existentes na imagem Linux. O check não instalou nada;
o resultado está em
`registro-local`.

## Controles e limites

- PNG/JPEG recebe validação do cabeçalho antes de decodificar; alpha, imagens de
  16 bits, formatos incompatíveis e dimensões fora do limite são rejeitados.
- Entrada tem no máximo 512 KiB; modelo, 70 MiB; saída, 4 MiB.
- Arquivos e diretórios com links são rejeitados. Nenhum destino existente é
  sobrescrito, e cada tentativa cria um subdiretório próprio preservado.
- Os bytes usados na decodificação e no `torch.load(weights_only=True)` são
  verificados por SHA-256. O checkpoint deve possuir exatamente os tensores
  finitos `float32`, com nomes e dimensões da arquitetura fixa.
- A saída é decodificada e suas dimensões, formato PNG e checksums são verificados
  antes de criar o destino. A fonte é conferida novamente.
- O subprocesso usa um thread de Torch, timeout de até 120 segundos e monitor de
  RSS com teto de 1,5 GiB. Falta do monitor, timeout e excesso de memória retornam
  indisponibilidade, preservando o arquivo original e a evidência da tentativa.
- `last_process_metrics` mede tempo decorrido e pico de RSS amostrado apenas do
  processo filho; não é uma medição completa da memória de todos os processos.

## Verificação executada em 5 de outubro de 2026

A suíte `tests/unit/test_advanced_restoration.py` passou em 32 testes no Windows e
34 no Linux. Dois testes foram ignorados no Windows: a conta não pode criar
links simbólicos e o `.venv` não contém psutil. Ambos passaram no Linux. O teste
de memória aloca 64 MiB em um processo descartável e comprova a interrupção
por RSS acima de 24 MiB; não é uma simulação do monitor. Um teste adicional do
runtime comum comprova que o timeout interrompe o próprio subprocesso.
O total Linux da execução final foi 35 testes aprovados. Ruff passou nos quatro
arquivos Python do adaptador, schema, arquitetura e suíte. Os testes de respostas
do subprocesso usam saídas simuladas e não são apresentados como inferência de
modelo real.

A inferência real repetida usou apenas a fotografia pública de astronauta
distribuída pelo skimage/NASA, entrada 128×128 e saída 512×512. Executou em Docker
com rede desativada, sistema raiz/código/modelo somente para leitura, limite de
1 CPU e 1,5 GiB. O tempo observado foi 11,75 segundos e o pico amostrado de RSS do
filho foi 660.303.872 bytes. A execução anterior registrara 17,36 segundos e
662.994.944 bytes; esses tempos de execução não constituem uma comparação
controlada de desempenho.

O checksum de saída permaneceu idêntico ao anterior:

```text
d546e736e3720b760db5d855c695a5f271d1d915631d96563026f5aa73965b28
```

As fontes, a imagem anterior e os relatórios anteriores foram preservados.
Evidências novas ficam em
`registro-local`, com JUnit
Windows/Linux ao lado. A origem e os checksums dos artefatos foram verificados
novamente e registrados em
`registro-local`.

A aceitação adicional no limite de 256×256 gerou 1024×1024 em 39,49 segundos, com
pico amostrado de RSS do filho de 1.413.951.488 bytes, sob os mesmos limites
Docker. Fonte e fixture pública original permaneceram intactas. O checksum da
saída foi `ce71782ce665b5066f33e9a13e9feb9f05d6404bc5eb981cc7eaee21c06fd6cf`.
O relatório completo está em
`registro-local`.
A tentativa `real-256-20261005-a1` completou a inferência, mas seu escritor de
evidência falhou ao serializar um booleano NumPy. Essa tentativa foi preservada;
o escritor recebeu conversão explícita para `bool` e foi executado novamente
com outro destino. Não houve substituição das evidências anteriores.

O consumo próximo ao teto de 1,5 GiB exige evitar outros modelos residentes e
execuções simultâneas no mesmo contêiner. O limite do monitor é do filho;
o orçamento Docker inclui também o processo pai e eventuais auxiliares.

A qualidade visual e a consistência temporal não foram avaliadas. O adaptador
continua opcional, e o preview limitado não deve ser anunciado como restauração
do vídeo completo.
