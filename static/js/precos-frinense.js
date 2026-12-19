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
        if (!badge) return;
        if (fri == null || cliKg == null) {
            badge.textContent = '—';
            badge.className = CLASSE_DIFF_VAZIO;
            badge.removeAttribute('title');
            return;
        }
        var diff = Math.round((cliKg - fri) * 100) / 100;
        badge.textContent = fmtDiff(diff);
        badge.className = diff >= 0 ? CLASSE_DIFF_POS : CLASSE_DIFF_NEG;
        badge.title = 'Cliente R$ ' + fmtNumero(cliKg) + '/kg − Frinense R$ ' + fmtNumero(fri) + '/kg';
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

    function lerImagem(arquivo, tipo) {
        if (ocupado()) return;
        var leitor = window.LeitorPrecosFrinense;
        if (!leitor || !window.Tesseract || !window.Tesseract.recognize) {
            mostrarAviso(
                'O leitor de imagem não carregou. Verifique a conexão e tente de novo. Os campos continuam editáveis.',
                'erro'
            );
            return;
        }
        lendo = true;
        travar(true);
        definirProgresso('Preparando imagem...');
        leitor.ler(arquivo, tipo, definirProgresso).then(function (data) {
            aplicarLeitura(data || {});
            var qtd = (data && data.celulas) || 0;
            var semPreco = (data && data.sem_preco) || [];
            if (qtd > 0) {
                var avisoOk = textoLeitura(qtd);
                if (tipo === 'cliente' && semPreco.length) {
                    avisoOk += ' ' + semPreco.length + (semPreco.length === 1 ? ' item lido sem preço seguro: ' : ' itens lidos sem preço seguro: ') + semPreco.join(', ') + ' — confira manualmente ou veja o Console';
                }
                mostrarAviso(avisoOk, semPreco.length && tipo === 'cliente' ? 'aviso' : 'ok');
            } else if (tipo === 'cliente' && semPreco.length) {
                mostrarAviso(
                    semPreco.length + (semPreco.length === 1 ? ' item lido sem preço seguro: ' : ' itens lidos sem preço seguro: ') + semPreco.join(', ') + ' — confira manualmente ou veja o Console',
                    'aviso'
                );
            } else if (data && (data.data_tabela || data.cliente_nome)) {
                mostrarAviso(
                    'Leitura concluída, mas nenhum preço foi reconhecido. Confira o que foi preenchido e complete o restante na mão.',
                    'aviso'
                );
            } else {
                mostrarAviso('Nenhum preço reconhecido nessa foto. Os campos continuam editáveis.', 'aviso');
            }
        }).catch(function () {
            mostrarAviso(
                'Não foi possível ler essa imagem. Tente outra foto ou preencha os campos na mão.',
                'erro'
            );
        }).then(function () {
            overlay(false);
            travar(false);
            lendo = false;
        });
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
                var btn = ev.target.closest ? ev.target.closest('[data-modo-val]') : null;
                if (!btn) return;
                var box = btn.closest('[data-modo]');
                if (!box) return;
                box.setAttribute('data-valor', btn.getAttribute('data-modo-val'));
                pintarModo(box);
                var tr = box.closest('tr');
                if (tr) atualizarLinha(tr);
            });
            tabelas.addEventListener('input', function (ev) {
                var tr = ev.target.closest ? ev.target.closest('tr[data-secao]') : null;
                if (tr) atualizarLinha(tr);
                espelhar1kgDaLinha(tr && ev.target.getAttribute('data-lado') === 'frinense' ? tr : null, false);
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
            });
        }

        function ligarArquivo(idBotao, idInput, tipo) {
            var botao = document.getElementById(idBotao);
            var input = document.getElementById(idInput);
            if (!botao || !input) return;
            botao.addEventListener('click', function () {
                if (!ocupado()) input.click();
            });
            input.addEventListener('change', function () {
                var arquivo = input.files && input.files[0];
                input.value = '';
                if (arquivo) lerImagem(arquivo, tipo);
            });
        }
        ligarArquivo('pf-btn-frinense', 'pf-arquivo-frinense', 'frinense');
        ligarArquivo('pf-btn-cliente', 'pf-arquivo-cliente', 'cliente');
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', iniciar);
    } else {
        iniciar();
    }
})();
