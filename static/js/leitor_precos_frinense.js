/**
 * Leitor local da tabela Frinense e do pedido do cliente.
 * Pré-processa a foto num canvas e lê com Tesseract.js (português).
 * Não envia a imagem para nenhuma API.
 */
(function (root, factory) {
    var api = factory(root);
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    }
    if (root) root.LeitorPrecosFrinense = api;
}(typeof window !== 'undefined' ? window : null, function (root) {
    'use strict';

    var TOLERANCIA_Y = 24;
    var LARGURA_MAX = 2600;
    var ORDEM_COLUNAS = ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g'];
    var EMBALAGENS = {
        jerkedbeef: {
            'PONTA DE AGULHA': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'DIANTEIRO': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'TRASEIRO': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'CUPIM': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'PEITO/2PELOS': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'LAGARTO PLANO': ['1x30kg', '3x10kg', '6x5kg', '20x500g', '25x400g', '1kg'],
            'COXÃO PALETA': ['1x30kg', '3x10kg', '6x5kg']
        },
        maxbeef: {
            'PONTA DE AGULHA': ['1x30kg', '6x5kg'],
            'DIANTEIRO': ['1x30kg', '6x5kg'],
            'PEITO': ['1x30kg'],
            'TRASEIRO': ['1x30kg'],
            'ROJÃO 2X5KG': ['1x30kg']
        }
    };

    function norm(texto) {
        return String(texto || '')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toUpperCase()
            .replace(/\./g, ' ')
            .replace(/[^A-Z0-9/]+/g, ' ')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function compactar(texto) {
        return norm(texto).replace(/[^A-Z0-9]/g, '');
    }

    function centroX(item) {
        return (item.bbox.x0 + item.bbox.x1) / 2;
    }

    function centroY(item) {
        return (item.bbox.y0 + item.bbox.y1) / 2;
    }

    function pad(n) {
        return (n < 10 ? '0' : '') + n;
    }

    function arredondar2(n) {
        return Math.round(Number(n) * 100) / 100;
    }

    function dataValida(ano, mes, dia) {
        if (ano < 2000 || ano > 2100 || mes < 1 || mes > 12 || dia < 1 || dia > 31) return '';
        var dt = new Date(Date.UTC(ano, mes - 1, dia));
        if (dt.getUTCFullYear() !== ano || dt.getUTCMonth() !== mes - 1 || dt.getUTCDate() !== dia) return '';
        return ano + '-' + pad(mes) + '-' + pad(dia);
    }

    function palavrasDe(ocr) {
        var lista = [];
        var brutas = (ocr && ocr.words) || [];
        var i;
        for (i = 0; i < brutas.length; i++) {
            if (brutas[i] && brutas[i].bbox && brutas[i].text) lista.push(brutas[i]);
        }
        if (lista.length) return lista;
        var linhas = (ocr && ocr.lines) || [];
        for (i = 0; i < linhas.length; i++) {
            var palavras = (linhas[i] && linhas[i].words) || [];
            var j;
            for (j = 0; j < palavras.length; j++) {
                if (palavras[j] && palavras[j].bbox && palavras[j].text) lista.push(palavras[j]);
            }
        }
        return lista;
    }

    function agruparPalavras(palavras) {
        var ordenadas = palavras.slice().sort(function (a, b) {
            return centroY(a) - centroY(b) || a.bbox.x0 - b.bbox.x0;
        });
        var grupos = [];
        var i;
        for (i = 0; i < ordenadas.length; i++) {
            var palavra = ordenadas[i];
            var y = centroY(palavra);
            var grupo = grupos.length ? grupos[grupos.length - 1] : null;
            if (!grupo || Math.abs(y - grupo.y) > TOLERANCIA_Y) {
                grupo = { y: y, palavras: [] };
                grupos.push(grupo);
            } else {
                grupo.y = (grupo.y * grupo.palavras.length + y) / (grupo.palavras.length + 1);
            }
            grupo.palavras.push(palavra);
        }
        return grupos.map(function (grupo) {
            grupo.palavras.sort(function (a, b) { return a.bbox.x0 - b.bbox.x0; });
            var x0 = Infinity;
            var y0 = Infinity;
            var x1 = -Infinity;
            var y1 = -Infinity;
            var texto = grupo.palavras.map(function (p) {
                x0 = Math.min(x0, p.bbox.x0);
                y0 = Math.min(y0, p.bbox.y0);
                x1 = Math.max(x1, p.bbox.x1);
                y1 = Math.max(y1, p.bbox.y1);
                return p.text;
            }).join(' ');
            return {
                text: texto,
                bbox: { x0: x0, y0: y0, x1: x1, y1: y1 },
                words: grupo.palavras,
                y: (y0 + y1) / 2
            };
        });
    }

    function linhasDe(ocr) {
        var linhas = ocr && ocr.lines;
        if (linhas && linhas.length) {
            var saida = [];
            var i;
            for (i = 0; i < linhas.length; i++) {
                var linha = linhas[i];
                if (!linha) continue;
                var palavras = (linha.words || []).filter(function (p) { return p && p.bbox; });
                var bbox = linha.bbox;
                if (!bbox && palavras.length) {
                    bbox = {
                        x0: Math.min.apply(null, palavras.map(function (p) { return p.bbox.x0; })),
                        y0: Math.min.apply(null, palavras.map(function (p) { return p.bbox.y0; })),
                        x1: Math.max.apply(null, palavras.map(function (p) { return p.bbox.x1; })),
                        y1: Math.max.apply(null, palavras.map(function (p) { return p.bbox.y1; }))
                    };
                }
                if (!bbox) continue;
                saida.push({
                    text: linha.text || '',
                    bbox: bbox,
                    words: palavras,
                    y: (bbox.y0 + bbox.y1) / 2
                });
            }
            if (saida.length) return saida;
        }
        return agruparPalavras(palavrasDe(ocr));
    }

    function extrairData(linhas, textoCheio) {
        var ordenadas = linhas.slice().sort(function (a, b) { return a.bbox.y0 - b.bbox.y0; });
        var maxY = 0;
        var i;
        for (i = 0; i < ordenadas.length; i++) {
            if (ordenadas[i].bbox.y1 > maxY) maxY = ordenadas[i].bbox.y1;
        }
        var topo = maxY * 0.35;
        var textos = [];
        for (i = 0; i < ordenadas.length; i++) {
            if (ordenadas[i].bbox.y0 <= topo) textos.push(ordenadas[i].text);
        }
        if (!textos.length) {
            for (i = 0; i < Math.min(3, ordenadas.length); i++) textos.push(ordenadas[i].text);
        }
        var fontes = [textos.join(' ')];
        if (textoCheio) fontes.push(String(textoCheio));
        for (i = 0; i < fontes.length; i++) {
            var junto = fontes[i].replace(/\s*\/\s*/g, '/');
            var m = junto.match(/(\d{2})\/(\d{2})\/(\d{4})/);
            if (!m) continue;
            var iso = dataValida(parseInt(m[3], 10), parseInt(m[2], 10), parseInt(m[1], 10));
            if (iso) return iso;
        }
        return '';
    }

    function idCabecalho(texto) {
        var c = compactar(texto);
        if (!c) return null;
        if (c === '6X5KK' || c === '6X5K' || c === '6X5KG' || c === '6X5') return '6x5kg';
        if (c === '1X30KG' || c === '1X30K' || c === '1X30' || /^[TIL]X30(KG|K)?$/.test(c)) return '1x30kg';
        if (c === '3X10KG' || c === '3X10K' || c === '3X10') return '3x10kg';
        if (c === '20X500G' || c === '20X500') return '20x500g';
        if (c === '25X400G' || c === '25X400') return '25x400g';
        return null;
    }

    function acharCabecalhos(palavras) {
        var ordenadas = palavras.slice().sort(function (a, b) {
            return a.bbox.y0 - b.bbox.y0 || a.bbox.x0 - b.bbox.x0;
        });
        var found = {};
        var yHeader = null;
        var i;
        for (i = 0; i < ordenadas.length; i++) {
            var pedacos = [ordenadas[i]];
            var texto = ordenadas[i].text;
            var id = idCabecalho(texto);
            var j;
            if (!id) {
                for (j = i + 1; j < ordenadas.length && j < i + 3; j++) {
                    if (Math.abs(centroY(ordenadas[j]) - centroY(ordenadas[i])) > 12) break;
                    if (ordenadas[j].bbox.x0 - pedacos[pedacos.length - 1].bbox.x1 > 28) break;
                    pedacos.push(ordenadas[j]);
                    texto += ordenadas[j].text;
                    id = idCabecalho(texto);
                    if (id) break;
                }
            }
            if (!id || found[id] != null) continue;
            found[id] = (pedacos[0].bbox.x0 + pedacos[pedacos.length - 1].bbox.x1) / 2;
            var y = centroY(pedacos[0]);
            yHeader = yHeader == null ? y : Math.min(yHeader, y);
        }
        found._y = yHeader;
        return found;
    }

    function passoMedio(detectadas) {
        var conhecidas = ORDEM_COLUNAS.filter(function (id) { return detectadas[id] != null; });
        var passos = [];
        var i;
        for (i = 0; i < conhecidas.length - 1; i++) {
            var a = ORDEM_COLUNAS.indexOf(conhecidas[i]);
            var b = ORDEM_COLUNAS.indexOf(conhecidas[i + 1]);
            if (b === a) continue;
            passos.push((detectadas[conhecidas[i + 1]] - detectadas[conhecidas[i]]) / (b - a));
        }
        if (!passos.length) return 90;
        passos.sort(function (a, b) { return a - b; });
        return passos[Math.floor(passos.length / 2)];
    }

    function completarColunas(detectadas, xsPrecos) {
        var conhecidas = ORDEM_COLUNAS.filter(function (id) { return detectadas[id] != null; });
        var mapa = {};
        var i;
        if (conhecidas.length >= 2) {
            var passo = passoMedio(detectadas);
            for (i = 0; i < ORDEM_COLUNAS.length; i++) {
                var id = ORDEM_COLUNAS[i];
                if (detectadas[id] != null) {
                    mapa[id] = detectadas[id];
                    continue;
                }
                var prev = null;
                var next = null;
                var p;
                var n;
                for (p = i - 1; p >= 0; p--) {
                    if (detectadas[ORDEM_COLUNAS[p]] != null) { prev = p; break; }
                }
                for (n = i + 1; n < ORDEM_COLUNAS.length; n++) {
                    if (detectadas[ORDEM_COLUNAS[n]] != null) { next = n; break; }
                }
                if (prev != null && next != null) {
                    var x0 = detectadas[ORDEM_COLUNAS[prev]];
                    var x1 = detectadas[ORDEM_COLUNAS[next]];
                    mapa[id] = x0 + (x1 - x0) * ((i - prev) / (next - prev));
                } else if (prev != null) {
                    mapa[id] = detectadas[ORDEM_COLUNAS[prev]] + passo * (i - prev);
                } else if (next != null) {
                    mapa[id] = detectadas[ORDEM_COLUNAS[next]] - passo * (next - i);
                }
            }
            return mapa;
        }
        var xs = (xsPrecos || []).filter(function (x) { return isFinite(x); });
        if (xs.length >= 2) {
            var min = Math.min.apply(null, xs);
            var max = Math.max.apply(null, xs);
            if (max - min >= 40) {
                for (i = 0; i < ORDEM_COLUNAS.length; i++) {
                    mapa[ORDEM_COLUNAS[i]] = min + (max - min) * (i / (ORDEM_COLUNAS.length - 1));
                }
                return mapa;
            }
        }
        if (conhecidas.length === 1) {
            var ancora = conhecidas[0];
            var indice = ORDEM_COLUNAS.indexOf(ancora);
            for (i = 0; i < ORDEM_COLUNAS.length; i++) {
                mapa[ORDEM_COLUNAS[i]] = detectadas[ancora] + (i - indice) * 90;
            }
        }
        return mapa;
    }

    function acharYMaxbeef(palavras, linhas) {
        var y = null;
        function considerar(texto, y0) {
            var s = norm(texto);
            if (s.indexOf('MAXBEEF') >= 0 || (s.indexOf('SABOR') >= 0 && s.indexOf('AGRESTE') >= 0)) {
                if (y == null || y0 < y) y = y0;
            }
        }
        var i;
        for (i = 0; i < palavras.length; i++) considerar(palavras[i].text, palavras[i].bbox.y0);
        for (i = 0; i < linhas.length; i++) considerar(linhas[i].text, linhas[i].bbox.y0);
        return y;
    }

    function corteDaTabela(texto, secao) {
        var s = norm(texto);
        if (!s) return null;
        if (secao === 'maxbeef') {
            if (s.indexOf('ROJAO') >= 0) return 'ROJÃO 2X5KG';
            if (s.indexOf('PONTA') >= 0 || /\bP A\b/.test(s) || /\bPA\b/.test(s)) return 'PONTA DE AGULHA';
            if (s.indexOf('DIANTEIRO') >= 0) return 'DIANTEIRO';
            if (/\bPEITO\b/.test(s) && !/2\s*PELOS|2PELOS/.test(s)) return 'PEITO';
            if (s.indexOf('TRASEIRO') >= 0) return 'TRASEIRO';
            return null;
        }
        if (s.indexOf('COXAO') >= 0 || /\bPALETA\b/.test(s)) return 'COXÃO PALETA';
        if (s.indexOf('LARGATO') >= 0 || s.indexOf('LAGARTO') >= 0) return 'LAGARTO PLANO';
        if (s.indexOf('PEITO') >= 0) return 'PEITO/2PELOS';
        if (s.indexOf('PONTA') >= 0 || /\bP A\b/.test(s) || /\bPA\b/.test(s)) return 'PONTA DE AGULHA';
        if (s.indexOf('DIANTEIRO') >= 0) return 'DIANTEIRO';
        if (s.indexOf('TRASEIRO') >= 0) return 'TRASEIRO';
        if (s.indexOf('CUPIM') >= 0) return 'CUPIM';
        return null;
    }

    function limparToken(texto) {
        return String(texto || '')
            .replace(/R\$/gi, '')
            .replace(/\s/g, '')
            .replace(/[oO]/g, '0')
            .replace(/[lI|]/g, '1');
    }

    function parsePrecoTabela(texto) {
        var bruto = String(texto || '');
        if (/x/i.test(bruto) && /k|g/i.test(bruto)) return null;
        var s = limparToken(bruto);
        if (!s || /[A-Za-z]/.test(s)) return null;
        var m = s.match(/^(\d{1,3})[.,](\d{2})$/);
        if (!m) return null;
        var n = parseFloat(m[1] + '.' + m[2]);
        if (!(n > 0 && n <= 999.99)) return null;
        return arredondar2(n);
    }

    function colunaParaPreco(x, colunas, validas) {
        var melhorId = null;
        var melhor = Infinity;
        var idQualquer = null;
        var distQualquer = Infinity;
        var i;
        for (i = 0; i < ORDEM_COLUNAS.length; i++) {
            var id = ORDEM_COLUNAS[i];
            if (colunas[id] == null) continue;
            var d = Math.abs(colunas[id] - x);
            if (d < distQualquer) {
                distQualquer = d;
                idQualquer = id;
            }
            if (validas.indexOf(id) >= 0 && d < melhor) {
                melhor = d;
                melhorId = id;
            }
        }
        if (!melhorId) return null;
        if (idQualquer && validas.indexOf(idQualquer) < 0 && distQualquer + 8 < melhor) return null;
        return melhorId;
    }

    function gravarNumero(dados, secao, corte, emb, valor) {
        if (!dados[secao]) dados[secao] = {};
        if (!dados[secao][corte]) dados[secao][corte] = {};
        dados[secao][corte][emb] = valor;
    }

    function parsearTabelaFrinense(ocrData) {
        var ocr = ocrData || {};
        var palavras = palavrasDe(ocr);
        var linhas = linhasDe(ocr);
        var dataTabela = extrairData(linhas, ocr.text);
        var cab = acharCabecalhos(palavras);
        var ySecao = acharYMaxbeef(palavras, linhas);
        var precos = [];
        var i;
        for (i = 0; i < palavras.length; i++) {
            var valor = parsePrecoTabela(palavras[i].text);
            if (valor == null) continue;
            var y = centroY(palavras[i]);
            if (cab._y != null && Math.abs(y - cab._y) <= TOLERANCIA_Y) continue;
            precos.push({ valor: valor, x: centroX(palavras[i]), y: y });
        }
        var colunas = completarColunas(cab, precos.map(function (p) { return p.x; }));
        var cortes = [];
        for (i = 0; i < linhas.length; i++) {
            var linha = linhas[i];
            var secao = (ySecao == null || linha.y < ySecao) ? 'jerkedbeef' : 'maxbeef';
            var corte = corteDaTabela(linha.text, secao);
            if (!corte) continue;
            cortes.push({ secao: secao, corte: corte, y: linha.y, x: linha.bbox.x0 });
        }
        var dados = {};
        var porCorte = [];
        for (i = 0; i < cortes.length; i++) {
            porCorte.push({ corte: cortes[i], precos: [] });
        }
        for (i = 0; i < precos.length; i++) {
            var preco = precos[i];
            var melhor = null;
            var dy = Infinity;
            var c;
            for (c = 0; c < porCorte.length; c++) {
                var dist = Math.abs(preco.y - porCorte[c].corte.y);
                if (dist <= TOLERANCIA_Y && dist < dy) {
                    dy = dist;
                    melhor = porCorte[c];
                }
            }
            if (melhor) melhor.precos.push(preco);
        }
        for (i = 0; i < porCorte.length; i++) {
            var grupo = porCorte[i];
            var validas = (EMBALAGENS[grupo.corte.secao] || {})[grupo.corte.corte] || [];
            if (!validas.length || !grupo.precos.length) continue;
            var temColuna = false;
            var ci;
            for (ci = 0; ci < ORDEM_COLUNAS.length; ci++) {
                if (colunas[ORDEM_COLUNAS[ci]] != null) temColuna = true;
            }
            if (!temColuna) {
                var ordenados = grupo.precos.slice().sort(function (a, b) { return a.x - b.x; });
                var destinos = ORDEM_COLUNAS.filter(function (id) { return validas.indexOf(id) >= 0; });
                if (ordenados.length === 1 && validas.indexOf('1x30kg') >= 0) {
                    gravarNumero(dados, grupo.corte.secao, grupo.corte.corte, '1x30kg', ordenados[0].valor);
                    continue;
                }
                for (k = 0; k < ordenados.length && k < destinos.length; k++) {
                    gravarNumero(dados, grupo.corte.secao, grupo.corte.corte, destinos[k], ordenados[k].valor);
                }
                continue;
            }
            if (validas.length === 1 && grupo.precos.length === 1) {
                gravarNumero(dados, grupo.corte.secao, grupo.corte.corte, validas[0], grupo.precos[0].valor);
                continue;
            }
            var escolhidos = {};
            var k;
            for (k = 0; k < grupo.precos.length; k++) {
                var item = grupo.precos[k];
                var emb = colunaParaPreco(item.x, colunas, validas);
                if (!emb) continue;
                var atual = escolhidos[emb];
                var distX = Math.abs((colunas[emb] == null ? item.x : colunas[emb]) - item.x);
                if (!atual || distX < atual.dist) escolhidos[emb] = { valor: item.valor, dist: distX };
            }
            for (emb in escolhidos) {
                if (Object.prototype.hasOwnProperty.call(escolhidos, emb)) {
                    gravarNumero(dados, grupo.corte.secao, grupo.corte.corte, emb, escolhidos[emb].valor);
                }
            }
        }
        var corteEspelho;
        var blocoJerked = dados.jerkedbeef;
        if (blocoJerked) {
            for (corteEspelho in blocoJerked) {
                if (!Object.prototype.hasOwnProperty.call(blocoJerked, corteEspelho)) continue;
                var pacotesCorte = (EMBALAGENS.jerkedbeef || {})[corteEspelho] || [];
                if (pacotesCorte.indexOf('20x500g') < 0 || pacotesCorte.indexOf('1kg') < 0) continue;
                var preco500 = blocoJerked[corteEspelho]['20x500g'];
                if (preco500 == null || !(preco500 > 0)) continue;
                blocoJerked[corteEspelho]['1kg'] = preco500;
            }
        }
        var celulas = 0;
        var secaoId;
        for (secaoId in dados) {
            if (!Object.prototype.hasOwnProperty.call(dados, secaoId)) continue;
            var cortesDados = dados[secaoId];
            var nomeCorte;
            for (nomeCorte in cortesDados) {
                if (Object.prototype.hasOwnProperty.call(cortesDados, nomeCorte)) {
                    celulas += Object.keys(cortesDados[nomeCorte]).length;
                }
            }
        }
        return { data_tabela: dataTabela, dados: dados, celulas: celulas };
    }

    function corteCliente(texto) {
        var s = norm(texto);
        if (!s) return null;
        if (s.indexOf('ROJAO') >= 0) return { secao: 'maxbeef', corte: 'ROJÃO 2X5KG' };
        var maxbeef = s.indexOf('MAXBEEF') >= 0 || (s.indexOf('SABOR') >= 0 && s.indexOf('AGRESTE') >= 0);
        var corte = null;
        if (s.indexOf('LARGATO') >= 0 || s.indexOf('LAGARTO') >= 0 || /\bL P\b/.test(s) || /\bLP\b/.test(s)) {
            corte = 'LAGARTO PLANO';
        } else if (s.indexOf('COXAO') >= 0 || /\bPALETA\b/.test(s)) {
            corte = 'COXÃO PALETA';
        } else if (s.indexOf('PONTA') >= 0 || /\bP A\b/.test(s) || /\bPA\b/.test(s)) {
            corte = 'PONTA DE AGULHA';
        } else if (s.indexOf('DIANTEIRO') >= 0) {
            corte = 'DIANTEIRO';
        } else if (s.indexOf('CUPIM') >= 0) {
            corte = 'CUPIM';
        } else if (/2\s*PELOS|2PELOS|PEITO\s*\/\s*2/.test(s)) {
            corte = 'PEITO/2PELOS';
        } else if (/\bPEITO\b/.test(s)) {
            corte = maxbeef ? 'PEITO' : 'PEITO/2PELOS';
        } else if (s.indexOf('TRASEIRO') >= 0) {
            corte = 'TRASEIRO';
        }
        if (!corte) return null;
        var secao = 'jerkedbeef';
        if (EMBALAGENS.maxbeef[corte] && (maxbeef || !EMBALAGENS.jerkedbeef[corte])) secao = 'maxbeef';
        if (corte === 'PEITO/2PELOS') secao = 'jerkedbeef';
        return { secao: secao, corte: corte };
    }

    function ehCodigoInicial(token) {
        if (/[A-Za-z]/.test(token)) return false;
        var digitos = String(token || '').replace(/\D/g, '');
        if (digitos.length < 4) return false;
        if (digitos === '400' || digitos === '500') return false;
        return true;
    }

    function tirarCodigosIniciais(texto) {
        var partes = String(texto || '').trim().split(/\s+/);
        var i = 0;
        while (i < partes.length && ehCodigoInicial(partes[i])) i += 1;
        return partes.slice(i).join(' ');
    }

    function tirarNumerosFinais(texto) {
        var s = String(texto || '').replace(/\s+/g, ' ').trim();
        var milhar = /\d{1,3}(?:\.\d{3})+,\d{2,4}$/;
        var decimal = /\d{1,4}[.,]\d{2,4}$/;
        var anterior = null;
        while (s && s !== anterior) {
            anterior = s;
            if (milhar.test(s)) s = s.replace(milhar, '').trim();
            else if (decimal.test(s)) s = s.replace(decimal, '').trim();
        }
        return s;
    }

    function tirarMarcaFinal(texto) {
        return String(texto || '').replace(/\s+(?:FRINENSE|M\.?\s*DIVERSOS)\s*$/i, '').trim();
    }

    function descricaoDoItem(linha) {
        var texto = tirarCodigosIniciais(linha && linha.text);
        texto = tirarNumerosFinais(texto);
        texto = tirarMarcaFinal(texto);
        return texto.replace(/\s+/g, ' ').trim();
    }

    function corrigirGramatura(texto) {
        return String(texto || '')
            .replace(/(^|[^0-9])([45])[0Oo]{2}([qQ9])(?![0-9A-Za-z])/g, function (_, borda, dezena) {
                return borda + dezena + '00g';
            })
            .replace(/(^|[^0-9])([45])[0Oo]{2}(?![0-9])/g, function (_, borda, dezena) {
                return borda + dezena + '00';
            });
    }

    function temPacote400(texto) {
        if (/(^|[^0-9])[0O][,.]4\s*kg\b/i.test(texto)) return true;
        return /(?:^|[^0-9])400(?:\s*[gG])?(?![0-9])/i.test(texto);
    }

    function temPacote500(texto) {
        if (/(^|[^0-9])[0O][,.]5\s*kg\b/i.test(texto)) return true;
        return /(?:^|[^0-9])500(?:\s*[gG])?(?![0-9])/i.test(texto);
    }

    function embalagemCliente(texto, dest) {
        if (dest && dest.corte === 'ROJÃO 2X5KG') return '1x30kg';
        var gramatura = corrigirGramatura(texto);
        if (temPacote400(gramatura)) return '25x400g';
        if (temPacote500(gramatura)) return '20x500g';
        var s = norm(texto);
        if (/3\s*X\s*10|\b10\s*KG\b/.test(s)) return '3x10kg';
        if (/1\s*X\s*30|\b30\s*KG\b/.test(s)) return '1x30kg';
        if (/(?:^|\s)[1IL]\s*KG\b/.test(s)) return '1kg';
        if (/2\s*X\s*5|6\s*X\s*5|\b5\s*KG\b/.test(s)) return '6x5kg';
        if (/\bKG\b/.test(s)) return '6x5kg';
        return '1x30kg';
    }

    function clienteNoDom(secao, corte, emb) {
        if (typeof document === 'undefined' || !document.querySelectorAll) return false;
        var linhas = document.querySelectorAll('tr[data-secao][data-corte][data-emb]');
        var i;
        for (i = 0; i < linhas.length; i++) {
            var tr = linhas[i];
            if (
                tr.getAttribute('data-secao') === secao &&
                tr.getAttribute('data-corte') === corte &&
                tr.getAttribute('data-emb') === emb
            ) {
                return !!tr.querySelector('[data-lado="cliente"]');
            }
        }
        return false;
    }

    function tokenNumerico(texto) {
        var s = limparToken(texto);
        if (!s || /[A-Za-z]/.test(s)) return null;
        var mil = s.match(/^(\d{1,3}(?:\.\d{3})+),(\d{2,4})$/);
        if (mil) {
            return {
                raw: s,
                valor: arredondar2(parseFloat(mil[1].replace(/\./g, '') + '.' + mil[2])),
                casas: mil[2].length
            };
        }
        var virgula = s.match(/^(\d{1,4}),(\d{2,4})$/);
        if (virgula) {
            return {
                raw: s,
                valor: arredondar2(parseFloat(virgula[1] + '.' + virgula[2])),
                casas: virgula[2].length
            };
        }
        var ponto = s.match(/^(\d{1,4})\.(\d{4})$/);
        if (ponto) {
            return {
                raw: s,
                valor: arredondar2(parseFloat(ponto[1] + '.' + ponto[2])),
                casas: 4
            };
        }
        var ponto2 = s.match(/^(\d{1,3})\.(\d{2})$/);
        if (ponto2) {
            return {
                raw: s,
                valor: arredondar2(parseFloat(ponto2[1] + '.' + ponto2[2])),
                casas: 2
            };
        }
        return null;
    }

    function empurrarToken(tokens, texto, xCenter) {
        var n = tokenNumerico(texto);
        if (!n || !(n.valor > 0) || n.valor > 999999) return false;
        tokens.push({
            raw: n.raw,
            valor: n.valor,
            casas: n.casas,
            xCenter: xCenter == null ? null : xCenter
        });
        return true;
    }

    function tokensNumericos(linha) {
        var tokens = [];
        var palavras = (linha.words || []).filter(function (p) { return p && p.text && p.bbox; });
        var i;
        if (palavras.length) {
            palavras = palavras.slice().sort(function (a, b) { return a.bbox.x0 - b.bbox.x0; });
            for (i = 0; i < palavras.length; i++) {
                var atual = palavras[i];
                var proxima = palavras[i + 1];
                var junto = null;
                if (proxima && /[.,]$/.test(limparToken(atual.text)) && /^[0-9oOlI]{2,4}$/.test(limparToken(proxima.text))) {
                    junto = limparToken(atual.text) + limparToken(proxima.text);
                }
                if (junto && empurrarToken(tokens, junto, (centroX(atual) + centroX(proxima)) / 2)) {
                    i += 1;
                    continue;
                }
                empurrarToken(tokens, atual.text, centroX(atual));
            }
        }
        if (!tokens.length) {
            var re = /\d{1,3}(?:\.\d{3})+,\d{2,4}|\d{1,4}[.,]\s*\d{2,4}|[0-9oOlI]{1,4}[.,]\s*[0-9oOlI]{2,4}/g;
            var m;
            var texto = linha.text || '';
            while ((m = re.exec(texto))) empurrarToken(tokens, m[0], null);
        }
        if (tokens.length && tokens.every(function (t) { return t.xCenter != null; })) {
            tokens.sort(function (a, b) { return a.xCenter - b.xCenter; });
        }
        return tokens;
    }

    function palavrasDoPedido(linhas) {
        var saida = [];
        var i, j;
        for (i = 0; i < linhas.length; i++) {
            var palavras = (linhas[i].words || []).filter(function (p) { return p && p.text && p.bbox; });
            for (j = 0; j < palavras.length; j++) saida.push(palavras[j]);
        }
        return saida;
    }

    function caixaPalavra(palavra) {
        return {
            x0: palavra.bbox.x0,
            x1: palavra.bbox.x1,
            xCenter: centroX(palavra),
            y: centroY(palavra)
        };
    }

    function mapearFaixaBrutoUnit(linhas) {
        var palavras = palavrasDoPedido(linhas);
        if (!palavras.length) return null;
        var grupos = [];
        var i, j;
        palavras.sort(function (a, b) { return centroY(a) - centroY(b) || a.bbox.x0 - b.bbox.x0; });
        for (i = 0; i < palavras.length; i++) {
            var y = centroY(palavras[i]);
            var grupo = grupos.length ? grupos[grupos.length - 1] : null;
            if (!grupo || Math.abs(y - grupo.y) > TOLERANCIA_Y) {
                grupo = { y: y, palavras: [] };
                grupos.push(grupo);
            }
            grupo.palavras.push(palavras[i]);
        }
        for (i = 0; i < grupos.length; i++) {
            var faixa = faixaDoGrupo(grupos[i].palavras);
            if (faixa) return faixa;
        }
        return null;
    }

    function faixaDoGrupo(palavras) {
        var quant = null;
        var unit = null;
        var total = null;
        var i, j;
        for (i = 0; i < palavras.length; i++) {
            var nome = norm(palavras[i].text);
            if (!quant && (nome === 'QUANT' || nome === 'QTD' || nome.indexOf('QUANT') === 0)) {
                quant = caixaPalavra(palavras[i]);
            }
        }
        for (i = 0; i < palavras.length; i++) {
            var rotulo = norm(palavras[i].text);
            if (rotulo !== 'UNIT' && rotulo !== 'UNITARIO' && rotulo.indexOf('UNIT') !== 0) continue;
            var bruto = null;
            var distancia = Infinity;
            for (j = 0; j < palavras.length; j++) {
                if (norm(palavras[j].text) !== 'BRUTO') continue;
                if (palavras[j].bbox.x1 > palavras[i].bbox.x0 + 12) continue;
                var d = palavras[i].bbox.x0 - palavras[j].bbox.x1;
                if (d < distancia) {
                    distancia = d;
                    bruto = palavras[j];
                }
            }
            var x0 = bruto ? bruto.bbox.x0 : palavras[i].bbox.x0;
            var x1 = palavras[i].bbox.x1;
            unit = { x0: x0, x1: x1, xCenter: (x0 + x1) / 2 };
        }
        for (i = 0; i < palavras.length; i++) {
            var totalNome = norm(palavras[i].text);
            if (totalNome !== 'TOTAL' && totalNome.indexOf('TOTAL') !== 0) continue;
            if (unit && palavras[i].bbox.x0 < unit.xCenter) continue;
            total = caixaPalavra(palavras[i]);
        }
        if (!quant || !unit || !total) return null;
        if (!(quant.xCenter < unit.xCenter && unit.xCenter < total.xCenter)) return null;
        return {
            esquerdo: (quant.xCenter + unit.xCenter) / 2,
            direito: (unit.xCenter + total.xCenter) / 2
        };
    }

    function proximoDe(obtido, esperado) {
        var base = Math.max(Math.abs(esperado), 1);
        return Math.abs(obtido - esperado) <= base * 0.02;
    }

    function precoDeUnitario(token) {
        return !!(token && token.casas !== 3 && token.valor > 0 && token.valor <= 999.99);
    }

    function provaMatematica(tokens) {
        var melhor = null;
        var i, j, k;
        for (i = 0; i < tokens.length; i++) {
            for (j = 0; j < tokens.length; j++) {
                if (i === j || !precoDeUnitario(tokens[j])) continue;
                for (k = 0; k < tokens.length; k++) {
                    if (k === i || k === j) continue;
                    var a = tokens[i];
                    var b = tokens[j];
                    var c = tokens[k];
                    if (!proximoDe(a.valor * b.valor, c.valor)) continue;
                    var score = 0;
                    if (b.casas === 4) score += 4;
                    if (a.casas === 3) score += 2;
                    if (Math.min(a.valor, c.valor) < b.valor && b.valor < Math.max(a.valor, c.valor)) score += 2;
                    if (b.valor < c.valor) score += 1;
                    if (!melhor || score > melhor.score) melhor = { token: b, score: score };
                }
            }
        }
        return melhor ? melhor.token : null;
    }

    function tokenNaColuna(tokens, faixa) {
        if (!faixa) return null;
        var dentro = [];
        var i;
        for (i = 0; i < tokens.length; i++) {
            var t = tokens[i];
            if (t.xCenter == null) continue;
            if (t.xCenter < faixa.esquerdo || t.xCenter > faixa.direito) continue;
            if (!precoDeUnitario(t)) continue;
            dentro.push(t);
        }
        if (!dentro.length) return null;
        var quatro = dentro.filter(function (t) { return t.casas === 4; });
        return (quatro.length ? quatro : dentro)[ (quatro.length ? quatro : dentro).length - 1 ];
    }

    function multiploIncompativel(quant, candidato) {
        if (!(quant > 0) || !(candidato >= 100)) return false;
        var razao = candidato / quant;
        return razao >= 8 && razao <= 200;
    }

    function escolherBrutoUnit(tokens, faixa) {
        var porColuna = tokenNaColuna(tokens, faixa);
        var prova = provaMatematica(tokens);
        if (porColuna) {
            if (prova && !proximoDe(prova.valor, porColuna.valor)) {
                return { token: prova, metodo: 'matematica', recusouQuant: false };
            }
            return { token: porColuna, metodo: 'coluna_x', recusouQuant: false };
        }
        if (prova) return { token: prova, metodo: 'matematica', recusouQuant: false };
        var quatro = tokens.filter(function (t) { return t.casas === 4 && precoDeUnitario(t); });
        if (quatro.length === 1) return { token: quatro[0], metodo: '4_casas', recusouQuant: false };
        if (quatro.length > 1) return { token: quatro[quatro.length - 2], metodo: '4_casas', recusouQuant: false };
        if (tokens.length >= 3) {
            var penultimo = tokens[tokens.length - 2];
            if (precoDeUnitario(penultimo)) return { token: penultimo, metodo: 'fallback', recusouQuant: false };
        }
        if (tokens.length === 2) {
            var primeiro = tokens[0];
            var segundo = tokens[1];
            var primeiroEhQuant = primeiro.casas === 3 || (faixa && primeiro.xCenter != null && primeiro.xCenter < faixa.esquerdo);
            if (primeiroEhQuant) {
                var aceita = precoDeUnitario(segundo) && (
                    segundo.casas === 4 || !multiploIncompativel(primeiro.valor, segundo.valor)
                );
                if (aceita) return { token: segundo, metodo: 'fallback', recusouQuant: false };
                return { token: null, metodo: null, recusouQuant: true };
            }
        }
        return { token: null, metodo: null, recusouQuant: false };
    }

    function resumoTokens(tokens) {
        return tokens.map(function (t) {
            return { raw: t.raw, casasDecimais: t.casas, xCenter: t.xCenter };
        });
    }

    function registrarLinhaCliente(info) {
        if (typeof console === 'undefined' || !console.debug) return;
        console.debug('pedido cliente', info);
        if (info.recusouQuant && typeof console.warn === 'function') {
            console.warn('pedido cliente: Bruto Unit não definido para não gravar a coluna Quant', info);
        }
    }

    function extrairNomeCliente(texto) {
        var m = String(texto || '').match(/empresa\s*:\s*([^\n\r]+)/i);
        if (!m) return '';
        var s = m[1].replace(/^\s*\d+\s*/, '');
        s = s.split(/\d{1,3}[.,]\d{2,}/)[0];
        s = s.replace(/[\s|:;-]+$/g, '').replace(/\s+/g, ' ').trim();
        return s.slice(0, 150);
    }

    function gravarCliente(dados, secao, corte, emb, valor, modo) {
        if (!dados[secao]) dados[secao] = {};
        if (!dados[secao][corte]) dados[secao][corte] = {};
        dados[secao][corte][emb] = { valor: valor, modo: modo };
    }

    function parsearPedidoCliente(ocrData) {
        var ocr = ocrData || {};
        var linhas = linhasDe(ocr);
        var textoTodo = [];
        if (ocr.text) textoTodo.push(ocr.text);
        var i;
        for (i = 0; i < linhas.length; i++) textoTodo.push(linhas[i].text);
        var nome = extrairNomeCliente(textoTodo.join('\n'));
        var faixa = mapearFaixaBrutoUnit(linhas);
        var dados = {};
        var celulas = 0;
        for (i = 0; i < linhas.length; i++) {
            var linha = linhas[i];
            var descricao = descricaoDoItem(linha);
            if (!descricao) continue;
            var dest = corteCliente(descricao);
            var emb = dest ? embalagemCliente(descricao, dest) : null;
            var tokens = tokensNumericos(linha);
            var leitura = escolherBrutoUnit(tokens, faixa);
            var valor = leitura.token ? leitura.token.valor : null;
            if (dest && emb) {
                var validas = (EMBALAGENS[dest.secao] || {})[dest.corte] || [];
                if (validas.indexOf(emb) < 0) {
                    if (emb === '1kg' && validas.indexOf('1x30kg') >= 0) emb = '1x30kg';
                    else emb = null;
                }
            }
            registrarLinhaCliente({
                descricao: descricao,
                corte: dest ? dest.corte : null,
                embalagem: emb || null,
                tokensCandidatos: resumoTokens(tokens),
                faixaBrutoUnit: faixa,
                metodoEscolhido: leitura.metodo,
                brutoUnitFinal: valor,
                recusouQuant: !!leitura.recusouQuant,
                inputEncontrado: !!(dest && emb && clienteNoDom(dest.secao, dest.corte, emb))
            });
            if (!dest || !emb) continue;
            if (valor == null || valor <= 0 || valor > 999.99) continue;
            var modo = (emb === '20x500g' || emb === '25x400g') ? 'pacote' : 'kg';
            var jaExistia = dados[dest.secao]
                && dados[dest.secao][dest.corte]
                && dados[dest.secao][dest.corte][emb];
            gravarCliente(dados, dest.secao, dest.corte, emb, valor, modo);
            if (!jaExistia) celulas += 1;
        }
        return { cliente_nome: nome, dados: dados, celulas: celulas };
    }

    function preprocessarImagem(arquivo) {
        return new Promise(function (resolve, reject) {
            if (!arquivo || !/^image\//.test(arquivo.type || '')) {
                reject(new Error('arquivo'));
                return;
            }
            var url = URL.createObjectURL(arquivo);
            var img = new Image();
            img.onload = function () {
                try {
                    var largura = img.naturalWidth * 2;
                    var altura = img.naturalHeight * 2;
                    if (!largura || !altura) throw new Error('vazia');
                    if (largura > LARGURA_MAX) {
                        altura = altura * (LARGURA_MAX / largura);
                        largura = LARGURA_MAX;
                    }
                    var canvas = document.createElement('canvas');
                    canvas.width = Math.max(1, Math.round(largura));
                    canvas.height = Math.max(1, Math.round(altura));
                    var ctx = canvas.getContext('2d', { willReadFrequently: true });
                    ctx.imageSmoothingEnabled = true;
                    ctx.imageSmoothingQuality = 'high';
                    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
                    var quadro = ctx.getImageData(0, 0, canvas.width, canvas.height);
                    var px = quadro.data;
                    var i;
                    for (i = 0; i < px.length; i += 4) {
                        var r = px[i];
                        var g = px[i + 1];
                        var b = px[i + 2];
                        var cinza = 0.299 * r + 0.587 * g + 0.114 * b;
                        if (r > 120 && r > g + 30 && r > b + 30) cinza *= 0.7;
                        cinza = (cinza - 128) * 1.4 + 128;
                        if (cinza < 0) cinza = 0;
                        if (cinza > 255) cinza = 255;
                        px[i] = px[i + 1] = px[i + 2] = cinza;
                    }
                    ctx.putImageData(quadro, 0, 0);
                    resolve(canvas.toDataURL('image/png'));
                } catch (e) {
                    reject(e);
                } finally {
                    URL.revokeObjectURL(url);
                }
            };
            img.onerror = function () {
                URL.revokeObjectURL(url);
                reject(new Error('imagem'));
            };
            img.src = url;
        });
    }

    function textoProgresso(mensagem) {
        if (!mensagem) return null;
        var pct = Math.max(0, Math.min(100, Math.round((mensagem.progress || 0) * 100)));
        if (mensagem.status === 'recognizing text') return 'Lendo imagem... ' + pct + '%';
        return 'Preparando leitura... ' + pct + '%';
    }

    function ler(arquivo, tipo, aoProgresso) {
        if (aoProgresso) aoProgresso('Preparando imagem...');
        return preprocessarImagem(arquivo).then(function (dataUrl) {
            if (!root || !root.Tesseract || !root.Tesseract.recognize) {
                return Promise.reject(new Error('sem-tesseract'));
            }
            return root.Tesseract.recognize(dataUrl, 'por', {
                logger: function (mensagem) {
                    if (!aoProgresso) return;
                    var texto = textoProgresso(mensagem);
                    if (texto) aoProgresso(texto);
                }
            }).then(function (res) {
                var data = (res && res.data) || {};
                var lido = tipo === 'cliente' ? parsearPedidoCliente(data) : parsearTabelaFrinense(data);
                lido.tipo = tipo === 'cliente' ? 'cliente' : 'frinense';
                return lido;
            });
        });
    }

    return {
        preprocessarImagem: preprocessarImagem,
        parsearTabelaFrinense: parsearTabelaFrinense,
        parsearPedidoCliente: parsearPedidoCliente,
        ler: ler,
        textoProgresso: textoProgresso
    };
}));
