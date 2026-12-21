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

    function normalizarCorteCliente(textoLinha) {
        return String(textoLinha || '')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toUpperCase()
            .replace(/\s+/g, ' ')
            .trim();
    }

    function cortePorAliasCliente(texto) {
        var s = normalizarCorteCliente(texto);
        if (!s) return null;
        if (/\bDT\.?\b/.test(s) || /\bDIANT\.?\b/.test(s)) return 'DIANTEIRO';
        if (/\bP\.?A\.?\b/.test(s) || /\bPONT\b/.test(s)) return 'PONTA DE AGULHA';
        if (
            /\(LP\)/.test(s) ||
            /\bLP\b/.test(s) ||
            /\bL\.P\.?\b/.test(s) ||
            /LARG\.?\s*PLANT\.?/.test(s) ||
            /LAG\.?\s*PLANO/.test(s) ||
            /LARG\.?\s*PLANO/.test(s)
        ) {
            return 'LAGARTO PLANO';
        }
        return null;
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
        if (!corte) corte = cortePorAliasCliente(texto);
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
        if (s.indexOf(',') < 0) {
            var ponto = s.match(/^(\d{1,4})\.(\d{2,4})$/);
            if (ponto) {
                return {
                    raw: s,
                    valor: arredondar2(parseFloat(ponto[1] + '.' + ponto[2])),
                    casas: ponto[2].length
                };
            }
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

    function podeJuntar(esquerda, direita) {
        var a = limparToken(esquerda);
        var b = limparToken(direita);
        if (!a || !b) return false;
        if (/[.,]$/.test(a) && /^[0-9]{2,4}$/.test(b)) return true;
        if (/^[0-9]{1,4}$/.test(a) && /^[.,][0-9]{2,4}$/.test(b)) return true;
        if (/^[0-9]{1,4},[0-9]{2}$/.test(a) && /^0{1,2}$/.test(b)) return true;
        return false;
    }

    function tokensDoTexto(texto) {
        var tokens = [];
        var re = /\d{1,3}(?:\.\d{3})+,\d{2,4}|\d{1,4}[.,]\s*\d{2,4}|[0-9oOlI]{1,4}[.,]\s*[0-9oOlI]{2,4}/g;
        var m;
        var fonte = String(texto || '');
        while ((m = re.exec(fonte))) empurrarToken(tokens, m[0], null);
        return tokens;
    }

    function tokensDasPalavras(linha) {
        var tokens = [];
        var palavras = (linha.words || []).filter(function (p) { return p && p.text && p.bbox; });
        var i;
        if (!palavras.length) return tokens;
        palavras = palavras.slice().sort(function (a, b) { return a.bbox.x0 - b.bbox.x0; });
        for (i = 0; i < palavras.length; i++) {
            var atual = palavras[i];
            var proxima = palavras[i + 1];
            if (proxima && podeJuntar(atual.text, proxima.text)) {
                var junto = limparToken(atual.text) + limparToken(proxima.text);
                if (empurrarToken(tokens, junto, (centroX(atual) + centroX(proxima)) / 2)) {
                    i += 1;
                    continue;
                }
            }
            empurrarToken(tokens, atual.text, centroX(atual));
        }
        return tokens;
    }

    function tokensNumericos(linha) {
        var dasPalavras = tokensDasPalavras(linha);
        var doTexto = tokensDoTexto(linha.text);
        var tokens = dasPalavras.length ? dasPalavras.slice() : doTexto;
        if (dasPalavras.length && doTexto.length) {
            var i;
            for (i = 0; i < doTexto.length; i++) {
                var jaTem = tokens.some(function (t) {
                    return Math.abs(t.valor - doTexto[i].valor) < 0.001 && t.casas === doTexto[i].casas;
                });
                if (!jaTem) tokens.push(doTexto[i]);
            }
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

    function mediana(valores) {
        var lista = valores.slice().sort(function (a, b) { return a - b; });
        var meio = Math.floor(lista.length / 2);
        if (!lista.length) return null;
        if (lista.length % 2) return lista[meio];
        return (lista[meio - 1] + lista[meio]) / 2;
    }

    function faixaEntre(esquerda, centro, direita) {
        return {
            centro: centro,
            min: (esquerda + centro) / 2,
            max: (centro + direita) / 2
        };
    }

    function colunasDoCabecalho(linhas) {
        var palavras = palavrasDoPedido(linhas);
        if (!palavras.length) return { colunas: null, cabecalhos: 0 };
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
        var melhor = 0;
        for (i = 0; i < grupos.length; i++) {
            var lido = cabecalhosDoGrupo(grupos[i].palavras);
            if (lido.cabecalhos > melhor) melhor = lido.cabecalhos;
            if (lido.colunas) return lido;
        }
        return { colunas: null, cabecalhos: melhor };
    }

    function cabecalhosDoGrupo(palavras) {
        var quant = null;
        var unit = null;
        var total = null;
        var i, j;
        for (i = 0; i < palavras.length; i++) {
            var nome = norm(palavras[i].text);
            if (!quant && (nome === 'QUANT' || nome === 'QTD' || nome.indexOf('QUANT') === 0)) quant = centroX(palavras[i]);
        }
        for (i = 0; i < palavras.length; i++) {
            var rotulo = norm(palavras[i].text);
            if (rotulo !== 'UNIT' && rotulo !== 'UNITARIO' && rotulo.indexOf('UNIT') !== 0) continue;
            var brutoX = null;
            var distancia = Infinity;
            for (j = 0; j < palavras.length; j++) {
                if (norm(palavras[j].text) !== 'BRUTO') continue;
                if (palavras[j].bbox.x1 > palavras[i].bbox.x0 + 12) continue;
                var d = palavras[i].bbox.x0 - palavras[j].bbox.x1;
                if (d < distancia) {
                    distancia = d;
                    brutoX = centroX(palavras[j]);
                }
            }
            unit = brutoX == null ? centroX(palavras[i]) : (brutoX + centroX(palavras[i])) / 2;
        }
        for (i = 0; i < palavras.length; i++) {
            var totalNome = norm(palavras[i].text);
            if (totalNome !== 'TOTAL' && totalNome.indexOf('TOTAL') !== 0) continue;
            if (unit != null && palavras[i].bbox.x0 < unit) continue;
            total = centroX(palavras[i]);
        }
        var cabecalhos = (quant != null ? 1 : 0) + (unit != null ? 1 : 0) + (total != null ? 1 : 0);
        if (cabecalhos < 3 || !(quant < unit && unit < total)) return { colunas: null, cabecalhos: cabecalhos };
        var largura = ((unit - quant) + (total - unit)) / 2;
        if (largura < 24 || largura > 520) return { colunas: null, cabecalhos: cabecalhos };
        return {
            cabecalhos: cabecalhos,
            colunas: {
                origem: 'cabecalho',
                quant: { centro: quant, min: quant - largura / 2, max: (quant + unit) / 2 },
                unit: faixaEntre(quant, unit, total),
                total: { centro: total, min: (unit + total) / 2, max: total + largura / 2 }
            }
        };
    }

    function colunasDosDados(tokensPorLinha) {
        var xs = [];
        var i, j;
        for (i = 0; i < tokensPorLinha.length; i++) {
            var daLinha = tokensPorLinha[i].filter(function (t) { return t.xCenter != null; });
            if (daLinha.length < 3) continue;
            daLinha.sort(function (a, b) { return a.xCenter - b.xCenter; });
            xs.push(daLinha[daLinha.length - 3].xCenter);
            xs.push(daLinha[daLinha.length - 2].xCenter);
            xs.push(daLinha[daLinha.length - 1].xCenter);
        }
        if (xs.length < 6) return null;
        var ordenados = xs.slice().sort(function (a, b) { return a - b; });
        var cortes = [];
        for (i = 1; i < ordenados.length; i++) {
            cortes.push({ indice: i, gap: ordenados[i] - ordenados[i - 1] });
        }
        cortes.sort(function (a, b) { return b.gap - a.gap; });
        if (cortes.length < 2 || cortes[1].gap < 18) return null;
        var limites = [cortes[0].indice, cortes[1].indice].sort(function (a, b) { return a - b; });
        var grupos = [
            ordenados.slice(0, limites[0]),
            ordenados.slice(limites[0], limites[1]),
            ordenados.slice(limites[1])
        ];
        if (!grupos[0].length || !grupos[1].length || !grupos[2].length) return null;
        var q = mediana(grupos[0]);
        var u = mediana(grupos[1]);
        var t = mediana(grupos[2]);
        if (!(q < u && u < t)) return null;
        return {
            origem: 'dados',
            quant: { centro: q, min: q - (u - q) / 2, max: (q + u) / 2 },
            unit: faixaEntre(q, u, t),
            total: { centro: t, min: (u + t) / 2, max: t + (t - u) / 2 }
        };
    }

    function escolherColunas(linhas, tokensPorLinha) {
        var cabecalho = colunasDoCabecalho(linhas);
        var dados = colunasDosDados(tokensPorLinha);
        if (dados && (!cabecalho.colunas || cabecalho.cabecalhos < 2)) return dados;
        if (dados && cabecalho.colunas) {
            var meioCabecalho = cabecalho.colunas.unit.centro;
            if (Math.abs(meioCabecalho - dados.unit.centro) > 40) return dados;
        }
        return cabecalho.colunas || dados;
    }

    function proximoDe(obtido, esperado) {
        var base = Math.max(Math.abs(esperado), 1);
        return Math.abs(obtido - esperado) <= base * 0.03;
    }

    function precoPlausivel(valor) {
        return valor >= 10 && valor <= 150;
    }

    function naFaixa(token, faixa) {
        return !!(token && faixa && token.xCenter != null && token.xCenter >= faixa.min && token.xCenter <= faixa.max);
    }

    function provaMatematica(tokens, colunas) {
        var melhor = null;
        var i, j, k;
        if (tokens.length < 3) return null;
        for (i = 0; i < tokens.length; i++) {
            for (j = 0; j < tokens.length; j++) {
                if (i === j) continue;
                for (k = 0; k < tokens.length; k++) {
                    if (k === i || k === j) continue;
                    var a = tokens[i];
                    var b = tokens[j];
                    var c = tokens[k];
                    if (!(b.valor > 0) || b.valor > 999.99) continue;
                    if (!proximoDe(a.valor * b.valor, c.valor)) continue;
                    if (colunas && naFaixa(b, colunas.quant)) continue;
                    var score = 0;
                    if (precoPlausivel(b.valor)) score += 3;
                    if (b.casas === 4) score += 2;
                    if (a.casas === 3) score += 1;
                    if (b.valor < c.valor) score += 1;
                    if (colunas && naFaixa(b, colunas.unit)) score += 4;
                    if (colunas && naFaixa(a, colunas.quant)) score += 2;
                    if (colunas && naFaixa(c, colunas.total)) score += 2;
                    if (!melhor || score > melhor.score) melhor = { token: b, score: score };
                }
            }
        }
        if (!melhor || !precoPlausivel(melhor.token.valor)) return null;
        return melhor.token;
    }

    function tokenNaColunaMeio(tokens, colunas) {
        if (!colunas || !colunas.unit) return null;
        var dentro = tokens.filter(function (t) {
            return naFaixa(t, colunas.unit) && t.valor > 0 && t.valor <= 150;
        });
        if (!dentro.length) return null;
        dentro.sort(function (a, b) {
            return Math.abs(a.xCenter - colunas.unit.centro) - Math.abs(b.xCenter - colunas.unit.centro);
        });
        return dentro[0];
    }

    function tokenQuatroCasas(tokens, colunas) {
        var quatro = tokens.filter(function (t) {
            if (t.casas !== 4 || !(t.valor > 0) || t.valor > 150) return false;
            if (colunas && (naFaixa(t, colunas.quant) || naFaixa(t, colunas.total))) return false;
            return true;
        });
        if (quatro.length === 1) return quatro[0];
        if (quatro.length > 1) return quatro[quatro.length - 1];
        return null;
    }

    function candidatoDaColuna(tokens, faixa, lado) {
        var i;
        if (faixa) {
            for (i = 0; i < tokens.length; i++) {
                if (naFaixa(tokens[i], faixa) && tokens[i].valor > 0) return tokens[i];
            }
        }
        if (!tokens.length) return null;
        return lado === 'esquerda' ? tokens[0] : tokens[tokens.length - 1];
    }

    function divisaoTotalQuant(tokens, colunas) {
        if (tokens.length < 2) return null;
        var quant = candidatoDaColuna(tokens, colunas && colunas.quant, 'esquerda');
        var total = candidatoDaColuna(tokens, colunas && colunas.total, 'direita');
        if (!quant || !total || quant === total || !(quant.valor > 0) || !(total.valor > 0)) return null;
        if (colunas && naFaixa(total, colunas.unit)) return null;
        var preco = arredondar2(total.valor / quant.valor);
        if (!precoPlausivel(preco)) return null;
        return { raw: total.raw + '/' + quant.raw, valor: preco, casas: 2, xCenter: null };
    }

    function escolherBrutoUnit(tokens, colunas) {
        if (!tokens.length) return { token: null, metodo: null, motivo: 'sem tokens numericos na linha' };
        var prova = provaMatematica(tokens, colunas);
        if (prova) return { token: prova, metodo: 'matematica', motivo: null };
        var meio = tokenNaColunaMeio(tokens, colunas);
        if (meio) return { token: meio, metodo: 'coluna_x', motivo: null };
        var quatro = tokenQuatroCasas(tokens, colunas);
        if (quatro) return { token: quatro, metodo: '4_casas', motivo: null };
        var divisao = divisaoTotalQuant(tokens, colunas);
        if (divisao) return { token: divisao, metodo: 'divisao', motivo: null };
        if (tokens.length === 2) {
            var esquerda = tokens[0];
            var direita = tokens[1];
            var esquerdaEhQuant = esquerda.casas === 3 || (colunas && naFaixa(esquerda, colunas.quant));
            if (esquerdaEhQuant && precoPlausivel(direita.valor) && !precoPlausivel(arredondar2(direita.valor / esquerda.valor))) {
                return { token: direita, metodo: 'fallback', motivo: null };
            }
        }
        return {
            token: null,
            metodo: null,
            motivo: 'sem Bruto Unit seguro: prova, coluna do meio, 4 casas e Total/Quant nao fecharam'
        };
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

    function yDaLinha(linha) {
        if (!linha) return 0;
        if (linha.y != null) return linha.y;
        if (linha.bbox && linha.bbox.y0 != null) return linha.bbox.y0;
        return 0;
    }

    function capturarOrdemCliente(preparadas) {
        var visuais = (preparadas || []).slice().sort(function (a, b) {
            return yDaLinha(a.linha) - yDaLinha(b.linha);
        });
        var ordemCliente = [];
        var ordemCortes = [];
        var vistosItem = {};
        var vistosCorte = {};
        var i;
        for (i = 0; i < visuais.length; i++) {
            var item = visuais[i];
            if (!item.dest) continue;
            var chaveCorte = item.dest.secao + '|' + item.dest.corte;
            if (!vistosCorte[chaveCorte]) {
                vistosCorte[chaveCorte] = true;
                ordemCortes.push({
                    secao: item.dest.secao,
                    corte: item.dest.corte,
                    ordem: ordemCortes.length
                });
            }
            if (!item.emb) continue;
            var chaveItem = chaveCorte + '|' + item.emb;
            if (vistosItem[chaveItem]) continue;
            vistosItem[chaveItem] = true;
            ordemCliente.push({
                secao: item.dest.secao,
                corte: item.dest.corte,
                embalagem: item.emb,
                ordem: ordemCliente.length
            });
        }
        return { ordemCliente: ordemCliente, ordemCortes: ordemCortes };
    }

    function ehLinhaMetadadoPedido(texto) {
        var s = String(texto || '');
        if (!s) return false;
        if (/dt\.?\s*(pedido|entrega|faturamento|emiss[aã]o|vencimento)/i.test(s)) return true;
        if (/forma\s+pgto/i.test(s)) return true;
        if (/esp[eé]cie\s*:/i.test(s)) return true;
        return false;
    }

    function temAbreviacaoDianteiro(texto) {
        return /(?:^|[^A-Za-z])(?:dint|dt)\.?(?![A-Za-z])/i.test(String(texto || ''));
    }

    function dianteiroComEmbalagemAFrente(texto) {
        return /\b(?:dianteiro|dint\.?|dt\.?)\s*[:\-]?\s*(?:\d+\s*[xX×]\s*\d+(?:\s*(?:g|kg))?|400\s*g|500\s*g|1\s*kg)\b/i.test(String(texto || ''));
    }

    function abreviacaoDianteiroSemEmbalagem(textoLinha, descricao) {
        var temAbrev = temAbreviacaoDianteiro(textoLinha) || temAbreviacaoDianteiro(descricao);
        if (!temAbrev) return false;
        return !dianteiroComEmbalagemAFrente(textoLinha) && !dianteiroComEmbalagemAFrente(descricao);
    }

    function destDianteiroDaLinha(texto) {
        var s = norm(texto);
        var maxbeef = s.indexOf('MAXBEEF') >= 0 || (s.indexOf('SABOR') >= 0 && s.indexOf('AGRESTE') >= 0);
        return { secao: maxbeef ? 'maxbeef' : 'jerkedbeef', corte: 'DIANTEIRO' };
    }

    function parsearPedidoCliente(ocrData) {
        var ocr = ocrData || {};
        var linhas = linhasDe(ocr);
        var textoTodo = [];
        if (ocr.text) textoTodo.push(ocr.text);
        var i;
        for (i = 0; i < linhas.length; i++) textoTodo.push(linhas[i].text);
        var nome = extrairNomeCliente(textoTodo.join('\n'));
        var preparadas = [];
        for (i = 0; i < linhas.length; i++) {
            var linhaPrep = linhas[i];
            var textoLinhaPrep = (linhaPrep && linhaPrep.text) || '';
            var descricaoPrep = descricaoDoItem(linhaPrep);
            if (ehLinhaMetadadoPedido(textoLinhaPrep) || ehLinhaMetadadoPedido(descricaoPrep)) continue;
            if (abreviacaoDianteiroSemEmbalagem(textoLinhaPrep, descricaoPrep)) continue;
            if (!descricaoPrep) continue;
            var destPrep = corteCliente(descricaoPrep);
            if (!destPrep && (dianteiroComEmbalagemAFrente(descricaoPrep) || dianteiroComEmbalagemAFrente(textoLinhaPrep))) {
                destPrep = destDianteiroDaLinha(descricaoPrep || textoLinhaPrep);
            }
            var embPrep = destPrep ? embalagemCliente(descricaoPrep, destPrep) : null;
            if (destPrep && embPrep) {
                var validasPrep = (EMBALAGENS[destPrep.secao] || {})[destPrep.corte] || [];
                if (validasPrep.indexOf(embPrep) < 0) {
                    if (embPrep === '1kg' && validasPrep.indexOf('1x30kg') >= 0) embPrep = '1x30kg';
                    else embPrep = null;
                }
            }
            preparadas.push({
                linha: linhaPrep,
                descricao: descricaoPrep,
                dest: destPrep,
                emb: embPrep,
                tokens: tokensNumericos(linhaPrep)
            });
        }
        var colunas = escolherColunas(linhas, preparadas.filter(function (item) {
            return item.dest && item.emb;
        }).map(function (item) { return item.tokens; }));
        var dados = {};
        var celulas = 0;
        var semPreco = [];
        var diagnostico = [];
        for (i = 0; i < preparadas.length; i++) {
            var item = preparadas[i];
            var leitura = escolherBrutoUnit(item.tokens, colunas);
            var valor = leitura.token ? leitura.token.valor : null;
            var ignorado = null;
            if ((!item.dest || !item.emb) && (pareceLinhaPedido(item.linha.text, item.tokens) || pareceLinhaPedido(item.descricao, item.tokens))) {
                ignorado = itemIgnorado(item, !item.dest ? 'corte nao reconhecido' : 'embalagem nao reconhecida');
            } else if (item.dest && item.emb && (valor == null || valor <= 0 || valor > 999.99)) {
                ignorado = itemIgnorado(item, leitura.motivo || 'preco unitario ambiguo');
            }
            var registro = {
                textoLinha: item.linha.text || item.descricao,
                corte: item.dest ? item.dest.corte : null,
                embalagem: item.emb || null,
                tokensRaw: item.tokens.map(function (t) { return t.raw; }),
                colunasX: colunas,
                metodoEscolhido: leitura.metodo,
                brutoUnitFinal: valor,
                motivoDescarte: valor == null ? leitura.motivo : null,
                ignorado: ignorado,
                inputEncontrado: !!(item.dest && item.emb && clienteNoDom(item.dest.secao, item.dest.corte, item.emb))
            };
            diagnostico.push(registro);
            if (typeof console !== 'undefined' && console.debug) console.debug('pedido cliente', registro);
            if (!item.dest || !item.emb) continue;
            if (valor == null || valor <= 0 || valor > 999.99) {
                semPreco.push(item.descricao);
                continue;
            }
            var modo = (item.emb === '20x500g' || item.emb === '25x400g') ? 'pacote' : 'kg';
            var jaExistia = dados[item.dest.secao]
                && dados[item.dest.secao][item.dest.corte]
                && dados[item.dest.secao][item.dest.corte][item.emb];
            gravarCliente(dados, item.dest.secao, item.dest.corte, item.emb, valor, modo);
            if (!jaExistia) celulas += 1;
        }
        if (root) root.__DEBUG_OCR_CLIENTE = diagnostico;
        if (typeof console !== 'undefined' && console.table) console.table(diagnostico);
        var pedidosIgnorados = [];
        for (i = 0; i < diagnostico.length; i++) {
            if (diagnostico[i].ignorado) pedidosIgnorados.push(diagnostico[i].ignorado);
        }
        var ordem = capturarOrdemCliente(preparadas);
        return {
            cliente_nome: nome,
            dados: dados,
            celulas: celulas,
            sem_preco: semPreco,
            pedidos_ignorados: pedidosIgnorados,
            diagnostico: diagnostico,
            ordemCliente: ordem.ordemCliente,
            ordemCortes: ordem.ordemCortes
        };
    }

    function textoDoOcr(ocrData) {
        var ocr = ocrData || {};
        var partes = [];
        if (ocr.text) partes.push(ocr.text);
        var linhas = linhasDe(ocr);
        var i;
        for (i = 0; i < linhas.length; i++) partes.push(linhas[i].text || '');
        return partes.join('\n');
    }

    function detectarTipoImagem(ocrData) {
        var bruto = textoDoOcr(ocrData);
        var s = norm(bruto);
        var c = compactar(bruto);
        var frinense = 0;
        var cliente = 0;
        if (c.indexOf('1X30') >= 0) frinense += 3;
        if (c.indexOf('3X10') >= 0) frinense += 2;
        if (c.indexOf('6X5') >= 0) frinense += 2;
        if (c.indexOf('20X500') >= 0) frinense += 2;
        if (c.indexOf('25X400') >= 0) frinense += 2;
        if (s.indexOf('MAXBEEF') >= 0) frinense += 2;
        if (s.indexOf('SABOR') >= 0 && s.indexOf('AGRESTE') >= 0) frinense += 2;
        if (s.indexOf('FRINENSE') >= 0) frinense += 1;
        if (s.indexOf('EMPRESA') >= 0) cliente += 3;
        if (s.indexOf('BRUTO') >= 0 && s.indexOf('UNIT') >= 0) cliente += 3;
        else if (s.indexOf('BRUTO') >= 0) cliente += 1;
        if (s.indexOf('CHARQUE') >= 0) cliente += 2;
        if (s.indexOf('JERKED BEEF') >= 0 || /\bJERKED\b/.test(s)) cliente += 2;
        if (s.indexOf('QUANT') >= 0) cliente += 1;
        var tipo = null;
        var ambigua = true;
        if (frinense >= 3 && frinense >= cliente + 2) {
            tipo = 'frinense';
            ambigua = false;
        } else if (cliente >= 3 && cliente >= frinense + 2) {
            tipo = 'cliente';
            ambigua = false;
        }
        return {
            tipo: tipo,
            ambigua: ambigua,
            pontosFrinense: frinense,
            pontosCliente: cliente
        };
    }

    function pareceLinhaPedido(texto, tokens) {
        var s = norm(texto);
        if (!s) return false;
        if (s.indexOf('EMPRESA') === 0) return false;
        if (/\bQUANT\b/.test(s) && /\bBRUTO\b/.test(s)) return false;
        if (s.indexOf('CHARQUE') >= 0 || s.indexOf('JERKED') >= 0 || s.indexOf('MAXBEEF') >= 0) return true;
        return !!(corteCliente(texto) && tokens && tokens.length);
    }

    function itemIgnorado(item, motivo) {
        return {
            texto: (item.linha && item.linha.text) || item.descricao,
            descricao: item.descricao,
            secao: item.dest ? item.dest.secao : null,
            corte: item.dest ? item.dest.corte : null,
            embalagem: item.emb || null,
            motivo: motivo
        };
    }

    function preprocessarImagem(arquivo, tipo) {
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
                        if (tipo !== 'cliente' && r > 120 && r > g + 30 && r > b + 30) cinza *= 0.7;
                        cinza = (cinza - 128) * (tipo === 'cliente' ? 1.15 : 1.4) + 128;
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

    function reconhecerImagem(dataUrl, aoProgresso) {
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
            return (res && res.data) || {};
        });
    }

    function lerTipo(arquivo, tipo, aoProgresso) {
        return preprocessarImagem(arquivo, tipo).then(function (dataUrl) {
            return reconhecerImagem(dataUrl, aoProgresso).then(function (data) {
                var lido = tipo === 'cliente' ? parsearPedidoCliente(data) : parsearTabelaFrinense(data);
                lido.tipo = tipo === 'cliente' ? 'cliente' : 'frinense';
                return lido;
            });
        });
    }

    function ler(arquivo, tipo, aoProgresso) {
        if (aoProgresso) aoProgresso('Preparando imagem...');
        if (tipo === 'cliente' || tipo === 'frinense') return lerTipo(arquivo, tipo, aoProgresso);
        return preprocessarImagem(arquivo, 'cliente').then(function (dataUrl) {
            return reconhecerImagem(dataUrl, aoProgresso).then(function (data) {
                var deteccao = detectarTipoImagem(data);
                if (deteccao.ambigua || !deteccao.tipo) {
                    return {
                        tipo: null,
                        ambigua: true,
                        deteccao: deteccao,
                        ocr: data
                    };
                }
                if (deteccao.tipo === 'frinense') {
                    if (aoProgresso) aoProgresso('Lendo tabela Frinense...');
                    return lerTipo(arquivo, 'frinense', aoProgresso).then(function (lido) {
                        lido.deteccao = deteccao;
                        return lido;
                    });
                }
                var pedido = parsearPedidoCliente(data);
                pedido.tipo = 'cliente';
                pedido.deteccao = deteccao;
                return pedido;
            });
        });
    }

    return {
        preprocessarImagem: preprocessarImagem,
        parsearTabelaFrinense: parsearTabelaFrinense,
        parsearPedidoCliente: parsearPedidoCliente,
        detectarTipoImagem: detectarTipoImagem,
        ler: ler,
        textoProgresso: textoProgresso
    };
}));
