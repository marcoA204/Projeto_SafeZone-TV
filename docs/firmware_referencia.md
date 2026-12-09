# Referência para o firmware da central (ESP32 / Arduino)

## Firmware real da central

O firmware usado na central ESP32 está em [firmware/central_safezone/central_safezone.ino](../firmware/central_safezone/central_safezone.ino) (placa "ESP32 Dev Module", biblioteca IRremoteESP8266, 9600 baud). Ele segue o contrato serial do dashboard:

| Ponto do contrato | No firmware |
|---|---|
| `STATUS\|DIST:<cm>\|RSSI:<dBm>\|TV:LIGADA\|DESLIGADA` | a cada ~1 s (o scan BLE bloqueia 1 s), com o campo extra `TAG:ON` |
| Sem `DIST` quando a tag some | sem a tag por mais de 5 s envia só `STATUS\|TV:...\|TAG:OFF` |
| `DIST` mínimo 20 | `constrain(cm, 20, 999)` |
| `EVENTO:PERIGO\|DIST\|IR` / `EVENTO:SEGURA\|DIST\|IR:RELIGAR` | sim, com intervalo mínimo de 4 s entre envios IR; depois de desligar, só religa após 15 s (a TV LG ignora o "ligar" logo após desligar) |
| `CFG:RED=<cm>;GREEN=<cm>` → `ACK:CFG` | aceita RED 50–400 e GREEN > RED até 600; fora disso responde `EVENTO:CFG_INVALIDO` (sem ACK) e grava os limites na memória (Preferences) |
| `BUZZER:ON/OFF` → `ACK:BUZZER`, `BYPASS:ON/OFF` → `ACK:BYPASS` | sim (o buzzer fica gravado; o BYPASS não, mas o dashboard o reenvia ao conectar) |

Limites padrão da central: **RED = 250 cm, GREEN = 350 cm**, os mesmos padrões do dashboard. O dashboard envia `CFG` ao (re)conectar, então o valor em vigor é sempre o do dashboard; o maior que ele envia (calibração 350 + Perfil Noturno) é RED=400/GREEN=500, dentro da faixa aceita.

Linhas e comandos extras do firmware, que o dashboard ignora sem efeito colateral:
- Linhas: `EVENTO:INICIO`, `EVENTO:IR_ATUAL`, `EVENTO:TAG_OK`, `EVENTO:TAG_PERDIDA`, `EVENTO:APRENDER_INICIO`, `EVENTO:APRENDIDO`, `EVENTO:APRENDER_FALHOU`, `EVENTO:TESTE_IR`, `EVENTO:IR_PADRAO`, `EVENTO:CAL_INICIO`, `EVENTO:CAL1M`, `EVENTO:CALDIST`, `EVENTO:CAL_ATUAL`, `EVENTO:CAL_FALHOU`, `EVENTO:CFG_INVALIDO`. As linhas de calibração usam `CM:` e `RSSI_MEDIO:` (não `DIST:`/`RSSI:`) para o dashboard não confundi-las com leituras.
- Comandos (pelo monitor serial): os de calibração e de IR abaixo, e `TVSTATE:ON/OFF`.
- Linhas de IR: `EVENTO:IR_ATUAL|PROTO|OFF|ON|REP`, `EVENTO:IR_PRESET`, `EVENTO:APRENDER_IGNORADO`, `EVENTO:IR_PRESET_INVALIDO`, `EVENTO:IRREP_INVALIDO`.

### Calibração da distância

A central converte o RSSI em distância pelo modelo `RSSI = RSSI_1M - 10·N·log10(d)`. Os dois números dependem da tag e da sala, por isso são calibrados no local e ficam gravados na placa.

| Comando | O que faz |
|---|---|
| `CAL1M` | com a tag **parada a 1 m**, mede por 8 s e grava o `RSSI_1M` |
| `CAL3M` | com a tag **parada a 3 m**, mede por 8 s e calcula o fator `N` da sala (aceito entre 1,5 e 5,0) |
| `CALDIST:<cm>` | igual ao `CAL3M`, numa distância à escolha (150 a 600 cm) |
| `CALINFO` | mostra `EVENTO:CAL_ATUAL\|RSSI_1M\|N` (também aparece ao ligar) |
| `CALRESET` | volta ao padrão (`RSSI_1M` = -59, `N` = 2,5) |

Pelo dashboard: aba **Ajustes → Calibração da distância (tag)**, botões "Medir a 1 m" e "Medir a 3 m". A tela mostra o andamento e os valores em uso. Pelo Monitor Serial, use os comandos acima.

Faça sempre o `CAL1M` primeiro e depois o `CAL3M`. Se refizer o `CAL1M`, refaça o `CAL3M`. Durante a medição os LEDs piscam e a central não lê outros comandos.

### Códigos IR da TV

A central guarda dois códigos: **OFF**, enviado no `EVENTO:PERIGO`, e **ON**, enviado no `EVENTO:SEGURA`. Eles ficam gravados na memória da placa.

| Comando | O que faz |
|---|---|
| `IRPRESET:LG` | **padrão**: NEC `0x20DF10EF` (botão Power, alterna) |
| `IRPRESET:LG_DISCRETO` | NEC `0x20DFA35C` (POWER OFF) / `0x20DF23DC` (POWER ON). Não alterna, então a TV nunca fica invertida; nem todo modelo LG aceita |
| `IRPRESET:SAMSUNG` | Samsung `0xE0E040BF` (o padrão antigo; a TV LG ignora este protocolo) |
| `TESTIR` / `TESTON` | envia o código OFF / ON na hora |
| `LEARN` | aprende um botão do controle para OFF e ON (também pelo botão BOOT) |
| `LEARNOFF` / `LEARNON` | aprende só o OFF / só o ON (mesmo protocolo do código atual) |
| `IRREP:0..3` | repetições do sinal (teste `IRREP:1` se a TV reagir só às vezes) |
| `RESETIR` | volta ao perfil LG |

**Sem computador (botão BOOT):** a central faz o teste sozinha, ligada só na energia. Os LEDs piscam e o buzzer bipa para confirmar cada ação.

| Botão BOOT | O que faz |
|---|---|
| toque rápido | envia o IR: o 1º toque desliga a TV, o 2º liga, e assim por diante |
| segurar até 1 bipe (2 s) e soltar | troca o perfil: LG → LG_DISCRETO → SAMSUNG; depois pisca 1, 2 ou 3 vezes |
| segurar até o bipe longo (5 s) e soltar | aprende um botão de um controle IR (mesmo que `LEARN`) |
| ao ligar a central | pisca 1/2/3 vezes = perfil atual; 4 piscadas longas = código aprendido |

Na primeira inicialização desta versão, um código antigo gravado (formato de 1 código, padrão Samsung) é apagado e a central passa a usar o perfil LG.

**TV LG:** o *Magic Remote* (controle de apontar, com rodinha) fala por Bluetooth/RF e normalmente não serve para o `LEARN`. Use `IRPRESET:LG` ou aprenda com um controle LG comum, de infravermelho.

As seções abaixo são a referência original, escrita antes do firmware real, com a mesma lógica do simulador.

## Referência original (simulador em C++)

> **Atenção:** este código **não foi testado em hardware**. É a mesma lógica do [simulador.py](../simulador.py), que é testada automaticamente, traduzida para C++ (Arduino/ESP32) com a biblioteca IRremoteESP8266. Use como base. As partes marcadas com `TODO` dependem do hardware: pinos, leitura BLE, buzzer e bateria.

## O que a central precisa fazer

1. **A cada ~500 ms**: ler o RSSI da tag, filtrar, converter em distância, aplicar a histerese e enviar `STATUS`.
2. **Quando mudar de estado**: enviar Power por IR e a linha `EVENTO:PERIGO` ou `EVENTO:SEGURA`.
3. **Sempre**: ler comandos da serial (`CFG`, `BUZZER`, `BYPASS`) e responder `ACK`.

Regras do contrato que o firmware precisa respeitar:
- `DIST` **mínimo 20**: valores abaixo de 20 são lidos pelo app como metros.
- **Não enviar `DIST` quando a tag não for vista.** É isso que faz o alerta "Tag sem sinal" funcionar.
- Linhas terminadas em `\n` (o `Serial.println` usa `\r\n`, e o app aceita os dois).

## Código

```cpp
#include <IRremoteESP8266.h>   // biblioteca citada na documentação do projeto
#include <IRsend.h>

// ===================== Pinos (TODO: ajustar à montagem) =====================
const uint16_t PINO_IR = 4;          // LED IR 940 nm via transistor NPN
const int LED_TAG = 25;              // aceso = tag detectada
const int LED_PROXIMIDADE = 26;      // aceso = criança fora da Zona Verde
const int LED_COMANDO = 27;          // pisca = comando IR enviado

IRsend irsend(PINO_IR);

// Código Power capturado com o exemplo IRrecvDumpV2 NO PRÓPRIO ESP32.
// NÃO copie o 0xFD020707 do Uno: ele está no formato da biblioteca IRremote
// (Arduino). Na IRremoteESP8266, o mesmo Power Samsung costuma aparecer como
// 0xE0E040BF. Se a TV tiver códigos separados de ligar e desligar, use-os
// (resolve o problema do Power alternado; ver limitacoes.md, item 1).
const uint64_t CODIGO_POWER = 0xE0E040BF;   // TODO: confirmar com a captura
const char*    CODIGO_POWER_TXT = "0xE0E040BF";  // vai no campo IR: do EVENTO

// ===================== Configuração =====================
const float RSSI_1M = -59.0;            // RSSI da tag a 1 m: MEDIR com a tag real
const float FATOR_AMBIENTE = 2.0;       // N: 2 = espaço livre; 2.5-4 = sala com móveis
const int   JANELA_FILTRO = 5;          // média móvel de 5 leituras
const unsigned long CONFIRMACAO_MS = 1000;  // tempo mínimo na Zona Vermelha
const unsigned long PERIODO_MS = 500;       // envio de STATUS
const unsigned long TAG_PERDIDA_MS = 3000;  // sem anúncio BLE por 3 s = tag não vista

// Estado (alterado pelos comandos do dashboard)
int  redCm = 250;          // CFG:RED   (mesmo padrão do dashboard)
int  greenCm = 350;        // CFG:GREEN
bool buzzerOn = true;      // BUZZER:ON/OFF
bool bypassOn = false;     // BYPASS:ON/OFF (Modo Pais)
bool tvLigada = true;      // estado que a central ACREDITA (ver docs/limitacoes.md, item 1)

// Filtro de média móvel
float janelaRssi[JANELA_FILTRO];
int   nAmostras = 0, posJanela = 0;

// Tempo mínimo na Zona Vermelha
bool naVermelha = false;
unsigned long vermelhaDesde = 0;

// ===================== Funções do hardware =====================
bool lerRssiTag(float &rssi, unsigned long &vistoEm);  // TODO: último anúncio BLE da tag
void bipar(int vezes);                                 // TODO: buzzer
int  lerBateriaTag();  // TODO: -1 se desconhecida (a tag precisa enviar a tensão da LiPo no anúncio BLE)

void enviarIRPower() {
  irsend.sendSAMSUNG(CODIGO_POWER);
  digitalWrite(LED_COMANDO, HIGH);   // apagado no loop após ~200 ms
}

// ===================== Filtro e conversão =====================
float filtrarRssi(float bruto) {
  janelaRssi[posJanela] = bruto;
  posJanela = (posJanela + 1) % JANELA_FILTRO;
  if (nAmostras < JANELA_FILTRO) nAmostras++;
  float soma = 0;
  for (int i = 0; i < nAmostras; i++) soma += janelaRssi[i];
  return soma / nAmostras;
}

// Modelo log-distância: RSSI = RSSI_1M - 10*N*log10(d)  ->  d = 10^((RSSI_1M - RSSI) / (10*N))
int rssiParaCm(float rssi) {
  float cm = 100.0 * pow(10.0, (RSSI_1M - rssi) / (10.0 * FATOR_AMBIENTE));
  if (cm < 20) cm = 20;   // contrato: DIST < 20 seria lido como metros!
  return (int)cm;
}

// ===================== Histerese com tempo mínimo =====================
void aplicarHisterese(int distCm) {
  unsigned long agora = millis();

  if (distCm < redCm) {
    if (!naVermelha) {                  // acabou de entrar na Vermelha
      naVermelha = true;
      vermelhaDesde = agora;
      if (buzzerOn && tvLigada && !bypassOn) bipar(3);   // aviso prévio
    }
    // millis() - inicio funciona mesmo quando millis() dá a volta (~49 dias)
    if (tvLigada && !bypassOn && agora - vermelhaDesde >= CONFIRMACAO_MS) {
      enviarIRPower();
      tvLigada = false;
      Serial.print("EVENTO:PERIGO|DIST:");
      Serial.print(distCm);
      Serial.print("|IR:");
      Serial.println(CODIGO_POWER_TXT);   // o dashboard mostra o código que vier
    }
    return;
  }

  naVermelha = false;                    // saiu da Vermelha: zera a contagem
  if (distCm > greenCm && !tvLigada) {   // só religa na Zona Verde
    enviarIRPower();
    tvLigada = true;
    Serial.print("EVENTO:SEGURA|DIST:");
    Serial.print(distCm);
    Serial.println("|IR:RELIGAR");
  }
  // Zona Amarela: mantém o estado atual ("aguardando recuo")
}

// ===================== Comandos do dashboard =====================
void processarComando(String cmd) {
  cmd.trim();
  if (cmd.startsWith("CFG:")) {                 // CFG:RED=250;GREEN=350
    int iR = cmd.indexOf("RED="), iG = cmd.indexOf("GREEN=");
    if (iR < 0 || iG < 0) return;
    int red = cmd.substring(iR + 4).toInt();    // toInt() para no ';'
    int green = cmd.substring(iG + 6).toInt();
    if (red <= 0 || green <= red) return;       // incoerente: não aplica nem confirma
    redCm = red;
    greenCm = green;
    Serial.println("ACK:CFG");
  } else if (cmd == "BUZZER:ON" || cmd == "BUZZER:OFF") {
    buzzerOn = cmd.endsWith("ON");
    Serial.println("ACK:BUZZER");
  } else if (cmd == "BYPASS:ON" || cmd == "BYPASS:OFF") {
    bypassOn = cmd.endsWith("ON");
    Serial.println("ACK:BYPASS");
  }
  // Qualquer outra coisa é ignorada (sem ACK)
}

void lerComandos() {
  static String buffer;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      processarComando(buffer);
      buffer = "";
    } else if (c != '\r' && buffer.length() < 64) {
      buffer += c;
    }
  }
}

// ===================== Loop principal =====================
void setup() {
  Serial.begin(9600);
  irsend.begin();
  pinMode(LED_TAG, OUTPUT);
  pinMode(LED_PROXIMIDADE, OUTPUT);
  pinMode(LED_COMANDO, OUTPUT);
  // TODO: iniciar BLE scan (filtrando só o identificador da tag) e buzzer
}

void loop() {
  lerComandos();

  // LED de comando: apaga ~200 ms depois de um envio IR
  static unsigned long ledComandoDesde = 0;
  if (digitalRead(LED_COMANDO) == HIGH) {
    if (ledComandoDesde == 0) ledComandoDesde = millis();
    else if (millis() - ledComandoDesde > 200) { digitalWrite(LED_COMANDO, LOW); ledComandoDesde = 0; }
  }

  static unsigned long ultimoEnvio = 0;
  if (millis() - ultimoEnvio < PERIODO_MS) return;
  ultimoEnvio = millis();

  float rssiBruto;
  unsigned long vistoEm;
  bool tagVista = lerRssiTag(rssiBruto, vistoEm) && (millis() - vistoEm < TAG_PERDIDA_MS);
  digitalWrite(LED_TAG, tagVista ? HIGH : LOW);

  if (!tagVista) {
    // PERDA DE SINAL (decisão de projeto): MANTER o estado da TV.
    //  - TV desligada continua desligada: só religa com a tag vista na Zona Verde.
    //    ("na dúvida, o sistema não libera a TV")
    //  - TV ligada continua ligada: a criança provavelmente saiu do alcance.
    // Não enviamos DIST: o dashboard mostra "Tag sem sinal" após 10 s.
    naVermelha = false;   // cancela uma contagem de confirmação em andamento
    return;
  }

  float rssi = filtrarRssi(rssiBruto);
  int distCm = rssiParaCm(rssi);
  aplicarHisterese(distCm);
  digitalWrite(LED_PROXIMIDADE, distCm <= greenCm ? HIGH : LOW);

  Serial.print("STATUS|DIST:");
  Serial.print(distCm);
  Serial.print(tvLigada ? "|TV:LIGADA" : "|TV:DESLIGADA");
  int batt = lerBateriaTag();
  if (batt >= 0) { Serial.print("|BATT:"); Serial.print(batt); }
  Serial.print("|RSSI:");
  Serial.println((int)rssi);
}
```

## Como capturar o código IR no ESP32

1. Ligue o receptor VS1838B no ESP32 (OUT em um GPIO, VCC em 3,3 V, GND).
2. Na Arduino IDE, abra *Exemplos → IRremoteESP8266 → IRrecvDumpV2* e ajuste o pino.
3. Aponte o controle da TV e aperte **Power**. O monitor serial mostra o protocolo (por exemplo, `SAMSUNG`) e o código (por exemplo, `0xE0E040BF`).
4. Procure também códigos separados de ligar e desligar (teclas de serviço ou um banco de códigos do modelo). Se existirem, use-os no lugar do Power.
5. Coloque o código em `CODIGO_POWER` e `CODIGO_POWER_TXT`, e troque `sendSAMSUNG` pela função do protocolo mostrado.

## Como calibrar `RSSI_1M` e `FATOR_AMBIENTE`

1. Coloque a tag a **1 m** da central, no lugar da apresentação, e anote a média do RSSI por ~10 s. Esse valor é o `RSSI_1M`.
2. Afaste a tag para **2 m** e anote a média (`RSSI_2M`).
3. Calcule `N = (RSSI_1M - RSSI_2M) / (10 * log10(2))`, ou seja, `N ≈ (RSSI_1M - RSSI_2M) / 3,01`.

## Testar o firmware contra o dashboard

- **Pela serial:** `python app.py`, conectar na COM da placa e rodar o Pre-Flight Check. "Configuração da central" deve dar ✅ com "ACK:CFG".
- **Pelo Wi-Fi (experimental):** se o ESP32 abrir um servidor TCP que envia as mesmas linhas, use `python app.py --porta socket://IP_DO_ESP32:3333`.
