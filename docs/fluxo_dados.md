# Fluxo de dados: SafeZone TV

## Visão geral

```mermaid
flowchart LR
    TAG["Tag BLE<br/>(com a criança)"] -- "anúncio BLE<br/>(RSSI)" --> CENTRAL
    POT["Potenciômetro<br/>(protótipo Uno)"] -.-> CENTRAL
    CENTRAL["Central<br/>Uno / ESP32<br/>histerese + emissor IR"] -- "IR 0xFD020707" --> TV["TV"]
    CENTRAL -- "Serial 9600 (ou socket://)<br/>STATUS / EVENTO / ACK" --> LEITOR

    subgraph APP["app.py (Flask)"]
        LEITOR["Thread leitora<br/>escutar_serial()"] --> PARSER["parse_linha()"]
        PARSER --> PROC["processar_linha()"]
        PROC --> ESTADO[("dados_sistema<br/>+ estado_lock")]
        MONITOR["Thread monitor<br/>tick_monitor() 1 s"] --> ESTADO
        ESTADO --> API["/api/status<br/>/api/historico_distancia<br/>/api/semana"]
        ESTADO <--> DB[("safezone.db<br/>SQLite")]
        ROTAS["/api/calibrar<br/>/api/toggle_*"] --> CMD["enviar_comando()<br/>+ serial_lock"]
    end

    API -- "JSON (polling 500 ms)" --> JS["main.js<br/>4 abas"]
    JS -- "POST" --> ROTAS
    CMD -- "CFG / BUZZER / BYPASS" --> CENTRAL
```

## Sequência de uma proteção

```mermaid
sequenceDiagram
    participant T as Tag
    participant C as Central
    participant A as app.py
    participant D as Dashboard
    T->>C: RSSI forte (criança perto)
    C->>C: DIST < RED e BYPASS=OFF
    C->>C: buzzer (se ON), IR Power
    C->>A: EVENTO:PERIGO|DIST:110|IR:0xFD020707
    A->>A: estado_tv=DESLIGADA, alertas_hoje+1, log
    D->>A: GET /api/status
    A-->>D: estado_tv, zona, alertas_hoje...
    T->>C: RSSI fraco (criança recuou)
    C->>C: DIST > GREEN
    C->>A: EVENTO:SEGURA|DIST:190|IR:RELIGAR
```

## Máquina de estados da TV (histerese na central)

```mermaid
stateDiagram-v2
    [*] --> LIGADA
    LIGADA --> DESLIGADA: DIST < RED (e BYPASS OFF)\nenvia EVENTO:PERIGO
    DESLIGADA --> DESLIGADA: RED ≤ DIST ≤ GREEN\n(Zona Amarela: aguardando recuo)
    DESLIGADA --> LIGADA: DIST > GREEN\nenvia EVENTO:SEGURA
```

Padrões: RED = 250 cm, GREEN = 350 cm (iguais aos do firmware da central). Com o Perfil Noturno, 300/400 cm.

## Conexão serial e auto-recovery

```mermaid
stateDiagram-v2
    [*] --> Desconectado
    Desconectado --> Conectado: Conectar (abre porta, inicia leitora,\nenvia CFG/BUZZER/BYPASS após 2 s)
    Conectado --> Reconectando: erro de leitura / porta caiu
    Reconectando --> Conectado: reabriu a porta (tentativa n ≤ 5)
    Reconectando --> Falha: 5 tentativas sem sucesso
    Reconectando --> Desconectado: usuário clicou Desconectar
    Conectado --> Desconectado: usuário clicou Desconectar
    Falha --> Conectado: Conectar manualmente
```
