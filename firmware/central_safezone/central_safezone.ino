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
//  3) Codigos IR: perfis prontos (LG, LG_DISCRETO, SAMSUNG) ou MODO
//     APRENDIZADO com o controle da TV (receptor VS1838B). Fica na memoria.
//     Padrao: LG (NEC 0x20DF10EF, botao Power).
//  4) Fala com o dashboard pela Serial (formato abaixo)
//
// Pinos:
//   D13 -> base do BC337 (LED IR)        D4  <- OUT do VS1838B (receptor IR)
//   D26 -> LED azul (TV ligada/segura)   D27 -> LED amarelo (alerta)
//   D25 -> buzzer                        BOOT (GPIO0) = botao de teste
//   VS1838B: VCC -> 3V3 (NAO use 5V), GND -> GND, OUT -> D4
//
// Botao BOOT (teste sem computador; LEDs piscam e o buzzer bipa juntos):
//   toque rapido      -> envia o IR: 1o toque DESLIGA, 2o LIGA, e assim por diante
//   segurar 2 s (1 bipe) e soltar  -> troca o perfil: LG -> LG_DISCRETO -> SAMSUNG
//                                     depois pisca 1, 2 ou 3 vezes = perfil escolhido
//   segurar 5 s (bipe longo) e soltar -> aprende o botao de um controle IR
//   Ao ligar, pisca 1/2/3 vezes = perfil atual (4 piscadas longas = codigo aprendido)
//
// Saida Serial (linhas):
//   STATUS|DIST:149|RSSI:-62|TV:LIGADA|TAG:ON   (TAG:OFF = tag sem sinal ha >5 s)
//   EVENTO:TAG_PERDIDA / EVENTO:TAG_OK
//   EVENTO:PERIGO|DIST:110|IR:0x20DF10EF
//   EVENTO:SEGURA|DIST:190|IR:RELIGAR
//   EVENTO:APRENDIDO|PROTO:NEC|IR:0x20DF10EF|USO:AMBOS
//   EVENTO:IR_ATUAL|PROTO:NEC|OFF:0x20DF10EF|ON:0x20DF10EF|REP:0
//
// Comandos aceitos (terminados em \n):
//   IR:   IRPRESET:LG | IRPRESET:LG_DISCRETO | IRPRESET:SAMSUNG
//         TESTIR (envia o codigo de DESLIGAR) | TESTON (envia o de LIGAR)
//         LEARN (aprende 1 botao p/ ligar e desligar) | LEARNOFF | LEARNON
//         IRREP:0..3 (repeticoes do sinal) | RESETIR (volta ao perfil LG)
//   Calibracao da distancia (tag PARADA, mede por 8 s):
//         CAL1M (tag a 1 m) e depois CAL3M (tag a 3 m) | CALDIST:<cm> (150-600)
//         CALINFO (mostra os valores) | CALRESET (volta ao padrao)
//   Outros: TVSTATE:ON / TVSTATE:OFF | BUZZER:ON / BUZZER:OFF
//           BYPASS:ON / BYPASS:OFF | CFG:RED=250;GREEN=350
//
// TV LG: o "Magic Remote" (controle de apontar) fala por Bluetooth/RF e
// quase nunca serve para o LEARN. Use IRPRESET:LG (ou LG_DISCRETO), ou
// aprenda com um controle LG comum (infravermelho).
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
const float  N_PADRAO        = 2.5;    // expoente de perda padrao (calibre com CAL3M)
const int    TXPOW_PADRAO    = -59;    // RSSI a 1 m padrao (calibre com CAL1M)
const int    CAL_SEGUNDOS    = 8;      // tempo de medicao de cada ponto da calibracao
const int    AVG_SAMPLES     = 8;      // tamanho da media movel
const unsigned long TAG_LOST_MS   = 5000;  // sem ver a tag por 5 s => "longe"
const unsigned long IR_COOLDOWN_MS= 4000;  // intervalo minimo entre envios IR
const uint32_t LEARN_TIMEOUT_MS   = 15000;
// Depois de desligar, a TV leva alguns segundos para aceitar o "ligar" de
// novo. A central so religa depois deste tempo.
const unsigned long ESPERA_RELIGAR_MS = 15000;

// Perfis de IR. "off" = enviado para DESLIGAR (PERIGO), "on" = para RELIGAR.
//  LG          : protocolo NEC, botao Power (alterna liga/desliga)
//  LG_DISCRETO : NEC, codigos separados POWER OFF / POWER ON (nao alternam,
//                entao a TV nunca fica "invertida"). Nem todo modelo aceita.
//  SAMSUNG     : botao Power Samsung. O Uno/IRremote mostrava 0xFD020707
//                (LSB first) = 0xE0E040BF na IRremoteESP8266 (MSB first).
// A TV LG ignora o protocolo SAMSUNG: era o padrao antigo deste firmware.
struct IrPreset { const char* nome; decode_type_t tipo; uint64_t off; uint64_t on; uint16_t bits; };
const IrPreset PRESETS[] = {
  {"LG",          NEC,     0x20DF10EFULL, 0x20DF10EFULL, 32},
  {"LG_DISCRETO", NEC,     0x20DFA35CULL, 0x20DF23DCULL, 32},
  {"SAMSUNG",     SAMSUNG, 0xE0E040BFULL, 0xE0E040BFULL, 32},
};
const int N_PRESETS     = sizeof(PRESETS) / sizeof(PRESETS[0]);
const int PRESET_PADRAO = 0;   // LG
const int IR_VERSAO     = 2;   // muda o formato salvo: apaga o codigo antigo (Samsung)

// ---------- Estado ----------
Preferences prefs;
IRsend irsend(PIN_IR_TX);
IRrecv irrecv(PIN_IR_RX, 1024, 50, true);
decode_results irResults;
BLEScan* pScan;

int      irType, irBits, irRepeats = 0;
uint64_t irOff, irOn;            // codigo para desligar / para religar
int      redCm = 250, greenCm = 350;
int      txPower = TXPOW_PADRAO; // RSSI medido a 1 m (CAL1M)
float    nExp = N_PADRAO;        // expoente de perda do ambiente (CAL3M / CALDIST)
volatile bool calibrando = false;
volatile long calSoma = 0;
volatile int  calAmostras = 0;
bool     buzzerOn = true, bypass = false;

bool     tvLigada = true;        // assume TV ligada ao iniciar (TVSTATE:OFF corrige)
unsigned long lastIr = 0, lastSeen = 0, lastStatus = 0;
int      rssiBuf[AVG_SAMPLES];
int      rssiCount = 0, rssiIdx = 0;
volatile int  lastRssiRaw = 0;
String   cmdBuf;

// ---------- Utilidades ----------
// Bipa mesmo com o buzzer desligado (retorno do botao BOOT)
void beepForcado(int ms) {
  unsigned long t = millis();
  while (millis() - t < (unsigned long)ms) {
    digitalWrite(PIN_BUZZER, HIGH); delayMicroseconds(250);
    digitalWrite(PIN_BUZZER, LOW);  delayMicroseconds(250);
  }
}

void beep(int ms) {
  if (buzzerOn) beepForcado(ms);
}

// Pisca os dois LEDs (e bipa) n vezes: retorno visual do botao BOOT
void sinalizar(int n, int ms) {
  for (int i = 0; i < n; i++) {
    digitalWrite(PIN_LED_AZUL, HIGH); digitalWrite(PIN_LED_AMARELO, HIGH);
    beepForcado(ms);
    digitalWrite(PIN_LED_AZUL, LOW);  digitalWrite(PIN_LED_AMARELO, LOW);
    delay(250);
  }
}

void printHex(uint64_t v) {
  Serial.print("0x");
  uint32_t hi = (uint32_t)(v >> 32), lo = (uint32_t)v;
  if (hi) Serial.printf("%X%08X", hi, lo); else Serial.printf("%X", lo);
}

void salvarIR() {
  prefs.putInt("irType", irType); prefs.putInt("irBits", irBits);
  prefs.putULong64("irOff", irOff); prefs.putULong64("irOn", irOn);
}

void aplicarPreset(int i) {
  irType = PRESETS[i].tipo; irBits = PRESETS[i].bits;
  irOff = PRESETS[i].off;   irOn = PRESETS[i].on;
  salvarIR();
}

// Indice do perfil em uso, ou -1 se o codigo foi aprendido
int presetAtual() {
  for (int k = 0; k < N_PRESETS; k++)
    if (irType == PRESETS[k].tipo && irOff == PRESETS[k].off && irOn == PRESETS[k].on) return k;
  return -1;
}

void sinalizarPerfil() {
  int k = presetAtual();
  if (k >= 0) sinalizar(k + 1, 150); else sinalizar(4, 400);
}

void imprimirIR(const char* evento) {
  Serial.print(evento); Serial.print("|PROTO:"); Serial.print(typeToString((decode_type_t)irType));
  Serial.print("|OFF:"); printHex(irOff);
  Serial.print("|ON:");  printHex(irOn);
  Serial.print("|REP:"); Serial.println(irRepeats);
}

void loadConfig() {
  prefs.begin("safezone", false);
  // Formato antigo (1 codigo so, padrao Samsung): descarta e usa o perfil LG
  if (prefs.getInt("irVer", 1) < IR_VERSAO) {
    prefs.remove("irType"); prefs.remove("irBits"); prefs.remove("irValue");
    prefs.putInt("irVer", IR_VERSAO);
  }
  const IrPreset& p = PRESETS[PRESET_PADRAO];
  irType  = prefs.getInt("irType", p.tipo);
  irBits  = prefs.getInt("irBits", p.bits);
  irOff   = prefs.getULong64("irOff", p.off);
  irOn    = prefs.getULong64("irOn", p.on);
  irRepeats = prefs.getInt("irRep", 0);
  redCm   = prefs.getInt("red", 250);
  greenCm = prefs.getInt("green", 350);
  txPower = prefs.getInt("txPow", TXPOW_PADRAO);
  nExp    = prefs.getFloat("nExp", N_PADRAO);
  buzzerOn= prefs.getBool("buzzer", true);
}

// desligar=true envia o codigo OFF; false envia o ON
void sendIR(bool desligar) {
  irsend.send((decode_type_t)irType, desligar ? irOff : irOn, irBits, irRepeats);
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
      if (calibrando) { calSoma += dev.getRSSI(); calAmostras++; }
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
  float d = pow(10.0f, (txPower - rssi) / (10.0f * nExp)); // metros
  int cm = (int)(d * 100.0f);
  return constrain(cm, 20, 999);
}

// ---------- Calibracao da distancia ----------
// Modelo: RSSI = RSSI_1M - 10*N*log10(d). CAL1M mede o RSSI_1M; CAL3M (ou
// CALDIST) mede o RSSI numa distancia conhecida e calcula o N da sala:
//   N = (RSSI_1M - RSSI_d) / (10 * log10(d em metros))
// Obs.: os eventos usam CM: e RSSI_MEDIO: (e nao DIST:/RSSI:) para o
// dashboard nao confundir a calibracao com uma leitura de distancia.
void imprimirCal() {
  Serial.printf("EVENTO:CAL_ATUAL|RSSI_1M:%d|N:%.2f\n", txPower, nExp);
}

// Mede o RSSI medio da tag por CAL_SEGUNDOS (LEDs piscando). false = sem tag
bool medirRssiCal(int &media, int &amostras) {
  calSoma = 0; calAmostras = 0; calibrando = true;
  for (int i = 0; i < CAL_SEGUNDOS; i++) {
    digitalWrite(PIN_LED_AZUL, i % 2); digitalWrite(PIN_LED_AMARELO, !(i % 2));
    pScan->start(1, false);
    pScan->clearResults();
  }
  calibrando = false;
  digitalWrite(PIN_LED_AZUL, LOW); digitalWrite(PIN_LED_AMARELO, LOW);
  amostras = calAmostras;
  if (amostras < 5) return false;
  media = (int)lround((double)calSoma / amostras);
  return true;
}

void calibrar(int distCm) {
  Serial.printf("EVENTO:CAL_INICIO|CM:%d|MSG:deixe a tag parada por %d s\n", distCm, CAL_SEGUNDOS);
  int media = 0, amostras = 0;
  if (!medirRssiCal(media, amostras)) {
    Serial.println("EVENTO:CAL_FALHOU|MSG:tag nao detectada (ligada e perto?)");
    beep(500);
    return;
  }
  if (distCm == 100) {
    txPower = media;
    prefs.putInt("txPow", txPower);
    Serial.printf("EVENTO:CAL1M|RSSI_MEDIO:%d|AMOSTRAS:%d|MSG:agora coloque a tag a 3 m e envie CAL3M\n",
                  media, amostras);
  } else {
    float n = (txPower - media) / (10.0f * log10f(distCm / 100.0f));
    if (n < 1.5f || n > 5.0f) {
      Serial.printf("EVENTO:CAL_FALHOU|RSSI_MEDIO:%d|N:%.2f|MSG:N fora de 1.5-5.0; faca o CAL1M antes e confira a distancia\n",
                    media, n);
      beep(500);
      return;
    }
    nExp = n;
    prefs.putFloat("nExp", nExp);
    Serial.printf("EVENTO:CALDIST|CM:%d|RSSI_MEDIO:%d|N:%.2f|AMOSTRAS:%d\n", distCm, media, nExp, amostras);
  }
  imprimirCal();
  beep(150);
}

// ---------- Aprendizado do controle ----------
// uso: 0 = o mesmo botao liga e desliga | 1 = so DESLIGAR | 2 = so LIGAR
void aprender(int uso) {
  Serial.println("EVENTO:APRENDER_INICIO|MSG:aponte o controle para o receptor e aperte o botao");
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
      // LEARNOFF/LEARNON guardam 1 codigo so: precisa ser do mesmo protocolo
      bool mesmoProto = uso == 0 || irResults.decode_type == irType;
      if (valido && mesmoProto) {
        irType = irResults.decode_type; irBits = irResults.bits;
        if (uso != 2) irOff = irResults.value;
        if (uso != 1) irOn  = irResults.value;
        salvarIR();
        Serial.print("EVENTO:APRENDIDO|PROTO:");
        Serial.print(typeToString((decode_type_t)irType));
        Serial.print("|IR:"); printHex(irResults.value);
        Serial.println(uso == 0 ? "|USO:AMBOS" : uso == 1 ? "|USO:DESLIGAR" : "|USO:LIGAR");
        ok = true;
      } else if (!irResults.repeat) {
        // Ajuda no diagnostico: algo chegou, mas nao serve
        Serial.print("EVENTO:APRENDER_IGNORADO|PROTO:");
        Serial.print(typeToString(irResults.decode_type));
        Serial.print("|BITS:"); Serial.print(irResults.bits);
        Serial.println(valido ? "|MSG:protocolo diferente do codigo atual"
                              : "|MSG:sinal nao reconhecido, tente de novo");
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

// ---------- Botao BOOT ----------
// O scan BLE bloqueia o loop por 1 s; a interrupcao garante que um toque
// rapido no meio do scan nao se perca.
volatile bool          botaoApertado = false;   // esta pressionado agora
volatile bool          botaoPronto   = false;   // houve um toque completo
volatile unsigned long botaoDesde = 0, botaoDuracao = 0;
bool proximoTesteDesliga = true;                 // alterna DESLIGA / LIGA

void IRAM_ATTR isrBotao() {
  unsigned long agora = millis();
  if (digitalRead(PIN_LEARN) == LOW) {
    if (!botaoApertado) { botaoApertado = true; botaoDesde = agora; }
  } else if (botaoApertado) {
    botaoApertado = false;
    if (agora - botaoDesde >= 50) { botaoDuracao = agora - botaoDesde; botaoPronto = true; }  // debounce
  }
}

void tratarBotao() {
  // Ainda segurando: espera soltar, avisando ao passar de 2 s e de 5 s
  if (botaoApertado) {
    bool aviso2 = false, aviso5 = false;
    while (botaoApertado && millis() - botaoDesde < 15000) {
      unsigned long t = millis() - botaoDesde;
      if (!aviso2 && t >= 2000) { aviso2 = true; sinalizar(1, 80); }
      if (!aviso5 && t >= 5000) { aviso5 = true; sinalizar(1, 600); }
      delay(10);
    }
  }
  if (!botaoPronto) return;
  unsigned long dur = botaoDuracao;
  botaoPronto = false;

  if (dur >= 5000) {
    aprender(0);
  } else if (dur >= 2000) {
    int k = (presetAtual() + 1) % N_PRESETS;      // aprendido (-1) -> LG
    aplicarPreset(k);
    proximoTesteDesliga = true;
    Serial.print("EVENTO:IR_PRESET|NOME:"); Serial.println(PRESETS[k].nome);
    imprimirIR("EVENTO:IR_ATUAL");
    delay(400);
    sinalizarPerfil();
  } else {
    sendIR(proximoTesteDesliga);
    Serial.print("EVENTO:TESTE_IR|IR:"); printHex(proximoTesteDesliga ? irOff : irOn);
    Serial.println(proximoTesteDesliga ? "|ACAO:DESLIGAR" : "|ACAO:LIGAR");
    proximoTesteDesliga = !proximoTesteDesliga;
    sinalizar(1, 60);
  }
}

// ---------- Comandos pela Serial ----------
void handleCmd(String c) {
  c.trim(); c.toUpperCase();
  if (c == "LEARN")           aprender(0);
  else if (c == "LEARNOFF")   aprender(1);
  else if (c == "LEARNON")    aprender(2);
  else if (c == "TESTIR")  { sendIR(true);  Serial.print("EVENTO:TESTE_IR|IR:"); printHex(irOff); Serial.println(); }
  else if (c == "TESTON")  { sendIR(false); Serial.print("EVENTO:TESTE_IR|IR:"); printHex(irOn);  Serial.println(); }
  else if (c == "RESETIR") { aplicarPreset(PRESET_PADRAO); imprimirIR("EVENTO:IR_PADRAO"); }
  else if (c.startsWith("IRPRESET:")) {
    String nome = c.substring(9);
    int i = -1;
    for (int k = 0; k < N_PRESETS; k++) if (nome == PRESETS[k].nome) i = k;
    if (i >= 0) { aplicarPreset(i); Serial.print("EVENTO:IR_PRESET|NOME:"); Serial.println(nome); imprimirIR("EVENTO:IR_ATUAL"); }
    else Serial.println("EVENTO:IR_PRESET_INVALIDO|MSG:use LG, LG_DISCRETO ou SAMSUNG");
  }
  else if (c.startsWith("IRREP:")) {
    int n = c.substring(6).toInt();
    if (n >= 0 && n <= 3) { irRepeats = n; prefs.putInt("irRep", n); imprimirIR("EVENTO:IR_ATUAL"); }
    else Serial.println("EVENTO:IRREP_INVALIDO|MSG:use 0 a 3");
  }
  else if (c == "CAL1M")    calibrar(100);
  else if (c == "CAL3M")    calibrar(300);
  else if (c.startsWith("CALDIST:")) {
    int cm = c.substring(8).toInt();
    if (cm >= 150 && cm <= 600) calibrar(cm);
    else Serial.println("EVENTO:CAL_FALHOU|MSG:use CALDIST:150 a CALDIST:600");
  }
  else if (c == "CALINFO")  imprimirCal();
  else if (c == "CALRESET") {
    txPower = TXPOW_PADRAO; nExp = N_PADRAO;
    prefs.remove("txPow"); prefs.remove("nExp");
    imprimirCal();
  }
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
  attachInterrupt(digitalPinToInterrupt(PIN_LEARN), isrBotao, CHANGE);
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
  imprimirIR("EVENTO:IR_ATUAL");
  imprimirCal();
  beep(100);
  delay(300);
  sinalizarPerfil();      // 1 = LG, 2 = LG_DISCRETO, 3 = SAMSUNG, 4 longas = aprendido
}

void loop() {
  // 1 s de escaneamento BLE (bloqueante)
  pScan->start(1, false);
  pScan->clearResults();

  readSerial();
  tratarBotao();

  // tag perdida por muito tempo => considera longe (limpa media)
  bool visivel = rssiCount > 0 && (millis() - lastSeen) < TAG_LOST_MS;
  if (!visivel) { rssiCount = 0; rssiIdx = 0; }
  int rssi = visivel ? avgRssi() : 0;
  int dist = visivel ? distanciaCm(rssi) : 999;   // 999 so p/ logica interna

  bool podeEnviar = !bypass && (millis() - lastIr) > IR_COOLDOWN_MS;

  if (visivel && dist < redCm && tvLigada && podeEnviar) {
    sendIR(true); tvLigada = false;
    Serial.printf("EVENTO:PERIGO|DIST:%d|IR:", dist); printHex(irOff); Serial.println();
    beep(400);
  } else if (visivel && dist > greenCm && !tvLigada && podeEnviar &&
             (millis() - lastIr) > ESPERA_RELIGAR_MS) {
    sendIR(false); tvLigada = true;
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
