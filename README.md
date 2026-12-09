# SafeZone TV: Dashboard

Projeto de Sistemas Embarcados. O SafeZone TV desliga a TV por infravermelho quando uma criança (com uma tag BLE) chega perto demais da tela e a religa quando ela se afasta.

Este repositório é o **dashboard web** (Flask). Ele recebe por serial as linhas da **central** (hoje um Arduino Uno com potenciômetro simulando a distância; em breve um ESP32 lendo o RSSI real da tag), mostra o estado em tempo real e envia configurações de volta à central.

```
Tag BLE ──► Central (Uno/ESP32) ──serial 9600──► app.py (Flask) ──HTTP──► navegador
                     ▲                                │
                     └──── comandos CFG/BUZZER/BYPASS ┘
```

Documentação em [docs/](docs/):
- [fluxo_dados.md](docs/fluxo_dados.md): diagramas do fluxo de dados e dos estados;
- [limitacoes.md](docs/limitacoes.md): limitações conhecidas e respostas para a banca;
- [firmware_referencia.md](docs/firmware_referencia.md): lógica da central em C++ (filtro de RSSI, histerese, comandos);
- [trabalhos_futuros.md](docs/trabalhos_futuros.md): Wi-Fi e múltiplas tags;
- [texto_para_documentacao.md](docs/texto_para_documentacao.md): trechos para atualizar o documento do projeto.

## Estrutura

| Arquivo | Função |
|---|---|
| `app.py` | Servidor Flask: leitura serial, regras (heartbeat, histerese, Modo Pais), API |
| `simulador.py` | Central simulada (plano B sem hardware); também é a referência da lógica do firmware |
| `persistencia.py` | Histórico em SQLite (`safezone.db`) |
| `templates/index.html` | Layout do app (phone-frame, 4 abas) |
| `static/main.js` | Atualiza a tela a cada 500 ms a partir de `/api/status` |
| `static/style.css` | Estilos |
| `tests/test_app.py` | Testes automáticos |

## Como rodar

Requisitos: Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

**Com o hardware:**
```powershell
python app.py
```
Abra http://localhost:5000, escolha a porta COM da central e clique em **Conectar**.

**Sem hardware (simulador):**
```powershell
python app.py --simulate
```
Escolha a porta **SIMULADOR** e clique em **Conectar**. A aba **Ajustes** ganha o painel *Simulador*, com estes controles:
- **Movimento automático**: ciclo de ~60 s (aproxima, entra na Vermelha, recua para a Amarela, depois para a Verde).
- **Slider de distância**: você controla a posição da criança (desliga o automático).
- **Bateria fraca/cheia** e **Perder sinal da tag (15 s)**: disparam os alertas.

Opções da linha de comando:

| Opção | Efeito |
|---|---|
| `--simulate` | adiciona a porta virtual SIMULADOR |
| `--porta COM3` | conecta nessa porta ao iniciar (aceita `SIMULADOR` e, experimental, `socket://IP:PORTA` para central via Wi-Fi) |
| `--host 0.0.0.0` | permite abrir o dashboard pelo celular na mesma rede (padrão: só este PC) |
| `--web-port 5000` | porta HTTP |
| `--pin 4321` | PIN exigido para **ativar** o Modo Pais (padrão `1234`; 5 erros seguidos bloqueiam por 60 s) |
| `--db caminho.db` | arquivo do histórico (padrão: `safezone.db` ao lado do `app.py`) |
| `--sem-db` | não grava nada em disco |

O histórico fica salvo em `safezone.db` (SQLite). Se o app fechar ou travar no meio da demo, ao reabrir ele recupera **Proteções Hoje**, o tempo seguro, o log, a calibração, o Perfil Noturno e o buzzer. O Modo Pais **não** é restaurado, de propósito: ao reiniciar, a proteção volta.

Para rodar o simulador sozinho: `python simulador.py` imprime as linhas no terminal, e `python simulador.py --porta COM11` escreve numa porta real (por exemplo, um par virtual do com0com).

## Contrato serial: central → app (9600 baud, uma linha por mensagem)

```
STATUS|DIST:149|TV:LIGADA                 leitura periódica
EVENTO:PERIGO|DIST:110|IR:0xFD020707      central desligou a TV
EVENTO:SEGURA|DIST:190|IR:RELIGAR         central religou a TV
```
- Campos opcionais em qualquer linha: `BATT:85` (bateria da tag, %) e `RSSI:-62` (sinal BLE, dBm).
- `DIST` em cm. Se o valor for `< 20`, ele é tratado como metros (`DIST:1.5` = 150 cm).
- **Heartbeat da tag** = linha com `DIST`. Após 10 s sem `DIST`, aparece o alerta "Tag sem sinal". Linhas sem `DIST` só provam que a *central* está viva. Por isso o firmware **não deve enviar `DIST` quando a tag não for detectada**.
- O firmware deve enviar `DIST` de no mínimo 20 (abaixo disso, o valor é lido como metros).

## Protocolo de comandos: app → central

Cada comando é uma linha ASCII terminada em `\n`. O app reenvia `CFG`, `BUZZER` e `BYPASS` ao conectar e ao reconectar.

| Comando | Quando é enviado | O que a central deve fazer |
|---|---|---|
| `CFG:RED=<cm>;GREEN=<cm>` | calibração ou Perfil Noturno | `DIST < RED` desliga a TV; `DIST > GREEN` religa; entre os dois, mantém o estado |
| `BUZZER:ON` / `BUZZER:OFF` | toggle "Aviso Prévio" | liga ou desliga os 3 bipes antes de desligar |
| `BYPASS:ON` / `BYPASS:OFF` | Modo Pais (expira em 1 h) | com `ON`, não desliga a TV |
| `CAL1M` / `CAL3M` | Ajustes → Calibração da distância ("Medir a 1 m" / "Medir a 3 m") | mede o sinal da tag parada por 8 s e responde `EVENTO:CAL_INICIO`, `EVENTO:CAL1M` ou `EVENTO:CALDIST`, e `EVENTO:CAL_ATUAL` (ou `EVENTO:CAL_FALHOU`). Ver [docs/firmware_referencia.md](docs/firmware_referencia.md) |

**Confirmação (opcional), central → app:** depois de aplicar um comando, a central responde `ACK:CFG`, `ACK:BUZZER` ou `ACK:BYPASS`. O dashboard mostra "✔ Confirmado pela central" e o Pre-Flight só dá PASS em Configuração com o ACK. Sem ACK, nada quebra: aparece "sem confirmação".

> O firmware da central ESP32 em [firmware/central_safezone/central_safezone.ino](firmware/central_safezone/central_safezone.ino) trata esses comandos e responde `ACK`. O firmware antigo do Uno não trata (ignora sem efeito colateral). A lógica de referência está no [simulador.py](simulador.py) (testado); ver também [docs/firmware_referencia.md](docs/firmware_referencia.md).

## Zonas (histerese)

| Zona | Padrão | Com Perfil Noturno | Ação |
|---|---|---|---|
| Vermelha | < 250 cm | < 300 cm | desliga a TV (conta 1 proteção) |
| Amarela | 250–350 cm | 300–400 cm | mantém desligada ("aguardando recuo") |
| Verde | > 350 cm | > 400 cm | religa a TV |

`RED` = valor da calibração (80–350 cm; valores fora da faixa são recusados), `GREEN = RED + 100`, e o Perfil Noturno soma +50 cm aos dois limites. Os padrões são os mesmos do firmware da central (RED=250, GREEN=350), e o maior valor possível (RED=400, GREEN=500) cabe na faixa que a central aceita (RED 50–400, GREEN até 600).

## De onde vem cada número da tela

| Tela | Valor | Origem |
|---|---|---|
| Início | Distância / radar | campo `DIST` da última linha |
| Início | Estado da TV | `EVENTO` ou campo `TV:` do STATUS |
| Início | 🔋 | campo `BATT` (`--` se a central não envia) |
| Stats | Proteções Hoje | nº de transições para DESLIGADA (`EVENTO:PERIGO`) no dia; zera à meia-noite |
| Stats | Sinal IR | campo `IR:` do último EVENTO |
| Stats | Tempo de tela segura | segundos do dia com a central conectada, a tag respondendo e a TV LIGADA |
| Stats | Gráfico "últimos 2 min" | amostras de `DIST`; faixas = zonas em vigor; marcadores = `EVENTO:PERIGO` / `EVENTO:SEGURA` |
| Stats | Últimos 7 dias | tabela `resumo_diario` do `safezone.db` (hoje vem do estado ao vivo) |
| Tags | RSSI | campo `RSSI` (dBm): ≥ -60 Excelente, ≥ -75 Bom, ≥ -85 Fraco |
| Ajustes | Pre-Flight Check | testa serial aberta, central respondendo (< 10 s), tag vista (`DIST` < 10 s), bateria, RSSI e CFG confirmado (ACK) |

## Roteiro da demo

1. `python app.py` e conectar na COM da central. Se o hardware falhar, use o **plano B**: `python app.py --simulate` e a porta SIMULADOR.
2. **Ajustes → Pre-Flight Check**: todos os itens com ✅. BATT e RSSI ficam ⚠️ se a central não envia esses campos.
3. Aproximar a tag (ou girar o potenciômetro): a TV desliga, **Proteções Hoje** sobe 1 e o **Sinal IR** mostra `0xFD020707`.
4. Recuar até a Amarela: a TV continua desligada ("Aguardando recuo"). Recuar até a Verde: ela religa. Na aba **Stats**, o gráfico mostra a linha cruzando as faixas, com os marcadores de "desligou" e "religou".
5. **Calibração** em 2,0 m: o log mostra `CFG:RED=200;GREEN=260`, e as faixas do gráfico mudam.
6. **Modo Pais**: digite um PIN errado (aparece "PIN incorreto" e fica registrado no log) e depois o certo (`1234`). O log mostra `BYPASS:ON` e o timer de 1 h começa a contar.
7. **Simular Falha**: aparece "Reconectando (1/5)..." e o sistema reconecta sozinho.
8. **Stats → Exportar Logs (CSV)**: o arquivo abre direto no Excel.

## Testes

```powershell
python -m unittest discover -s tests -v
```
Os testes cobrem o parser do contrato, a histerese e a contagem de proteções, o heartbeat, o reset diário, o timer do Modo Pais, a validação da calibração, o CSV e o fluxo completo com o simulador (conectar → PERIGO → SEGURA → recovery → desconectar sem threads sobrando).
