# Armazenamento de objetos e URLs assinadas (Fase 2)

Data: 06/10/2026. Esta fase introduz armazenamento externo compatível com S3 e upload/download
diretos por URL assinada. O mesmo código serve o modo local e o modo nuvem. **O padrão continua
`local`, com comportamento idêntico ao anterior.**

## O que existe agora

| Peça | Local (`STUDIO_STORAGE_BACKEND=local`, padrão) | S3-compatible (`=s3`) |
| --- | --- | --- |
| Objetos (fontes, áudio, exports, prévias, recursos) | Disco em `STUDIO_STORAGE_ROOT` | Bucket (AWS S3, Cloudflare R2, Backblaze B2, MinIO, SeaweedFS) |
| Pastas de trabalho dos jobs e cache semântico | Disco local | Disco local do worker (`attempts/`, `sc/`) |
| Arquivo para FFmpeg/modelos | `materialize()` devolve o próprio arquivo (sem cópia) | `materialize()` copia para a pasta da tentativa e confere o SHA-256 |
| Upload de vídeo pela interface | `presign` → `PUT` na API (rota assinada) → `complete` | `presign` → `PUT` **direto no bucket** → `complete` |
| Download/exportação | `/content` (sessão) e `download-url` (rota assinada) | `/content` e `download-url` redirecionam para URL assinada do bucket |
| Exclusão segura | Igual à anterior (inode/mtime/tamanho) | Tamanho + ETag/LastModified, conferidos antes de apagar cada objeto |

Endpoints novos: `GET /v1/storage/capabilities`, `POST /v1/uploads/presign`,
`POST /v1/uploads/{id}/complete`, `GET /v1/artifacts/{id}/download-url` e, só no modo local,
`PUT /v1/storage/uploads/{token}` e `GET|HEAD /v1/storage/downloads/{token}`.
O endpoint antigo `POST /v1/projects/{id}/videos` continua funcionando por compatibilidade.

## Configuração do modo S3

```env
STUDIO_STORAGE_BACKEND=s3
STUDIO_S3_BUCKET=meu-bucket-privado
STUDIO_S3_ENDPOINT_URL=https://<conta>.r2.cloudflarestorage.com   # vazio para AWS S3
STUDIO_S3_REGION=auto                                             # ou us-east-1 etc.
STUDIO_S3_ACCESS_KEY_ID=...
STUDIO_S3_SECRET_ACCESS_KEY=...
STUDIO_S3_PATH_STYLE=false        # true para MinIO/SeaweedFS
STUDIO_S3_PREFIX=                 # opcional, ex.: prod/
STUDIO_STORAGE_URL_TTL_SECONDS=900
# Servidor web (proxy): origem do bucket para onde /content pode redirecionar
STUDIO_STORAGE_PUBLIC_ORIGINS=["https://<conta>.r2.cloudflarestorage.com"]
```

Requisitos do bucket:

- **Privado** (bloqueio de acesso público); o acesso é só por URL assinada.
- **CORS** permitindo `PUT` e `GET` a partir da origem do Studio, com o cabeçalho `Content-Type`
  (o navegador envia o arquivo direto ao bucket).
- O `STUDIO_STORAGE_PUBLIC_ORIGINS` precisa conter exatamente a origem das URLs assinadas; o proxy
  recusa qualquer outro redirecionamento.

## Segurança

- **Chaves sempre geradas pelo servidor** (`sources/…`, `artifacts/…`); o cliente nunca escolhe chave,
  caminho ou tamanho depois da assinatura. Validação contra traversal, barras duplas e `\`.
- **Objetos write-once:** gravar numa chave existente falha. No S3, o SHA-256 vai como metadado e é
  conferido sempre que o worker materializa o objeto.
- **Tokens locais:** HMAC-SHA256 com chave derivada (separada do segredo de sessão), vinculados a
  propósito, chave, tamanho, tipo e usuário, com expiração curta. As rotas locais exigem também a sessão.
- **URL de upload S3:** assina `Content-Length` e `Content-Type`; o próprio bucket recusa um corpo de
  outro tamanho (verificado no teste real).
- **Downloads:** URL curta com `Content-Disposition: attachment`; o proxy só repassa `307` de
  `/content` para origens autorizadas e nunca envia o cookie do Studio ao bucket.

## Testes executados

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

## Limites e próximos passos

- No modo S3, o `complete` calcula o SHA-256 lendo o objeto pela API. Passar essa conferência para o
  worker evita esse tráfego (ainda pendente).
- Upload em uma única requisição `PUT` (limite padrão de 2 GiB; o S3 aceita até 5 GB por PUT).
  Upload multipart retomável fica para depois.
- Músicas, imagens de marca e recursos (arquivos pequenos) ainda sobem pela API.
- As chaves seguem o layout atual. O prefixo `users/{user_id}/projects/{project_id}/` entra com o
  multiusuário (Fase 6), junto com a migração dos objetos existentes.
- **Não há script de migração** de um armazenamento local existente para o S3 nesta fase; a instalação
  atual continua `local`.
- O `docker-compose.yml` atual repassa variáveis de forma explícita e ainda não inclui as do S3 nem
  `STUDIO_STORAGE_PUBLIC_ORIGINS`. O modo S3 foi validado nos testes; o compose de staging (Fase 7) vai expor
  essas variáveis.
