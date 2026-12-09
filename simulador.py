"""
SafeZone TV - Simulador da Central (plano B para a demo sem hardware)
=====================================================================

Este módulo imita a central (Arduino Uno hoje / ESP32 no futuro) e gera as
MESMAS linhas do contrato serial que o hardware envia a 9600 baud:

    STATUS|DIST:149|TV:LIGADA|BATT:85|RSSI:-62
    EVENTO:PERIGO|DIST:110|IR:0xFD020707      (TV desliga)
    EVENTO:SEGURA|DIST:190|IR:RELIGAR         (TV religa)

A classe `SerialSimulada` tem a mesma interface que o app.py usa de
`serial.Serial` (in_waiting, readline, write, close, is_open). Assim o
dashboard percorre exatamente o mesmo caminho de código do hardware real.

Ela também OBEDECE aos comandos que o app envia (ver protocolo em app.py):
    CFG:RED=<cm>;GREEN=<cm>   BUZZER:ON|OFF   BYPASS:ON|OFF
e responde com a confirmação opcional ACK:CFG / ACK:BUZZER / ACK:BYPASS.

IMPLEMENTAÇÃO DE REFERÊNCIA PARA O FIRMWARE DO ESP32
A central simulada faz o que o ESP32 deve fazer com o RSSI real:
  1. mede o RSSI da tag (aqui: gerado pelo modelo log-distância + ruído);
  2. FILTRA com média móvel das últimas JANELA_FILTRO leituras
     (o RSSI cru oscila vários dBm mesmo com a tag parada);
  3. converte RSSI -> distância (rssi_para_distancia_cm);
  4. aplica a histerese com TEMPO DE CONFIRMAÇÃO: só desliga a TV se a
     distância ficar abaixo de RED por TEMPO_CONFIRMACAO_S seguidos
     (evita desligar por um pico isolado de ruído).
Ver `_medir_distancia` e `_aplicar_histerese`; docs/firmware_referencia.md
traz o mesmo algoritmo em C++ para Arduino/ESP32.

Uso standalone (sem o dashboard):
    python simulador.py                 # imprime as linhas no terminal
    python simulador.py --porta COM11   # escreve numa porta real (ex.: par com0com)
"""

import math
import random
import threading
import time
from collections import deque

# Código IR "Power" enviado pela central para desligar/ligar a TV.
IR_POWER = "0xFD020707"

# Modelo de propagação BLE (log-distância): RSSI = RSSI_1M - 10*N*log10(d)
RSSI_1M = -59          # RSSI medido com a tag a 1 m (calibrar com a tag real!)
FATOR_AMBIENTE = 2.0   # N: 2 = espaço livre; 2.5-4 = sala com móveis/pessoas
RUIDO_RSSI_DB = 1.5    # amplitude do ruído simulado (+-dBm); o real costuma ser maior
JANELA_FILTRO = 5      # média móvel das últimas 5 leituras (2,5 s a 2 Hz)
TEMPO_CONFIRMACAO_S = 1.0  # tempo mínimo na Zona Vermelha antes de desligar


def distancia_para_rssi(dist_cm):
    d_m = max(dist_cm / 100.0, 0.1)
    return RSSI_1M - 10 * FATOR_AMBIENTE * math.log10(d_m)


def rssi_para_distancia_cm(rssi):
    """Inverso do modelo: estima a distância a partir do RSSI (em dBm)."""
    return 100.0 * 10 ** ((RSSI_1M - rssi) / (10 * FATOR_AMBIENTE))


# Perfil do modo automático: (distância alvo em cm, segundos para chegar lá).
# Ciclo de ~60 s: criança se aproxima, entra na Vermelha, recua para a
# Amarela (TV continua desligada), recua para a Verde (TV religa).
ROTEIRO_AUTO = [
    (420, 6),
    (150, 14),  # entra na Zona Vermelha -> PERIGO
    (150, 6),
    (300, 8),   # Zona Amarela -> continua desligada ("aguardando recuo")
    (300, 8),
    (420, 8),   # Zona Verde -> SEGURA (religa); > 400 vale também no Perfil Noturno
    (420, 10),
]


class SerialSimulada:
    """Substituto de serial.Serial que gera o tráfego da central."""

    INTERVALO_STATUS = 0.5  # segundos entre linhas STATUS (igual ao firmware)

    def __init__(self, porta="SIMULADOR", baudrate=9600, timeout=1):
        self.port = porta
        self.baudrate = baudrate
        self.timeout = timeout

        # --- Estado "físico" simulado ---
        self.distancia_cm = 420.0
        self.bateria = 87.0
        self.auto = True              # segue ROTEIRO_AUTO
        self.silencio_ate = 0.0       # tag "sem sinal" até este instante

        # --- Estado da central (o que o firmware guarda) ---
        self.red_cm = 250             # mesmos padrões do firmware
        self.green_cm = 350
        self.buzzer = True
        self.bypass = False
        self.tv_ligada = True
        self.cal_rssi_1m = RSSI_1M     # calibração da distância (CAL1M / CAL3M)
        self.cal_n = FATOR_AMBIENTE
        self._janela_rssi = deque(maxlen=JANELA_FILTRO)  # filtro de média móvel
        self._vermelha_desde = None   # início da permanência na Zona Vermelha

        self._buffer = []             # linhas prontas para leitura
        self._cond = threading.Condition()
        self._aberta = True
        self._t0 = time.time()
        self._thread = threading.Thread(target=self._gerar, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    # Interface compatível com serial.Serial
    # ------------------------------------------------------------------
    @property
    def is_open(self):
        return self._aberta

    @property
    def in_waiting(self):
        if not self._aberta:
            # Igual ao pyserial: acessar porta fechada gera exceção,
            # o que dispara o auto-recovery do app.py.
            raise OSError("Porta simulada fechada")
        with self._cond:
            return sum(len(l) for l in self._buffer)

    def readline(self):
        """Retorna a próxima linha (bytes) ou b'' após o timeout."""
        if not self._aberta:
            raise OSError("Porta simulada fechada")
        with self._cond:
            if not self._buffer:
                self._cond.wait(self.timeout)
            if not self._buffer:
                return b""
            return self._buffer.pop(0)

    def write(self, dados):
        """Recebe comandos do app (bytes terminados em \\n)."""
        if not self._aberta:
            raise OSError("Porta simulada fechada")
        for cmd in dados.decode("utf-8", errors="ignore").splitlines():
            self._processar_comando(cmd.strip())
        return len(dados)

    def close(self):
        self._aberta = False
        with self._cond:
            self._cond.notify_all()

    # ------------------------------------------------------------------
    # Controles usados pelo painel "Simulador" do dashboard
    # ------------------------------------------------------------------
    def definir_distancia(self, cm):
        self.auto = False
        self.distancia_cm = float(max(20, min(500, cm)))

    def silenciar_tag(self, segundos):
        self.silencio_ate = time.time() + segundos

    # ------------------------------------------------------------------
    # Lógica interna (referência para o firmware)
    # ------------------------------------------------------------------
    def _processar_comando(self, cmd):
        """Interpreta o protocolo app -> central e confirma com ACK:<TIPO>."""
        try:
            if cmd.startswith("CFG:"):
                # CFG:RED=250;GREEN=350
                pares = dict(p.split("=") for p in cmd[4:].split(";"))
                red, green = int(pares["RED"]), int(pares["GREEN"])
                if not 0 < red < green:
                    return            # valores incoerentes: não aplica nem confirma
                self.red_cm, self.green_cm = red, green
                self._publicar("ACK:CFG")
            elif cmd in ("BUZZER:ON", "BUZZER:OFF"):
                self.buzzer = cmd.endswith("ON")
                self._publicar("ACK:BUZZER")
            elif cmd in ("BYPASS:ON", "BYPASS:OFF"):
                self.bypass = cmd.endswith("ON")
                self._publicar("ACK:BYPASS")
            elif cmd in ("CAL1M", "CAL3M"):
                cm = 100 if cmd == "CAL1M" else 300
                self._publicar(f"EVENTO:CAL_INICIO|CM:{cm}|MSG:deixe a tag parada")
                # A central real mede por 8 s; aqui, 1 s basta para a demo
                t = threading.Timer(1.0, self._concluir_calibracao, args=(cm,))
                t.daemon = True
                t.start()
        except (ValueError, KeyError):
            pass  # firmware ignora comando malformado (sem ACK)

    def _concluir_calibracao(self, cm):
        """Mesma conta do firmware: CAL1M grava o RSSI a 1 m; CAL3M calcula N."""
        rssi = int(round(distancia_para_rssi(self.distancia_cm)))
        if cm == 100:
            self.cal_rssi_1m = rssi
            self._publicar(f"EVENTO:CAL1M|RSSI_MEDIO:{rssi}|AMOSTRAS:40")
        else:
            n = (self.cal_rssi_1m - rssi) / (10 * math.log10(cm / 100))
            if not 1.5 <= n <= 5.0:
                self._publicar(f"EVENTO:CAL_FALHOU|RSSI_MEDIO:{rssi}|N:{n:.2f}"
                               "|MSG:N fora de 1.5-5.0; faca o CAL1M antes e confira a distancia")
                return
            self.cal_n = n
            self._publicar(f"EVENTO:CALDIST|CM:{cm}|RSSI_MEDIO:{rssi}|N:{n:.2f}|AMOSTRAS:40")
        self._publicar(f"EVENTO:CAL_ATUAL|RSSI_1M:{self.cal_rssi_1m}|N:{self.cal_n:.2f}")

    def _distancia_auto(self):
        """Interpola a distância conforme o ROTEIRO_AUTO (cíclico)."""
        duracao = sum(d for _, d in ROTEIRO_AUTO)
        t = (time.time() - self._t0) % duracao
        anterior = ROTEIRO_AUTO[-1][0]
        for alvo, dur in ROTEIRO_AUTO:
            if t < dur:
                return anterior + (alvo - anterior) * (t / dur)
            t -= dur
            anterior = alvo
        return anterior

    def _medir_distancia(self):
        """
        Passos 1-3 do firmware: lê o RSSI (cru, com ruído), filtra por média
        móvel e converte em distância. Retorna (distancia_cm, rssi_filtrado).
        """
        bruto = distancia_para_rssi(self.distancia_cm) + random.uniform(-RUIDO_RSSI_DB, RUIDO_RSSI_DB)
        self._janela_rssi.append(bruto)
        rssi = sum(self._janela_rssi) / len(self._janela_rssi)
        return rssi_para_distancia_cm(rssi), rssi

    def _aplicar_histerese(self, dist, agora=None):
        """
        Passo 4: <RED (por TEMPO_CONFIRMACAO_S seguidos) desliga,
        >GREEN religa, entre os dois mantém o estado.
        """
        agora = agora if agora is not None else time.time()
        if dist < self.red_cm:
            if self._vermelha_desde is None:
                self._vermelha_desde = agora   # (firmware: começa a bipar aqui se BUZZER:ON)
            confirmado = agora - self._vermelha_desde >= TEMPO_CONFIRMACAO_S
            if confirmado and self.tv_ligada and not self.bypass:
                self.tv_ligada = False
                return f"EVENTO:PERIGO|DIST:{int(dist)}|IR:{IR_POWER}"
            return None
        self._vermelha_desde = None
        if dist > self.green_cm and not self.tv_ligada:
            self.tv_ligada = True
            return f"EVENTO:SEGURA|DIST:{int(dist)}|IR:RELIGAR"
        return None

    def _publicar(self, linha):
        with self._cond:
            self._buffer.append((linha + "\r\n").encode("utf-8"))
            self._buffer = self._buffer[-50:]  # evita crescer sem limite
            self._cond.notify_all()

    def _gerar(self):
        """Thread que produz as linhas enquanto a porta estiver aberta."""
        while self._aberta:
            if self.auto:
                self.distancia_cm = self._distancia_auto()
            dist, rssi = self._medir_distancia()
            # ATENÇÃO firmware: pelo contrato, DIST < 20 é lido como METROS.
            # Uma estimativa de 15 cm viraria 15 m! Por isso limitamos em 20 cm.
            dist = max(20.0, dist)
            self.bateria = max(0.0, self.bateria - 0.005)

            if time.time() >= self.silencio_ate:  # tag "fora do ar"?
                evento = self._aplicar_histerese(dist)
                if evento:
                    self._publicar(evento)
                tv = "LIGADA" if self.tv_ligada else "DESLIGADA"
                self._publicar(
                    f"STATUS|DIST:{int(dist)}|TV:{tv}"
                    f"|BATT:{int(self.bateria)}|RSSI:{int(round(rssi))}"
                )
            time.sleep(self.INTERVALO_STATUS)


def _main():
    """Execução standalone: imprime ou escreve numa porta serial real."""
    import argparse

    parser = argparse.ArgumentParser(description="Simulador da central SafeZone TV")
    parser.add_argument("--porta", help="porta serial de saída (ex.: COM11). Sem ela, imprime no terminal.")
    args = parser.parse_args()

    sim = SerialSimulada()
    saida = None
    if args.porta:
        import serial
        saida = serial.Serial(args.porta, 9600, timeout=1)
        print(f"Escrevendo em {args.porta} a 9600 baud (Ctrl+C para sair)")
    try:
        while True:
            linha = sim.readline()
            if not linha:
                continue
            if saida:
                saida.write(linha)
                # Repassa comandos recebidos da porta para o simulador
                if saida.in_waiting:
                    sim.write(saida.read(saida.in_waiting))
            else:
                print(linha.decode().strip())
    except KeyboardInterrupt:
        pass
    finally:
        sim.close()
        if saida:
            saida.close()


if __name__ == "__main__":
    _main()
