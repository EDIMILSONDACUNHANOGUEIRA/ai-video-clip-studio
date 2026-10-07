# Processamento conservador de voz — 04/10/2026


`normalize_audio` e `reduce_noise` são controles opcionais da edição com IA e ficam desligados por padrão. O bloco altera somente o áudio da nova revisão, antes de misturar música/SFX; não modifica a fonte, os tempos de fala, a EDL, o Clip Score ou as revisões anteriores. Não instala modelos nem acessa provedores externos.

## Normalização RMS

O worker decodifica a voz da EDL final em um WAV privado de tentativa, PCM16 estéreo/48 kHz, limitado a 120 segundos. A análise faz streaming e preserva os dois canais; cancelamento/prazo global continuam obrigatórios. Não usa PCM grande no stdout, que permanece limitado pelo runner.

O ganho constante tenta aproximar os bins de fala conhecidos de RMS 0,1 (-20 dBFS), limitado a **±6 dB**. O pico PCM amostrado limita a previsão a **0,88**, mesmo quando isso impede alcançar o alvo. Voz muito baixa/ausente, alinhamento incompleto e fonte sem áudio produzem omissão explicada. Mute é preservado; volume manual diferente de 1 não é substituído pela normalização.

Isso é normalização por **RMS e pico de amostras**, não LUFS ou true peak. Um alvo limitado não é anunciado como alcançado. O módulo não aplica compressão de dinâmica à fala. A resposta do Llama não contém filtros ou ganhos livres.

## Redução de ruído

O filtro fixo `afftdn` usa redução máxima de **6 dB**, sem perfil treinado ou adaptação automática. Só é elegível quando existem timestamps completos e uma janela contígua de pelo menos **0,5 s** fora dos segmentos de fala, com margem de **250 ms**. Usa no máximo quatro segundos dessa janela para medir ruído; não agrega várias pausas curtas para simular uma janela contínua.

A medida exige RMS entre 0,002–0,03, estabilidade dos bins, flatness espectral na banda explicitamente medida de **200–8000 Hz** e RMS de voz pelo menos três vezes maior. A banda evita classificar o corte de frequências altas de AAC/MP3 como ausência de ruído broadband. Um fundo tonal, uma pausa sem evidência ou ruído excessivo são omitidos. O sistema não identifica semanticamente todo som nem promete remover qualquer tipo de ruído.

Timestamps incompletos nunca autorizam classificar fala baixa como ruído. Mesmo com essas proteções, o resultado precisa de escuta humana para avaliar inteligibilidade; correlação/RMS e timestamps não substituem essa avaliação. O efeito é opcional para permitir essa revisão.

## Plano, execução e replay

`AudioProcessingPlan` é Pydantic/versionado e armazena apenas medições numéricas, decisões e motivos. O plano em `compilation.audio_processing` está vinculado ao SHA-256 da EDL canônica e ao volume manual. O renderer revalida o plano antes de usar os únicos filtros permitidos: denoise fixo e ganho limitado.

Uma reexportação da mesma revisão reutiliza o plano salvo. Uma nova proposta ou revisão manual que possa mudar a EDL mede novamente, usando o alinhamento da transcrição canônica, inclusive quando o replay manual não gera novo relatório de entendimento. Planos antigos sem o bloco mantêm seu comportamento; desligar as duas opções não acrescenta filtros, medições ou argumentos ao caminho legado. Falha local opcional gera omissão `unavailable`; cancelamento e prazo global não viram fallback silencioso. WAVs da tentativa são preservados, não removidos automaticamente.

## Validação executada

Os testes estão no repositório. Registros de execução e inventários da instalação são mantidos somente no ambiente local.

## Diagnóstico da revisão fictícia 5 — medição de pico corrigida

A edição educacional pela interface isolada criou a revisão 5 com ganho planejado de **+2,319458 dB** e música própria selecionada. O verificador externo inicialmente relatou pico 1,255921 ao decodificar o estéreo com `-ac 1`. Esse valor não era o pico de um canal do export: a conversão mono aplicava aproximadamente `(L + R) / sqrt(2)`, acrescentando **3,01023 dB** aos trechos com canais semelhantes.

A decodificação nativa estéreo/48 kHz dos mesmos MP4s encontrou picos de **0,888077/0,888063**, zero amostras acima de 0,98 e PCM idêntico no replay. A fonte nativa mediu **0,673753**, compatível com o pico **0,673767** registrado pelo processamento PCM16 estéreo/48 kHz. A produção não usa o downmix mono/16 kHz para esta medição. A diferença entre o teto previsto de 0,88 antes de AAC e o pico decodificado de 0,888 é pequena; esse teto não é garantia de true peak ou limite pós-codec.

O controle sem música versus o controle sem normalização mediu ganho **+2,293302 dB**, correlação **0,998322**. A correção é somente no helper de validação: medir picos por canal nativo e usar média aritmética `(L + R) / 2` somente nas comparações de correlação. Não houve alteração nos filtros de produção, defaults, planos ou versões para resolver esse falso positivo.

Evidências preservadas: diagnóstico estéreo (registro local não incluído) e diagnóstico mono inicial (registro local não incluído). O aceite completo dos novos presets/visuais ainda está pendente: essa mesma revisão usou fallback `LLM_TIMEOUT`, portanto estes controles de áudio não demonstram participação bem-sucedida do modelo nessas decisões novas.
