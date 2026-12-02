# Trabalhos futuros

Melhorias planejadas que **não estão implementadas** (ou estão só em fase experimental), com o desenho proposto para cada uma.

---

## 1. Tirar o PC do meio (central via Wi-Fi)

**Hoje:** a central fica ligada por cabo USB a um PC que roda o dashboard.

**Passo 1 (experimental, já suportado pelo app):** o ESP32 abre um servidor TCP na rede Wi-Fi e envia **as mesmas linhas do contrato serial**. O app conecta com:
```
python app.py --porta socket://192.168.0.50:3333
```
O pyserial trata a URL como uma porta serial. Leitura, comandos, ACK e auto-recovery funcionam sem mudar o código (testado com um servidor TCP que imita o ESP32, não com o ESP32 real). Assim a central pode ficar perto da TV e o PC em qualquer lugar da casa.

**Passo 2 (proposta):** rodar o dashboard num **Raspberry Pi** (ou num servidor na nuvem), sempre ligado, com o ESP32 publicando os dados por Wi-Fi. Opções:

| Opção | Prós | Contras |
|---|---|---|
| TCP com o mesmo contrato (passo 1) | zero mudança no app | o app precisa saber o IP do ESP32 |
| MQTT (broker Mosquitto) | padrão de IoT, vários assinantes, reconexão nativa | mais uma peça (o broker) |
| ESP32 hospeda a página sozinho | nenhum computador extra | memória limitada; perde histórico, gráfico e banco |

Recomendação: começar pela opção TCP (já funciona) e migrar para MQTT se houver mais de uma central.

---

## 2. Múltiplas tags (mais de uma criança)

**Hoje:** uma tag. O card "Slot 2" na aba Tags indica a capacidade futura.

**Extensão proposta do contrato** (compatível com o atual):
```
STATUS|TAG:1|DIST:149|TV:LIGADA|RSSI:-62|BATT:85
STATUS|TAG:2|DIST:250|TV:LIGADA|RSSI:-71|BATT:40
EVENTO:PERIGO|TAG:2|DIST:110|IR:0xFD020707
```
- `TAG:<id>` opcional. Se faltar, vale `TAG:1`, então o firmware atual continua funcionando.
- **Regra da central:** desliga se **qualquer** tag entrar na Vermelha e religa só quando **todas** estiverem na Verde (ou não forem vistas).

**Mudanças no app:**
- `dados_sistema["tags"] = {id: {distancia, rssi, bateria, ultima_dist_ts, conectada}}` no lugar dos campos únicos;
- heartbeat e alerta de bateria por tag;
- aba Tags com um card por tag (nome editável e salvo no `safezone.db`);
- gráfico com uma linha por tag.

Ficou de fora desta versão porque muda o contrato serial e mexe em todas as telas. O risco era grande demais às vésperas da apresentação.

---

## 3. Estado real da TV

Sensor de luz (LDR) na tela ou sensor de corrente na tomada, para resolver o problema do Power IR alternado. Ver [limitacoes.md](limitacoes.md), item 1.

---

## 4. Outras ideias

- **Relatórios**: horários do dia com mais aproximações (os dados já estão na tabela `eventos` do `safezone.db`).
- **Notificação no celular** (Telegram ou push) quando a TV for desligada ou a bateria estiver baixa.
- **Perfil Noturno automático** por horário (ex.: das 19 h às 7 h).
- **Segurança**: login, HTTPS e PIN com hash.
