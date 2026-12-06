# Limitações conhecidas e respostas para a banca

Este documento lista os pontos fracos do SafeZone TV que conhecemos, o que já foi feito para cada um e o que faríamos na próxima versão.

> O SafeZone TV é uma **medida de apoio** e **não substitui a supervisão de um responsável**. O RSSI estima a proximidade, mas não mede a distância exata.

---

## 1. O código IR é "Power", que alterna o estado da TV (liga/desliga)

**O problema.** `0xFD020707` é o botão Power do controle. A TV não recebe a ordem "desligue": ela recebe "troque de estado". A central guarda um `tvLigada` próprio, mas não sabe o estado real da TV. Exemplos de dessincronização:
- Alguém desliga a TV pelo controle. A criança chega perto e a central envia Power: **a TV liga**.
- O IR falha (alguém na frente do emissor ou a TV fora do ângulo). A central acha que desligou, mas a TV continua ligada.

**Hoje.** O dashboard mostra o estado que a *central acredita* ter. Isso fica explícito no README ("o estado da TV vem do `EVENTO` ou do campo `TV:`").

**Como resolver** (em ordem de custo):
1. **Códigos discretos de ligar e desligar.** Alguns fabricantes têm códigos separados para "Power On" e "Power Off", diferentes do Power alternado. É preciso verificar se o modelo usado tem. Se tiver, enviar "Off" duas vezes nunca liga a TV.
2. **Medir o estado real da TV** e fechar a malha:
   - um LDR (sensor de luz) colado no canto da tela, ou
   - um sensor de corrente na tomada (TV ligada consome muito mais que em standby).

   A central só envia Power se o sensor disser que a TV está no estado errado, e depois confere se o comando funcionou (reenvia se não).
3. **HDMI-CEC**: comando de standby pelo cabo HDMI, sem depender de linha de visada. Exige hardware extra.

**Cuidado ao trocar o Uno pelo ESP32:** a mesma tecla pode aparecer com números diferentes conforme a biblioteca. O `0xFD020707` (biblioteca IRremote, no Uno) costuma ser o Power Samsung, que na IRremoteESP8266 aparece como `0xE0E040BF`. Capturem de novo no ESP32 (passo a passo em [firmware_referencia.md](firmware_referencia.md)).

**Resposta curta para a banca:** "O Power do controle IR é alternado, então o sistema assume o estado da TV. A melhoria é medir o estado real com um sensor de luz ou de corrente e só enviar o comando quando necessário. Isso transforma o controle em malha fechada."

---

## 2. O RSSI do Bluetooth oscila muito

**O problema.** O RSSI (intensidade do sinal) varia vários dBm mesmo com a tag parada, por causa de:
- reflexões nas paredes (multipercurso);
- o corpo da criança absorvendo o sinal de 2,4 GHz (tag no bolso ou nas costas);
- a orientação da antena;
- outros aparelhos de 2,4 GHz (Wi-Fi).

Como a distância cresce *exponencialmente* com a queda do RSSI, ±3 dBm podem significar dezenas de centímetros de diferença.

**O que o sistema faz** (em camadas):
1. **Filtro de média móvel**: média das últimas 5 leituras de RSSI antes de converter em distância.
2. **Histerese** (Vermelha / Amarela / Verde): uma oscilação perto do limite não liga e desliga a TV repetidamente. Para religar, a criança precisa ir até a Verde, 100 cm além.
3. **Tempo mínimo na Vermelha**: só desliga se a criança *permanecer* abaixo do limite por 1 s seguido. Um pico isolado de ruído é ignorado. Esse tempo também é a janela dos 3 bipes do aviso prévio.
4. **Calibração por ambiente**: o limite ajustável (80–350 cm) compensa salas diferentes.

Os itens 1 e 3 estão implementados como referência em [simulador.py](../simulador.py) (`_medir_distancia` e `_aplicar_histerese`) e em C++ em [firmware_referencia.md](firmware_referencia.md). Os testes `test_tempo_minimo_na_vermelha` e `test_modelo_rssi_ida_e_volta` cobrem essa lógica.

**Calibração do modelo.** A conversão usa `RSSI = RSSI_1M − 10·N·log10(d)`. Os valores `RSSI_1M` (RSSI a 1 m; usamos -59 dBm) e `N` (fator do ambiente: 2 em espaço livre, 2,5–4 em sala com móveis) precisam ser medidos com a tag real no ambiente da apresentação.

**Resposta curta:** "RSSI dá uma *estimativa* de distância, não uma medida exata. Por isso usamos filtro, histerese e tempo mínimo, e calibramos o modelo no ambiente. Para precisão maior, existe o UWB (Ultra-Wideband), mas com custo maior."

---

## 3. A central não confirmava que aplicou os comandos

**Era assim:** o dashboard sabia que *enviou* `CFG:RED=150;GREEN=210`, mas não sabia se a central aplicou.

**Agora:** a central pode responder `ACK:CFG`, `ACK:BUZZER` e `ACK:BYPASS`. O card de calibração mostra "✔ Confirmado pela central" ou "⚠ Enviado, mas a central não confirmou". O Pre-Flight Check só dá PASS em Configuração quando o ACK chega. O ACK é **opcional**: o Uno atual não responde, e nada quebra.

---

## 4. O heartbeat precisa medir a tag, não a central

Antes, qualquer linha da serial era tratada como "tag viva". Com o ESP32, a central pode estar funcionando sem enxergar a tag (bateria acabou, criança saiu de casa). Agora:
- **qualquer linha** prova que a *central* está viva (Pre-Flight: "Comunicação com a central");
- **só linhas com `DIST`** provam que a *tag* está sendo vista (Pre-Flight: "Heartbeat da tag"; alerta após 10 s).

**Regra para o firmware do ESP32:** não envie `DIST` quando a tag não foi detectada nos últimos segundos.

> Cuidado com o contrato: `DIST` menor que 20 é interpretado como **metros**. O firmware deve enviar no mínimo `DIST:20` (o simulador já limita assim).

---

## 5. Perda de sinal da tag (decisão de projeto)

**Decisão: manter o estado atual da TV e avisar os responsáveis.**

| Onde a tag estava quando sumiu | Comportamento | Justificativa |
|---|---|---|
| Zona Vermelha (TV desligada) | continua desligada | a TV só religa com a tag **vista** na Zona Verde |
| Zona Verde (TV ligada) | continua ligada | a criança provavelmente saiu da sala ou do alcance |
| qualquer | dashboard mostra "Tag sem sinal" após 10 s; LED "tag detectada" apaga | os pais ficam sabendo (bateria, tag esquecida) |

A regra se resume a: **"na dúvida, o sistema não libera a TV"**. A histerese garante isso sem lógica extra, porque o religamento exige uma leitura na Zona Verde.

**Por que não desligar a TV sempre que a tag some?** A tag some por instantes mesmo com a criança longe (corpo bloqueando o sinal, interferência). A TV desligaria sem motivo com os adultos assistindo, e um sistema que incomoda acaba sendo desligado pela família.

**Limitação que não tem solução simples:** se a criança **tirar a tag** e se aproximar com a TV ligada, o sistema não percebe, porque ela deixou de ser detectada longe. Isso vale para qualquer solução baseada em algo que a criança carrega. A alternativa seria detectar a presença sem tag (câmera, radar, ultrassom), que o projeto descartou por custo e privacidade.

---

## 6. Segurança do dashboard

- **Modo Pais** exige PIN para ativar e bloqueia por 60 s após 5 erros. O PIN padrão é `1234`; troque com `--pin`.
- O servidor, por padrão, só aceita conexões do próprio PC (`127.0.0.1`). Com `--host 0.0.0.0`, qualquer aparelho da rede acessa.
- Não há HTTPS nem login de usuário. Para uso real: autenticação, HTTPS e PIN guardado com hash.

---

## 7. Outras limitações

| Limitação | Situação |
|---|---|
| Uma tag por sistema | Proposta de extensão em [trabalhos_futuros.md](trabalhos_futuros.md) |
| Depende de um PC ligado com o dashboard | Conexão por Wi-Fi experimental (`socket://`); ver [trabalhos_futuros.md](trabalhos_futuros.md) |
| No protótipo com Uno, a distância vem de um potenciômetro | É uma simulação física da leitura; o ESP32 usará o RSSI real |
