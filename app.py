"""
SafeZone TV - Dashboard (Flask)
===============================

Recebe as linhas da central (Arduino Uno hoje / ESP32 depois) pela serial a
9600 baud, mantém o estado do sistema e o expõe em /api/status para o
dashboard (templates/index.html + static/main.js, polling a cada 500 ms).

------------------------------------------------------------------------
CONTRATO SERIAL  central -> app   (NÃO ALTERAR sem alterar o firmware)
------------------------------------------------------------------------
    STATUS|DIST:149|TV:LIGADA              leitura periódica
    EVENTO:PERIGO|DIST:110|IR:0xFD020707   central desligou a TV
    EVENTO:SEGURA|DIST:190|IR:RELIGAR      central religou a TV
  Campos opcionais em qualquer linha (separados por "|"):
    BATT:85     bateria da tag em %
    RSSI:-62    intensidade do sinal BLE em dBm
  DIST em cm; se o valor for < 20 ele é tratado como metros (1.5 -> 150 cm).

------------------------------------------------------------------------
PROTOCOLO DE COMANDOS  app -> central   (a implementar no firmware ESP32)
------------------------------------------------------------------------
  Cada comando é uma linha ASCII terminada em "\\n":
    CFG:RED=<cm>;GREEN=<cm>   limites da histerese.
                              RED   = início da Zona Vermelha (desliga se DIST < RED)
                              GREEN = início da Zona Verde   (religa  se DIST > GREEN)
                              Entre RED e GREEN (Amarela) a TV mantém o estado.
                              Ex.: CFG:RED=250;GREEN=350
                              A central (firmware/central_safezone) aceita
                              RED 50-400 e GREEN > RED, até 600; fora disso
                              responde EVENTO:CFG_INVALIDO (sem ACK).
    BUZZER:ON | BUZZER:OFF    liga/desliga o aviso prévio de 3 bipes.
    BYPASS:ON | BYPASS:OFF    Modo Pais: com ON a central NÃO desliga a TV.
    CAL1M | CAL3M             calibração da distância na central (ESP32): a tag
                              fica parada a 1 m / 3 m e a central mede por 8 s.
                              Respostas: EVENTO:CAL_INICIO|CM:<cm>,
                              EVENTO:CAL1M|RSSI_MEDIO:<dBm>,
                              EVENTO:CALDIST|CM:<cm>|RSSI_MEDIO:<dBm>|N:<n>,
                              EVENTO:CAL_ATUAL|RSSI_1M:<dBm>|N:<n>,
                              EVENTO:CAL_FALHOU|MSG:<motivo>.
                              (CM/RSSI_MEDIO, e não DIST/RSSI, para não
                              virarem leituras de distância.)
  O app reenvia os três primeiros comandos sempre que (re)conecta, para a central
  ficar sincronizada com o dashboard. Um firmware que não conhece os
  comandos deve simplesmente ignorar a linha.

  CONFIRMAÇÃO (opcional, central -> app):
    ACK:CFG | ACK:BUZZER | ACK:BYPASS
  Enviada pela central DEPOIS de aplicar o comando. Se o firmware não
  responder (ex.: Uno atual), nada quebra: o dashboard só mostra
  "sem confirmação" em vez de "confirmado pela central".

------------------------------------------------------------------------
HISTERESE (padrão)
------------------------------------------------------------------------
  Vermelha < 250 cm  -> desliga a TV
  Amarela 250-350 cm -> mantém desligada ("aguardando recuo")
  Verde   > 350 cm   -> religa
  RED vem da calibração (80-350 cm); GREEN = RED + 100 cm.
  Perfil Noturno soma +50 cm aos dois limites (padrão 300/400).
  Mesmos padrões do firmware da central (RED=250, GREEN=350). O pior caso
  (calibração 350 + noturno) dá RED=400/GREEN=500, dentro da faixa aceita
  pela central (RED 50-400, GREEN até 600).

------------------------------------------------------------------------
THREADS
------------------------------------------------------------------------
  * Thread de leitura serial: uma por conexão (a anterior é encerrada antes).
  * Thread de monitor: UMA só, iniciada no startup (heartbeat, timer do
    Modo Pais, tempo de tela segura, reset diário).
  * Flask atende requisições em outras threads.
  Todo acesso a `dados_sistema` é protegido por `estado_lock`; toda escrita
  na porta serial por `serial_lock`. Ordem de aquisição: nunca pegar
  `serial_lock` segurando `estado_lock`.

Uso:
    python app.py                    # dashboard em http://127.0.0.1:5000
    python app.py --simulate         # adiciona a porta virtual SIMULADOR
    python app.py --porta COM3       # já conecta na COM3 ao iniciar
    python app.py --host 0.0.0.0     # acessível por outros aparelhos da rede
    python app.py --pin 4321         # PIN para ativar o Modo Pais (padrão 1234)
    python app.py --sem-db           # não grava histórico em disco (safezone.db)
"""

import argparse
import csv
import hmac
import io
import math
import os
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta

import serial
import serial.tools.list_ports
from flask import Flask, Response, jsonify, render_template, request

from persistencia import Persistencia
from simulador import SerialSimulada

app = Flask(__name__)

# ----------------------------------------------------------------------
# Constantes de configuração
# ----------------------------------------------------------------------
BAUD = 9600
HEARTBEAT_TIMEOUT_S = 10        # sem linhas por 10 s => tag sem sinal
BATERIA_BAIXA = 20              # % abaixo da qual alertamos
MAX_TENTATIVAS_RECONEXAO = 5    # auto-recovery desiste depois disso
CALIB_MIN, CALIB_MAX = 80, 350  # faixa aceita para o limite da Zona Vermelha
LARGURA_AMARELA_CM = 100        # GREEN = RED + 100
OFFSET_NOTURNO_CM = 50          # Perfil Noturno afasta os limites
DURACAO_MODO_PAIS_S = 3600      # 1 hora
MAX_LOG = 200
PORTA_SIMULADA = "SIMULADOR"
ESPERA_RESET_UNO_S = 2.0        # abrir a porta reseta o Uno (DTR)
ESPERA_ACK_S = 3.0              # prazo para a central responder ACK:<TIPO>
ESPERA_CAL_INICIO_S = 5.0       # prazo para a central começar a calibração
ESPERA_CAL_FIM_S = 20.0         # prazo para terminar (a central mede por 8 s)
JANELA_GRAFICO_S = 120          # gráfico de distância mostra os últimos 2 min
SALVAR_A_CADA_S = 5             # contadores vão para o banco a cada 5 s
MAX_TENTATIVAS_PIN = 5          # erros seguidos antes de bloquear o PIN
BLOQUEIO_PIN_S = 60

MODO_SIMULACAO = False          # definido por --simulate
PIN_MODO_PAIS = "1234"          # definido por --pin (exigido para ATIVAR o Modo Pais)
db = None                       # Persistencia (SQLite); None = sem persistência (testes)

# ----------------------------------------------------------------------
# Estado global (protegido por estado_lock)
# ----------------------------------------------------------------------
estado_lock = threading.RLock()
serial_lock = threading.Lock()

dados_sistema = {
    "status_conexao": "Desconectado",
    "porta_atual": None,
    "tentativa_reconexao": 0,
    "estado_tv": "LIGADA",          # último estado informado pela central
    "distancia_cm": None,           # None = ainda não recebido
    "zona": None,                   # VERMELHA | AMARELA | VERDE
    "crianca_proxima": False,
    "modo_pais": False,
    "tempo_restante_modo_pais": 0,
    "alertas_hoje": 0,              # nº de EVENTO:PERIGO no dia
    "tempo_seguro_s": 0,            # segundos com TV LIGADA no dia
    "data_contadores": date.today().isoformat(),
    "ultimo_codigo_ir": "Nenhum",   # valor do campo IR: do último EVENTO
    "tag_conectada": False,         # heartbeat (linhas chegando)
    "bateria_tag": None,            # campo BATT (opcional)
    "rssi_dbm": None,               # campo RSSI (opcional)
    "buzzer_ativo": True,
    "perfil_noturno": False,
    "calibracao_cm": 250,
    "limite_vermelho": 250,
    "limite_verde": 350,
    "ultimo_cfg_ok": None,          # True/False após tentar enviar CFG
    "ultima_linha_ts": None,        # epoch da última linha recebida
    "ultima_dist_ts": None,         # epoch da última DIST recebida
    "historico_log": [],            # [{"data","hora","msg"}], mais recente primeiro
    # Calibração da distância na central (CAL1M / CAL3M)
    "cal_estado": None,             # None | enviado | medindo | ok | falhou (status: + sem_resposta)
    "cal_ponto_cm": None,           # 100 ou 300: ponto sendo medido
    "cal_msg": None,                # motivo de falha informado pela central
    "cal_ts": None,                 # epoch do envio / do início da medição
    "cal_rssi_1m": None,            # RSSI a 1 m em uso na central (dBm)
    "cal_n": None,                  # fator N do ambiente em uso na central
}

# Conexão serial atual (protegida por serial_lock)
serial_inst = None
# Controle da thread de leitura: {"parar": Event, "thread": Thread}
conexao = {"parar": None, "thread": None}
# Instância do simulador em uso (para o painel de controle da demo)
simulador_atual = None
_monitor_iniciado = False

# Amostras para o gráfico de distância: (epoch, cm, evento|None).
# 0,5 s por linha -> 240 amostras cobrem a janela de 2 min. Protegido por estado_lock.
historico_dist = deque(maxlen=int(JANELA_GRAFICO_S / 0.5))

# Confirmação dos comandos: instante do último envio e do último ACK por tipo
# (CFG, BUZZER, BYPASS). Protegido por estado_lock.
confirmacoes = {"enviado": {}, "ack": {}}

# Proteção do PIN contra tentativa e erro (protegido por estado_lock)
pin_estado = {"erros": 0, "bloqueado_ate": 0.0}


# ======================================================================
# Utilidades
# ======================================================================
def adicionar_log(mensagem):
    """Registra um evento no histórico de auditoria (mais recente primeiro)."""
    agora = datetime.now()
    entrada = {"data": agora.strftime("%Y-%m-%d"), "hora": agora.strftime("%H:%M:%S"), "msg": mensagem}
    with estado_lock:
        dados_sistema["historico_log"].insert(0, entrada)
        del dados_sistema["historico_log"][MAX_LOG:]
    if db:
        try:
            db.registrar_evento(entrada["data"], entrada["hora"], mensagem)
        except Exception as e:  # falha no disco nunca derruba o sistema
            print(f"[persistência] erro ao gravar evento: {e}")


# ======================================================================
# Persistência (SQLite, ver persistencia.py)
# ======================================================================
CHAVES_CONFIG = ("calibracao_cm", "perfil_noturno", "buzzer_ativo")


def salvar_estado():
    """Grava os contadores do dia e a configuração no banco."""
    if not db:
        return
    with estado_lock:
        d = dados_sistema
        resumo = (d["data_contadores"], d["alertas_hoje"], d["tempo_seguro_s"])
        config = {k: d[k] for k in CHAVES_CONFIG}
    try:
        db.salvar_resumo(*resumo)
        db.salvar_config(config)
    except Exception as e:
        print(f"[persistência] erro ao salvar estado: {e}")


def carregar_estado():
    """Restaura configuração, contadores de hoje e o histórico ao iniciar."""
    if not db:
        return
    config = db.carregar_config()
    hoje = date.today().isoformat()
    resumo = db.resumo(hoje)
    eventos = db.ultimos_eventos(MAX_LOG)
    with estado_lock:
        d = dados_sistema
        if isinstance(config.get("calibracao_cm"), int) and CALIB_MIN <= config["calibracao_cm"] <= CALIB_MAX:
            d["calibracao_cm"] = config["calibracao_cm"]
        for chave in ("perfil_noturno", "buzzer_ativo"):
            if isinstance(config.get(chave), bool):
                d[chave] = config[chave]
        recalcular_limites()
        d["data_contadores"] = hoje
        if resumo:
            d["alertas_hoje"], d["tempo_seguro_s"] = resumo
        d["historico_log"] = eventos


def calcular_limites(calibracao_cm, noturno):
    """Retorna (RED, GREEN) a partir da calibração e do Perfil Noturno."""
    red = calibracao_cm + (OFFSET_NOTURNO_CM if noturno else 0)
    return red, red + LARGURA_AMARELA_CM


def calcular_zona(dist_cm, red, green):
    """Classifica a distância nas zonas da histerese."""
    if dist_cm is None:
        return None
    if dist_cm < red:
        return "VERMELHA"
    if dist_cm <= green:
        return "AMARELA"
    return "VERDE"


def classificar_rssi(rssi):
    """Texto amigável para o RSSI em dBm (mesmas faixas do main.js)."""
    if rssi is None:
        return "N/D"
    if rssi >= -60:
        return "Excelente"
    if rssi >= -75:
        return "Bom"
    if rssi >= -85:
        return "Fraco"
    return "Muito fraco"


def recalcular_limites():
    """Atualiza RED/GREEN e a zona atual. Chamar com estado_lock."""
    red, green = calcular_limites(dados_sistema["calibracao_cm"], dados_sistema["perfil_noturno"])
    dados_sistema["limite_vermelho"] = red
    dados_sistema["limite_verde"] = green
    dados_sistema["zona"] = calcular_zona(dados_sistema["distancia_cm"], red, green)


# ======================================================================
# Parser do contrato serial
# ======================================================================
def parse_linha(linha):
    """
    Converte uma linha do contrato serial em dicionário.

    Ex.: "EVENTO:PERIGO|DIST:110|IR:0xFD020707|BATT:85"
      -> {"tipo": "PERIGO", "dist_cm": 110, "tv": None,
          "ir": "0xFD020707", "batt": 85, "rssi": None}

    Campos ausentes ou inválidos ficam None. A ordem dos campos não importa.
    """
    r = {"tipo": None, "dist_cm": None, "tv": None, "ir": None, "batt": None, "rssi": None, "ack": None,
         "cm": None, "rssi_medio": None, "rssi_1m": None, "n_exp": None, "msg": None}
    for parte in linha.strip().split("|"):
        parte = parte.strip()
        if parte.upper() == "STATUS":
            r["tipo"] = "STATUS"
            continue
        if ":" not in parte:
            continue
        chave, valor = parte.split(":", 1)
        chave, valor = chave.strip().upper(), valor.strip()
        try:
            if chave == "EVENTO":
                r["tipo"] = valor.upper()            # PERIGO | SEGURA
            elif chave == "DIST":
                v = float(valor.lower().replace("cm", ""))
                # Regra do contrato: valores < 20 estão em metros
                r["dist_cm"] = int(round(v * 100)) if v < 20 else int(round(v))
            elif chave == "TV":
                r["tv"] = valor.upper()
            elif chave == "IR":
                r["ir"] = valor
            elif chave == "BATT":
                r["batt"] = max(0, min(100, int(float(valor))))
            elif chave == "RSSI":
                r["rssi"] = int(float(valor))
            elif chave == "ACK":
                r["ack"] = valor.upper()             # CFG | BUZZER | BYPASS
            # Campos da calibração da distância (CAL1M / CAL3M)
            elif chave == "CM":
                r["cm"] = int(float(valor))
            elif chave == "RSSI_MEDIO":
                r["rssi_medio"] = int(float(valor))
            elif chave == "RSSI_1M":
                r["rssi_1m"] = int(float(valor))
            elif chave == "N":
                r["n_exp"] = round(float(valor), 2)
            elif chave == "MSG":
                r["msg"] = valor
        except ValueError:
            pass  # campo corrompido: ignora só ele
    return r


def processar_linha(linha, agora=None):
    """Aplica uma linha recebida ao estado do sistema."""
    agora = agora or time.time()
    p = parse_linha(linha)
    logs = []
    with estado_lock:
        d = dados_sistema

        # Qualquer linha prova que a CENTRAL está viva...
        d["ultima_linha_ts"] = agora

        # ...mas só uma leitura de distância prova que a TAG está sendo vista.
        # Regra 1 - Heartbeat da tag: baseado na última linha com DIST.
        # (Firmware ESP32: não envie DIST quando a tag não for detectada.)
        if p["dist_cm"] is not None:
            if not d["tag_conectada"]:
                d["tag_conectada"] = True
                logs.append("Sinal da tag recebido (heartbeat ativo).")
            d["distancia_cm"] = p["dist_cm"]
            d["ultima_dist_ts"] = agora
            d["zona"] = calcular_zona(p["dist_cm"], d["limite_vermelho"], d["limite_verde"])
            # Amostra para o gráfico; eventos viram marcadores
            evento = p["tipo"] if p["tipo"] in ("PERIGO", "SEGURA") else None
            historico_dist.append((agora, p["dist_cm"], evento))

        if p["batt"] is not None:
            anterior = d["bateria_tag"]
            d["bateria_tag"] = p["batt"]
            # Loga só na transição para "baixa", não a cada linha
            if p["batt"] < BATERIA_BAIXA and (anterior is None or anterior >= BATERIA_BAIXA):
                logs.append(f"AVISO: Bateria da tag baixa ({p['batt']}%). Troque a bateria.")

        if p["rssi"] is not None:
            d["rssi_dbm"] = p["rssi"]

        # Confirmação opcional de comando (ACK:CFG etc.)
        if p["ack"] in ("CFG", "BUZZER", "BYPASS"):
            confirmacoes["ack"][p["ack"]] = agora
            logs.append(f"Central confirmou o comando {p['ack']}.")

        # Calibração da distância (a central mede; o app mostra o resultado)
        if p["tipo"] == "CAL_INICIO":
            d.update(cal_estado="medindo", cal_ponto_cm=p["cm"], cal_msg=None, cal_ts=agora)
            logs.append(f"Calibração: medindo o sinal da tag a {p['cm']} cm (deixe a tag parada)...")
        elif p["tipo"] == "CAL1M":
            d.update(cal_estado="ok", cal_rssi_1m=p["rssi_medio"])
            logs.append(f"Calibração a 1 m concluída: RSSI {p['rssi_medio']} dBm. "
                        "Agora coloque a tag a 3 m e meça de novo.")
        elif p["tipo"] == "CALDIST":
            d.update(cal_estado="ok", cal_n=p["n_exp"])
            logs.append(f"Calibração a {p['cm']} cm concluída: fator do ambiente N = {p['n_exp']}.")
        elif p["tipo"] == "CAL_FALHOU":
            d.update(cal_estado="falhou", cal_msg=p["msg"])
            logs.append(f"Calibração falhou: {p['msg'] or 'motivo não informado'}.")
        if p["tipo"] in ("CAL_ATUAL", "CAL1M", "CALDIST"):
            if p["rssi_1m"] is not None:
                d["cal_rssi_1m"] = p["rssi_1m"]
            if p["n_exp"] is not None:
                d["cal_n"] = p["n_exp"]

        # Regra 2 - Eventos de histerese (a decisão é da central; o app registra)
        if p["tipo"] == "PERIGO":
            d["ultimo_codigo_ir"] = p["ir"] or "Nenhum"
            # Conta só a transição LIGADA -> DESLIGADA (evita contagem dupla)
            if d["estado_tv"] != "DESLIGADA":
                d["estado_tv"] = "DESLIGADA"
                d["crianca_proxima"] = True
                d["alertas_hoje"] += 1
                extra = " (Modo Pais ativo, mas a central não aplicou o BYPASS)" if d["modo_pais"] else ""
                logs.append(f"ALERTA: Criança na Zona Vermelha ({p['dist_cm']} cm). "
                            f"IR {p['ir']} enviado: TV desligada.{extra}")
        elif p["tipo"] == "SEGURA":
            d["ultimo_codigo_ir"] = p["ir"] or "Nenhum"
            if d["estado_tv"] != "LIGADA":
                d["estado_tv"] = "LIGADA"
                d["crianca_proxima"] = False
                logs.append(f"Zona Verde ({p['dist_cm']} cm): distância segura. TV religada.")
        elif p["tv"] in ("LIGADA", "DESLIGADA"):
            # STATUS sincroniza o estado caso algum EVENTO tenha se perdido
            d["estado_tv"] = p["tv"]
            d["crianca_proxima"] = p["tv"] == "DESLIGADA"

    for msg in logs:
        adicionar_log(msg)
    return p


# ======================================================================
# Comunicação serial
# ======================================================================
def abrir_porta(porta):
    """Abre a porta real ou, em modo simulação, a central simulada."""
    global simulador_atual
    if porta == PORTA_SIMULADA and MODO_SIMULACAO:
        simulador_atual = SerialSimulada(porta, BAUD, timeout=1)
        return simulador_atual
    if "://" in porta:
        # EXPERIMENTAL: central via Wi-Fi. Ex.: --porta socket://192.168.0.50:3333
        # O ESP32 abre um servidor TCP e envia as MESMAS linhas do contrato;
        # o pyserial trata a URL como se fosse uma porta serial.
        return serial.serial_for_url(porta, timeout=1)
    return serial.Serial(porta, BAUD, timeout=1)


def enviar_comando(cmd):
    """
    Envia um comando (protocolo app -> central) pela serial.
    Retorna True se escreveu na porta. Sem conexão, só registra: o estado
    fica salvo e é reenviado por sincronizar_central() ao conectar.
    """
    with estado_lock:
        conectado = dados_sistema["status_conexao"] == "Conectado"
    if not conectado:
        adicionar_log(f"Comando {cmd} salvo; será enviado ao conectar.")
        return False
    tipo = cmd.split(":", 1)[0]
    try:
        with estado_lock:
            # Registrado ANTES de escrever: o ACK pode chegar antes do write() retornar
            confirmacoes["enviado"][tipo] = time.time()
        with serial_lock:
            if serial_inst is None or not serial_inst.is_open:
                raise OSError("porta fechada")
            serial_inst.write((cmd + "\n").encode("ascii"))
        adicionar_log(f"Comando enviado à central: {cmd}")
        return True
    except Exception as e:
        adicionar_log(f"Falha ao enviar {cmd}: {e}")
        return False


def status_confirmacao(tipo, agora=None):
    """
    Situação do último comando `tipo` enviado:
      None              nunca enviado nesta conexão
      "pendente"        enviado há menos de ESPERA_ACK_S, aguardando ACK
      "confirmado"      a central respondeu ACK:<tipo> depois do envio
      "sem_confirmacao" prazo esgotado sem ACK (firmware sem suporte ou falha)
    """
    agora = agora or time.time()
    with estado_lock:
        enviado = confirmacoes["enviado"].get(tipo)
        ack = confirmacoes["ack"].get(tipo)
    if enviado is None:
        return None
    if ack is not None and ack >= enviado:
        return "confirmado"
    if agora - enviado < ESPERA_ACK_S:
        return "pendente"
    return "sem_confirmacao"


def comando_cfg():
    with estado_lock:
        return f"CFG:RED={dados_sistema['limite_vermelho']};GREEN={dados_sistema['limite_verde']}"


def enviar_cfg():
    """Envia os limites atuais e guarda se deu certo (usado no diagnóstico)."""
    ok = enviar_comando(comando_cfg())
    with estado_lock:
        dados_sistema["ultimo_cfg_ok"] = ok
    return ok


def sincronizar_central():
    """Envia toda a configuração do dashboard para a central."""
    with estado_lock:
        buzzer = dados_sistema["buzzer_ativo"]
        bypass = dados_sistema["modo_pais"]
    enviar_cfg()
    enviar_comando("BUZZER:ON" if buzzer else "BUZZER:OFF")
    enviar_comando("BYPASS:ON" if bypass else "BYPASS:OFF")


def agendar_sincronizacao(porta):
    """Sincroniza após o reset do Uno (abrir a porta reinicia a placa)."""
    espera = 0.3 if porta == PORTA_SIMULADA else ESPERA_RESET_UNO_S
    t = threading.Timer(espera, sincronizar_central)
    t.daemon = True
    t.start()


def tentar_reconectar(porta, parar):
    """
    Regra 4 - Auto-recovery: até MAX_TENTATIVAS_RECONEXAO tentativas com
    espera crescente (2, 4, 6... s). Para imediatamente se o usuário
    desconectar (evento `parar`). Retorna True se reconectou.
    """
    global serial_inst
    for n in range(1, MAX_TENTATIVAS_RECONEXAO + 1):
        with estado_lock:
            dados_sistema["status_conexao"] = f"Reconectando ({n}/{MAX_TENTATIVAS_RECONEXAO})..."
            dados_sistema["tentativa_reconexao"] = n
        adicionar_log(f"Conexão serial perdida. Tentativa {n}/{MAX_TENTATIVAS_RECONEXAO} em {2 * n} s...")
        if parar.wait(2 * n):          # desconexão manual durante a espera
            return False
        try:
            nova = abrir_porta(porta)
            with serial_lock:
                serial_inst = nova
            with estado_lock:
                dados_sistema["status_conexao"] = "Conectado"
                dados_sistema["tentativa_reconexao"] = 0
            adicionar_log("Reconexão serial bem-sucedida.")
            agendar_sincronizacao(porta)
            return True
        except Exception:
            continue
    with estado_lock:
        dados_sistema["status_conexao"] = "Falha na conexão"
        dados_sistema["tentativa_reconexao"] = 0
        dados_sistema["tag_conectada"] = False
    adicionar_log("CRÍTICO: Auto-recovery esgotou as tentativas. Reconecte manualmente.")
    return False


def escutar_serial(porta, parar):
    """Thread de leitura: lê linhas até `parar` ser sinalizado."""
    while not parar.is_set():
        try:
            with serial_lock:
                s = serial_inst
            if s is None:
                raise OSError("sem porta")
            linha = s.readline().decode("utf-8", errors="ignore").strip()
            if linha:
                processar_linha(linha)
        except Exception:
            if parar.is_set():
                break
            if not tentar_reconectar(porta, parar):
                break


def conectar(porta):
    """Abre a porta e inicia a (única) thread de leitura."""
    global serial_inst
    desconectar(registrar=False)   # garante que não sobra thread antiga
    s = abrir_porta(porta)         # pode lançar exceção (porta ocupada etc.)
    with serial_lock:
        serial_inst = s
    with estado_lock:
        confirmacoes["enviado"].clear()   # nova conexão: confirmações antigas não valem
        confirmacoes["ack"].clear()
        dados_sistema["status_conexao"] = "Conectado"
        dados_sistema["porta_atual"] = porta
        dados_sistema["tentativa_reconexao"] = 0
    adicionar_log(f"Conectado na porta {porta} ({BAUD} baud).")

    parar = threading.Event()
    t = threading.Thread(target=escutar_serial, args=(porta, parar), daemon=True, name="leitor-serial")
    conexao["parar"], conexao["thread"] = parar, t
    t.start()
    agendar_sincronizacao(porta)


def desconectar(registrar=True):
    """Desconexão manual: para a thread (inclusive o auto-recovery) e fecha a porta."""
    global serial_inst
    parar, t = conexao["parar"], conexao["thread"]
    if parar:
        parar.set()
    with serial_lock:
        if serial_inst is not None:
            try:
                serial_inst.close()
            except Exception:
                pass
        serial_inst = None
    if t and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=3)
    conexao["parar"], conexao["thread"] = None, None
    with estado_lock:
        porta = dados_sistema["porta_atual"]
        dados_sistema["status_conexao"] = "Desconectado"
        dados_sistema["tentativa_reconexao"] = 0
        dados_sistema["tag_conectada"] = False
    if registrar:
        adicionar_log(f"Desconectado da porta {porta}.")


def conexao_ativa():
    t = conexao["thread"]
    return t is not None and t.is_alive()


# ======================================================================
# Monitor (uma única thread para todo o processo)
# ======================================================================
def tick_monitor(dt=1.0, hoje=None, agora=None):
    """
    Executa as regras periódicas. `dt` = segundos desde o último tick.
    Separado do loop para poder ser testado.
    """
    hoje = (hoje or date.today()).isoformat()
    agora = agora or time.time()
    logs, enviar_bypass_off, dia_encerrado = [], False, None
    with estado_lock:
        d = dados_sistema
        # Reset diário dos contadores (o dia que terminou vai para o banco antes)
        if d["data_contadores"] != hoje:
            dia_encerrado = (d["data_contadores"], d["alertas_hoje"], d["tempo_seguro_s"])
            d["data_contadores"] = hoje
            d["alertas_hoje"] = 0
            d["tempo_seguro_s"] = 0
            logs.append("Novo dia: contadores de proteções e tempo seguro zerados.")

        # Regra 1 - Heartbeat da tag (10 s sem linhas = sem sinal)
        if d["tag_conectada"] and d["ultima_dist_ts"] and agora - d["ultima_dist_ts"] > HEARTBEAT_TIMEOUT_S:
            d["tag_conectada"] = False
            logs.append(f"ALERTA: Tag sem sinal há mais de {HEARTBEAT_TIMEOUT_S} s.")

        # Regra 3 - Expiração automática do Modo Pais
        if d["modo_pais"] and d["tempo_restante_modo_pais"] > 0:
            d["tempo_restante_modo_pais"] = max(0, d["tempo_restante_modo_pais"] - dt)
            if d["tempo_restante_modo_pais"] <= 0:
                d["modo_pais"] = False
                enviar_bypass_off = True
                logs.append("Modo Pais expirou. Proteção reativada automaticamente.")

        # Tempo de tela segura: TV ligada com a central respondendo
        if d["status_conexao"] == "Conectado" and d["tag_conectada"] and d["estado_tv"] == "LIGADA":
            d["tempo_seguro_s"] += dt

    if dia_encerrado and db:
        try:
            db.salvar_resumo(*dia_encerrado)
        except Exception as e:
            print(f"[persistência] erro ao fechar o dia: {e}")
    for msg in logs:
        adicionar_log(msg)
    if enviar_bypass_off:
        enviar_comando("BYPASS:OFF")


def monitor_regras_negocio():
    ultimo = time.monotonic()
    ultimo_save = ultimo
    while True:
        time.sleep(1)
        agora = time.monotonic()
        tick_monitor(dt=min(agora - ultimo, 5.0))   # limita saltos (ex.: PC suspenso)
        ultimo = agora
        if agora - ultimo_save >= SALVAR_A_CADA_S:
            salvar_estado()
            ultimo_save = agora


def iniciar_monitor():
    """Inicia a thread de monitor uma única vez."""
    global _monitor_iniciado
    if not _monitor_iniciado:
        _monitor_iniciado = True
        threading.Thread(target=monitor_regras_negocio, daemon=True, name="monitor").start()


# ======================================================================
# Diagnóstico (Pre-Flight Check)
# ======================================================================
def executar_diagnostico(agora=None):
    """Testa o estado real do sistema. Retorna lista de checks PASS/WARN/FAIL."""
    agora = agora or time.time()
    with estado_lock:
        d = {k: v for k, v in dados_sistema.items() if k != "historico_log"}
    with serial_lock:
        aberta = serial_inst is not None and serial_inst.is_open

    checks = []

    def add(nome, status, detalhe):
        checks.append({"nome": nome, "status": status, "detalhe": detalhe})

    # 1. Serial
    if d["status_conexao"] == "Conectado" and aberta:
        add("Conexão serial", "PASS", f"Porta {d['porta_atual']} aberta a {BAUD} baud")
    elif d["status_conexao"].startswith("Reconectando"):
        add("Conexão serial", "WARN", d["status_conexao"])
    else:
        add("Conexão serial", "FAIL", f"{d['status_conexao']}: conecte uma porta")

    # 2. Central respondendo (qualquer linha)
    if d["ultima_linha_ts"] is None:
        add("Comunicação com a central", "FAIL", "Nenhuma linha recebida da central")
    else:
        idade = agora - d["ultima_linha_ts"]
        st = "PASS" if idade <= HEARTBEAT_TIMEOUT_S else "FAIL"
        add("Comunicação com a central", st, f"Última linha há {idade:.1f} s (limite {HEARTBEAT_TIMEOUT_S} s)")

    # 3. Heartbeat da tag = leitura de distância recente
    if d["ultima_dist_ts"] is None:
        add("Heartbeat da tag (DIST)", "FAIL", "Nenhum campo DIST recebido")
    else:
        idade = agora - d["ultima_dist_ts"]
        st = "PASS" if idade <= HEARTBEAT_TIMEOUT_S else "FAIL"
        add("Heartbeat da tag (DIST)", st, f"{d['distancia_cm']} cm, zona {d['zona']}, há {idade:.1f} s")

    # 4. Bateria
    if d["bateria_tag"] is None:
        add("Bateria da tag", "WARN", "Central não envia BATT (campo opcional)")
    elif d["bateria_tag"] < BATERIA_BAIXA:
        add("Bateria da tag", "WARN", f"{d['bateria_tag']}%: abaixo de {BATERIA_BAIXA}%")
    else:
        add("Bateria da tag", "PASS", f"{d['bateria_tag']}%")

    # 5. RSSI
    if d["rssi_dbm"] is None:
        add("Sinal BLE (RSSI)", "WARN", "Central não envia RSSI (campo opcional)")
    else:
        add("Sinal BLE (RSSI)", "PASS", f"{d['rssi_dbm']} dBm ({classificar_rssi(d['rssi_dbm'])})")

    # 6. Configuração enviada à central
    limites = f"Vermelha < {d['limite_vermelho']} cm, Verde > {d['limite_verde']} cm"
    conf = status_confirmacao("CFG", agora)
    if not d["ultimo_cfg_ok"]:
        add("Configuração da central", "WARN", f"{limites} (CFG ainda não enviado)")
    elif conf == "confirmado":
        add("Configuração da central", "PASS", f"{limites} (confirmado pela central: ACK:CFG)")
    elif conf == "pendente":
        add("Configuração da central", "WARN", f"{limites} (CFG enviado, aguardando ACK)")
    else:
        add("Configuração da central", "WARN", f"{limites} (CFG enviado, mas a central não confirmou; firmware sem ACK?)")

    if any(c["status"] == "FAIL" for c in checks):
        resultado = "FAIL"
    elif any(c["status"] == "WARN" for c in checks):
        resultado = "WARN"
    else:
        resultado = "PASS"
    return {"resultado": resultado, "checks": checks}


# ======================================================================
# Rotas HTTP
# ======================================================================
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def status():
    """Snapshot do estado (cópia feita dentro do lock)."""
    agora = time.time()
    with estado_lock:
        d = {k: v for k, v in dados_sistema.items() if k != "historico_log"}
        d["historico_log"] = [f"[{e['hora']}] {e['msg']}" for e in dados_sistema["historico_log"]]
    d["tempo_seguro_s"] = int(d["tempo_seguro_s"])
    d["tempo_restante_modo_pais"] = int(math.ceil(d["tempo_restante_modo_pais"]))
    d["ultima_linha_ha_s"] = round(agora - d["ultima_linha_ts"], 1) if d["ultima_linha_ts"] else None
    d["ultima_dist_ha_s"] = round(agora - d["ultima_dist_ts"], 1) if d["ultima_dist_ts"] else None
    d["modo_simulacao"] = MODO_SIMULACAO
    d["confirmacao"] = {t: status_confirmacao(t, agora) for t in ("CFG", "BUZZER", "BYPASS")}
    d["cal_estado"] = estado_calibracao(d, agora)
    d.pop("cal_ts", None)
    d["bateria_baixa"] = BATERIA_BAIXA
    return jsonify(d)


@app.route("/api/portas")
def listar_portas():
    portas = [p.device for p in serial.tools.list_ports.comports()]
    if MODO_SIMULACAO:
        portas.insert(0, PORTA_SIMULADA)
    return jsonify(portas)


@app.route("/api/conectar", methods=["POST"])
def conectar_serial():
    """Botão Conectar/Desconectar (toggle)."""
    if conexao_ativa():
        desconectar()
        return jsonify({"sucesso": True, "status": "Desconectado"})

    porta = (request.get_json(silent=True) or {}).get("porta")
    if not porta:
        return jsonify({"sucesso": False, "erro": "Selecione uma porta serial."}), 400
    try:
        conectar(porta)
        return jsonify({"sucesso": True, "status": "Conectado"})
    except Exception as e:
        adicionar_log(f"Erro ao conectar em {porta}: {e}")
        return jsonify({"sucesso": False, "erro": str(e)})


def verificar_pin(pin, agora=None):
    """
    Confere o PIN do Modo Pais. Retorna (ok, http_status, mensagem_de_erro).
    Após MAX_TENTATIVAS_PIN erros seguidos, bloqueia por BLOQUEIO_PIN_S
    (impede que alguém descubra o PIN tentando todos os números).
    """
    agora = agora or time.time()
    with estado_lock:
        restante = pin_estado["bloqueado_ate"] - agora
        if restante > 0:
            return False, 429, f"Muitas tentativas erradas. Aguarde {int(restante) + 1} s."
        if hmac.compare_digest(str(pin or ""), PIN_MODO_PAIS):
            pin_estado["erros"] = 0
            return True, 200, None
        pin_estado["erros"] += 1
        bloqueou = pin_estado["erros"] >= MAX_TENTATIVAS_PIN
        if bloqueou:
            pin_estado["erros"] = 0
            pin_estado["bloqueado_ate"] = agora + BLOQUEIO_PIN_S
    if bloqueou:
        adicionar_log(f"SEGURANÇA: {MAX_TENTATIVAS_PIN} PINs errados. Modo Pais bloqueado por {BLOQUEIO_PIN_S} s.")
        return False, 429, f"PIN incorreto. Bloqueado por {BLOQUEIO_PIN_S} s."
    adicionar_log("SEGURANÇA: tentativa de ativar o Modo Pais com PIN incorreto.")
    return False, 403, "PIN incorreto."


@app.route("/api/toggle_modo_pais", methods=["POST"])
def toggle_modo_pais():
    """Ativar exige PIN (a criança não pode desligar a proteção); desativar não."""
    with estado_lock:
        ativando = not dados_sistema["modo_pais"]
    if ativando:
        ok, codigo, erro = verificar_pin((request.get_json(silent=True) or {}).get("pin"))
        if not ok:
            return jsonify({"sucesso": False, "erro": erro, "modo_pais": False}), codigo
    with estado_lock:
        ativo = not dados_sistema["modo_pais"]
        dados_sistema["modo_pais"] = ativo
        dados_sistema["tempo_restante_modo_pais"] = DURACAO_MODO_PAIS_S if ativo else 0
    adicionar_log("Modo Pais ATIVADO por 1 hora." if ativo else "Modo Pais DESATIVADO manualmente.")
    enviar_comando("BYPASS:ON" if ativo else "BYPASS:OFF")
    return jsonify({"sucesso": True, "modo_pais": ativo})


@app.route("/api/toggle_buzzer", methods=["POST"])
def toggle_buzzer():
    with estado_lock:
        ativo = not dados_sistema["buzzer_ativo"]
        dados_sistema["buzzer_ativo"] = ativo
    adicionar_log(f"Aviso prévio (buzzer) {'ATIVADO' if ativo else 'DESATIVADO'}.")
    enviar_comando("BUZZER:ON" if ativo else "BUZZER:OFF")
    salvar_estado()
    return jsonify({"buzzer_ativo": ativo})


@app.route("/api/toggle_noturno", methods=["POST"])
def toggle_noturno():
    """Perfil Noturno: afasta os limites em +50 cm e envia o novo CFG."""
    with estado_lock:
        ativo = not dados_sistema["perfil_noturno"]
        dados_sistema["perfil_noturno"] = ativo
        recalcular_limites()
        red, green = dados_sistema["limite_vermelho"], dados_sistema["limite_verde"]
    adicionar_log(f"Perfil Noturno {'ATIVADO' if ativo else 'DESATIVADO'}: Vermelha < {red} cm, Verde > {green} cm.")
    enviar_cfg()
    salvar_estado()
    return jsonify({"perfil_noturno": ativo, "limite_vermelho": red, "limite_verde": green})


@app.route("/api/calibrar", methods=["POST"])
def calibrar():
    """Define o limite da Zona Vermelha (80-350 cm) e envia CFG à central."""
    valor = (request.get_json(silent=True) or {}).get("limite")
    try:
        limite = int(str(valor).strip())
    except (TypeError, ValueError):
        return jsonify({"sucesso": False, "erro": "Valor de calibração inválido: informe um número inteiro em cm."}), 400
    if not CALIB_MIN <= limite <= CALIB_MAX:
        return jsonify({"sucesso": False, "erro": f"Calibração deve estar entre {CALIB_MIN} e {CALIB_MAX} cm."}), 400

    with estado_lock:
        dados_sistema["calibracao_cm"] = limite
        recalcular_limites()
        red, green = dados_sistema["limite_vermelho"], dados_sistema["limite_verde"]
    adicionar_log(f"Calibração: Vermelha < {red} cm, Amarela {red}-{green} cm, Verde > {green} cm.")
    enviar_cfg()
    salvar_estado()
    return jsonify({"sucesso": True, "limite_vermelho": red, "limite_verde": green})


def estado_calibracao(d, agora):
    """Estado da calibração; vira "sem_resposta" se a central não responder no prazo."""
    prazo = {"enviado": ESPERA_CAL_INICIO_S, "medindo": ESPERA_CAL_FIM_S}.get(d["cal_estado"])
    if prazo is not None and d["cal_ts"] is not None and agora - d["cal_ts"] > prazo:
        return "sem_resposta"
    return d["cal_estado"]


@app.route("/api/calibrar_distancia", methods=["POST"])
def calibrar_distancia():
    """Pede à central para medir o sinal da tag a 1 m (CAL1M) ou a 3 m (CAL3M)."""
    ponto = str((request.get_json(silent=True) or {}).get("ponto", "")).strip()
    comando = {"100": "CAL1M", "300": "CAL3M"}.get(ponto)
    if comando is None:
        return jsonify({"sucesso": False, "erro": "Ponto inválido: use 100 (1 m) ou 300 (3 m)."}), 400
    agora = time.time()
    with estado_lock:
        d = dados_sistema
        if d["status_conexao"] != "Conectado":
            return jsonify({"sucesso": False, "erro": "Conecte a central antes de calibrar."}), 409
        if estado_calibracao(d, agora) in ("enviado", "medindo"):
            return jsonify({"sucesso": False, "erro": "Já há uma medição em andamento. Aguarde."}), 409
        d.update(cal_estado="enviado", cal_ponto_cm=int(ponto), cal_msg=None, cal_ts=agora)
    if not enviar_comando(comando):
        with estado_lock:
            dados_sistema.update(cal_estado="falhou", cal_msg="não foi possível enviar o comando à central")
        return jsonify({"sucesso": False, "erro": "Falha ao enviar o comando à central."}), 500
    return jsonify({"sucesso": True, "comando": comando})


@app.route("/api/historico_distancia")
def historico_distancia():
    """Amostras dos últimos JANELA_GRAFICO_S segundos para o gráfico da aba Stats."""
    agora = time.time()
    with estado_lock:
        pontos = [[round(agora - ts, 1), cm, ev] for ts, cm, ev in historico_dist
                  if agora - ts <= JANELA_GRAFICO_S]
        red, green = dados_sistema["limite_vermelho"], dados_sistema["limite_verde"]
    return jsonify({"janela_s": JANELA_GRAFICO_S, "red": red, "green": green, "pontos": pontos})


@app.route("/api/semana")
def semana():
    """Proteções e tempo seguro dos últimos 7 dias (hoje vem do estado ao vivo)."""
    hoje = date.today()
    inicio = (hoje - timedelta(days=6)).isoformat()
    salvos = db.resumos_desde(inicio) if db else {}
    with estado_lock:
        salvos[dados_sistema["data_contadores"]] = (dados_sistema["alertas_hoje"], dados_sistema["tempo_seguro_s"])
    dias = []
    for i in range(6, -1, -1):
        dia = (hoje - timedelta(days=i)).isoformat()
        protecoes, tempo = salvos.get(dia, (0, 0))
        dias.append({"data": dia, "protecoes": int(protecoes), "tempo_seguro_s": int(tempo)})
    return jsonify({"dias": dias, "persistencia": db is not None})


@app.route("/api/diagnostico", methods=["POST"])
def diagnostico():
    adicionar_log("Iniciando Pre-Flight Check...")
    r = executar_diagnostico()
    for c in r["checks"]:
        adicionar_log(f"Check: {c['nome']} [{c['status']}] {c['detalhe']}")
    adicionar_log(f"Pre-Flight Check concluído: {r['resultado']}")
    return jsonify(r)


@app.route("/api/simular_falha", methods=["POST"])
def simular_falha():
    """Fecha a porta sem 'desconexão manual' para disparar o auto-recovery."""
    adicionar_log("CRÍTICO: Falha de hardware simulada (porta fechada à força).")
    with serial_lock:
        if serial_inst is not None and serial_inst.is_open:
            serial_inst.close()
    return jsonify({"sucesso": True})


@app.route("/api/sim", methods=["POST"])
def controlar_simulador():
    """Controles do simulador (só com --simulate). Ex.: {"distancia": 90}."""
    if not MODO_SIMULACAO:
        return jsonify({"sucesso": False, "erro": "Modo simulação desligado."}), 404
    sim = simulador_atual
    if sim is None or not sim.is_open:
        return jsonify({"sucesso": False, "erro": "Conecte na porta SIMULADOR primeiro."}), 409
    dados = request.get_json(silent=True) or {}
    try:
        if "distancia" in dados:
            sim.definir_distancia(int(dados["distancia"]))
        if "auto" in dados:
            sim.auto = bool(dados["auto"])
        if "bateria" in dados:
            sim.bateria = float(max(0, min(100, int(dados["bateria"]))))
        if "silenciar_tag" in dados:
            sim.silenciar_tag(int(dados["silenciar_tag"]))
    except (TypeError, ValueError):
        return jsonify({"sucesso": False, "erro": "Valor inválido."}), 400
    return jsonify({"sucesso": True, "auto": sim.auto, "distancia": int(sim.distancia_cm)})


@app.route("/api/exportar_logs")
def exportar_logs():
    """CSV em ordem cronológica, separador ';' e BOM (abre direto no Excel pt-BR)."""
    with estado_lock:
        entradas = list(reversed(dados_sistema["historico_log"]))
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["Data", "Hora", "Evento"])
    for e in entradas:
        w.writerow([e["data"], e["hora"], e["msg"]])
    nome = f"log_safezone_{date.today().isoformat()}.csv"
    return Response(buf.getvalue().encode("utf-8"), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment;filename={nome}"})


# ======================================================================
# Inicialização
# ======================================================================
def main():
    global MODO_SIMULACAO, PIN_MODO_PAIS, db
    parser = argparse.ArgumentParser(description="Dashboard SafeZone TV")
    parser.add_argument("--simulate", action="store_true", help="habilita a porta virtual SIMULADOR (sem hardware)")
    parser.add_argument("--porta", help="conecta nesta porta ao iniciar (ex.: COM3 ou SIMULADOR)")
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 para acessar de outro aparelho na rede")
    parser.add_argument("--web-port", type=int, default=5000)
    parser.add_argument("--pin", default=PIN_MODO_PAIS, help="PIN para ativar o Modo Pais (padrão 1234)")
    parser.add_argument("--db", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "safezone.db"),
                        help="arquivo SQLite do histórico (padrão: safezone.db ao lado do app.py)")
    parser.add_argument("--sem-db", action="store_true", help="não salva nada em disco")
    args = parser.parse_args()

    MODO_SIMULACAO = args.simulate
    PIN_MODO_PAIS = args.pin
    if not args.sem_db:
        db = Persistencia(args.db)
        carregar_estado()
    iniciar_monitor()
    adicionar_log("Sistema inicializado" + (" em MODO SIMULAÇÃO." if MODO_SIMULACAO else "."))
    if args.porta:
        try:
            conectar(args.porta)
        except Exception as e:
            print(f"Não foi possível conectar em {args.porta}: {e}")

    print(f"Dashboard em http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.web_port}")
    try:
        # debug/reloader desligados: o reloader criaria threads duplicadas
        app.run(host=args.host, port=args.web_port, debug=False, use_reloader=False, threaded=True)
    finally:
        salvar_estado()   # Ctrl+C: grava os contadores antes de sair


if __name__ == "__main__":
    main()
