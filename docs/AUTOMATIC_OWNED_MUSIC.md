# Música própria automática — implementação opcional


`EditingOptions.auto_music` é desabilitado por padrão. Quando habilitado e sem seleção manual, `MusicAgent.choose` considera até 20 faixas READY do mesmo projeto, com autorização de uso, upload completo, duração positiva e checksum. A escolha fica vinculada ao ID e hash do asset; o resolver revalida ambos antes do render. Uma escolha manual tem prioridade, inclusive ao editar uma revisão existente.

O upload aceita humor e gênero opcionais declarados pelo usuário. Não são inferidos do nome do arquivo. O seletor combina compatibilidade desses rótulos com energia RMS amostrada e, quando válido, pulso local regular. Essa pontuação serve para ordenar candidatos, não representa confiança do modelo nem análise semântica da música. Metadados inválidos, falta de evidência, amostra silenciosa ou ausência de compatibilidade produzem omissão explicável.

| Categoria | Preferência de humor/gênero |
| --- | --- |
| Podcast/entrevista | Calmo/ambiente |
| Educação/tutorial | Neutro/instrumental |
| Tecnologia | Neutro/eletrônico |
| Produto | Alegre/instrumental |
| Gameplay | Energético/eletrônico |
| Motivacional | Energético/cinemático |
| Vlog | Alegre/acústico |
| Storytelling | Dramático/cinemático |
| Notícias | Neutro/instrumental |

Os pesos são humor 0,5, gênero 0,2, pulso válido 0,2 e energia 0,1; empates usam ID, preservando independência do nome e ordem de upload. O pulso só participa quando produzido por `energy-onsets-v1`, com regularidade mínima de 0,85 e intervalo de 40–240 BPM. Não há sincronização automática de cortes com batidas. O renderer conserva offset/volume/ducking previstos no documento; normalização opcional atua na voz antes da mistura.

Nenhuma busca externa ou envio de conteúdo é necessário. Credenciais, caminhos internos e vínculos privados de seleção não são enviados ao frontend. Ao salvar uma alteração manual, o vínculo da nova revisão é reconstruído; as versões anteriores permanecem disponíveis.

## Verificação executada e limite atual

- 51 testes de seleção/regras de música e ritmo passaram no desenvolvimento deste módulo.
- A integração de API, ownership, vínculo e revisão manual passou em 101 testes backend; os casos de decodificação simulada estão identificados nessa evidência e não comprovam FFmpeg real.
- 22 testes frontend desse conjunto, TypeScript e Ruff passaram. A suíte completa frontend posterior passou em 228 testes.
- Evidência: `registro-local`.

O recurso está na instalação fictícia, sem rollout principal nem aceite completo da ampliação. Uma tentativa real pela interface enviou duas faixas autorizadas, retirou a seleção manual e escolheu neutral/instrumental na revisão educacional 5. A nova revisão preservou as duas faixas e as versões anteriores; controles nativos de PCM encontraram áudio finito sem clipping. O cenário completo continuou reprovado porque o Director usou timeout/fallback e não aplicou os presets/visuais novos. Não confundir sucesso do seletor local com participação do Llama ou aceite global.

Evidências e diagnóstico do falso positivo de downmix: EDITOR_APPLICATION_ACCEPTANCE.md (registro operacional local), [AUDIO_PROCESSING.md](AUDIO_PROCESSING.md). A reedição seguinte preservará a faixa já escolhida com `auto_music=false` e prioridade da seleção existente; esse caso não representa nova escolha automática. A comparação independente da mistura musical ainda não foi aprovada no critério de correlação; picos seguros e escolha registrada não comprovam essa mistura por si. O aceite final da mistura e do vínculo salvo permanece separado do teste de contratos acima e dos resultados anteriores de SFX.
