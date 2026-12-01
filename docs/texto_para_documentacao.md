# Trechos para atualizar a documentação do projeto

Cada bloco indica **onde** entra no documento "Sistema Embarcado de Proteção Infantil para Televisores" e o texto pronto para colar.

---

## Seção 1 (Introdução), tabela de módulos: linha "3. Interface gráfica"

**Função:**
> Aplicação em Python com Flask (interface web), executada no computador e acessada pelo navegador. Mostra a proximidade estimada, a intensidade do sinal (RSSI), o estado da tag e da TV, os alertas e o histórico de comandos. Conecta-se à central por USB/Serial (pySerial) e envia de volta as configurações de calibração.

**Situação:** Implementado

---

## Seção 3.2 (Tag portátil): acrescentar ao final

> Opcionalmente, a tag mede a tensão da bateria LiPo por um divisor resistivo ligado ao ADC do ESP32 e inclui o nível de carga no anúncio BLE, permitindo que a interface alerte quando a bateria estiver abaixo de 20%.

---

## Seção 3.3 (Central da TV): substituir o item "Tratamento de perda de sinal"

> **Tratamento de perda de sinal:** quando a tag deixa de ser recebida por mais de alguns segundos, a central **mantém o estado atual da TV** e a interface gráfica exibe o alerta "Tag sem sinal". Se a TV estava desligada, ela continua desligada, pois o religamento só ocorre quando a tag é detectada novamente na faixa de distância segura. Se estava ligada, continua ligada, já que a criança provavelmente se afastou para fora do alcance. A regra adotada é: na dúvida, o sistema não libera a TV. Desligar a TV a cada perda momentânea de sinal foi descartado porque causaria desligamentos indevidos com adultos assistindo.

Acrescentar também:

> **Confirmação de tempo mínimo:** a central só solicita o desligamento se a leitura permanecer na faixa "muito próxima" por pelo menos 1 segundo seguido, o que evita reações a picos isolados de ruído do RSSI. Esse intervalo coincide com o aviso sonoro prévio (buzzer).

---

## Seção 3.4 (Interface gráfica): substituir a seção inteira

> - Aplicação em **Python com Flask**, com interface web acessada pelo navegador do computador (ou do celular, na mesma rede), conectada à central por USB/Serial por meio da biblioteca pySerial.
> - Exibição da proximidade estimada, da intensidade do sinal (RSSI), do estado da tag e da TV, dos alertas (bateria baixa, tag sem sinal, perda de conexão) e do histórico de comandos, com exportação em CSV.
> - Envio de configurações à central: limites de proximidade (calibração), perfil noturno, aviso sonoro e modo de liberação temporária para os responsáveis (protegido por PIN).
> - Gráfico da distância em tempo real com as faixas de histerese e histórico dos últimos 7 dias, armazenado em banco SQLite.
> - Modo de simulação, que reproduz o comportamento da central sem hardware, usado em testes e como plano de contingência na apresentação.
>
> A opção por uma interface web em vez de Tkinter permite o acesso por outros dispositivos e facilita a exibição de gráficos, mantendo o uso de Python e pySerial.

---

## Seção 3.6 (Limitações e cuidados): acrescentar ao final

> Além disso, por depender de um dispositivo carregado pela criança, o sistema não detecta a aproximação caso a tag seja retirada. Soluções sem tag, como câmeras, foram descartadas por custo e privacidade.

---

## Seção 3.7 (Situação atual): substituir

**Definido**
> - Dois dispositivos físicos: tag portátil e central da TV.
> - Bluetooth BLE para comunicação e estimativa de proximidade.
> - Infravermelho para transmitir o comando à televisão.
> - Interface gráfica web (Python/Flask) conectada à central por USB/Serial.
> - Lógica de decisão com histerese em três faixas, filtro de média móvel e tempo mínimo de confirmação.
> - Comportamento na perda de sinal: manter o estado da TV e alertar o responsável.

**Implementado**
> - Interface gráfica completa, com testes automatizados e modo de simulação.
> - Protótipo de integração com Arduino Uno, no qual um potenciômetro simula a distância estimada pelo RSSI, validando a cadeia decisão → comando IR → serial → interface enquanto o firmware BLE do ESP32 é finalizado.

**Pendente**
> - Firmware BLE da tag e da central no ESP32.
> - Captura dos códigos infravermelhos no ESP32 (biblioteca IRremoteESP8266) e verificação de códigos separados de ligar e desligar.
> - Calibração do modelo de RSSI e validação experimental dos limites de proximidade no ambiente real.

---

## Seção 4 (Software e ferramentas): substituir o último item

> - Python com Flask e pySerial, para a interface gráfica.
