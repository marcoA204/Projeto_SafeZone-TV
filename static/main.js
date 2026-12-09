/*
 * SafeZone TV - lógica do dashboard
 * ---------------------------------
 * A cada 500 ms busca /api/status (estado mantido pelo app.py a partir das
 * linhas da serial) e atualiza as 4 abas. Nenhum número da tela é fixo:
 * cada um vem de um campo do JSON, comentado onde é usado.
 */

// Últimos limites recebidos do servidor (usados no radar e na calibração)
let limites = { red: 250, green: 350 };
let calibracaoAtual = 250;

// ---------------------------------------------------------------------
// Utilidades
// ---------------------------------------------------------------------
async function postJSON(url, corpo) {
    const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(corpo || {})
    });
    let data = {};
    try { data = await res.json(); } catch (e) { /* resposta sem JSON */ }
    return { ok: res.ok, data };
}

function setToggle(id, ativo) {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('active', !!ativo);
}

// Mesmas faixas de classificar_rssi() no app.py
function classificarRSSI(rssi) {
    if (rssi === null || rssi === undefined) return 'N/D';
    if (rssi >= -60) return 'Excelente';
    if (rssi >= -75) return 'Bom';
    if (rssi >= -85) return 'Fraco';
    return 'Muito fraco';
}

function formatarDuracao(segundos) {
    const h = Math.floor(segundos / 3600);
    const m = Math.floor((segundos % 3600) / 60);
    return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

const metros = cm => (cm / 100).toFixed(1);

// ---------------------------------------------------------------------
// Conexão
// ---------------------------------------------------------------------
async function carregarPortas() {
    const res = await fetch('/api/portas');
    const portas = await res.json();
    const select = document.getElementById('select-porta');
    select.innerHTML = '<option value="">Selecione a Porta COM</option>';
    portas.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p;
        opt.textContent = p;
        select.appendChild(opt);
    });
}

async function conectarHardware() {
    const porta = document.getElementById('select-porta').value;
    const btn = document.getElementById('btn-conectar');
    // Só exige porta quando vamos CONECTAR (o botão também desconecta)
    if (btn.textContent === 'Conectar' && !porta) return alert("Selecione a porta serial!");
    const { data } = await postJSON('/api/conectar', { porta });
    if (!data.sucesso) alert("Erro ao conectar: " + data.erro);
    atualizarDashboard();
}

// ---------------------------------------------------------------------
// Toggles (cada um também envia um comando à central; ver app.py)
// ---------------------------------------------------------------------
async function toggleModoPais() {          // BYPASS:ON/OFF
    // Ativar exige o PIN (a criança não pode desligar a própria proteção); desativar não
    const ativando = !document.getElementById('toggle-pais').classList.contains('active');
    const corpo = {};
    if (ativando) {
        const pin = prompt('Digite o PIN do Modo Pais:');
        if (pin === null) return;
        corpo.pin = pin;
    }
    const { data } = await postJSON('/api/toggle_modo_pais', corpo);
    if (data.sucesso === false) alert(data.erro);
    setToggle('toggle-pais', data.modo_pais);
}

async function toggleBuzzer() {            // BUZZER:ON/OFF
    const { data } = await postJSON('/api/toggle_buzzer');
    setToggle('toggle-buzzer', data.buzzer_ativo);
}

async function toggleNoturno() {           // CFG:RED=..;GREEN=.. (+50 cm)
    const { data } = await postJSON('/api/toggle_noturno');
    setToggle('toggle-noturno', data.perfil_noturno);
}

// ---------------------------------------------------------------------
// Atualização periódica
// ---------------------------------------------------------------------
function montarAlertas(data) {
    const alertas = [];
    const conectado = data.status_conexao === 'Conectado';

    if (data.status_conexao.startsWith('Reconectando')) {
        alertas.push(['warning', `🔄 ${data.status_conexao} Conexão serial perdida.`]);
    } else if (data.status_conexao === 'Falha na conexão') {
        alertas.push(['danger', '❌ Falha na conexão: o auto-recovery desistiu. Reconecte manualmente.']);
    }
    if (conectado && !data.tag_conectada) {
        const ha = data.ultima_dist_ha_s !== null ? ` (última leitura há ${Math.round(data.ultima_dist_ha_s)} s)` : '';
        alertas.push(['danger', `📡 Tag sem sinal${ha}. A proteção está cega!`]);
    }
    if (data.bateria_tag !== null && data.bateria_tag < data.bateria_baixa) {
        alertas.push(['danger', `🔋 Bateria da tag baixa: ${data.bateria_tag}%. Troque a bateria.`]);
    }
    if (data.modo_pais) {
        alertas.push(['info', '🛡️ Modo Pais ativo: a TV não será desligada.']);
    }

    const banner = document.getElementById('alert-banner');
    banner.replaceChildren(...alertas.map(([tipo, texto]) => {
        const div = document.createElement('div');
        div.className = 'alert-item ' + tipo;
        div.textContent = texto;
        return div;
    }));
    document.getElementById('nav-alert-dot')
        .classList.toggle('visible', alertas.some(([tipo]) => tipo !== 'info'));
}

async function atualizarDashboard() {
    try {
        const res = await fetch('/api/status');
        const data = await res.json();
        limites = { red: data.limite_vermelho, green: data.limite_verde };

        // 1. Conexão (status_conexao) e bateria (campo BATT)
        const badge = document.getElementById('badge-status');
        badge.innerText = data.status_conexao;
        badge.className = 'status-badge';
        if (data.status_conexao === "Conectado") badge.classList.add('connected');
        if (data.status_conexao.startsWith("Reconectando")) badge.classList.add('reconnecting');

        // O botão vira "Desconectar" enquanto há conexão ou recovery em andamento
        const ativo = data.status_conexao === 'Conectado' || data.status_conexao.startsWith('Reconectando');
        document.getElementById('btn-conectar').textContent = ativo ? 'Desconectar' : 'Conectar';

        const badgeBat = document.getElementById('badge-bateria');
        if (data.bateria_tag === null) {
            badgeBat.innerText = '🔋 --';
            badgeBat.className = 'status-badge';
        } else {
            badgeBat.innerText = `🔋 ${data.bateria_tag}%`;
            badgeBat.className = data.bateria_tag < data.bateria_baixa ? 'status-badge danger' : 'status-badge connected';
        }

        const tagWarning = document.getElementById('tag-warning');
        tagWarning.style.display = (!data.tag_conectada && data.status_conexao === "Conectado") ? 'block' : 'none';

        montarAlertas(data);

        // 2. Radar (campo DIST). Escala acompanha os limites calibrados.
        const radarFill = document.getElementById('radar-fill');
        radarFill.className = 'radar-bar-fill';
        if (data.distancia_cm === null) {
            document.getElementById('radar-valor').innerText = '--';
            radarFill.style.width = '0%';
        } else {
            document.getElementById('radar-valor').innerText = `${metros(data.distancia_cm)}m`;
            const escala = Math.max(300, limites.green + 60);
            const pct = Math.min(100, Math.max(5, (data.distancia_cm / escala) * 100));
            radarFill.style.width = `${pct}%`;
            if (data.zona === 'VERMELHA') radarFill.classList.add('danger');
            else if (data.zona === 'AMARELA') radarFill.classList.add('warning');
            else radarFill.classList.add('safe');
        }

        // 3. Card da TV (estado_tv vem da central; zona é calculada no app.py)
        const tvCard = document.getElementById('tv-card');
        const tvStatus = document.getElementById('tv-status');
        const tvSub = document.getElementById('tv-subtext');
        const timerPais = document.getElementById('timer-pais');
        setToggle('toggle-pais', data.modo_pais);

        if (data.modo_pais) {
            tvCard.className = "tv-card";
            tvStatus.innerText = "MODO PAIS ATIVO";
            tvSub.innerText = "Proteção suspensa";
            const min = Math.floor(data.tempo_restante_modo_pais / 60).toString().padStart(2, '0');
            const sec = (data.tempo_restante_modo_pais % 60).toString().padStart(2, '0');
            timerPais.innerText = `Ativo: ${min}:${sec} restantes`;
            timerPais.classList.add('active-timer');
        } else {
            timerPais.innerText = "Desativa o bloqueio temporariamente";
            timerPais.classList.remove('active-timer');

            if (data.estado_tv === "DESLIGADA" && data.zona === 'AMARELA') {
                // Histerese: na Amarela a TV continua desligada até a Verde
                tvCard.className = "tv-card warning";
                tvStatus.innerText = "TV DESLIGADA";
                tvSub.innerText = `Aguardando recuo: volte para mais de ${metros(limites.green)} m`;
            } else if (data.estado_tv === "DESLIGADA") {
                tvCard.className = "tv-card danger";
                tvStatus.innerText = "TV DESLIGADA";
                tvSub.innerText = "⚠️ Criança muito próxima!";
            } else if (data.zona === 'AMARELA') {
                tvCard.className = "tv-card warning";
                tvStatus.innerText = "TV LIGADA";
                tvSub.innerText = "Criança na Zona Amarela - atenção";
            } else {
                tvCard.className = "tv-card";
                tvStatus.innerText = "TV LIGADA";
                tvSub.innerText = data.distancia_cm === null ? "Aguardando leitura da central" : "Distância da criança: segura";
            }
        }

        // 4. Aba Stats
        document.getElementById('val-alertas').innerText = data.alertas_hoje;     // nº de EVENTO:PERIGO hoje
        document.getElementById('val-ir').innerText = data.ultimo_codigo_ir;      // campo IR: do último EVENTO

        document.getElementById('val-tempo-seguro').innerText = formatarDuracao(data.tempo_seguro_s);
        let msg = 'Nenhum dado ainda: conecte a central';
        if (data.tempo_seguro_s > 0) {
            msg = data.alertas_hoje === 0
                ? 'Nenhuma aproximação perigosa hoje!'
                : `${data.alertas_hoje} aproximação(ões) bloqueada(s) hoje`;
        }
        document.getElementById('msg-tempo-seguro').innerText = msg;

        // textContent (não innerHTML): o log contém texto vindo da serial
        const logList = document.getElementById('log-list');
        if (data.historico_log.length > 0) {
            logList.replaceChildren(...data.historico_log.map(item => {
                const div = document.createElement('div');
                div.className = 'log-item';
                div.textContent = item;
                return div;
            }));
        }

        // 5. Aba Tags (heartbeat, BATT, RSSI)
        const tagCard = document.getElementById('tag1-card');
        const tagBadge = document.getElementById('tag1-badge');
        tagCard.classList.toggle('ativa', data.tag_conectada);
        tagCard.classList.toggle('sem-sinal', !data.tag_conectada);
        tagBadge.textContent = data.tag_conectada ? 'Ativa' : 'Sem sinal';
        tagBadge.className = 'status-badge' + (data.tag_conectada ? ' connected' : '');
        document.getElementById('bateria-tag1-detalhe').innerText =
            data.bateria_tag === null ? 'N/D (central não envia BATT)' : `${data.bateria_tag}%`;
        document.getElementById('rssi-tag1').innerText =
            data.rssi_dbm === null ? 'N/D (central não envia RSSI)' : `${data.rssi_dbm} dBm (${classificarRSSI(data.rssi_dbm)})`;
        document.getElementById('ultima-leitura-tag1').innerText =
            data.ultima_dist_ha_s === null ? '--' : `há ${data.ultima_dist_ha_s.toFixed(1)} s`;
        setToggle('toggle-buzzer', data.buzzer_ativo);

        // 6. Aba Ajustes (zonas em vigor)
        setToggle('toggle-noturno', data.perfil_noturno);
        calibracaoAtual = data.calibracao_cm;
        const slider = document.getElementById('slider-calibracao');
        if (document.activeElement !== slider) {   // não briga com o usuário arrastando
            slider.value = calibracaoAtual;
            atualizarLabelCalibracao(calibracaoAtual);
        }
        document.getElementById('zona-red').innerText = metros(limites.red);
        document.getElementById('zona-amarela').innerText = `${metros(limites.red)}–${metros(limites.green)}`;
        document.getElementById('zona-green').innerText = metros(limites.green);
        document.getElementById('painel-sim').style.display = data.modo_simulacao ? 'block' : 'none';

        // Confirmação do CFG pela central (ACK opcional; o Uno atual não responde)
        const textosConf = {
            confirmado: ['ok', '✔ Confirmado pela central (ACK:CFG)'],
            pendente: ['pendente', '⏳ Aguardando confirmação da central...'],
            sem_confirmacao: ['aviso', '⚠ Enviado, mas a central não confirmou (firmware sem ACK?)'],
        };
        const [classe, texto] = textosConf[data.confirmacao.CFG] || ['', 'Será enviado à central ao conectar'];
        const conf = document.getElementById('cfg-confirmacao');
        conf.className = 'confirmacao ' + classe;
        conf.textContent = texto;

        atualizarCalibracaoDistancia(data);

    } catch (e) {
        console.error("Erro ao atualizar dashboard:", e);
    }
}

// ---------------------------------------------------------------------
// Aba Stats: gráfico de distância (SVG) e últimos 7 dias
// ---------------------------------------------------------------------
let telaAtual = 'inicio';

async function atualizarGrafico() {
    if (telaAtual !== 'stats') return;   // só busca quando a aba está visível
    try {
        const g = await (await fetch('/api/historico_distancia')).json();
        const W = 300, H = 130;
        const escala = Math.max(300, g.green + 60);
        const y = cm => H - (Math.min(cm, escala) / escala) * H;
        const x = idade => W - (idade / g.janela_s) * W;
        const yr = y(g.red), yg = y(g.green);

        // Só números entram no SVG (seguro usar innerHTML aqui)
        let s = `<rect x="0" y="0" width="${W}" height="${yg}" fill="#22c55e" opacity="0.10"/>`
              + `<rect x="0" y="${yg}" width="${W}" height="${yr - yg}" fill="#eab308" opacity="0.14"/>`
              + `<rect x="0" y="${yr}" width="${W}" height="${H - yr}" fill="#ef4444" opacity="0.16"/>`;
        [[g.red, yr], [g.green, yg]].forEach(([cm, yy]) => {
            s += `<line x1="0" x2="${W}" y1="${yy}" y2="${yy}" stroke="#94a3b8" stroke-dasharray="3 3" stroke-width="0.6"/>`
               + `<text x="3" y="${yy - 3}" font-size="8" fill="#94a3b8">${metros(cm)} m</text>`;
        });

        if (g.pontos.length > 1) {
            const pts = g.pontos.map(([idade, cm]) => `${x(idade).toFixed(1)},${y(cm).toFixed(1)}`).join(' ');
            s += `<polyline points="${pts}" fill="none" stroke="#c7d2fe" stroke-width="1.6" stroke-linejoin="round"/>`;
            g.pontos.filter(p => p[2]).forEach(([idade, cm, ev]) => {
                const cor = ev === 'PERIGO' ? '#ef4444' : '#22c55e';
                s += `<circle cx="${x(idade).toFixed(1)}" cy="${y(cm).toFixed(1)}" r="4" fill="${cor}" stroke="#0f172a" stroke-width="1.5"/>`;
            });
        } else {
            s += `<text x="${W / 2}" y="${H / 2}" font-size="10" fill="#94a3b8" text-anchor="middle">Sem leituras de distância ainda</text>`;
        }
        document.getElementById('grafico-dist').innerHTML = s;
    } catch (e) {
        console.error('Erro no gráfico:', e);
    }
}

async function atualizarSemana() {
    if (telaAtual !== 'stats') return;
    try {
        const { dias, persistencia } = await (await fetch('/api/semana')).json();
        const max = Math.max(1, ...dias.map(d => d.tempo_seguro_s));
        const hoje = dias[dias.length - 1].data;
        const linhas = dias.map(d => {
            const linha = document.createElement('div');
            linha.className = 'semana-linha' + (d.data === hoje ? ' hoje' : '');
            linha.title = `${d.data}: ${formatarDuracao(d.tempo_seguro_s)} de tela segura, ${d.protecoes} proteção(ões)`;

            const rotulo = document.createElement('span');
            rotulo.textContent = d.data === hoje ? 'Hoje'
                : new Date(d.data + 'T12:00:00').toLocaleDateString('pt-BR', { weekday: 'short' }).replace('.', '');
            const barra = document.createElement('div');
            barra.className = 'semana-barra';
            const preenchimento = document.createElement('div');
            preenchimento.style.width = `${(d.tempo_seguro_s / max) * 100}%`;
            barra.appendChild(preenchimento);
            const valor = document.createElement('span');
            valor.className = 'semana-valor';
            valor.textContent = `${formatarDuracao(d.tempo_seguro_s)} · 🛡️${d.protecoes}`;

            linha.append(rotulo, barra, valor);
            return linha;
        });
        if (!persistencia) {
            const aviso = document.createElement('div');
            aviso.className = 'semana-aviso';
            aviso.textContent = 'Histórico em disco desativado (--sem-db): só o dia de hoje.';
            linhas.push(aviso);
        }
        document.getElementById('semana-lista').replaceChildren(...linhas);
    } catch (e) {
        console.error('Erro nos últimos 7 dias:', e);
    }
}

// ---------------------------------------------------------------------
// Navegação entre abas
// ---------------------------------------------------------------------
function mudarTela(telaSelecionada) {
    ['inicio', 'stats', 'tags', 'ajustes'].forEach(t => {
        document.getElementById('tela-' + t).style.display = 'none';
        document.getElementById('nav-' + t).classList.remove('active');
    });
    document.getElementById('tela-' + telaSelecionada).style.display = 'flex';
    document.getElementById('nav-' + telaSelecionada).classList.add('active');
    telaAtual = telaSelecionada;
    if (telaSelecionada === 'stats') {   // atualiza na hora, sem esperar o próximo ciclo
        atualizarGrafico();
        atualizarSemana();
    }
}

function baixarLogs() {
    window.location.href = '/api/exportar_logs';
}

// ---------------------------------------------------------------------
// Aba Ajustes / Engenharia
// ---------------------------------------------------------------------
function atualizarLabelCalibracao(valor) {
    document.getElementById('label-calibracao').innerText = metros(valor) + 'm';
}

async function enviarCalibracao(valor) {
    const erro = document.getElementById('erro-calibracao');
    const { ok, data } = await postJSON('/api/calibrar', { limite: valor });
    if (!ok) {
        // Valor recusado pelo servidor: mostra o motivo e volta o slider
        erro.textContent = data.erro || 'Calibração recusada.';
        document.getElementById('slider-calibracao').value = calibracaoAtual;
        atualizarLabelCalibracao(calibracaoAtual);
    } else {
        erro.textContent = '';
    }
}

// Calibração da distância (a central mede o sinal da tag a 1 m e a 3 m)
async function calibrarDistancia(ponto) {
    const st = document.getElementById('cal-status');
    const { ok, data } = await postJSON('/api/calibrar_distancia', { ponto });
    if (!ok) {
        st.className = 'confirmacao aviso';
        st.textContent = '⚠ ' + (data.erro || 'Não foi possível calibrar.');
    }
}

function atualizarCalibracaoDistancia(data) {
    document.getElementById('cal-rssi-1m').innerText = data.cal_rssi_1m === null ? '--' : `${data.cal_rssi_1m} dBm`;
    document.getElementById('cal-n').innerText = data.cal_n === null ? '--' : data.cal_n.toFixed(2);

    const conectado = data.status_conexao === 'Conectado';
    const ocupado = data.cal_estado === 'enviado' || data.cal_estado === 'medindo';
    ['btn-cal-100', 'btn-cal-300'].forEach(id => { document.getElementById(id).disabled = !conectado || ocupado; });

    const ponto = data.cal_ponto_cm ? metros(data.cal_ponto_cm) + ' m' : '';
    const textos = {
        enviado: ['pendente', `⏳ Pedido enviado à central (${ponto})...`],
        medindo: ['pendente', `⏳ Medindo a ${ponto}: deixe a tag parada (8 s)...`],
        ok: ['ok', data.cal_ponto_cm === 100
            ? '✔ 1 m concluído. Agora coloque a tag a 3 m e clique em "Medir a 3 m".'
            : `✔ Calibração concluída (${ponto}). A distância já usa os novos valores.`],
        falhou: ['aviso', `⚠ Falhou: ${data.cal_msg || 'motivo não informado'}`],
        sem_resposta: ['aviso', '⚠ A central não respondeu (firmware sem calibração?).'],
    };
    const [classe, texto] = textos[data.cal_estado] || ['', conectado ? '' : 'Conecte a central para calibrar.'];
    const st = document.getElementById('cal-status');
    // Erro da última tentativa (ex.: medição em andamento) fica até o próximo estado
    if (data.cal_estado || !st.textContent.startsWith('⚠')) {
        st.className = 'confirmacao ' + classe;
        st.textContent = texto;
    }
}

async function rodarDiagnostico() {
    const caixa = document.getElementById('diag-resultado');
    caixa.style.display = 'flex';
    caixa.replaceChildren(Object.assign(document.createElement('div'), { className: 'diag-titulo', textContent: 'Executando...' }));

    const { data } = await postJSON('/api/diagnostico');
    const icone = { PASS: '✅', WARN: '⚠️', FAIL: '❌' };
    const titulo = document.createElement('div');
    titulo.className = 'diag-titulo';
    titulo.textContent = `${icone[data.resultado]} Pre-Flight Check: ${data.resultado}`;
    const itens = data.checks.map(c => {
        const div = document.createElement('div');
        div.className = 'diag-item';
        div.textContent = `${icone[c.status]} ${c.nome}`;
        const det = document.createElement('small');
        det.textContent = c.detalhe;
        div.appendChild(det);
        return div;
    });
    caixa.replaceChildren(titulo, ...itens);
}

async function simularFalha() {
    if (confirm("Isso vai derrubar a porta COM para testar a resiliência do sistema. Continuar?")) {
        await postJSON('/api/simular_falha');
    }
}

// ---------------------------------------------------------------------
// Painel do simulador (só em "python app.py --simulate")
// ---------------------------------------------------------------------
async function simComando(corpo) {
    const { ok, data } = await postJSON('/api/sim', corpo);
    document.getElementById('erro-sim').textContent = ok ? '' : (data.erro || 'Erro no simulador');
    if (ok) setToggle('toggle-sim-auto', data.auto);
    return ok;
}

function moverSim(valor) {
    document.getElementById('label-sim-dist').innerText = metros(valor) + 'm';
    simComando({ distancia: valor });   // mover o slider desliga o modo automático
}

function toggleSimAuto() {
    const ativo = !document.getElementById('toggle-sim-auto').classList.contains('active');
    simComando({ auto: ativo });
}

// ---------------------------------------------------------------------
carregarPortas();
atualizarDashboard();
setInterval(atualizarDashboard, 500);
setInterval(atualizarGrafico, 1000);
setInterval(atualizarSemana, 5000);
