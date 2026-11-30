"""
SafeZone TV - Persistência em SQLite
====================================

Guarda em disco (arquivo safezone.db, criado automaticamente) para que nada
se perca se o app fechar ou o PC reiniciar:

  * eventos        -> histórico de auditoria (o mesmo do log da aba Stats)
  * resumo_diario  -> proteções e tempo de tela segura de cada dia
                      (alimenta o gráfico "Últimos 7 dias")
  * config         -> calibração, Perfil Noturno e buzzer

O Modo Pais NÃO é salvo de propósito: se o app reiniciar, a proteção volta.

sqlite3 é da biblioteca padrão do Python (não precisa instalar nada).
Cada operação abre e fecha sua conexão, protegida por um lock, pois o app
chama estes métodos a partir de várias threads.
"""

import json
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS eventos (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    data  TEXT NOT NULL,          -- AAAA-MM-DD
    hora  TEXT NOT NULL,          -- HH:MM:SS
    msg   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS resumo_diario (
    data            TEXT PRIMARY KEY,   -- AAAA-MM-DD
    protecoes       INTEGER NOT NULL,   -- nº de EVENTO:PERIGO no dia
    tempo_seguro_s  INTEGER NOT NULL    -- segundos com TV LIGADA
);
CREATE TABLE IF NOT EXISTS config (
    chave  TEXT PRIMARY KEY,
    valor  TEXT NOT NULL              -- valor em JSON
);
"""

MAX_EVENTOS = 10000  # mantém o arquivo pequeno


class Persistencia:
    def __init__(self, caminho):
        self.caminho = caminho
        self._lock = threading.Lock()
        with self._lock:
            con = sqlite3.connect(self.caminho, timeout=5)
            try:
                con.executescript(SCHEMA)
                # Poda eventos antigos
                con.execute("DELETE FROM eventos WHERE id <= (SELECT MAX(id) FROM eventos) - ?", (MAX_EVENTOS,))
                con.commit()
            finally:
                con.close()

    def _exec(self, sql, params=(), fetch=False):
        with self._lock:
            con = sqlite3.connect(self.caminho, timeout=5)
            try:
                cur = con.execute(sql, params)
                linhas = cur.fetchall() if fetch else None
                con.commit()
                return linhas
            finally:
                con.close()

    # --- Eventos (log de auditoria) ---
    def registrar_evento(self, data, hora, msg):
        self._exec("INSERT INTO eventos (data, hora, msg) VALUES (?, ?, ?)", (data, hora, msg))

    def ultimos_eventos(self, n):
        """Últimos n eventos, mais recente primeiro."""
        linhas = self._exec("SELECT data, hora, msg FROM eventos ORDER BY id DESC LIMIT ?", (n,), fetch=True)
        return [{"data": d, "hora": h, "msg": m} for d, h, m in linhas]

    # --- Resumo diário ---
    def salvar_resumo(self, data, protecoes, tempo_seguro_s):
        self._exec(
            "INSERT INTO resumo_diario (data, protecoes, tempo_seguro_s) VALUES (?, ?, ?) "
            "ON CONFLICT(data) DO UPDATE SET protecoes = excluded.protecoes, "
            "tempo_seguro_s = excluded.tempo_seguro_s",
            (data, int(protecoes), int(tempo_seguro_s)),
        )

    def resumo(self, data):
        linhas = self._exec("SELECT protecoes, tempo_seguro_s FROM resumo_diario WHERE data = ?", (data,), fetch=True)
        return linhas[0] if linhas else None

    def resumos_desde(self, data_inicio):
        """{data: (protecoes, tempo_seguro_s)} a partir de data_inicio (inclusive)."""
        linhas = self._exec(
            "SELECT data, protecoes, tempo_seguro_s FROM resumo_diario WHERE data >= ? ORDER BY data",
            (data_inicio,), fetch=True)
        return {d: (p, t) for d, p, t in linhas}

    # --- Configuração ---
    def salvar_config(self, valores):
        for chave, valor in valores.items():
            self._exec(
                "INSERT INTO config (chave, valor) VALUES (?, ?) "
                "ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
                (chave, json.dumps(valor)))

    def carregar_config(self):
        return {k: json.loads(v) for k, v in self._exec("SELECT chave, valor FROM config", fetch=True)}
