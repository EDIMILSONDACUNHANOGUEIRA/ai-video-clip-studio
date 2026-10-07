# Biblioteca local opcional

O catálogo inclui três acentos digitais originais e discretos: `soft_impact`,
`click` e `whoosh`. Foram sintetizados localmente por DSP inteiro em
`scripts/prepare_sfx.py`, sem amostras de terceiros, downloads ou IA generativa.
São WAV PCM16 mono de 48 kHz, com ataque/saída suaves e até 350 ms. O pico da
fonte fica entre 0,12 e 0,16 da escala completa; o editor limita o ganho adicional
do efeito a 0,12. Esses limites reduzem o risco de sobrepor a voz, mas não
substituem a revisão auditiva da mixagem.

O manifesto declara `owned`, origem procedural, autor técnico e SHA-256 de
cada arquivo. Isso descreve estes recursos próprios e não altera a licença do
código ou de modelos. O código do aplicativo continua privado.

Efeitos sonoros continuam desligados por padrão. Marque **Efeitos sonoros
aprovados** em **Editar com IA** para usar a biblioteca. O agente aplica
`soft_impact` apenas em ênfases elegíveis, com quantidade/ganho limitados pelo
perfil. `click` e `whoosh` estão disponíveis para ferramentas que os referenciem;
não são inseridos aleatoriamente. A escolha atual vem das regras locais,
enquanto Ollama sugere zoom e destaque de palavras. Ausência ou alteração de
hash/licença faz o efeito ser omitido, mantendo o processamento do vídeo.

## Preparação segura e reproduzível

Na raiz do projeto, o modo padrão e `--dry-run` somente conferem o destino:

```powershell
.venv\Scripts\python scripts\prepare_sfx.py --destination assets\sfx --dry-run
```

Para criar um catálogo em uma pasta nova, autorize explicitamente a escrita:

```powershell
.venv\Scripts\python scripts\prepare_sfx.py --destination caminho-novo --write
```

Somente para o inicializador exatamente `{"version":1,"assets":[]}`, use também
`--populate-empty-manifest`. Esse sinal autoriza preencher o catálogo vazio;
catálogos personalizados, WAVs diferentes, symlinks e junctions são recusados.
Arquivos idênticos são reutilizados sem alteração de bytes/data. Falhas
preservam arquivos parciais, sem limpeza automática. A publicação do catálogo
vazio usa arquivo temporário e substituição atômica depois dos WAVs verificados;
modificações detectadas no catálogo durante a preparação interrompem a operação.
Não execute duas preparações nem edições administrativas do catálogo ao mesmo
tempo. O runtime não executa o preparador automaticamente.

O relatório informa duração, pico/RMS, hashes e criação/reuso. A preparação usa
somente a biblioteca padrão de Python e não lê mídia do usuário.

## Recursos próprios adicionais

Use apenas WAV PCM mono/estéreo, até 2 segundos e 5 MiB, com direitos declarados.
O catálogo é administrado no servidor; usuários e modelos não fornecem caminhos.

Exemplo de entrada em `manifest.json` (substitua todos os valores):

```json
{"id":"soft_impact","file":"meu-som.wav","sha256":"SHA256_DO_ARQUIVO",
 "author":"Autor ou titular","origin":"Origem documentada",
 "license":"owned","authorization_declared":true}
```

IDs disponíveis: `soft_impact`, `click`, `whoosh`. Licenças aceitas no catálogo:
`owned`, `CC0-1.0`, `CC-BY-4.0`. Esta declaração administrativa não verifica
direitos autorais; preserve a documentação e as atribuições aplicáveis.
O relatório do plano registra autoria, origem, licença e checksum sem caminhos
privados. Alteração do checksum impede a reutilização do som em uma revisão.
Não há download externo e nenhuma licença do código do aplicativo é alterada.

Configure `STUDIO_SFX_LIBRARY_ROOT` para uma pasta local somente leitura. No
Docker, monte a pasta em `/app/assets/sfx:ro`. O `.dockerignore` exclui WAV
do contexto de build para preservar mídia privada. Não inclua mídia privada
em pacotes públicos.
