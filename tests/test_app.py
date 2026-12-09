"""
Testes do dashboard SafeZone TV.

Rodar (na raiz do projeto):
    python -m unittest -v          (biblioteca padrão)
    python -m pytest -v            (se o pytest estiver instalado)
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as A  # noqa: E402

ESTADO_INICIAL = {k: (list(v) if isinstance(v, list) else v) for k, v in A.dados_sistema.items()}


def resetar_estado():
    A.desconectar(registrar=False)
    with A.estado_lock:
        A.dados_sistema.clear()
        A.dados_sistema.update({k: (list(v) if isinstance(v, list) else v) for k, v in ESTADO_INICIAL.items()})
        A.dados_sistema["data_contadores"] = date.today().isoformat()
        A.historico_dist.clear()
        A.pin_estado.update({"erros": 0, "bloqueado_ate": 0.0})
        A.confirmacoes["enviado"].clear()
        A.confirmacoes["ack"].clear()
    A.db = None


def esperar(cond, timeout=8.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if cond():
            return True
        time.sleep(0.05)
    return False


class TestParser(unittest.TestCase):
    def test_status(self):
        p = A.parse_linha("STATUS|DIST:149|TV:LIGADA")
        self.assertEqual((p["tipo"], p["dist_cm"], p["tv"]), ("STATUS", 149, "LIGADA"))
        self.assertIsNone(p["batt"])
        self.assertIsNone(p["rssi"])

    def test_perigo(self):
        p = A.parse_linha("EVENTO:PERIGO|DIST:110|IR:0xFD020707")
        self.assertEqual((p["tipo"], p["dist_cm"], p["ir"]), ("PERIGO", 110, "0xFD020707"))

    def test_segura(self):
        p = A.parse_linha("EVENTO:SEGURA|DIST:190|IR:RELIGAR")
        self.assertEqual((p["tipo"], p["dist_cm"], p["ir"]), ("SEGURA", 190, "RELIGAR"))

    def test_campos_opcionais(self):
        p = A.parse_linha("STATUS|DIST:149|TV:LIGADA|BATT:85|RSSI:-62\r\n")
        self.assertEqual((p["batt"], p["rssi"]), (85, -62))

    def test_metros(self):
        self.assertEqual(A.parse_linha("STATUS|DIST:1.5|TV:LIGADA")["dist_cm"], 150)
        self.assertEqual(A.parse_linha("STATUS|DIST:19|TV:LIGADA")["dist_cm"], 1900)
        self.assertEqual(A.parse_linha("STATUS|DIST:20|TV:LIGADA")["dist_cm"], 20)

    def test_campo_corrompido(self):
        p = A.parse_linha("STATUS|DIST:abc|TV:LIGADA|BATT:")
        self.assertIsNone(p["dist_cm"])
        self.assertEqual(p["tv"], "LIGADA")


class TestRegras(unittest.TestCase):
    def setUp(self):
        resetar_estado()

    def test_zonas(self):
        self.assertEqual(A.calcular_zona(119, 120, 180), "VERMELHA")
        self.assertEqual(A.calcular_zona(120, 120, 180), "AMARELA")
        self.assertEqual(A.calcular_zona(180, 120, 180), "AMARELA")
        self.assertEqual(A.calcular_zona(181, 120, 180), "VERDE")

    def test_limites(self):
        self.assertEqual(A.calcular_limites(250, False), (250, 350))
        self.assertEqual(A.calcular_limites(250, True), (300, 400))

    def test_histerese_conta_so_transicao(self):
        A.processar_linha("EVENTO:PERIGO|DIST:110|IR:0xFD020707")
        A.processar_linha("EVENTO:PERIGO|DIST:105|IR:0xFD020707")  # repetido
        A.processar_linha("STATUS|DIST:300|TV:DESLIGADA")
        d = A.dados_sistema
        self.assertEqual(d["alertas_hoje"], 1)
        self.assertEqual(d["estado_tv"], "DESLIGADA")
        self.assertEqual(d["zona"], "AMARELA")
        self.assertEqual(d["ultimo_codigo_ir"], "0xFD020707")
        A.processar_linha("EVENTO:SEGURA|DIST:380|IR:RELIGAR")
        self.assertEqual(d["estado_tv"], "LIGADA")
        self.assertEqual(d["ultimo_codigo_ir"], "RELIGAR")
        A.processar_linha("EVENTO:PERIGO|DIST:100|IR:0xFD020707")
        self.assertEqual(d["alertas_hoje"], 2)

    def test_bateria_loga_so_na_transicao(self):
        for b in (50, 19, 18, 17):
            A.processar_linha(f"STATUS|DIST:200|TV:LIGADA|BATT:{b}")
        avisos = [e for e in A.dados_sistema["historico_log"] if "Bateria" in e["msg"]]
        self.assertEqual(len(avisos), 1)

    def test_heartbeat_so_com_dist(self):
        """ACK ou linha sem DIST prova que a central vive, não que a tag é vista."""
        A.processar_linha("ACK:CFG")
        self.assertFalse(A.dados_sistema["tag_conectada"])
        self.assertIsNotNone(A.dados_sistema["ultima_linha_ts"])
        A.processar_linha("STATUS|DIST:200|TV:LIGADA")
        self.assertTrue(A.dados_sistema["tag_conectada"])

    def test_heartbeat_timeout(self):
        A.processar_linha("STATUS|DIST:200|TV:LIGADA", agora=1000.0)
        self.assertTrue(A.dados_sistema["tag_conectada"])
        A.tick_monitor(dt=1, agora=1005.0)
        self.assertTrue(A.dados_sistema["tag_conectada"])
        A.tick_monitor(dt=1, agora=1011.0)
        self.assertFalse(A.dados_sistema["tag_conectada"])

    def test_tempo_seguro_so_com_tv_ligada(self):
        A.dados_sistema["status_conexao"] = "Conectado"
        A.processar_linha("STATUS|DIST:200|TV:LIGADA")
        for _ in range(3):
            A.tick_monitor(dt=1)
        A.processar_linha("EVENTO:PERIGO|DIST:100|IR:0xFD020707")
        for _ in range(3):
            A.tick_monitor(dt=1)
        self.assertEqual(A.dados_sistema["tempo_seguro_s"], 3)

    def test_reset_diario(self):
        A.dados_sistema["alertas_hoje"] = 5
        A.dados_sistema["tempo_seguro_s"] = 300
        A.dados_sistema["data_contadores"] = "2026-12-01"
        A.tick_monitor(dt=1, hoje=date(2026, 12, 2))
        self.assertEqual(A.dados_sistema["alertas_hoje"], 0)
        self.assertEqual(A.dados_sistema["tempo_seguro_s"], 0)

    def test_modo_pais_decrementa_um_por_segundo(self):
        A.dados_sistema["modo_pais"] = True
        A.dados_sistema["tempo_restante_modo_pais"] = 3
        A.tick_monitor(dt=1)
        self.assertEqual(A.dados_sistema["tempo_restante_modo_pais"], 2)
        A.tick_monitor(dt=1)
        A.tick_monitor(dt=1)
        self.assertFalse(A.dados_sistema["modo_pais"])


class TestRotas(unittest.TestCase):
    def setUp(self):
        resetar_estado()
        A.MODO_SIMULACAO = True
        self.c = A.app.test_client()

    def tearDown(self):
        A.desconectar(registrar=False)

    def test_calibracao_validacao(self):
        for v in (79, 351, "abc", None, "120.5"):
            r = self.c.post("/api/calibrar", json={"limite": v})
            self.assertEqual(r.status_code, 400, v)
        r = self.c.post("/api/calibrar", json={"limite": "200"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json["limite_vermelho"], r.json["limite_verde"]), (200, 300))

    def test_noturno(self):
        r = self.c.post("/api/toggle_noturno")
        self.assertEqual((r.json["limite_vermelho"], r.json["limite_verde"]), (300, 400))

    def test_csv(self):
        A.adicionar_log("primeiro; com ponto-e-vírgula")
        A.adicionar_log("segundo")
        r = self.c.get("/api/exportar_logs")
        texto = r.data.decode("utf-8")
        self.assertTrue(texto.startswith("﻿Data;Hora;Evento\r\n"))
        linhas = texto.strip().split("\r\n")
        self.assertIn('"primeiro; com ponto-e-vírgula"', linhas[1])  # cronológico e escapado
        self.assertIn("segundo", linhas[2])

    def test_diagnostico_desconectado(self):
        r = self.c.post("/api/diagnostico").json
        self.assertEqual(r["resultado"], "FAIL")
        self.assertEqual(r["checks"][0]["status"], "FAIL")

    def test_fluxo_completo_simulador(self):
        """Conecta no simulador, provoca PERIGO e SEGURA, desconecta sem sobrar threads."""
        antes = threading.active_count()
        r = self.c.post("/api/conectar", json={"porta": "SIMULADOR"})
        self.assertTrue(r.json["sucesso"])
        # CFG enviado após a sincronização
        self.assertTrue(esperar(lambda: A.dados_sistema["ultimo_cfg_ok"] is True))
        self.assertEqual((A.simulador_atual.red_cm, A.simulador_atual.green_cm), (250, 350))

        self.c.post("/api/sim", json={"distancia": 150})
        self.assertTrue(esperar(lambda: A.dados_sistema["estado_tv"] == "DESLIGADA"))
        self.c.post("/api/sim", json={"distancia": 300})
        time.sleep(1.2)
        self.assertEqual(A.dados_sistema["estado_tv"], "DESLIGADA")  # amarela mantém
        self.c.post("/api/sim", json={"distancia": 450})
        self.assertTrue(esperar(lambda: A.dados_sistema["estado_tv"] == "LIGADA"))
        self.assertEqual(A.dados_sistema["alertas_hoje"], 1)
        self.assertIsNotNone(A.dados_sistema["rssi_dbm"])
        self.assertIsNotNone(A.dados_sistema["bateria_tag"])

        diag = self.c.post("/api/diagnostico").json
        self.assertEqual(diag["checks"][0]["status"], "PASS")
        self.assertEqual(diag["checks"][1]["status"], "PASS")

        # Calibração chega ao simulador e muda o comportamento
        self.c.post("/api/calibrar", json={"limite": 200})
        self.assertTrue(esperar(lambda: A.simulador_atual.red_cm == 200))

        # Modo Pais: BYPASS impede o desligamento
        self.c.post("/api/toggle_modo_pais", json={"pin": "1234"})
        self.assertTrue(esperar(lambda: A.simulador_atual.bypass))

        r = self.c.post("/api/conectar", json={})   # toggle -> desconecta
        self.assertEqual(r.json["status"], "Desconectado")
        time.sleep(0.8)
        self.assertLessEqual(threading.active_count(), antes)

    def test_auto_recovery(self):
        self.c.post("/api/conectar", json={"porta": "SIMULADOR"})
        self.assertTrue(esperar(lambda: A.dados_sistema["tag_conectada"]))
        self.c.post("/api/simular_falha")
        self.assertTrue(esperar(lambda: A.dados_sistema["status_conexao"].startswith("Reconectando")))
        self.assertTrue(esperar(lambda: A.dados_sistema["status_conexao"] == "Conectado", timeout=6))

    def test_desconexao_interrompe_recovery(self):
        self.c.post("/api/conectar", json={"porta": "SIMULADOR"})
        self.c.post("/api/simular_falha")
        self.assertTrue(esperar(lambda: A.dados_sistema["status_conexao"].startswith("Reconectando")))
        self.c.post("/api/conectar", json={})       # usuário desconecta durante o recovery
        time.sleep(3)
        self.assertEqual(A.dados_sistema["status_conexao"], "Desconectado")
        self.assertFalse(A.conexao_ativa())


class TestEtapa1(unittest.TestCase):
    """PIN do Modo Pais, persistência em SQLite, gráfico e últimos 7 dias."""

    def setUp(self):
        resetar_estado()
        self.c = A.app.test_client()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        A.db = None
        self.tmp.cleanup()

    def test_pin_errado_e_certo(self):
        r = self.c.post("/api/toggle_modo_pais", json={"pin": "0000"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(A.dados_sistema["modo_pais"])
        r = self.c.post("/api/toggle_modo_pais", json={"pin": "1234"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(A.dados_sistema["modo_pais"])
        # Desativar não pede PIN
        r = self.c.post("/api/toggle_modo_pais", json={})
        self.assertFalse(r.json["modo_pais"])

    def test_pin_bloqueia_apos_5_erros(self):
        for _ in range(4):
            self.assertEqual(self.c.post("/api/toggle_modo_pais", json={"pin": "9"}).status_code, 403)
        self.assertEqual(self.c.post("/api/toggle_modo_pais", json={"pin": "9"}).status_code, 429)
        # Bloqueado: nem o PIN certo passa
        self.assertEqual(self.c.post("/api/toggle_modo_pais", json={"pin": "1234"}).status_code, 429)

    def test_persistencia_sobrevive_reinicio(self):
        caminho = os.path.join(self.tmp.name, "t.db")
        A.db = A.Persistencia(caminho)
        A.processar_linha("EVENTO:PERIGO|DIST:100|IR:0xFD020707")
        A.dados_sistema["tempo_seguro_s"] = 125
        self.c.post("/api/calibrar", json={"limite": 150})
        A.salvar_estado()

        resetar_estado()                       # "reinicia" o app
        A.db = A.Persistencia(caminho)
        A.carregar_estado()
        d = A.dados_sistema
        self.assertEqual(d["alertas_hoje"], 1)
        self.assertEqual(d["tempo_seguro_s"], 125)
        self.assertEqual((d["calibracao_cm"], d["limite_vermelho"], d["limite_verde"]), (150, 150, 250))
        self.assertTrue(any("Zona Vermelha" in e["msg"] for e in d["historico_log"]))
        self.assertFalse(d["modo_pais"])       # Modo Pais nunca é restaurado

    def test_virada_do_dia_salva_dia_anterior(self):
        A.db = A.Persistencia(os.path.join(self.tmp.name, "t.db"))
        A.dados_sistema.update({"data_contadores": "2026-12-01", "alertas_hoje": 4, "tempo_seguro_s": 600})
        A.tick_monitor(dt=1, hoje=date(2026, 12, 2))
        self.assertEqual(A.db.resumo("2026-12-01"), (4, 600))

    def test_semana_tem_7_dias(self):
        A.db = A.Persistencia(os.path.join(self.tmp.name, "t.db"))
        A.dados_sistema["alertas_hoje"] = 2
        dias = self.c.get("/api/semana").json["dias"]
        self.assertEqual(len(dias), 7)
        self.assertEqual(dias[-1]["data"], date.today().isoformat())
        self.assertEqual(dias[-1]["protecoes"], 2)

    def test_historico_distancia_marca_eventos(self):
        A.processar_linha("STATUS|DIST:200|TV:LIGADA")
        A.processar_linha("EVENTO:PERIGO|DIST:100|IR:0xFD020707")
        g = self.c.get("/api/historico_distancia").json
        self.assertEqual([p[1] for p in g["pontos"]], [200, 100])
        self.assertEqual(g["pontos"][1][2], "PERIGO")
        self.assertEqual((g["red"], g["green"]), (250, 350))


class TestEtapa2(unittest.TestCase):
    """Confirmação (ACK) dos comandos e filtro/tempo mínimo do simulador."""

    def setUp(self):
        resetar_estado()
        A.MODO_SIMULACAO = True
        self.c = A.app.test_client()

    def tearDown(self):
        A.desconectar(registrar=False)

    def test_parser_ack(self):
        self.assertEqual(A.parse_linha("ACK:CFG")["ack"], "CFG")
        self.assertIsNone(A.parse_linha("STATUS|DIST:150|TV:LIGADA")["ack"])

    def test_status_confirmacao(self):
        A.confirmacoes["enviado"]["CFG"] = 100.0
        self.assertEqual(A.status_confirmacao("CFG", agora=101.0), "pendente")
        self.assertEqual(A.status_confirmacao("CFG", agora=110.0), "sem_confirmacao")
        A.processar_linha("ACK:CFG", agora=101.5)
        self.assertEqual(A.status_confirmacao("CFG", agora=110.0), "confirmado")
        self.assertIsNone(A.status_confirmacao("BUZZER"))

    def test_simulador_confirma_comandos(self):
        self.c.post("/api/conectar", json={"porta": "SIMULADOR"})
        self.assertTrue(esperar(lambda: A.status_confirmacao("CFG") == "confirmado"))
        self.assertTrue(esperar(lambda: A.status_confirmacao("BUZZER") == "confirmado"))
        diag = self.c.post("/api/diagnostico").json
        self.assertIn("ACK:CFG", diag["checks"][5]["detalhe"])

    def test_tempo_minimo_na_vermelha(self):
        from simulador import SerialSimulada
        sim = SerialSimulada()
        sim.close()                      # usa só a lógica, sem a thread
        sim.red_cm, sim.green_cm = 120, 180
        self.assertIsNone(sim._aplicar_histerese(100, agora=10.0))   # entrou agora
        self.assertIsNone(sim._aplicar_histerese(100, agora=10.5))   # ainda não confirmou
        self.assertIsNone(sim._aplicar_histerese(150, agora=10.8))   # pico isolado: zera
        self.assertIsNone(sim._aplicar_histerese(100, agora=11.0))
        self.assertIn("PERIGO", sim._aplicar_histerese(100, agora=12.0))

    def test_modelo_rssi_ida_e_volta(self):
        from simulador import distancia_para_rssi, rssi_para_distancia_cm
        for cm in (50, 120, 180, 300):
            self.assertAlmostEqual(rssi_para_distancia_cm(distancia_para_rssi(cm)), cm, places=3)



class TestCalibracaoDistancia(unittest.TestCase):
    """Calibração da distância pela tela (CAL1M / CAL3M na central)."""

    def setUp(self):
        resetar_estado()
        A.MODO_SIMULACAO = True
        self.c = A.app.test_client()

    def tearDown(self):
        A.desconectar(registrar=False)

    def test_linhas_de_calibracao_nao_viram_leitura(self):
        for linha in ("EVENTO:CAL_INICIO|CM:300|MSG:deixe a tag parada",
                      "EVENTO:CALDIST|CM:300|RSSI_MEDIO:-90|N:2.31|AMOSTRAS:55"):
            p = A.parse_linha(linha)
            self.assertIsNone(p["dist_cm"])
            self.assertIsNone(p["rssi"])
        p = A.parse_linha("EVENTO:CALDIST|CM:300|RSSI_MEDIO:-90|N:2.31|AMOSTRAS:55")
        self.assertEqual((p["cm"], p["rssi_medio"], p["n_exp"]), (300, -90, 2.31))

    def test_estado_acompanha_a_central(self):
        A.processar_linha("EVENTO:CAL_INICIO|CM:100|MSG:deixe a tag parada")
        self.assertEqual(A.dados_sistema["cal_estado"], "medindo")
        A.processar_linha("EVENTO:CAL1M|RSSI_MEDIO:-77|AMOSTRAS:60")
        A.processar_linha("EVENTO:CAL_ATUAL|RSSI_1M:-77|N:2.50")
        d = A.dados_sistema
        self.assertEqual((d["cal_estado"], d["cal_rssi_1m"], d["cal_n"]), ("ok", -77, 2.5))
        A.processar_linha("EVENTO:CAL_FALHOU|MSG:tag nao detectada")
        self.assertEqual((d["cal_estado"], d["cal_msg"]), ("falhou", "tag nao detectada"))
        self.assertFalse(d["tag_conectada"])          # calibração não é heartbeat da tag
        self.assertEqual(len(A.historico_dist), 0)    # nem ponto no gráfico

    def test_rota_valida_ponto_e_conexao(self):
        self.assertEqual(self.c.post("/api/calibrar_distancia", json={"ponto": 200}).status_code, 400)
        r = self.c.post("/api/calibrar_distancia", json={"ponto": 100})
        self.assertEqual(r.status_code, 409)          # desconectado
        self.assertIn("Conecte", r.json["erro"])

    def test_sem_resposta_da_central(self):
        A.dados_sistema.update(cal_estado="enviado", cal_ts=time.time() - 10)
        self.assertEqual(self.c.get("/api/status").json["cal_estado"], "sem_resposta")

    def test_fluxo_com_simulador(self):
        self.c.post("/api/conectar", json={"porta": "SIMULADOR"})
        self.assertTrue(esperar(lambda: A.dados_sistema["ultimo_cfg_ok"] is True))
        self.c.post("/api/sim", json={"distancia": 100})
        r = self.c.post("/api/calibrar_distancia", json={"ponto": 100})
        self.assertTrue(r.json["sucesso"])
        # Segundo pedido durante a medição é recusado
        self.assertEqual(self.c.post("/api/calibrar_distancia", json={"ponto": 300}).status_code, 409)
        self.assertTrue(esperar(lambda: A.dados_sistema["cal_rssi_1m"] == -59))
        self.assertTrue(esperar(lambda: A.dados_sistema["cal_estado"] == "ok"))

        self.c.post("/api/sim", json={"distancia": 300})
        self.c.post("/api/calibrar_distancia", json={"ponto": 300})
        self.assertTrue(esperar(lambda: A.dados_sistema["cal_n"] not in (None, 2.0)))
        self.assertAlmostEqual(A.dados_sistema["cal_n"], 2.0, delta=0.2)   # FATOR_AMBIENTE do simulador


if __name__ == "__main__":
    unittest.main()
