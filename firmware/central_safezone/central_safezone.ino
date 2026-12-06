// ============================================================
// SafeZone TV - CENTRAL (ESP32 DevKit 30 pinos)
// Placa na IDE: "ESP32 Dev Module"
// Biblioteca necessaria: "IRremoteESP8266" (David Conran) - Gerenciar Bibliotecas
//
// O que faz:
//  1) Escaneia BLE e procura a tag "SAFEZONE-TAG", mede o RSSI (media movel)
//  2) Converte RSSI em distancia (cm) e decide a zona:
//       < RED   -> PERIGO : desliga a TV (IR) uma vez
//       > GREEN -> SEGURA : religa a TV (IR) uma vez
//       entre   -> histerese: mantem o estado ("aguardando recuo")
//  3) MODO APRENDIZADO: aprende o botao liga/desliga do controle da TV
//     (receptor VS1838B) e guarda na memoria (Preferences)
//  4) Fala com o dashboard pela Serial (formato abaixo)
//
// Pinos:
//   D13 -> base do BC337 (LED IR)        D4  <- OUT do VS1838B (receptor IR)
//   D26 -> LED azul (TV ligada/segura)   D27 -> LED amarelo (alerta)
//   D25 -> buzzer                        BOOT (GPIO0) = botao "aprender"
//   VS1838B: VCC -> 3V3 (NAO use 5V), GND -> GND, OUT -> D4
//
// Saida Serial (linhas):
//   STATUS|DIST:149|RSSI:-62|TV:LIGADA|TAG:ON   (TAG:OFF = tag sem sinal ha >5 s)
//   EVENTO:TAG_PERDIDA / EVENTO:TAG_OK
//   EVENTO:PERIGO|DIST:110|IR:0xFD020707
//   EVENTO:SEGURA|DIST:190|IR:RELIGAR
//   EVENTO:APRENDIDO|PROTO:NEC|IR:0xFD020707
//
// Comandos aceitos (terminados em \n):
//   LEARN | TESTIR | RESETIR | CAL1M | TVSTATE:ON / TVSTATE:OFF
//   BUZZER:ON / BUZZER:OFF | BYPASS:ON / BYPASS:OFF | CFG:RED=250;GREEN=350
// ============================================================
#include <Arduino.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <BLEAdvertisedDevice.h>
#include <IRremoteESP8266.h>
#include <IRsend.h>
#include <IRrecv.h>
#include <IRutils.h>
#include <Preferences.h>

// ---------- Pinos ----------
const int PIN_IR_TX      = 13;
const int PIN_IR_RX      = 4;
const int PIN_LED_AZUL   = 26;
const int PIN_LED_AMARELO= 27;
const int PIN_BUZZER     = 25;
const int PIN_LEARN      = 0;   // botao BOOT

// ---------- Configuracao ----------
const long   BAUD            = 9600;   // mesmo baud do app.py (mude aqui se o app mudar)
const char*  TAG_NAME        = "SAFEZONE-TAG";
const float  N_EXP           = 2.5;    // expoente de perda (ambiente interno ~2.0-3.0)
const int    AVG_SAMPLES     = 8;      // tamanho da media movel
const unsigned long TAG_LOST_MS   = 5000;  // sem ver a tag por 5 s => "longe"
const unsigned long IR_COOLDOWN_MS= 4000;  // intervalo minimo entre envios IR
const uint32_t LEARN_TIMEOUT_MS   = 15000;

// IR padrao (usado se nada foi aprendido): Samsung, botao power.
// O Uno/IRremote mostrou Raw-Data 0xFD020707 (LSB first) = 0xE0E040BF no formato
// da IRremoteESP8266 (MSB first). Mesmo botao, so muda a ordem dos bits.
const int      DEF_IR_TYPE  = SAMSUNG;
const uint64_t DEF_IR_VALUE = 0xE0E040BFULL;
const int      IR_REPEATS   = 0;   // se a TV nao reagir, teste 1
const int      DEF_IR_BITS  = 32;

// ---------- Estado ----------
Preferences prefs;
IRsend irsend(PIN_IR_TX);
IRrecv irrecv(PIN_IR_RX, 1024, 50, true);
decode_results irResults;
BLEScan* pScan;

int      irType, irBits;
uint64_t irValue;
int      redCm = 250, greenCm = 350;
int      txPower = -59;          // RSSI medido a 1 m (calibre com CAL1M)
bool     buzzerOn = true, bypass = false;

bool     tvLigada = true;        // assume TV ligada ao iniciar (TVSTATE:OFF corrige)
unsigned long lastIr = 0, lastSeen = 0, lastStatus = 0;
int      rssiBuf[AVG_SAMPLES];
int      rssiCount = 0, rssiIdx = 0;
volatile int  lastRssiRaw = 0;
String   cmdBuf;

// ---------- Utilidades ----------
void beep(int ms) {
  if (!buzzerOn) return;
  unsigned long t = millis();
  while (millis() - t < (unsigned long)ms) {
    digitalWrite(PIN_BUZZER, HIGH); delayMicroseconds(250);
    digitalWrite(PIN_BUZZER, LOW);  delayMicroseconds(250);
  }
}

void printHex(uint64_t v) {
  Serial.print("0x");
  uint32_t hi = (uint32_t)(v >> 32), lo = (uint32_t)v;
  if (hi) Serial.printf("%X%08X", hi, lo); else Serial.printf("%X", lo);
}

void loadConfig() {
  prefs.begin("safezone", false);
  irType  = prefs.getInt("irType", DEF_IR_TYPE);
  irBits  = prefs.getInt("irBits", DEF_IR_BITS);
  irValue = prefs.getULong64("irValue", DEF_IR_VALUE);
  redCm   = prefs.getInt("red", 250);
  greenCm = prefs.getInt("green", 350);
  txPower = prefs.getInt("txPow", -59);
  buzzerOn= prefs.getBool("buzzer", true);
}

void sendIR() {
  irsend.send((decode_type_t)irType, irValue, irBits, IR_REPEATS);
  lastIr = millis();
}

// ---------- BLE ----------
class TagCallback : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice dev) override {
    if (dev.haveName() && dev.getName() == TAG_NAME) {
      rssiBuf[rssiIdx] = dev.getRSSI();
      rssiIdx = (rssiIdx + 1) % AVG_SAMPLES;
      if (rssiCount < AVG_SAMPLES) rssiCount++;
      lastSeen = millis();
    }
  }
};

int avgRssi() {
  if (rssiCount == 0) return 0;
  long s = 0;
  for (int i = 0; i < rssiCount; i++) s += rssiBuf[i];
  return (int)(s / rssiCount);
}

int distanciaCm(int rssi) {
  float d = pow(10.0f, (txPower - rssi) / (10.0f * N_EXP)); // metros
  int cm = (int)(d * 100.0f);
  return constrain(cm, 20, 999);
}

// ---------- Aprendizado do controle ----------
void aprender() {
  Serial.println("EVENTO:APRENDER_INICIO|MSG:aponte o controle e aperte LIGAR/DESLIGAR");
  irrecv.enableIRIn();
  unsigned long t0 = millis();
  bool ok = false;
  while (millis() - t0 < LEARN_TIMEOUT_MS) {
    // pisca os dois LEDs enquanto aguarda
    bool on = ((millis() / 250) % 2) == 0;
    digitalWrite(PIN_LED_AZUL, on); digitalWrite(PIN_LED_AMARELO, on);
    if (irrecv.decode(&irResults)) {
      bool valido = !irResults.repeat && irResults.decode_type != UNKNOWN &&
                    !hasACState(irResults.decode_type) && irResults.bits > 0 &&
                    irResults.bits <= 64;
      if (valido) {
        irType = irResults.decode_type; irValue = irResults.value; irBits = irResults.bits;
        prefs.putInt("irType", irType); prefs.putInt("irBits", irBits);
        prefs.putULong64("irValue", irValue);
        Serial.print("EVENTO:APRENDIDO|PROTO:");
        Serial.print(typeToString((decode_type_t)irType));
        Serial.print("|IR:"); printHex(irValue); Serial.println();
        ok = true;
      }
      irrecv.resume();
      if (ok) break;
    }
    delay(5);
  }
  irrecv.disableIRIn();
  if (!ok) Serial.println("EVENTO:APRENDER_FALHOU|MSG:nenhum sinal valido recebido");
  digitalWrite(PIN_LED_AZUL, LOW); digitalWrite(PIN_LED_AMARELO, LOW);
  beep(ok ? 150 : 500);
}

// ---------- Comandos pela Serial ----------
void handleCmd(String c) {
  c.trim(); c.toUpperCase();
  if (c == "LEARN")        aprender();
  else if (c == "TESTIR")  { sendIR(); Serial.print("EVENTO:TESTE_IR|IR:"); printHex(irValue); Serial.println(); }
  else if (c == "RESETIR") { prefs.remove("irType"); prefs.remove("irBits"); prefs.remove("irValue"); loadConfig(); Serial.println("EVENTO:IR_PADRAO"); }
  else if (c == "CAL1M")   { if (rssiCount) { txPower = avgRssi(); prefs.putInt("txPow", txPower); Serial.print("EVENTO:CAL1M|RSSI:"); Serial.println(txPower); } else Serial.println("EVENTO:CAL1M_FALHOU|MSG:tag nao detectada"); }
  else if (c == "TVSTATE:ON")  tvLigada = true;
  else if (c == "TVSTATE:OFF") tvLigada = false;
  else if (c == "BUZZER:ON")   { buzzerOn = true;  prefs.putBool("buzzer", true);  Serial.println("ACK:BUZZER"); }
  else if (c == "BUZZER:OFF")  { buzzerOn = false; prefs.putBool("buzzer", false); Serial.println("ACK:BUZZER"); }
  else if (c == "BYPASS:ON")   { bypass = true;  Serial.println("ACK:BYPASS"); }
  else if (c == "BYPASS:OFF")  { bypass = false; Serial.println("ACK:BYPASS"); }
  else if (c.startsWith("CFG:")) {
    int r = redCm, g = greenCm;
    int ir = c.indexOf("RED="), ig = c.indexOf("GREEN=");
    if (ir >= 0) r = c.substring(ir + 4).toInt();
    if (ig >= 0) g = c.substring(ig + 6).toInt();
    if (r >= 50 && r <= 400 && g > r && g <= 600) {
      redCm = r; greenCm = g; prefs.putInt("red", r); prefs.putInt("green", g);
      Serial.println("ACK:CFG");
    } else Serial.println("EVENTO:CFG_INVALIDO");
  }
}

void readSerial() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n') { handleCmd(cmdBuf); cmdBuf = ""; }
    else if (ch != '\r' && cmdBuf.length() < 80) cmdBuf += ch;
  }
}

// ---------- Setup / Loop ----------
void setup() {
  Serial.begin(BAUD);
  pinMode(PIN_LED_AZUL, OUTPUT); pinMode(PIN_LED_AMARELO, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);   pinMode(PIN_LEARN, INPUT_PULLUP);
  digitalWrite(PIN_LED_AZUL, LOW); digitalWrite(PIN_LED_AMARELO, LOW);

  loadConfig();
  irsend.begin();

  BLEDevice::init("SAFEZONE-CENTRAL");
  pScan = BLEDevice::getScan();
  pScan->setAdvertisedDeviceCallbacks(new TagCallback(), true);  // true = recebe repeticoes
  pScan->setActiveScan(true);
  pScan->setInterval(100);
  pScan->setWindow(99);

  Serial.println("EVENTO:INICIO|MSG:SafeZone central pronta");
  Serial.print("EVENTO:IR_ATUAL|PROTO:"); Serial.print(typeToString((decode_type_t)irType));
  Serial.print("|IR:"); printHex(irValue); Serial.println();
  beep(100);
}

void loop() {
  // 1 s de escaneamento BLE (bloqueante)
  pScan->start(1, false);
  pScan->clearResults();

  readSerial();
  if (digitalRead(PIN_LEARN) == LOW) { delay(40); if (digitalRead(PIN_LEARN) == LOW) aprender(); }

  // tag perdida por muito tempo => considera longe (limpa media)
  bool visivel = rssiCount > 0 && (millis() - lastSeen) < TAG_LOST_MS;
  if (!visivel) { rssiCount = 0; rssiIdx = 0; }
  int rssi = visivel ? avgRssi() : 0;
  int dist = visivel ? distanciaCm(rssi) : 999;   // 999 so p/ logica interna

  bool podeEnviar = !bypass && (millis() - lastIr) > IR_COOLDOWN_MS;

  if (visivel && dist < redCm && tvLigada && podeEnviar) {
    sendIR(); tvLigada = false;
    Serial.printf("EVENTO:PERIGO|DIST:%d|IR:", dist); printHex(irValue); Serial.println();
    beep(400);
  } else if (visivel && dist > greenCm && !tvLigada && podeEnviar) {
    sendIR(); tvLigada = true;
    Serial.printf("EVENTO:SEGURA|DIST:%d|IR:RELIGAR\n", dist);
    beep(120);
  }

  // LEDs: azul = TV ligada/segura | amarelo = TV desligada (aguardando recuo)
  digitalWrite(PIN_LED_AZUL,    tvLigada ? HIGH : LOW);
  digitalWrite(PIN_LED_AMARELO, tvLigada ? LOW  : HIGH);

  // status periodico (1 s)
  static bool tagVisivelAntes = true;
  if (visivel != tagVisivelAntes) {
    Serial.println(visivel ? "EVENTO:TAG_OK" : "EVENTO:TAG_PERDIDA");
    tagVisivelAntes = visivel;
  }
  // Contrato do dashboard: sem tag => NAO envia DIST (o dashboard conta
  // o heartbeat so por linhas com DIST) e mantem o estado da TV.
  if (visivel)
    Serial.printf("STATUS|DIST:%d|RSSI:%d|TV:%s|TAG:ON\n", dist, rssi,
                  tvLigada ? "LIGADA" : "DESLIGADA");
  else
    Serial.printf("STATUS|TV:%s|TAG:OFF\n", tvLigada ? "LIGADA" : "DESLIGADA");
}
