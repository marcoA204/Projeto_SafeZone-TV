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
Por isso a lógica de `_aplicar_histerese` serve de implementação de
referência para o firmware do ESP32.

Uso standalone (sem o dashboard):
    python simulador.py                 # imprime as linhas no terminal
    python simulador.py --porta COM11   # escreve numa porta real (ex.: par com0com)
"""

import math
import random
import threading
import time

# Código IR "Power" enviado pela central para desligar/ligar a TV.
IR_POWER = "0xFD020707"

# Perfil do modo automático: (distância alvo em cm, segundos para chegar lá).
# Ciclo de ~60 s: criança se aproxima, entra na Vermelha, recua para a
# Amarela (TV continua desligada), recua para a Verde (TV religa).
ROTEIRO_AUTO = [
    (250, 6),
    (90, 14),   # entra na Zona Vermelha -> PERIGO
    (90, 6),
    (150, 8),   # Zona Amarela -> continua desligada ("aguardando recuo")
    (150, 8),
    (210, 8),   # Zona Verde -> SEGURA (religa)
    (250, 10),
]


class SerialSimulada:
    """Substituto de serial.Serial que gera o tráfego da central."""

    INTERVALO_STATUS = 0.5  # segundos entre linhas STATUS (igual ao firmware)

    def __init__(self, porta="SIMULADOR", baudrate=9600, timeout=1):
        self.port = porta
        self.baudrate = baudrate
        self.timeout = timeout

        # --- Estado "físico" simulado ---
        self.distancia_cm = 250.0
        self.bateria = 87.0
        self.auto = True              # segue ROTEIRO_AUTO
        self.silencio_ate = 0.0       # tag "sem sinal" até este instante

        # --- Estado da central (o que o firmware guarda) ---
        self.red_cm = 120
        self.green_cm = 180
        self.buzzer = True
        self.bypass = False
        self.tv_ligada = True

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
        self.distancia_cm = float(max(20, min(400, cm)))

    def silenciar_tag(self, segundos):
        self.silencio_ate = time.time() + segundos

    # ------------------------------------------------------------------
    # Lógica interna (referência para o firmware)
    # ------------------------------------------------------------------
    def _processar_comando(self, cmd):
        """Interpreta o protocolo app -> central."""
        try:
            if cmd.startswith("CFG:"):
                # CFG:RED=120;GREEN=180
                pares = dict(p.split("=") for p in cmd[4:].split(";"))
                self.red_cm = int(pares["RED"])
                self.green_cm = int(pares["GREEN"])
            elif cmd.startswith("BUZZER:"):
                self.buzzer = cmd.endswith("ON")
            elif cmd.startswith("BYPASS:"):
                self.bypass = cmd.endswith("ON")
        except (ValueError, KeyError):
            pass  # firmware ignora comando malformado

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

    def _rssi(self):
        """RSSI pelo modelo log-distância (-59 dBm a 1 m) + ruído."""
        d_m = max(self.distancia_cm / 100.0, 0.1)
        return int(round(-59 - 20 * math.log10(d_m) + random.uniform(-3, 3)))

    def _aplicar_histerese(self, dist):
        """Mesma regra da central: <RED desliga, >GREEN religa, meio mantém."""
        if dist < self.red_cm and self.tv_ligada and not self.bypass:
            self.tv_ligada = False
            return f"EVENTO:PERIGO|DIST:{int(dist)}|IR:{IR_POWER}"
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
            # Ruído pequeno, como o potenciômetro/RSSI real
            dist = max(20, self.distancia_cm + random.uniform(-2, 2))
            self.bateria = max(0.0, self.bateria - 0.005)

            if time.time() >= self.silencio_ate:  # tag "fora do ar"?
                evento = self._aplicar_histerese(dist)
                if evento:
                    self._publicar(evento)
                tv = "LIGADA" if self.tv_ligada else "DESLIGADA"
                self._publicar(
                    f"STATUS|DIST:{int(dist)}|TV:{tv}"
                    f"|BATT:{int(self.bateria)}|RSSI:{self._rssi()}"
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
