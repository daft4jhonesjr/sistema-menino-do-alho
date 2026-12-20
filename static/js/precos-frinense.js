/**
 * Tabela paralela Frinense × cliente.
 * A foto é lida no navegador por static/js/leitor_precos_frinense.js.
 * A conversão de pacote (limiar e fatores) vem do JSON #pf-boot, a mesma
 * regra de services/precos_frinense.py: abaixo de R$ 28 no modo Auto,
 * 400g divide por 0,4 e 500g por 0,5. A diferença é cliente/kg − Frinense.
 */
(function () {
    'use strict';

    var boot = {};
    var FATORES = {};
    var LIMIAR = 28;
    var salvando = false;
    var lendo = false;
    var textoOverlayOriginal = '';
    var frinenseCarregado = false;
    var clienteCarregado = false;
    var vaziosExpandidos = false;
    var pedidosIgnorados = [];
    var arquivoPendente = null;
    var cortesExpandidos = {};
    var escolhaTipoPendente = null;
    var loteEmAndamento = false;
    var ordemCliente = [];
    var ordemCortesCliente = [];
    var ordemPadrao = { cortes: [], itens: [] };
    var ordemAtual = 'frinense';

    var CLASSE_DIFF_POS = 'inline-flex px-2 py-0.5 rounded-full text-xs font-semibold bg-emerald-100 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-300';
    var CLASSE_DIFF_NEG = 'inline-flex px-2 py-0.5 rounded-full text-xs font-semibold bg-red-100 dark:bg-red-900/30 text-red-700 dark:text-red-400';
    var CLASSE_DIFF_VAZIO = 'inline-flex px-2 py-0.5 rounded-full text-xs font-semibold bg-gray-100 dark:bg-gray-700 text-gray-500 dark:text-gray-400';
    var CLASSE_MODO_ATIVO = 'px-2 py-0.5 text-xs font-semibold bg-emerald-600 text-white';
    var CLASSE_MODO_INATIVO = 'px-2 py-0.5 text-xs font-medium text-gray-600 dark:text-gray-300';

    function escaparHtml(texto) {
        return String(texto || '').replace(/[&<>"']/g, function (c) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
        });
    }

    function mostrarAviso(texto, tipo) {
        var el = document.getElementById('pf-aviso');
        if (el) {
            el.textContent = texto;
            var extra = tipo === 'erro'
                ? 'bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-300 border-red-200 dark:border-red-800'
                : tipo === 'aviso'
                    ? 'bg-amber-50 dark:bg-amber-900/30 border-amber-200 dark:border-amber-700 text-amber-800 dark:text-amber-200'
                    : 'border-emerald-200 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300';
            el.className = 'mb-4 rounded-lg border px-4 py-3 text-sm ' + extra;
        }
        if (window.showToast) {
            var mapa = { ok: 'success', erro: 'error', aviso: 'warning' };
            window.showToast(escaparHtml(texto), mapa[tipo] || 'info');
        }
    }

    function spanOverlay() {
        var overlayEl = document.getElementById('overlay-carregando-global');
        return overlayEl ? overlayEl.querySelector('span') : null;
    }

    function overlay(ativo) {
        if (ativo) {
            if (window.mostrarCarregamentoAcao) window.mostrarCarregamentoAcao(0);
            else if (window.showLoading) window.showLoading();
            return;
        }
        var span = spanOverlay();
        if (span && textoOverlayOriginal) {
            span.textContent = textoOverlayOriginal;
            span.style.whiteSpace = '';
        }
        if (window.ocultarCarregamentoAcao) window.ocultarCarregamentoAcao();
        if (window.hideLoading) window.hideLoading();
    }

    function definirProgresso(mensagem) {
        overlay(true);
        var span = spanOverlay();
        if (!span) return;
        if (!textoOverlayOriginal) textoOverlayOriginal = span.textContent || 'Carregando...';
        span.textContent = mensagem;
        span.style.whiteSpace = 'nowrap';
    }

    function travar(sim) {
        var botoes = document.querySelectorAll('[data-pf-acao]');
        for (var i = 0; i < botoes.length; i++) botoes[i].disabled = !!sim;
    }

    function ocupado() {
        return salvando || lendo;
    }

    function parsePreco(texto) {
        if (texto == null) return null;
        var s = String(texto).trim().replace(/\s/g, '').replace('R$', '');
        if (!s) return null;
        if (s.indexOf(',') >= 0 && s.indexOf('.') >= 0) {
            if (s.lastIndexOf(',') > s.lastIndexOf('.')) s = s.replace(/\./g, '').replace(',', '.');
            else s = s.replace(/,/g, '');
        } else if (s.indexOf(',') >= 0) {
            s = s.replace(',', '.');
        }
        var n = Number(s);
        if (!isFinite(n) || n <= 0 || n > 999.99) return null;
        return Math.round(n * 10000) / 10000;
    }

    function fmtNumero(n) {
        var x = Math.round(Number(n) * 100) / 100;
        var partes = x.toFixed(2).split('.');
        return partes[0] + ',' + partes[1];
    }

    function fmtDiff(n) {
        var x = Math.round(Number(n) * 100) / 100;
        if (x === 0) return '0,00';
        var sinal = x > 0 ? '+' : '-';
        return sinal + Math.abs(x).toFixed(2).replace('.', ',');
    }

    function precoClienteKg(emb, valor, modo) {
        if (valor == null) return null;
        var fator = FATORES[emb];
        if (!fator || modo === 'kg') return valor;
        if (modo === 'pacote' || valor < LIMIAR) return valor / fator;
        return valor;
    }

    function numeroAtributo(tr, nome) {
        if (!tr) return null;
        var bruto = tr.getAttribute(nome);
        if (bruto == null || bruto === '') return null;
        var n = Number(bruto);
        if (!isFinite(n) || n <= 0) return null;
        return n;
    }

    function guardarValoresPacoteKg(tr) {
        if (!tr) return;
        var emb = tr.getAttribute('data-emb');
        var fator = FATORES[emb];
        var input = tr.querySelector('[data-lado="cliente"]');
        if (!fator || !input) {
            tr.removeAttribute('data-valor-pacote');
            tr.removeAttribute('data-valor-kg');
            return;
        }
        var valor = parsePreco(input.value);
        if (valor == null) {
            tr.removeAttribute('data-valor-pacote');
            tr.removeAttribute('data-valor-kg');
            return;
        }
        var box = tr.querySelector('[data-modo]');
        var modo = box ? (box.getAttribute('data-valor') || 'auto') : 'kg';
        var pacote;
        var kg;
        if (modo === 'kg' || (modo !== 'pacote' && valor >= LIMIAR)) {
            kg = valor;
            pacote = valor * fator;
        } else {
            pacote = valor;
            kg = valor / fator;
        }
        tr.setAttribute('data-valor-pacote', String(pacote));
        tr.setAttribute('data-valor-kg', String(kg));
    }

    function aplicarModoCliente(tr, modoNovo) {
        if (!tr) return;
        var box = tr.querySelector('[data-modo]');
        var input = tr.querySelector('[data-lado="cliente"]');
        if (!box) return;
        guardarValoresPacoteKg(tr);
        box.setAttribute('data-valor', modoNovo);
        pintarModo(box);
        if (input && FATORES[tr.getAttribute('data-emb')]) {
            if (modoNovo === 'kg') {
                var kg = numeroAtributo(tr, 'data-valor-kg');
                if (kg != null) input.value = fmtNumero(kg);
            } else if (modoNovo === 'pacote') {
                var pacote = numeroAtributo(tr, 'data-valor-pacote');
                if (pacote != null) input.value = fmtNumero(pacote);
            }
        }
        atualizarLinha(tr);
    }

    function destacar(el, classe) {
        if (!el) return;
        el.classList.add(classe);
        window.setTimeout(function () {
            el.classList.remove(classe);
        }, 2200);
    }

    function pintarModo(box) {
        var atual = box.getAttribute('data-valor') || 'auto';
        var botoes = box.querySelectorAll('button');
        for (var i = 0; i < botoes.length; i++) {
            var ativo = botoes[i].getAttribute('data-modo-val') === atual;
            botoes[i].className = ativo ? CLASSE_MODO_ATIVO : CLASSE_MODO_INATIVO;
            botoes[i].setAttribute('aria-pressed', ativo ? 'true' : 'false');
        }
    }

    function acharLinha(secao, corte, emb) {
        var linhas = document.querySelectorAll('tr[data-secao]');
        for (var i = 0; i < linhas.length; i++) {
            var tr = linhas[i];
            if (
                tr.getAttribute('data-secao') === secao &&
                tr.getAttribute('data-corte') === corte &&
                tr.getAttribute('data-emb') === emb
            ) {
                return tr;
            }
        }
        return null;
    }

    function campoFrinenseVazio(input) {
        if (!input) return true;
        var bruto = String(input.value || '').trim().replace(/\s/g, '');
        if (!bruto || bruto === '0' || bruto === '0,0' || bruto === '0,00' || bruto === '0.0' || bruto === '0.00') {
            return true;
        }
        return parsePreco(bruto) == null;
    }

    function espelhar1kgDaLinha(tr500, destacarCampo) {
        if (!tr500 || tr500.getAttribute('data-secao') !== 'jerkedbeef') return;
        if (tr500.getAttribute('data-emb') !== '20x500g') return;
        var tr1 = acharLinha('jerkedbeef', tr500.getAttribute('data-corte'), '1kg');
        if (!tr1) return;
        var origem = tr500.querySelector('[data-lado="frinense"]');
        var destino = tr1.querySelector('[data-lado="frinense"]');
        if (!origem || !destino) return;
        destino.value = origem.value;
        if (destacarCampo && parsePreco(destino.value) != null) {
            destacar(destino, 'pf-flash-frinense');
        }
        atualizarLinha(tr1);
    }

    function sincronizar1kgFormatado(tr500) {
        if (!tr500 || tr500.getAttribute('data-secao') !== 'jerkedbeef') return;
        if (tr500.getAttribute('data-emb') !== '20x500g') return;
        var tr1 = acharLinha('jerkedbeef', tr500.getAttribute('data-corte'), '1kg');
        if (!tr1) return;
        var origem = tr500.querySelector('[data-lado="frinense"]');
        var destino = tr1.querySelector('[data-lado="frinense"]');
        if (!origem || !destino) return;
        var origemNum = parsePreco(origem.value);
        var destinoNum = parsePreco(destino.value);
        if (!campoFrinenseVazio(destino) && origemNum !== destinoNum) return;
        destino.value = origem.value;
        atualizarLinha(tr1);
    }

    function espelhar1kgAoCarregar() {
        var linhas = document.querySelectorAll('tr[data-secao="jerkedbeef"][data-emb="20x500g"]');
        var i;
        for (i = 0; i < linhas.length; i++) {
            var tr1 = acharLinha('jerkedbeef', linhas[i].getAttribute('data-corte'), '1kg');
            if (!tr1) continue;
            var origem = linhas[i].querySelector('[data-lado="frinense"]');
            var destino = tr1.querySelector('[data-lado="frinense"]');
            if (!origem || !destino || parsePreco(origem.value) == null) continue;
            if (!campoFrinenseVazio(destino)) continue;
            destino.value = origem.value;
            atualizarLinha(tr1);
        }
    }

    function atualizarLinha(tr) {
        var emb = tr.getAttribute('data-emb');
        var friInput = tr.querySelector('[data-lado="frinense"]');
        var cliInput = tr.querySelector('[data-lado="cliente"]');
        if (!friInput || !cliInput) return;
        var fri = parsePreco(friInput.value);
        var cli = parsePreco(cliInput.value);
        var box = tr.querySelector('[data-modo]');
        var modo = box ? (box.getAttribute('data-valor') || 'auto') : 'kg';
        var cliKg = precoClienteKg(emb, cli, modo);
        var equiv = tr.querySelector('[data-equiv]');
        if (equiv) {
            if (FATORES[emb] && cli != null && cliKg != null && Math.abs(cliKg - cli) > 0.001) {
                equiv.textContent = 'equiv. R$ ' + fmtNumero(cliKg) + '/kg';
            } else if (FATORES[emb] && cli != null) {
                equiv.textContent = 'em R$/kg';
            } else {
                equiv.textContent = '';
            }
        }
        var badge = tr.querySelector('[data-diff]');
        if (!badge) {
            guardarValoresPacoteKg(tr);
            return;
        }
        if (fri == null || cliKg == null) {
            badge.textContent = '—';
            badge.className = CLASSE_DIFF_VAZIO;
            badge.removeAttribute('title');
            guardarValoresPacoteKg(tr);
            return;
        }
        var diff = Math.round((cliKg - fri) * 100) / 100;
        badge.textContent = fmtDiff(diff);
        badge.className = diff >= 0 ? CLASSE_DIFF_POS : CLASSE_DIFF_NEG;
        badge.title = 'Cliente R$ ' + fmtNumero(cliKg) + '/kg − Frinense R$ ' + fmtNumero(fri) + '/kg';
        guardarValoresPacoteKg(tr);
    }

    function recalcularTudo() {
        var linhas = document.querySelectorAll('tr[data-secao]');
        for (var i = 0; i < linhas.length; i++) atualizarLinha(linhas[i]);
    }

    function limparLado(lado) {
        var linhas = document.querySelectorAll('tr[data-secao]');
        for (var i = 0; i < linhas.length; i++) {
            var tr = linhas[i];
            var input = tr.querySelector('[data-lado="' + lado + '"]');
            if (input) input.value = '';
            if (lado === 'cliente') {
                var box = tr.querySelector('[data-modo]');
                if (box) {
                    box.setAttribute('data-valor', 'auto');
                    pintarModo(box);
                }
                tr.removeAttribute('data-valor-pacote');
                tr.removeAttribute('data-valor-kg');
            }
        }
    }

    function preencherLado(lado, dados, destacarCampos) {
        if (!dados) return;
        var secao, corte, emb, bloco, cel, tr, input, valor, box, modo;
        for (secao in dados) {
            if (!Object.prototype.hasOwnProperty.call(dados, secao)) continue;
            for (corte in dados[secao]) {
                if (!Object.prototype.hasOwnProperty.call(dados[secao], corte)) continue;
                bloco = dados[secao][corte];
                if (!bloco) continue;
                for (emb in bloco) {
                    if (!Object.prototype.hasOwnProperty.call(bloco, emb)) continue;
                    cel = bloco[emb];
                    tr = acharLinha(secao, corte, emb);
                    if (!tr) continue;
                    input = tr.querySelector('[data-lado="' + lado + '"]');
                    if (!input) continue;
                    valor = (cel && typeof cel === 'object') ? cel.valor : cel;
                    if (valor == null || valor === '') continue;
                    input.value = fmtNumero(valor);
                    if (destacarCampos) destacar(input, 'pf-flash-frinense');
                    if (lado === 'cliente') {
                        box = tr.querySelector('[data-modo]');
                        if (box) {
                            modo = (cel && cel.modo) ? cel.modo : 'auto';
                            if (modo !== 'pacote' && modo !== 'kg' && modo !== 'auto') modo = 'auto';
                            box.setAttribute('data-valor', modo);
                            pintarModo(box);
                        }
                        input.dispatchEvent(new Event('input', { bubbles: true }));
                        input.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }
            }
        }
    }

    function aplicarLeitura(data) {
        var tipo = data.tipo;
        var celulas = data.celulas || 0;
        if (tipo === 'frinense' && data.data_tabela) {
            var campoData = document.getElementById('pf-data');
            campoData.value = data.data_tabela;
            destacar(campoData, 'pf-flash-frinense');
        }
        if (tipo === 'cliente' && data.cliente_nome) {
            var campoCliente = document.getElementById('pf-cliente');
            campoCliente.value = data.cliente_nome;
            destacar(campoCliente, 'pf-flash-frinense');
        }
        if (celulas > 0) {
            limparLado(tipo === 'cliente' ? 'cliente' : 'frinense');
            preencherLado(tipo === 'cliente' ? 'cliente' : 'frinense', data.dados || {}, true);
        }
        recalcularTudo();
    }

    function coletar() {
        var fr = {};
        var cl = {};
        var linhas = document.querySelectorAll('tr[data-secao]');
        for (var i = 0; i < linhas.length; i++) {
            var tr = linhas[i];
            var secao = tr.getAttribute('data-secao');
            var corte = tr.getAttribute('data-corte');
            var emb = tr.getAttribute('data-emb');
            var fri = parsePreco(tr.querySelector('[data-lado="frinense"]').value);
            var cli = parsePreco(tr.querySelector('[data-lado="cliente"]').value);
            if (fri != null) {
                if (!fr[secao]) fr[secao] = {};
                if (!fr[secao][corte]) fr[secao][corte] = {};
                fr[secao][corte][emb] = fri;
            }
            if (cli != null) {
                var box = tr.querySelector('[data-modo]');
                var modo = box ? (box.getAttribute('data-valor') || 'auto') : 'kg';
                if (!cl[secao]) cl[secao] = {};
                if (!cl[secao][corte]) cl[secao][corte] = {};
                cl[secao][corte][emb] = { valor: cli, modo: modo };
            }
        }
        return {
            data_tabela: document.getElementById('pf-data').value || '',
            cliente_nome: document.getElementById('pf-cliente').value || '',
            dados_frinense: fr,
            dados_cliente: cl
        };
    }

    function cabecalhosJson() {
        var headers = {
            'Content-Type': 'application/json',
            'X-Requested-With': 'XMLHttpRequest'
        };
        if (window.getCsrfHeaders) {
            var csrf = window.getCsrfHeaders();
            for (var k in csrf) {
                if (Object.prototype.hasOwnProperty.call(csrf, k)) headers[k] = csrf[k];
            }
        }
        return headers;
    }

    function lerJson(resp) {
        return resp.text().then(function (texto) {
            try {
                return JSON.parse(texto);
            } catch (e) {
                return { ok: false, erro: 'Não foi possível ler a resposta. Se a sessão expirou, entre de novo.' };
            }
        });
    }

    function salvar() {
        if (ocupado()) return;
        salvando = true;
        travar(true);
        overlay(true);
        fetch(boot.salvar_url, {
            method: 'POST',
            headers: cabecalhosJson(),
            body: JSON.stringify(coletar())
        }).then(function (resp) {
            return lerJson(resp).then(function (data) {
                if (!resp.ok || data.ok === false) {
                    mostrarAviso(data.erro || 'Não foi possível salvar.', 'erro');
                    return;
                }
                mostrarAviso('Alterações salvas.', 'ok');
                if (data.atualizado_em) {
                    var selo = document.getElementById('pf-atualizado');
                    if (selo) selo.textContent = 'Última gravação: ' + data.atualizado_em;
                }
            });
        }).catch(function () {
            mostrarAviso('Não foi possível salvar. Verifique a conexão e tente de novo.', 'erro');
        }).then(function () {
            overlay(false);
            travar(false);
            salvando = false;
        });
    }

    function textoLeitura(qtd) {
        if (qtd === 1) {
            return 'Leitura concluída: 1 preço preenchido. Confira os valores e clique em Salvar Alterações.';
        }
        return 'Leitura concluída: ' + qtd + ' preços preenchidos. Confira os valores e clique em Salvar Alterações.';
    }

    function campoClienteVazio(input) {
        return campoFrinenseVazio(input);
    }

    function temPrecoNoLado(lado) {
        var inputs = document.querySelectorAll('[data-lado="' + lado + '"]');
        var i;
        for (i = 0; i < inputs.length; i++) {
            if (parsePreco(inputs[i].value) != null) return true;
        }
        return false;
    }

    function atualizarEstadosCarga() {
        var data = document.getElementById('pf-data');
        frinenseCarregado = !!(data && data.value) || temPrecoNoLado('frinense');
        clienteCarregado = temPrecoNoLado('cliente');
    }

    function chaveCorte(secao, corte) {
        return secao + '|' + corte;
    }

    function linhaEmRevisao(tr) {
        return tr && tr.getAttribute('data-revisao') === '1';
    }

    function corteTemRevisao(secao, corte) {
        var linhas = document.querySelectorAll('tr[data-secao="' + secao + '"][data-corte="' + corte + '"][data-emb]');
        var i;
        for (i = 0; i < linhas.length; i++) {
            if (linhaEmRevisao(linhas[i])) return true;
        }
        return false;
    }

    function corteClienteVazio(secao, corte) {
        var linhas = document.querySelectorAll('tr[data-secao="' + secao + '"][data-corte="' + corte + '"][data-emb]');
        var i;
        for (i = 0; i < linhas.length; i++) {
            var input = linhas[i].querySelector('[data-lado="cliente"]');
            if (!campoClienteVazio(input)) return false;
        }
        return linhas.length > 0;
    }

    function ignoradoSemDestino() {
        var i;
        for (i = 0; i < pedidosIgnorados.length; i++) {
            if (!pedidosIgnorados[i].corte) return true;
        }
        return false;
    }

    function mostrarLinha(tr, visivel) {
        if (!tr) return;
        if (visivel) tr.classList.remove('hidden');
        else tr.classList.add('hidden');
    }

    function capturarOrdemPadrao() {
        var cortes = [];
        var itens = [];
        var cabecalhos = document.querySelectorAll('tr[data-corte-cabecalho]');
        var linhas = document.querySelectorAll('tr[data-secao][data-emb]');
        var i;
        for (i = 0; i < cabecalhos.length; i++) {
            cortes.push({
                secao: cabecalhos[i].getAttribute('data-secao'),
                corte: cabecalhos[i].getAttribute('data-corte'),
                ordem: cortes.length
            });
        }
        for (i = 0; i < linhas.length; i++) {
            itens.push({
                secao: linhas[i].getAttribute('data-secao'),
                corte: linhas[i].getAttribute('data-corte'),
                embalagem: linhas[i].getAttribute('data-emb'),
                ordem: itens.length
            });
        }
        ordemPadrao = { cortes: cortes, itens: itens };
    }

    function atualizarBotaoOrdem() {
        var botao = document.getElementById('pf-btn-ordem');
        if (!botao) return;
        botao.textContent = ordemAtual === 'cliente' ? 'Ordem: Cliente' : 'Ordem: Frinense';
        botao.setAttribute('aria-pressed', ordemAtual === 'cliente' ? 'true' : 'false');
    }

    function coletarBlocos(tbody) {
        var blocos = [];
        var filhos = tbody ? Array.prototype.slice.call(tbody.querySelectorAll('tr')) : [];
        var i;
        var j;
        for (i = 0; i < filhos.length; i++) {
            var cab = filhos[i];
            if (!cab.hasAttribute('data-corte-cabecalho')) continue;
            var bloco = {
                cab: cab,
                secao: cab.getAttribute('data-secao'),
                corte: cab.getAttribute('data-corte'),
                linhas: []
            };
            for (j = 0; j < filhos.length; j++) {
                var tr = filhos[j];
                if (!tr.getAttribute('data-emb')) continue;
                if (tr.getAttribute('data-secao') !== bloco.secao) continue;
                if (tr.getAttribute('data-corte') !== bloco.corte) continue;
                bloco.linhas.push(tr);
            }
            blocos.push(bloco);
        }
        return blocos;
    }

    function ordenarLinhasDoBloco(bloco, itensPreferidos, itensPadrao) {
        var mapa = {};
        var i;
        for (i = 0; i < bloco.linhas.length; i++) {
            mapa[bloco.linhas[i].getAttribute('data-emb')] = bloco.linhas[i];
        }
        var saida = [];
        var usados = {};
        function empurrar(emb) {
            if (!emb || usados[emb] || !mapa[emb]) return;
            usados[emb] = true;
            saida.push(mapa[emb]);
        }
        for (i = 0; i < itensPreferidos.length; i++) {
            var item = itensPreferidos[i];
            if (item.secao !== bloco.secao || item.corte !== bloco.corte) continue;
            empurrar(item.embalagem);
        }
        for (i = 0; i < itensPadrao.length; i++) {
            var padrao = itensPadrao[i];
            if (padrao.secao !== bloco.secao || padrao.corte !== bloco.corte) continue;
            empurrar(padrao.embalagem);
        }
        for (i = 0; i < bloco.linhas.length; i++) {
            empurrar(bloco.linhas[i].getAttribute('data-emb'));
        }
        return saida;
    }

    function reordenarSecao(tbody, cortesPreferidos, itensPreferidos) {
        if (!tbody) return;
        var blocos = coletarBlocos(tbody);
        if (!blocos.length) return;
        var secao = blocos[0].secao;
        var mapa = {};
        var i;
        for (i = 0; i < blocos.length; i++) mapa[blocos[i].corte] = blocos[i];
        var sequencia = [];
        var usados = {};
        function empurrarCorte(corte) {
            if (!corte || usados[corte] || !mapa[corte]) return;
            usados[corte] = true;
            sequencia.push(mapa[corte]);
        }
        for (i = 0; i < cortesPreferidos.length; i++) {
            if (cortesPreferidos[i].secao !== secao) continue;
            empurrarCorte(cortesPreferidos[i].corte);
        }
        for (i = 0; i < ordemPadrao.cortes.length; i++) {
            if (ordemPadrao.cortes[i].secao !== secao) continue;
            empurrarCorte(ordemPadrao.cortes[i].corte);
        }
        for (i = 0; i < blocos.length; i++) empurrarCorte(blocos[i].corte);
        for (i = 0; i < sequencia.length; i++) {
            var bloco = sequencia[i];
            tbody.appendChild(bloco.cab);
            var linhas = ordenarLinhasDoBloco(bloco, itensPreferidos, ordemPadrao.itens);
            var j;
            for (j = 0; j < linhas.length; j++) tbody.appendChild(linhas[j]);
        }
    }

    function ordenarTabelaPorPedidoCliente() {
        var usarCliente = ordemAtual === 'cliente' && (ordemCliente.length || ordemCortesCliente.length);
        var cortes = usarCliente ? ordemCortesCliente : ordemPadrao.cortes;
        var itens = usarCliente ? ordemCliente : ordemPadrao.itens;
        var tbodies = document.querySelectorAll('#pf-tabelas tbody');
        var i;
        for (i = 0; i < tbodies.length; i++) reordenarSecao(tbodies[i], cortes, itens);
        atualizarBotaoOrdem();
        recalcularTudo();
        aplicarMinimizacaoClienteVazios();
    }

    function aplicarMinimizacaoClienteVazios() {
        atualizarEstadosCarga();
        var cabecalhos = document.querySelectorAll('tr[data-corte-cabecalho]');
        var linhas = document.querySelectorAll('tr[data-secao][data-emb]');
        var i;
        var podeMinimizar = frinenseCarregado && clienteCarregado && !vaziosExpandidos && !ignoradoSemDestino();
        for (i = 0; i < linhas.length; i++) mostrarLinha(linhas[i], true);
        for (i = 0; i < cabecalhos.length; i++) {
            var botao = cabecalhos[i].querySelector('[data-expandir-corte]');
            var selo = cabecalhos[i].querySelector('[data-minimizado-corte]');
            if (botao) botao.textContent = '▾';
            if (selo) selo.classList.add('hidden');
        }
        if (!podeMinimizar) {
            aplicarModoExibicaoLinhasCorte();
            return;
        }
        for (i = 0; i < cabecalhos.length; i++) {
            var cab = cabecalhos[i];
            var secao = cab.getAttribute('data-secao');
            var corte = cab.getAttribute('data-corte');
            var chave = chaveCorte(secao, corte);
            var blocoVazio = corteClienteVazio(secao, corte);
            var revisao = corteTemRevisao(secao, corte);
            var expandido = !!cortesExpandidos[chave];
            var doCorte = document.querySelectorAll('tr[data-secao="' + secao + '"][data-corte="' + corte + '"][data-emb]');
            var j;
            var botaoCorte = cab.querySelector('[data-expandir-corte]');
            var seloCorte = cab.querySelector('[data-minimizado-corte]');
            if (blocoVazio && !revisao && !expandido) {
                for (j = 0; j < doCorte.length; j++) mostrarLinha(doCorte[j], false);
                if (botaoCorte) botaoCorte.textContent = '▸';
                if (seloCorte) seloCorte.classList.remove('hidden');
                continue;
            }
            if (botaoCorte) botaoCorte.textContent = revisao || expandido || !blocoVazio ? '▾' : '▸';
            if (revisao || expandido) continue;
            for (j = 0; j < doCorte.length; j++) {
                var tr = doCorte[j];
                var cliente = tr.querySelector('[data-lado="cliente"]');
                if (campoClienteVazio(cliente) && !linhaEmRevisao(tr)) mostrarLinha(tr, false);
            }
        }
        aplicarModoExibicaoLinhasCorte();
    }

    function ambosPedidosCarregados() {
        atualizarEstadosCarga();
        return frinenseCarregado && clienteCarregado;
    }

    function chaveLinha(secao, corte, emb) {
        return secao + '|' + corte + '|' + emb;
    }

    function ordenarLinhasCompactas(tbody, itensPreferidos) {
        if (!tbody) return;
        var filhos = Array.prototype.slice.call(tbody.querySelectorAll('tr'));
        var cabecalhos = [];
        var linhas = [];
        var mapa = {};
        var i;
        for (i = 0; i < filhos.length; i++) {
            var tr = filhos[i];
            if (tr.hasAttribute('data-corte-cabecalho')) cabecalhos.push(tr);
            else if (tr.getAttribute('data-emb')) {
                linhas.push(tr);
                mapa[chaveLinha(tr.getAttribute('data-secao'), tr.getAttribute('data-corte'), tr.getAttribute('data-emb'))] = tr;
            }
        }
        var secao = (cabecalhos[0] || linhas[0] || {}).getAttribute
            ? (cabecalhos[0] || linhas[0]).getAttribute('data-secao')
            : '';
        var saida = [];
        var usados = {};
        function empurrar(corte, emb) {
            var chave = chaveLinha(secao, corte, emb);
            if (!corte || !emb || usados[chave] || !mapa[chave]) return;
            usados[chave] = true;
            saida.push(mapa[chave]);
        }
        for (i = 0; i < itensPreferidos.length; i++) {
            if (itensPreferidos[i].secao !== secao) continue;
            empurrar(itensPreferidos[i].corte, itensPreferidos[i].embalagem);
        }
        for (i = 0; i < ordemPadrao.itens.length; i++) {
            if (ordemPadrao.itens[i].secao !== secao) continue;
            empurrar(ordemPadrao.itens[i].corte, ordemPadrao.itens[i].embalagem);
        }
        for (i = 0; i < linhas.length; i++) {
            empurrar(linhas[i].getAttribute('data-corte'), linhas[i].getAttribute('data-emb'));
        }
        for (i = 0; i < cabecalhos.length; i++) tbody.appendChild(cabecalhos[i]);
        for (i = 0; i < saida.length; i++) tbody.appendChild(saida[i]);
    }

    function aplicarModoExibicaoLinhasCorte() {
        var compacto = ambosPedidosCarregados();
        var raiz = document.getElementById('pf-tabelas');
        if (raiz) {
            if (compacto) raiz.setAttribute('data-modo-exibicao', 'linhas-corte');
            else raiz.removeAttribute('data-modo-exibicao');
        }
        var cabecalhos = document.querySelectorAll('tr[data-corte-cabecalho]');
        var linhas = document.querySelectorAll('tr[data-secao][data-emb]');
        var i;
        for (i = 0; i < cabecalhos.length; i++) mostrarLinha(cabecalhos[i], !compacto);
        for (i = 0; i < linhas.length; i++) {
            var corteLinha = linhas[i].querySelector('[data-corte-linha]');
            var sep = linhas[i].querySelector('[data-emb-sep]');
            var rotulo = linhas[i].querySelector('[data-emb-rotulo]');
            if (corteLinha) {
                if (compacto) corteLinha.classList.remove('hidden');
                else corteLinha.classList.add('hidden');
            }
            if (sep) {
                if (compacto) sep.classList.remove('hidden');
                else sep.classList.add('hidden');
            }
            if (rotulo) {
                if (compacto) {
                    rotulo.className = 'ml-1 px-2 py-0.5 text-xs font-semibold rounded-full bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-300';
                } else {
                    rotulo.className = 'text-sm font-medium text-gray-900 dark:text-gray-100';
                }
            }
        }
        var tbodies = document.querySelectorAll('#pf-tabelas tbody');
        var usarCliente = ordemAtual === 'cliente' && (ordemCliente.length || ordemCortesCliente.length);
        var itens = usarCliente ? ordemCliente : ordemPadrao.itens;
        var cortes = usarCliente ? ordemCortesCliente : ordemPadrao.cortes;
        for (i = 0; i < tbodies.length; i++) {
            if (compacto) ordenarLinhasCompactas(tbodies[i], itens);
            else reordenarSecao(tbodies[i], cortes, itens);
        }
    }

    function marcarRevisaoIgnorados() {
        var linhas = document.querySelectorAll('tr[data-secao][data-emb]');
        var i, j;
        for (i = 0; i < linhas.length; i++) linhas[i].removeAttribute('data-revisao');
        for (i = 0; i < pedidosIgnorados.length; i++) {
            var item = pedidosIgnorados[i];
            if (!item.corte) continue;
            for (j = 0; j < linhas.length; j++) {
                var tr = linhas[j];
                if (tr.getAttribute('data-corte') !== item.corte) continue;
                if (item.secao && tr.getAttribute('data-secao') !== item.secao) continue;
                if (item.embalagem && tr.getAttribute('data-emb') !== item.embalagem) continue;
                var input = tr.querySelector('[data-lado="cliente"]');
                if (!campoClienteVazio(input) && item.embalagem) continue;
                tr.setAttribute('data-revisao', '1');
            }
        }
    }

    function mostrarPedidosIgnorados() {
        var caixa = document.getElementById('pf-alerta-ignorados');
        var lista = document.getElementById('pf-alerta-ignorados-lista');
        if (!caixa || !lista) return;
        lista.innerHTML = '';
        if (!pedidosIgnorados.length) {
            caixa.classList.add('hidden');
            return;
        }
        var i;
        for (i = 0; i < pedidosIgnorados.length; i++) {
            var item = pedidosIgnorados[i];
            var li = document.createElement('li');
            var nome = item.descricao || item.texto || 'Item sem descrição';
            li.textContent = nome + (item.motivo ? ' — ' + item.motivo : '');
            lista.appendChild(li);
        }
        caixa.classList.remove('hidden');
        if (window.lucide && lucide.createIcons) lucide.createIcons();
    }

    function abrirModalTipo(aberto) {
        var modal = document.getElementById('pf-modal-tipo');
        if (!modal) return;
        if (aberto) modal.classList.remove('hidden');
        else modal.classList.add('hidden');
    }

    function pedirTipoImagem() {
        overlay(false);
        abrirModalTipo(true);
        mostrarAviso('Não deu para saber se a imagem é a tabela Frinense ou o pedido do cliente. Escolha o destino.', 'aviso');
        return new Promise(function (resolve) {
            escolhaTipoPendente = resolve;
        });
    }

    function resolverTipoImagem(tipo) {
        abrirModalTipo(false);
        if (!escolhaTipoPendente) return;
        var resolver = escolhaTipoPendente;
        escolhaTipoPendente = null;
        resolver(tipo);
    }

    function aplicarLeituraSemMinimizar(data) {
        aplicarLeitura(data);
        if (data.tipo === 'frinense') frinenseCarregado = true;
        if (data.tipo === 'cliente') {
            clienteCarregado = true;
            pedidosIgnorados = data.pedidos_ignorados || [];
            ordemCliente = data.ordemCliente || [];
            ordemCortesCliente = data.ordemCortes || [];
            vaziosExpandidos = false;
            cortesExpandidos = {};
            marcarRevisaoIgnorados();
            mostrarPedidosIgnorados();
        }
    }

    function limparResumoUpload() {
        var painel = document.getElementById('resumo-upload-fixo');
        var cards = document.getElementById('resumo-upload-cards');
        var caixa = document.getElementById('resumo-upload-ignorados');
        var lista = document.getElementById('resumo-upload-ignorados-lista');
        if (cards) cards.innerHTML = '';
        if (lista) lista.innerHTML = '';
        if (caixa) caixa.classList.add('hidden');
        if (painel) painel.classList.add('hidden');
    }

    function criarCardResumo(titulo, valor, detalhe, destaque) {
        var card = document.createElement('div');
        card.className = destaque
            ? 'rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-900/30 px-4 py-3'
            : 'rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900/50 px-4 py-3';
        var rotulo = document.createElement('p');
        rotulo.className = 'text-xs font-semibold uppercase tracking-wider text-gray-500 dark:text-gray-400';
        rotulo.textContent = titulo;
        var numero = document.createElement('p');
        numero.className = destaque
            ? 'mt-1 text-2xl font-bold text-amber-900 dark:text-amber-200'
            : 'mt-1 text-2xl font-bold text-gray-900 dark:text-white';
        numero.textContent = valor;
        var texto = document.createElement('p');
        texto.className = 'mt-1 text-xs text-gray-600 dark:text-gray-400';
        texto.textContent = detalhe;
        card.appendChild(rotulo);
        card.appendChild(numero);
        card.appendChild(texto);
        return card;
    }

    function mostrarResumoUpload(resumo) {
        var painel = document.getElementById('resumo-upload-fixo');
        var cards = document.getElementById('resumo-upload-cards');
        var caixa = document.getElementById('resumo-upload-ignorados');
        var lista = document.getElementById('resumo-upload-ignorados-lista');
        if (!painel || !cards) return;
        cards.innerHTML = '';
        var nomes = (resumo.arquivos || []).map(function (item) { return item.nome; }).join(', ');
        cards.appendChild(criarCardResumo(
            'Arquivos processados',
            String((resumo.arquivos || []).length),
            nomes || 'Nenhum arquivo processado.',
            false
        ));
        cards.appendChild(criarCardResumo(
            'Frinense',
            String(resumo.frinenseCelulas || 0),
            resumo.frinenseNesteLote ? 'carregada' : 'não enviada neste lote',
            false
        ));
        var itensCliente = resumo.clienteCelulas || 0;
        cards.appendChild(criarCardResumo(
            'Itens do cliente',
            String(itensCliente),
            resumo.clienteNesteLote
                ? (itensCliente === 1 ? '1 item preenchido' : itensCliente + ' itens preenchidos')
                : 'não enviado neste lote',
            false
        ));
        var ignorados = resumo.ignorados || [];
        cards.appendChild(criarCardResumo(
            'Ignorados / Revisão',
            String(ignorados.length),
            ignorados.length ? 'Confira a lista abaixo antes de salvar.' : 'Nenhum item ignorado neste lote.',
            ignorados.length > 0
        ));
        if (lista) lista.innerHTML = '';
        if (caixa) {
            if (!ignorados.length) {
                caixa.classList.add('hidden');
            } else {
                var i;
                for (i = 0; i < ignorados.length; i++) {
                    var item = ignorados[i];
                    var li = document.createElement('li');
                    li.textContent = (item.descricao || item.texto || 'Item sem descrição') + (item.motivo ? ' — ' + item.motivo : '');
                    lista.appendChild(li);
                }
                caixa.classList.remove('hidden');
            }
        }
        painel.classList.remove('hidden');
    }

    function progressoDoArquivo(indice, total) {
        return function (mensagem) {
            var prefixo = total > 1 ? ('Lendo arquivo ' + indice + ' de ' + total + '... ') : '';
            definirProgresso(prefixo + (mensagem || 'Preparando imagem...'));
        };
    }

    function lerArquivoDetectado(arquivo, tipo, indice, total) {
        var leitor = window.LeitorPrecosFrinense;
        var aoProgresso = progressoDoArquivo(indice, total);
        aoProgresso('Preparando imagem...');
        return leitor.ler(arquivo, tipo || 'auto', aoProgresso).then(function (data) {
            data = data || {};
            if (!tipo && (data.ambigua || !data.tipo)) {
                return pedirTipoImagem().then(function (escolhido) {
                    travar(true);
                    return leitor.ler(arquivo, escolhido, aoProgresso);
                });
            }
            return data;
        });
    }

    function processarLote(arquivos, avisoLimite) {
        if (ocupado()) return;
        var leitor = window.LeitorPrecosFrinense;
        if (!leitor || !window.Tesseract || !window.Tesseract.recognize) {
            mostrarAviso(
                'O leitor de imagem não carregou. Verifique a conexão e tente de novo. Os campos continuam editáveis.',
                'erro'
            );
            return;
        }
        loteEmAndamento = true;
        lendo = true;
        travar(true);
        limparResumoUpload();
        var resumo = {
            arquivos: [],
            frinenseNesteLote: false,
            clienteNesteLote: false,
            frinenseCelulas: 0,
            clienteCelulas: 0,
            ignorados: []
        };
        var cadeia = Promise.resolve();
        arquivos.forEach(function (arquivo, indice) {
            cadeia = cadeia.then(function () {
                arquivoPendente = arquivo;
                return lerArquivoDetectado(arquivo, null, indice + 1, arquivos.length).then(function (data) {
                    data = data || {};
                    var registro = {
                        nome: arquivo.name || ('arquivo ' + (indice + 1)),
                        tipo: data.tipo || null,
                        celulas: data.celulas || 0
                    };
                    resumo.arquivos.push(registro);
                    if (!data.tipo) return;
                    aplicarLeituraSemMinimizar(data);
                    if (data.tipo === 'frinense') {
                        resumo.frinenseNesteLote = true;
                        resumo.frinenseCelulas += data.celulas || 0;
                    }
                    if (data.tipo === 'cliente') {
                        resumo.clienteNesteLote = true;
                        resumo.clienteCelulas += data.celulas || 0;
                        resumo.ignorados = data.pedidos_ignorados || [];
                    }
                }).catch(function () {
                    resumo.arquivos.push({
                        nome: arquivo.name || ('arquivo ' + (indice + 1)),
                        tipo: null,
                        celulas: 0
                    });
                    mostrarAviso(
                        'Não foi possível ler ' + (arquivo.name || 'a imagem') + '. Os demais arquivos do lote seguem normalmente.',
                        'erro'
                    );
                });
            });
        });
        cadeia.then(function () {
            if (resumo.clienteNesteLote && (ordemCliente.length || ordemCortesCliente.length)) {
                ordemAtual = 'cliente';
            }
            ordenarTabelaPorPedidoCliente();
            mostrarResumoUpload(resumo);
            var totalPrecos = (resumo.frinenseCelulas || 0) + (resumo.clienteCelulas || 0);
            var avisoFinal = totalPrecos > 0
                ? (textoLeitura(totalPrecos) + ' O resumo completo ficou no painel da página.')
                : 'Nenhum preço reconhecido nesse envio. O resumo ficou no painel da página.';
            if (avisoLimite) avisoFinal = avisoLimite + ' ' + avisoFinal;
            mostrarAviso(avisoFinal, (avisoLimite || resumo.ignorados.length || totalPrecos === 0) ? 'aviso' : 'ok');
        }).then(function () {
            var input = document.getElementById('pf-arquivo');
            if (input) input.value = '';
            overlay(false);
            travar(false);
            lendo = false;
            loteEmAndamento = false;
            arquivoPendente = null;
        });
    }

    function receberArquivos(lista) {
        var arquivos = Array.prototype.slice.call(lista || []);
        var avisoLimite = '';
        if (!arquivos.length) return;
        if (arquivos.length > 2) {
            avisoLimite = 'Você pode enviar no máximo 2 arquivos por vez. Apenas os 2 primeiros serão processados.';
            mostrarAviso(avisoLimite, 'aviso');
            arquivos = arquivos.slice(0, 2);
        }
        processarLote(arquivos, avisoLimite);
    }

    function iniciar() {
        var bootEl = document.getElementById('pf-boot');
        if (!bootEl) return;
        try {
            boot = JSON.parse(bootEl.textContent);
        } catch (e) {
            return;
        }
        FATORES = boot.fatores_pacote || {};
        LIMIAR = boot.limiar_pacote || 28;
        if (boot.data_tabela) document.getElementById('pf-data').value = boot.data_tabela;
        if (boot.cliente_nome) document.getElementById('pf-cliente').value = boot.cliente_nome;

        var boxes = document.querySelectorAll('[data-modo]');
        for (var i = 0; i < boxes.length; i++) pintarModo(boxes[i]);
        preencherLado('frinense', boot.dados_frinense || {}, false);
        preencherLado('cliente', boot.dados_cliente || {}, false);
        espelhar1kgAoCarregar();
        recalcularTudo();
        atualizarEstadosCarga();
        capturarOrdemPadrao();
        atualizarBotaoOrdem();
        aplicarMinimizacaoClienteVazios();

        var form = document.getElementById('form-precos-frinense');
        if (form) {
            form.addEventListener('submit', function (ev) {
                ev.preventDefault();
                salvar();
            });
        }

        var tabelas = document.getElementById('pf-tabelas');
        if (tabelas) {
            tabelas.addEventListener('click', function (ev) {
                var expandir = ev.target.closest ? ev.target.closest('[data-expandir-corte]') : null;
                if (expandir) {
                    var cab = expandir.closest('tr[data-corte-cabecalho]');
                    if (!cab) return;
                    var chave = chaveCorte(cab.getAttribute('data-secao'), cab.getAttribute('data-corte'));
                    cortesExpandidos[chave] = !cortesExpandidos[chave];
                    if (cortesExpandidos[chave]) vaziosExpandidos = false;
                    aplicarMinimizacaoClienteVazios();
                    return;
                }
                var btn = ev.target.closest ? ev.target.closest('[data-modo-val]') : null;
                if (!btn) return;
                var box = btn.closest('[data-modo]');
                if (!box) return;
                var tr = box.closest('tr');
                aplicarModoCliente(tr, btn.getAttribute('data-modo-val'));
            });
            tabelas.addEventListener('input', function (ev) {
                var tr = ev.target.closest ? ev.target.closest('tr[data-secao]') : null;
                if (tr) atualizarLinha(tr);
                espelhar1kgDaLinha(tr && ev.target.getAttribute('data-lado') === 'frinense' ? tr : null, false);
                if (ev.target.getAttribute && ev.target.getAttribute('data-lado') === 'cliente') {
                    pedidosIgnorados = pedidosIgnorados.filter(function (item) {
                        if (!item.corte || !item.embalagem || !tr) return true;
                        if (tr.getAttribute('data-corte') !== item.corte) return true;
                        if (item.secao && tr.getAttribute('data-secao') !== item.secao) return true;
                        if (tr.getAttribute('data-emb') !== item.embalagem) return true;
                        return campoClienteVazio(ev.target);
                    });
                    marcarRevisaoIgnorados();
                    mostrarPedidosIgnorados();
                }
            });
            tabelas.addEventListener('change', function (ev) {
                var tr = ev.target.closest ? ev.target.closest('tr[data-secao]') : null;
                espelhar1kgDaLinha(tr && ev.target.getAttribute('data-lado') === 'frinense' ? tr : null, false);
            });
            tabelas.addEventListener('focusout', function (ev) {
                var alvo = ev.target;
                if (!alvo || !alvo.getAttribute) return;
                var lado = alvo.getAttribute('data-lado');
                if (lado !== 'frinense' && lado !== 'cliente') return;
                var n = parsePreco(alvo.value);
                if (n != null) alvo.value = fmtNumero(n);
                var tr = alvo.closest ? alvo.closest('tr[data-secao]') : null;
                if (tr) atualizarLinha(tr);
                if (lado === 'frinense') sincronizar1kgFormatado(tr);
                aplicarMinimizacaoClienteVazios();
            });
        }

        var botaoImagem = document.getElementById('pf-btn-imagem');
        var inputImagem = document.getElementById('pf-arquivo');
        var areaUpload = document.getElementById('pf-area-upload');
        if (botaoImagem && inputImagem) {
            botaoImagem.addEventListener('click', function () {
                if (!ocupado()) inputImagem.click();
            });
            inputImagem.addEventListener('change', function () {
                var arquivos = inputImagem.files;
                receberArquivos(arquivos);
                inputImagem.value = '';
            });
        }
        if (areaUpload) {
            areaUpload.addEventListener('dragover', function (ev) {
                ev.preventDefault();
            });
            areaUpload.addEventListener('drop', function (ev) {
                ev.preventDefault();
                if (!ocupado() && ev.dataTransfer) receberArquivos(ev.dataTransfer.files);
            });
        }
        var escolherFrinense = document.getElementById('pf-escolher-frinense');
        var escolherCliente = document.getElementById('pf-escolher-cliente');
        if (escolherFrinense) {
            escolherFrinense.addEventListener('click', function () {
                resolverTipoImagem('frinense');
            });
        }
        if (escolherCliente) {
            escolherCliente.addEventListener('click', function () {
                resolverTipoImagem('cliente');
            });
        }
        var limparResumo = document.getElementById('pf-limpar-resumo');
        if (limparResumo) {
            limparResumo.addEventListener('click', function () {
                limparResumoUpload();
            });
        }
        var botaoOrdem = document.getElementById('pf-btn-ordem');
        if (botaoOrdem) {
            botaoOrdem.addEventListener('click', function () {
                if (ordemAtual === 'cliente') {
                    ordemAtual = 'frinense';
                } else if (ordemCliente.length || ordemCortesCliente.length) {
                    ordemAtual = 'cliente';
                }
                ordenarTabelaPorPedidoCliente();
            });
        }
        var botaoVazios = document.getElementById('pf-btn-vazios');
        if (botaoVazios) {
            botaoVazios.addEventListener('click', function () {
                vaziosExpandidos = !vaziosExpandidos;
                if (vaziosExpandidos) cortesExpandidos = {};
                aplicarMinimizacaoClienteVazios();
            });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', iniciar);
    } else {
        iniciar();
    }
})();
