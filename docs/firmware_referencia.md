# Referência para o firmware da central (ESP32 / Arduino)

> **Atenção:** este código **não foi testado em hardware**. É a mesma lógica do [simulador.py](../simulador.py), que é testada automaticamente, traduzida para C++ (Arduino). Use como base e adapte às bibliotecas de BLE e IR que vocês já usam. As funções marcadas com `TODO` dependem do hardware.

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
// ===================== Configuração =====================
const float RSSI_1M = -59.0;            // RSSI da tag a 1 m: MEDIR com a tag real
const float FATOR_AMBIENTE = 2.0;       // N: 2 = espaço livre; 2.5-4 = sala com móveis
const int   JANELA_FILTRO = 5;          // média móvel de 5 leituras
const unsigned long CONFIRMACAO_MS = 1000;  // tempo mínimo na Zona Vermelha
const unsigned long PERIODO_MS = 500;       // envio de STATUS
const unsigned long TAG_PERDIDA_MS = 3000;  // sem anúncio BLE por 3 s = tag não vista

// Estado (alterado pelos comandos do dashboard)
int  redCm = 120;          // CFG:RED
int  greenCm = 180;        // CFG:GREEN
bool buzzerOn = true;      // BUZZER:ON/OFF
bool bypassOn = false;     // BYPASS:ON/OFF (Modo Pais)
bool tvLigada = true;      // estado que a central ACREDITA (ver docs/limitacoes.md, item 1)

// Filtro de média móvel
float janelaRssi[JANELA_FILTRO];
int   nAmostras = 0, posJanela = 0;

// Tempo mínimo na Zona Vermelha
bool naVermelha = false;
unsigned long vermelhaDesde = 0;

// ===================== Funções do hardware (TODO) =====================
bool lerRssiTag(float &rssi, unsigned long &vistoEm);  // TODO: último anúncio BLE da tag
void enviarIRPower();                                  // TODO: IrSender com 0xFD020707
void bipar(int vezes);                                 // TODO: buzzer
int  lerBateriaTag();                                  // TODO: -1 se desconhecida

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
      Serial.println("|IR:0xFD020707");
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
  if (cmd.startsWith("CFG:")) {                 // CFG:RED=120;GREEN=180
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
  // TODO: iniciar BLE scan, IR e buzzer
}

void loop() {
  lerComandos();

  static unsigned long ultimoEnvio = 0;
  if (millis() - ultimoEnvio < PERIODO_MS) return;
  ultimoEnvio = millis();

  float rssiBruto;
  unsigned long vistoEm;
  bool tagVista = lerRssiTag(rssiBruto, vistoEm) && (millis() - vistoEm < TAG_PERDIDA_MS);

  if (!tagVista) {
    // Sem DIST: o dashboard detecta "Tag sem sinal" após 10 s.
    // A TV mantém o estado atual (decisão de projeto: discutir na banca).
    return;
  }

  float rssi = filtrarRssi(rssiBruto);
  int distCm = rssiParaCm(rssi);
  aplicarHisterese(distCm);

  Serial.print("STATUS|DIST:");
  Serial.print(distCm);
  Serial.print(tvLigada ? "|TV:LIGADA" : "|TV:DESLIGADA");
  int batt = lerBateriaTag();
  if (batt >= 0) { Serial.print("|BATT:"); Serial.print(batt); }
  Serial.print("|RSSI:");
  Serial.println((int)rssi);
}
```

## Como calibrar `RSSI_1M` e `FATOR_AMBIENTE`

1. Coloque a tag a **1 m** da central, no lugar da apresentação, e anote a média do RSSI por ~10 s. Esse valor é o `RSSI_1M`.
2. Afaste a tag para **2 m** e anote a média (`RSSI_2M`).
3. Calcule `N = (RSSI_1M - RSSI_2M) / (10 * log10(2))`, ou seja, `N ≈ (RSSI_1M - RSSI_2M) / 3,01`.

## Testar o firmware contra o dashboard

- **Pela serial:** `python app.py`, conectar na COM da placa e rodar o Pre-Flight Check. "Configuração da central" deve dar ✅ com "ACK:CFG".
- **Pelo Wi-Fi (experimental):** se o ESP32 abrir um servidor TCP que envia as mesmas linhas, use `python app.py --porta socket://IP_DO_ESP32:3333`.
