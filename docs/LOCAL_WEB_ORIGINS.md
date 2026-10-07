# Origens locais do servidor Web

`STUDIO_WEB_ALLOWED_ORIGINS` é uma configuração JSON opcional do servidor Next.js. Quando ausente, o proxy e `/api/status` aceitam apenas `http://localhost:3000` e `http://127.0.0.1:3000`, mantendo o comportamento anterior. A variável é lida em runtime pelo servidor; não usa o prefixo `NEXT_PUBLIC_` nem contém credenciais.

Para uma instalação isolada publicada na porta local 3300, configure **nesse ambiente**, sem alterar a instalação existente:

```dotenv
STUDIO_WEB_ALLOWED_ORIGINS=["http://localhost:3300","http://127.0.0.1:3300"]
```

Essa lista substitui o padrão; não acrescenta implicitamente a porta 3000. Mantenha também as origens correspondentes em `STUDIO_ALLOWED_ORIGINS` da API, que valida a origem original encaminhada pelo proxy. A publicação de portas do gateway é uma configuração independente: essa variável não muda a porta interna 3000, a porta publicada nem o upstream `STUDIO_API_URL`.

Só são aceitas origens HTTP/HTTPS canônicas com host `localhost`, `127.0.0.1` ou `[::1]` e porta válida de 1 a 65535 quando explícita. Exemplos de HTTPS pressupõem que a instalação local já oferece TLS; essa opção não cria certificados. Uma origem não inclui barra final, caminho, usuário, senha, query ou fragmento. As portas padrão 80/443 devem ser omitidas para que a origem permaneça canônica. Wildcards, hosts externos e formas alternativas como `127.1` são recusados.

JSON inválido, lista vazia ou um único item inválido bloqueiam todas as chamadas do proxy e de readiness com `503 WEB_CONFIGURATION_REQUIRED`, antes de qualquer acesso à API. Há limites de 32 itens e 4096 caracteres. O Host precisa corresponder exatamente a um host/porta configurado. POST/PATCH/DELETE continuam exigindo Origin permitido; cookies de sessão, allowlist de rotas, bloqueio de redirects e restrições do upstream permanecem aplicados.

A configuração local privada `.env` não foi alterada para adicionar essa opção. Os testes unitários verificam portas padrão e alternativas, passagem da variável pelos handlers, origens inválidas, CSRF e preservação da restrição do upstream. A disponibilidade da instalação real deve ser conferida após construir e iniciar sua imagem Web.
