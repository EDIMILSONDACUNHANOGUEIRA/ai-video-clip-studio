# AI Video Clip Studio

Editor de vídeo com interface Next.js/React, backend FastAPI/Python e processamento assíncrono Celery/Redis/PostgreSQL.

O fluxo DirectorAgent → Tool Registry → ReviewerAgent produz planos tipados de edição. FFmpeg monta os vídeos; Ollama local pode orientar decisões por categoria usando transcrição e evidências visuais limitadas.

## Recursos

- Upload de vídeo e importação assíncrona de links públicos autorizados.
- Cortes verticais, transcrição local, legendas editáveis, música própria, efeitos e revisões preservadas.
- Legendas inteligentes, corte e zoom contextuais, templates por categoria, bloqueios, prévias, comparação A/B e histórico.
- Brand Kit, biblioteca de recursos e lower third animado opcional com HyperFrames.
- Recursos profissionais opcionais: DeepFilterNet, OpenColorIO/OpenTimelineIO, revisão técnica, miniaturas, ByteTrack, SAM2, Real-ESRGAN e RIFE.
- Armazenamento local ou S3 compatível, com upload/download por URLs assinadas.
- Gerenciador de modelos com instalação autorizada, hashes fixados, verificação e ações confirmadas.
- Código opcional de offload NVIDIA e B-roll generativo ComfyUI.
- Modo local por token ou modo cloud por conta/e-mail/senha, isolamento por proprietário, planos e cotas.
- Painéis de espaço, hardware e serviços; cancelamento de jobs.
- Edição opcional por momentos: zoom, replay, transições, palavras-chave, reações, progresso e bipe com timestamps. Cada categoria oferece sugestões revisáveis; os efeitos começam desligados.
- Administração opcional no modo cloud: usuários, planos, auditoria, métricas e suporte com acesso justificado.
- Integração comercial opt-in: cobrança em ambiente de teste, exportação ZIP, retenção sem aplicação retroativa e campanhas com consentimentos separados.

## Executar localmente

Requisitos: Python 3.12, Docker Desktop com contêineres Linux, Node.js 24 e pnpm compatível com o lock do frontend.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements-dev.lock
.venv\Scripts\python scripts/setup_local.py
.venv\Scripts\python scripts/prepare_asr.py --download --destination ./models-cache/tiny
docker compose config --quiet
docker compose up --build -d
```

O setup gera configuração e credenciais locais; preserve seu `.env` e não o versione. A preparação do ASR baixa pesos públicos com identidade fixada. Nenhum peso ou dado do operador está incluído neste repositório.

Web: `http://127.0.0.1:3000/`. API: `http://127.0.0.1:8000/`. No modo local, a entrada usa o token gerado na configuração. No modo cloud, usa conta, e-mail e senha; esse modo exige armazenamento S3, HTTPS, cookies seguros e configuração específica.

## Documentação

- [Contas, planos e modo cloud](docs/CLOUD_MODE.md)
- [Armazenamento e URLs assinadas](docs/OBJECT_STORAGE.md)
- [Serviços e filas](docs/SERVICE_SPLIT.md)
- [HyperFrames](docs/MOTION_HYPERFRAMES.md)
- [Modelos e cache](docs/MODELS.md)
- [GPU opcional](docs/GPU_WORKER.md)
- [ComfyUI e geração](docs/GENERATIVE_COMFYUI.md)
- [Edição por momentos e categoria](docs/MOMENT_EDITING.md)
- [Cobrança e retenção](docs/COMMERCIAL.md)
- [Administração e métricas](docs/ADMINISTRATION.md)
- [Consentimentos e campanhas](docs/MARKETING.md)
- [Resultados e limites desta entrega](docs/PRODUCT_RELEASE_20261010.md)

## Testes

```powershell
.venv\Scripts\python -m pytest -q -m "not postgres and not queue"
.venv\Scripts\python -m ruff check backend workers storage scripts tests
```

Em `apps/web`, use `pnpm install --frozen-lockfile`, `pnpm typecheck`, `pnpm test` e `pnpm build`. Testes PostgreSQL/Redis, mídia e modelos reais são opt-in e exigem ambientes descartáveis e dados fictícios/autorizados.

## Limites

- Pyannote aguarda pesos locais autorizados; o aplicativo não aceita termos por você.
- Tracking é amostrado; SAM2 e Real-ESRGAN geram derivados de um frame. RIFE gera prévia curta; esses recursos não processam automaticamente o vídeo inteiro.
- QualityGate é técnico e amostral, sem certificação de qualidade estética ou precisão semântica.
- Código, contratos e disponibilidade não comprovam inferência real. Os caminhos GPU/ComfyUI precisam dos pesos, capacidade e validação próprios.
- FramePack/Wan-Move permanecem no catálogo, sem os nós necessários instalados.
- A adaptação visual dos momentos exige modelo local de visão verificado e GPU autorizada. O modelo textual não substitui essa inferência.
- Cobrança externa depende de configuração Stripe de teste; campanhas, expiração automática e administração ficam desligadas por padrão. Hospedagem, domínio e preços ainda dependem da configuração do operador.
- As fontes, modelos, recursos de terceiros e saídas geradas têm condições de uso próprias. Licença de código não deve ser presumida como licença de pesos.

## Privacidade e licenças

Repositório privado. A licença própria do aplicativo ainda não foi definida. Notices e licenças das dependências incorporadas são preservados junto ao código e às fontes.

Credenciais, configurações da instalação, mídia do operador, modelos, bancos, backups e evidências internas foram excluídos desta cópia de código.
