'use strict';

const assert = require('assert');
const leitor = require('../static/js/leitor_precos_frinense.js');

function palavra(texto, x, y, largura) {
    const w = largura || Math.max(36, String(texto).length * 7);
    return { text: texto, bbox: { x0: x, y0: y, x1: x + w, y1: y + 16 } };
}

function linha(texto, y) {
    return { text: texto, bbox: { x0: 10, y0: y, x1: 520, y1: y + 18 }, words: [] };
}

function tabela() {
    return {
        text: '18/12/2026',
        words: [
            palavra('18/12/2026', 20, 8, 90),
            palavra('1x30kg', 120, 40),
            palavra('6x5kk', 320, 40),
            palavra('25x400g', 520, 40),
            palavra('DIANTEIRO', 10, 120, 90),
            palavra('32,50', 120, 120),
            palavra('18,00', 520, 120),
            palavra('LARGATO PLANO', 10, 160, 110),
            palavra('29,90', 320, 160),
            palavra('COXAO PALETA', 10, 200, 110),
            palavra('27,00', 120, 200),
            palavra('22,00', 420, 200),
            palavra('MAXBEEF', 10, 250, 80),
            palavra('PEITO', 10, 300, 60),
            palavra('26,40', 120, 300),
            palavra('ROJAO', 10, 340, 70),
            palavra('33,40', 260, 340),
        ],
    };
}

const frinense = leitor.parsearTabelaFrinense(tabela());
assert.strictEqual(frinense.data_tabela, '2026-12-18');
assert.strictEqual(frinense.dados.jerkedbeef.DIANTEIRO['1x30kg'], 32.5);
assert.strictEqual(frinense.dados.jerkedbeef.DIANTEIRO['25x400g'], 18);
assert.strictEqual(frinense.dados.jerkedbeef['LAGARTO PLANO']['6x5kg'], 29.9);
assert.strictEqual(frinense.dados.jerkedbeef['COXÃO PALETA']['1x30kg'], 27);
assert.strictEqual(frinense.dados.jerkedbeef['COXÃO PALETA']['20x500g'], undefined);
assert.strictEqual(frinense.dados.jerkedbeef['COXÃO PALETA']['25x400g'], undefined);
assert.strictEqual(frinense.dados.maxbeef.PEITO['1x30kg'], 26.4);
assert.strictEqual(frinense.dados.maxbeef['ROJÃO 2X5KG']['1x30kg'], 33.4);
assert.strictEqual(frinense.dados.jerkedbeef.PEITO, undefined);

const ocrRuido = {
    words: [
        palavra('2O,90', 120, 80),
        palavra('DIANTEIRO', 10, 80, 90),
        palavra('1x30kg', 120, 30),
        palavra('3x10kg', 220, 30),
    ],
};
assert.strictEqual(leitor.parsearTabelaFrinense(ocrRuido).dados.jerkedbeef.DIANTEIRO['1x30kg'], 20.9);

const cabecalhoTrocado = {
    words: [
        palavra('18/12/2026', 20, 8, 90),
        palavra('Tx30kg', 160, 40),
        palavra('DIANTEIRO', 10, 100, 90),
        palavra('32,50', 170, 100),
    ],
};
assert.strictEqual(
    leitor.parsearTabelaFrinense(cabecalhoTrocado).dados.jerkedbeef.DIANTEIRO['1x30kg'],
    32.5
);

const ponta500 = {
    words: [
        palavra('20x500g', 220, 40),
        palavra('PONTA DE AGULHA', 10, 110, 150),
        palavra('36,70', 220, 110),
    ],
};
const pontaLida = leitor.parsearTabelaFrinense(ponta500);
assert.strictEqual(pontaLida.dados.jerkedbeef['PONTA DE AGULHA']['20x500g'], 36.7);
assert.strictEqual(pontaLida.dados.jerkedbeef['PONTA DE AGULHA']['1kg'], 36.7);

const pedido = {
    text: 'Empresa: 001 Jns Comercio De Produtos Alimenticios Ltda',
    lines: [
        linha('Empresa: 001 Jns Comercio De Produtos Alimenticios Ltda', 10),
        linha('Charque 400g Dianteiro 250,000 18,0000 4.500,00', 40),
        linha('Charque 500g Traseiro L.P. 100,000 23,0500 2.305,00', 70),
        linha('Charque Kg Traseiro 80,000 34,2000 2.736,00', 100),
        linha('Charque Kg Cupim 10,000 36,0000 360,00', 130),
        linha('Jerked Beef Kg P.A 2x5 8,000 31,2000 249,60', 160),
        linha('Charque 1kg Cupim 4,000 40,0000 160,00', 190),
        linha('Charque Kg Peito 12,000 28,5000 342,00', 220),
        linha('Maxbeef Dianteiro 6x5kg 6,000 29,0000 174,00', 250),
        linha('Charque Kg Dianteiro 9,000 12,5000 112,50', 280),
    ],
};
const cliente = leitor.parsearPedidoCliente(pedido);
assert.strictEqual(cliente.cliente_nome, 'Jns Comercio De Produtos Alimenticios Ltda');
assert.strictEqual(cliente.dados.jerkedbeef.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(cliente.dados.jerkedbeef.DIANTEIRO['25x400g'].modo, 'pacote');
assert.strictEqual(cliente.dados.jerkedbeef.DIANTEIRO['20x500g'], undefined);
assert.strictEqual(cliente.dados.jerkedbeef['LAGARTO PLANO']['20x500g'].valor, 23.05);
assert.strictEqual(cliente.dados.jerkedbeef['LAGARTO PLANO']['20x500g'].modo, 'pacote');
assert.strictEqual(cliente.dados.jerkedbeef['LAGARTO PLANO']['1kg'], undefined);
assert.strictEqual(cliente.dados.jerkedbeef.TRASEIRO['6x5kg'].valor, 34.2);
assert.strictEqual(cliente.dados.jerkedbeef.TRASEIRO['6x5kg'].modo, 'kg');
assert.strictEqual(cliente.dados.jerkedbeef.TRASEIRO['1x30kg'], undefined);
assert.strictEqual(cliente.dados.jerkedbeef.CUPIM['6x5kg'].valor, 36);
assert.strictEqual(cliente.dados.jerkedbeef.CUPIM['1x30kg'], undefined);
assert.strictEqual(cliente.dados.jerkedbeef.CUPIM['1kg'].valor, 40);
assert.strictEqual(cliente.dados.jerkedbeef['PONTA DE AGULHA']['6x5kg'].valor, 31.2);
assert.strictEqual(cliente.dados.jerkedbeef['PEITO/2PELOS']['6x5kg'].valor, 28.5);
assert.strictEqual(cliente.dados.jerkedbeef['PEITO/2PELOS']['1x30kg'], undefined);
assert.strictEqual(cliente.dados.maxbeef.DIANTEIRO['6x5kg'].valor, 29);
assert.strictEqual(cliente.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 12.5);
assert.strictEqual(cliente.dados.jerkedbeef.DIANTEIRO['1x30kg'], undefined);
assert.ok(cliente.celulas >= 9);
assert.strictEqual(cliente.pedidos_ignorados.length, 0);
assert.deepStrictEqual(
    cliente.ordemCliente.map(function (item) { return item.secao + '|' + item.corte + '|' + item.embalagem; }),
    [
        'jerkedbeef|DIANTEIRO|25x400g',
        'jerkedbeef|LAGARTO PLANO|20x500g',
        'jerkedbeef|TRASEIRO|6x5kg',
        'jerkedbeef|CUPIM|6x5kg',
        'jerkedbeef|PONTA DE AGULHA|6x5kg',
        'jerkedbeef|CUPIM|1kg',
        'jerkedbeef|PEITO/2PELOS|6x5kg',
        'maxbeef|DIANTEIRO|6x5kg',
        'jerkedbeef|DIANTEIRO|6x5kg'
    ]
);
assert.deepStrictEqual(
    cliente.ordemCortes.map(function (item) { return item.secao + '|' + item.corte; }),
    [
        'jerkedbeef|DIANTEIRO',
        'jerkedbeef|LAGARTO PLANO',
        'jerkedbeef|TRASEIRO',
        'jerkedbeef|CUPIM',
        'jerkedbeef|PONTA DE AGULHA',
        'jerkedbeef|PEITO/2PELOS',
        'maxbeef|DIANTEIRO'
    ]
);
assert.strictEqual(leitor.detectarTipoImagem(pedido).tipo, 'cliente');
assert.strictEqual(leitor.detectarTipoImagem(tabela()).tipo, 'frinense');
assert.strictEqual(leitor.detectarTipoImagem({
    text: 'Empresa: JNS\nBruto Unit\nCharque 1kg Dianteiro\n1x30kg 3x10kg 6x5kg',
}).ambigua, true);

const semQuatroCasas = leitor.parsearPedidoCliente({
    lines: [linha('Charque Kg Dianteiro 10,00 44,50 445,00', 20)],
});
assert.strictEqual(semQuatroCasas.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 44.5);
assert.strictEqual(semQuatroCasas.dados.jerkedbeef.DIANTEIRO['1x30kg'], undefined);

const pedidoReal = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque 1kg Dianteiro 4,000 44,5000 178,00', 20),
        linha('Charque 1kg Ponta Agulha 3,000 36,5000 109,50', 40),
        linha('Charque 1kg Traseiro L.P. 2,000 49,6000 99,20', 60),
        linha('Charque 400g Dianteiro 250,000 18,0000 4.500,00', 80),
        linha('Charque 400g Traseiro Jerked Beef 100,000 18,6400 1.864,00', 100),
        linha('Charque 500g Traseiro L.P. 80,000 23,0500 1.844,00', 120),
        linha('Charque Kg Cupim 10,000 44,8000 448,00', 140),
        linha('Charque Kg Dianteiro 9,000 42,2000 379,80', 160),
        linha('Charque Kg Traseiro 8,000 43,8000 350,40', 180),
        linha('Jerked Beef Kg P.A 2x5 6,000 34,2000 205,20', 200),
    ],
});
const real = pedidoReal.dados.jerkedbeef;
assert.strictEqual(real.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(real.DIANTEIRO['1kg'].modo, 'kg');
assert.strictEqual(real['PONTA DE AGULHA']['1kg'].valor, 36.5);
assert.strictEqual(real['LAGARTO PLANO']['1kg'].valor, 49.6);
assert.strictEqual(real.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(real.DIANTEIRO['25x400g'].modo, 'pacote');
assert.strictEqual(real.TRASEIRO['25x400g'].valor, 18.64);
assert.strictEqual(real.TRASEIRO['25x400g'].modo, 'pacote');
assert.strictEqual(real['LAGARTO PLANO']['20x500g'].valor, 23.05);
assert.strictEqual(real['LAGARTO PLANO']['20x500g'].modo, 'pacote');
assert.strictEqual(real.CUPIM['6x5kg'].valor, 44.8);
assert.strictEqual(real.CUPIM['6x5kg'].modo, 'kg');
assert.strictEqual(real.CUPIM['1x30kg'], undefined);
assert.strictEqual(real.DIANTEIRO['6x5kg'].valor, 42.2);
assert.strictEqual(real.DIANTEIRO['1x30kg'], undefined);
assert.strictEqual(real.TRASEIRO['6x5kg'].valor, 43.8);
assert.strictEqual(real.TRASEIRO['1x30kg'], undefined);
assert.strictEqual(real['PONTA DE AGULHA']['6x5kg'].valor, 34.2);
assert.strictEqual(real['PONTA DE AGULHA']['1x30kg'], undefined);

const lidoComoL = leitor.parsearPedidoCliente({
    lines: [linha('Charque lkg Cupim 1,000 41,0000 41,00', 20)],
});
assert.strictEqual(lidoComoL.dados.jerkedbeef.CUPIM['1kg'].valor, 41);
assert.strictEqual(lidoComoL.dados.jerkedbeef.CUPIM['6x5kg'], undefined);

function lerLinha(texto) {
    return leitor.parsearPedidoCliente({ lines: [linha(texto, 20)] }).dados.jerkedbeef;
}

const comCodigo = lerLinha('7891234567890 Charque 400 Dianteiro Frinense 250,000 18,0000 4.500,00');
assert.strictEqual(comCodigo.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(comCodigo.DIANTEIRO['25x400g'].modo, 'pacote');
assert.strictEqual(comCodigo.DIANTEIRO['20x500g'], undefined);

const colado = lerLinha('Charque 400g Dianteiro 250,000 18,00004.500,00');
assert.strictEqual(colado.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(colado.DIANTEIRO['20x500g'], undefined);

const total400 = lerLinha('Charque 500g Traseiro L.P. 80,000 23,0500 1.400,00');
assert.strictEqual(total400['LAGARTO PLANO']['20x500g'].valor, 23.05);
assert.strictEqual(total400['LAGARTO PLANO']['25x400g'], undefined);

const semG = lerLinha('001234 Charque 500 Dianteiro M.Diversos 10,000 23,0500 230,50');
assert.strictEqual(semG.DIANTEIRO['20x500g'].valor, 23.05);
assert.strictEqual(semG.DIANTEIRO['25x400g'], undefined);

const quartoKg = lerLinha('Charque 0,4kg Dianteiro 2,000 18,6400 37,28');
assert.strictEqual(quartoKg.DIANTEIRO['25x400g'].valor, 18.64);
const meioKg = lerLinha('Charque 0,5kg Traseiro 2,000 23,0500 46,10');
assert.strictEqual(meioKg.TRASEIRO['20x500g'].valor, 23.05);

const ocrG = lerLinha('Charque 4OOq Dianteiro 1,000 18,0000 18,00');
assert.strictEqual(ocrG.DIANTEIRO['25x400g'].valor, 18);
const ocr9 = lerLinha('Charque 5009 Traseiro 1,000 18,6400 18,64');
assert.strictEqual(ocr9.TRASEIRO['25x400g'], undefined);
assert.strictEqual(ocr9.TRASEIRO['20x500g'].valor, 18.64);

const maior = lerLinha('Charque 1400 Dianteiro 1,000 30,0000 30,00');
assert.strictEqual(maior.DIANTEIRO['25x400g'], undefined);
assert.strictEqual(maior.DIANTEIRO['1x30kg'].valor, 30);
const quatroMil = lerLinha('Charque 4500 Dianteiro 1,000 30,0000 30,00');
assert.strictEqual(quatroMil.DIANTEIRO['20x500g'], undefined);

const pedidoBruto = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque 1kg Dianteiro 10,000 44,5000 445,00', 20),
        linha('Charque 1kg Ponta Agulha 10,000 36,5000 365,00', 40),
        linha('Charque 1kg Traseiro L.P. 10,000 49,6000 496,00', 60),
        linha('Charque 400g Dianteiro 250,000 18,0000 4.500,00', 80),
        linha('Charque 400g Traseiro Jerked Beef 75,000 18,6400 1.398,00', 100),
        linha('Charque 500g Traseiro L.P. 160,000 23,0500 3.688,00', 120),
        linha('Charque Kg Dianteiro 200,000 42,2000 8.440,00', 140),
        linha('Charque Kg Cupim 50,000 44,8000 2.240,00', 160),
        linha('Charque Kg Traseiro 40,000 43,8000 1.752,00', 180),
        linha('Jerked Beef Kg P.A 2x5 50,000 34,2000 1.710,00', 200),
    ],
});
const bruto = pedidoBruto.dados.jerkedbeef;
assert.strictEqual(bruto.DIANTEIRO['1kg'].valor, 44.5);
assert.notStrictEqual(bruto.DIANTEIRO['1kg'].valor, 10);
assert.strictEqual(bruto['PONTA DE AGULHA']['1kg'].valor, 36.5);
assert.strictEqual(bruto['LAGARTO PLANO']['1kg'].valor, 49.6);
assert.strictEqual(bruto.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(bruto.TRASEIRO['25x400g'].valor, 18.64);
assert.strictEqual(bruto['LAGARTO PLANO']['20x500g'].valor, 23.05);
assert.strictEqual(bruto.DIANTEIRO['6x5kg'].valor, 42.2);
assert.strictEqual(bruto.CUPIM['6x5kg'].valor, 44.8);
assert.strictEqual(bruto.TRASEIRO['6x5kg'].valor, 43.8);
assert.strictEqual(bruto['PONTA DE AGULHA']['6x5kg'].valor, 34.2);

const semTotal = lerLinha('Charque 1kg Dianteiro 10,000 44,50');
assert.strictEqual(semTotal.DIANTEIRO['1kg'].valor, 44.5);
const soTotal = leitor.parsearPedidoCliente({
    lines: [linha('Charque 1kg Ponta Agulha 10,000 365,00', 20)],
});
assert.strictEqual(soTotal.dados.jerkedbeef['PONTA DE AGULHA']['1kg'].valor, 36.5);
assert.notStrictEqual(soTotal.dados.jerkedbeef['PONTA DE AGULHA']['1kg'].valor, 10);

const tresCasas = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque 1kg Dianteiro 10,000 44,500 445,00', 20),
        linha('Charque Kg Dianteiro 200,000 42,2000 8.440,00', 40),
        linha('Charque 400g Dianteiro 250,000 18,0000 4.500,00', 60),
    ],
});
assert.strictEqual(tresCasas.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.notStrictEqual(tresCasas.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 10);
assert.strictEqual(tresCasas.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 42.2);
assert.strictEqual(tresCasas.dados.jerkedbeef.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(tresCasas.sem_preco.length, 0);
assert.ok(tresCasas.diagnostico.some(function (item) {
    return item.corte === 'DIANTEIRO' && item.embalagem === '1kg' && item.brutoUnitFinal === 44.5 && item.textoLinha && item.tokensRaw && item.metodoEscolhido;
}));

function linhaComPalavras(y, itens) {
    return {
        text: itens.map(function (item) { return item[0]; }).join(' '),
        bbox: { x0: 0, y0: y, x1: 800, y1: y + 16 },
        words: itens.map(function (item) { return palavra(item[0], item[1], y, item[2] || 48); }),
    };
}
const porColuna = leitor.parsearPedidoCliente({
    lines: [
        linhaComPalavras(8, [['Quant', 260], ['Bruto', 360], ['Unit', 420], ['Bruto', 540], ['Total', 600]]),
        linhaComPalavras(50, [
            ['Charque', 10, 60], ['1kg', 80], ['Dianteiro', 130, 80],
            ['10,000', 250], ['44,50', 400], ['445,00', 560],
        ]),
        linhaComPalavras(90, [
            ['Charque', 10, 60], ['1kg', 80], ['Ponta', 140], ['Agulha', 190],
            ['10,000', 250], ['36,50', 400],
        ]),
    ],
});
assert.strictEqual(porColuna.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(porColuna.dados.jerkedbeef['PONTA DE AGULHA']['1kg'].valor, 36.5);

const ruidoOcr = leitor.parsearPedidoCliente({
    lines: [{
        text: 'Charque 1kg Cupim',
        bbox: { x0: 0, y0: 40, x1: 700, y1: 56 },
        words: [
            palavra('Charque', 10, 40, 60),
            palavra('1kg', 80, 40),
            palavra('Cupim', 130, 40),
            palavra('10,000', 250, 40),
            palavra('44, 5000', 400, 40, 60),
            palavra('445,00', 560, 40),
        ],
    }, {
        text: 'Charque 1kg Dianteiro',
        bbox: { x0: 0, y0: 80, x1: 700, y1: 96 },
        words: [
            palavra('Charque', 10, 80, 60),
            palavra('1kg', 80, 80),
            palavra('Dianteiro', 130, 80, 80),
            palavra('10,000', 250, 80),
            palavra('44,5OOO', 400, 80, 60),
            palavra('445,00', 560, 80),
        ],
    }],
});
assert.strictEqual(ruidoOcr.dados.jerkedbeef.CUPIM['1kg'].valor, 44.5);
assert.strictEqual(ruidoOcr.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(ruidoOcr.dados.jerkedbeef.CUPIM['20x500g'], undefined);

const virgulaDepois = leitor.parsearPedidoCliente({
    lines: [{
        text: 'Charque 1kg Dianteiro 10,000 44,5000 445,00',
        bbox: { x0: 0, y0: 20, x1: 700, y1: 36 },
        words: [
            palavra('Charque', 10, 20, 60),
            palavra('1kg', 80, 20),
            palavra('Dianteiro', 130, 20, 80),
            palavra('10,000', 250, 20),
            palavra('44', 400, 20),
            palavra(',5000', 448, 20),
            palavra('445,00', 560, 20),
        ],
    }],
});
assert.strictEqual(virgulaDepois.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.notStrictEqual(virgulaDepois.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 10);

const semCabecalho = leitor.parsearPedidoCliente({
    lines: [
        linhaComPalavras(40, [
            ['Charque', 10, 60], ['1kg', 80], ['Dianteiro', 130, 80],
            ['10,000', 250], ['44,500', 400], ['445,00', 560],
        ]),
        linhaComPalavras(80, [
            ['Charque', 10, 60], ['Kg', 80], ['Dianteiro', 130, 80],
            ['200,000', 250], ['42,2000', 400], ['8.440,00', 560],
        ]),
        linhaComPalavras(120, [
            ['Charque', 10, 60], ['400g', 80], ['Dianteiro', 140, 80],
            ['250,000', 250], ['18,0000', 400], ['4.500,00', 560],
        ]),
    ],
});
assert.strictEqual(semCabecalho.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(semCabecalho.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 42.2);
assert.strictEqual(semCabecalho.dados.jerkedbeef.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(semCabecalho.diagnostico[0].colunasX.origem, 'dados');

const cabecalhoDeslocado = leitor.parsearPedidoCliente({
    lines: [
        linhaComPalavras(8, [['Quant', 400], ['Bruto', 500], ['Unit', 560], ['Bruto', 680], ['Total', 740]]),
        linhaComPalavras(40, [
            ['Charque', 10, 60], ['1kg', 80], ['Dianteiro', 130, 80],
            ['10,000', 250], ['44,500', 400], ['445,00', 560],
        ]),
        linhaComPalavras(80, [
            ['Charque', 10, 60], ['Kg', 80], ['Dianteiro', 130, 80],
            ['200,000', 250], ['42,2000', 400], ['8.440,00', 560],
        ]),
    ],
});
assert.strictEqual(cabecalhoDeslocado.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.notStrictEqual(cabecalhoDeslocado.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 10);

const soQuant = leitor.parsearPedidoCliente({
    lines: [linha('Charque 1kg Dianteiro 10,000', 20)],
});
assert.strictEqual(soQuant.dados.jerkedbeef, undefined);
assert.deepStrictEqual(soQuant.sem_preco, ['Charque 1kg Dianteiro']);
assert.ok(soQuant.diagnostico[0].motivoDescarte);
assert.strictEqual(soQuant.pedidos_ignorados.length, 1);
assert.strictEqual(soQuant.pedidos_ignorados[0].corte, 'DIANTEIRO');
assert.strictEqual(soQuant.pedidos_ignorados[0].embalagem, '1kg');

const corteDesconhecido = leitor.parsearPedidoCliente({
    lines: [linha('Charque Especial Sem Corte 10,000 20,0000 200,00', 20)],
});
assert.strictEqual(corteDesconhecido.dados.jerkedbeef, undefined);
assert.strictEqual(corteDesconhecido.pedidos_ignorados.length, 1);
assert.strictEqual(corteDesconhecido.pedidos_ignorados[0].corte, null);
assert.deepStrictEqual(corteDesconhecido.ordemCliente, []);
assert.deepStrictEqual(corteDesconhecido.ordemCortes, []);

const ordemPorY = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque Kg Cupim 10,000 36,0000 360,00', 80),
        linha('Charque 1kg Dianteiro 4,000 44,5000 178,00', 20),
        linha('Charque 1kg Cupim 4,000', 50),
    ],
});
assert.deepStrictEqual(
    ordemPorY.ordemCliente.map(function (item) { return item.corte + '|' + item.embalagem; }),
    ['DIANTEIRO|1kg', 'CUPIM|1kg', 'CUPIM|6x5kg']
);
assert.strictEqual(ordemPorY.pedidos_ignorados.length, 1);
assert.strictEqual(ordemPorY.pedidos_ignorados[0].corte, 'CUPIM');
assert.strictEqual(ordemPorY.pedidos_ignorados[0].embalagem, '1kg');

const aliasesCliente = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque DT 6x5 9,000 42,2000 379,80', 20),
        linha('Charque DT. 1kg 4,000 44,5000 178,00', 40),
        linha('Charque Kg DIANT 8,000 41,0000 328,00', 60),
        linha('Charque Kg PONT 6,000 34,2000 205,20', 80),
        linha('Charque Kg P.A. 5,000 33,1000 165,50', 100),
        linha('Charque 500g (LP) 80,000 23,0500 1.844,00', 120),
        linha('Charque 500g LARG. PLANT 70,000 22,8000 1.596,00', 140),
        linha('Charque 1kg LAG. PLANO 2,000 49,6000 99,20', 160),
        linha('Charque 1kg LARG. PLANO 3,000 48,5000 145,50', 180),
        linha('Charque Kg Traseiro 8,000 43,8000 350,40', 200),
        linha('Charque Kg Cupim 10,000 36,0000 360,00', 220),
        linha('Charque Kg Paleta 4,000 27,0000 108,00', 240),
    ],
});
assert.strictEqual(aliasesCliente.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 41);
assert.strictEqual(aliasesCliente.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(aliasesCliente.dados.jerkedbeef['PONTA DE AGULHA']['6x5kg'].valor, 33.1);
assert.strictEqual(aliasesCliente.dados.jerkedbeef['LAGARTO PLANO']['20x500g'].valor, 22.8);
assert.strictEqual(aliasesCliente.dados.jerkedbeef['LAGARTO PLANO']['20x500g'].modo, 'pacote');
assert.strictEqual(aliasesCliente.dados.jerkedbeef['LAGARTO PLANO']['1kg'].valor, 48.5);
assert.strictEqual(aliasesCliente.dados.jerkedbeef.TRASEIRO['6x5kg'].valor, 43.8);
assert.strictEqual(aliasesCliente.dados.jerkedbeef.CUPIM['6x5kg'].valor, 36);
assert.strictEqual(aliasesCliente.dados.jerkedbeef['COXÃO PALETA']['6x5kg'].valor, 27);
assert.strictEqual(aliasesCliente.pedidos_ignorados.length, 0);
assert.ok(aliasesCliente.celulas >= 8);
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /DT/.test(item.textoLinha) && item.corte === 'DIANTEIRO';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /DIANT/.test(item.textoLinha) && item.corte === 'DIANTEIRO';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /PONT/.test(item.textoLinha) && item.corte === 'PONTA DE AGULHA';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /P\.A\./.test(item.textoLinha) && item.corte === 'PONTA DE AGULHA';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /\(LP\)/.test(item.textoLinha) && item.corte === 'LAGARTO PLANO';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /LARG\. PLANT/.test(item.textoLinha) && item.corte === 'LAGARTO PLANO';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /LAG\. PLANO/.test(item.textoLinha) && item.corte === 'LAGARTO PLANO';
}));
assert.ok(aliasesCliente.diagnostico.some(function (item) {
    return /LARG\. PLANO/.test(item.textoLinha) && item.corte === 'LAGARTO PLANO';
}));
assert.ok(aliasesCliente.ordemCliente.some(function (item) {
    return item.corte === 'DIANTEIRO' && item.embalagem === '6x5kg';
}));
assert.ok(aliasesCliente.ordemCliente.some(function (item) {
    return item.corte === 'PONTA DE AGULHA' && item.embalagem === '6x5kg';
}));
assert.ok(aliasesCliente.ordemCliente.some(function (item) {
    return item.corte === 'LAGARTO PLANO' && item.embalagem === '20x500g';
}));

const cabecalhoPedido = leitor.parsearPedidoCliente({
    lines: [
        linha('Dt. Pedido: 17/12/26, Dt. Entrega: 27/12/26, Dt. Faturamento: 17/12/26, Forma Pgto: 904 Parc.3x 28/35/42, Espécie:', 10),
        linha('Charque 1kg Dianteiro 4,000 44,5000 178,00', 40),
        linha('Charque 400g Dianteiro 250,000 18,0000 4.500,00', 70),
        linha('Charque Kg Dianteiro 9,000 42,2000 379,80', 100),
    ],
});
assert.strictEqual(cabecalhoPedido.pedidos_ignorados.length, 0);
assert.strictEqual(cabecalhoPedido.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(cabecalhoPedido.dados.jerkedbeef.DIANTEIRO['25x400g'].valor, 18);
assert.strictEqual(cabecalhoPedido.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 42.2);
assert.ok(!cabecalhoPedido.diagnostico.some(function (item) {
    return /Dt\.\s*Pedido/i.test(item.textoLinha);
}));

const dianteiroAbreviado = leitor.parsearPedidoCliente({
    lines: [
        linha('Charque DT 2x5 9,000 42,2000 379,80', 20),
        linha('Charque DT. 1 kg 4,000 44,5000 178,00', 40),
        linha('Charque Dint. 25 x 400 10,000 18,0000 180,00', 60),
        linha('Charque Dianteiro 20x500 8,000 23,0500 184,40', 80),
        linha('Charque DT 400g 5,000 18,6400 93,20', 100),
        linha('Charque Kg DT 7,000 41,0000 287,00', 120),
        linha('Obs DT sem embalagem 1,000 10,0000 10,00', 140),
    ],
});
assert.strictEqual(dianteiroAbreviado.dados.jerkedbeef.DIANTEIRO['6x5kg'].valor, 42.2);
assert.strictEqual(dianteiroAbreviado.dados.jerkedbeef.DIANTEIRO['1kg'].valor, 44.5);
assert.strictEqual(dianteiroAbreviado.dados.jerkedbeef.DIANTEIRO['25x400g'].valor, 18.64);
assert.strictEqual(dianteiroAbreviado.dados.jerkedbeef.DIANTEIRO['20x500g'].valor, 23.05);
assert.strictEqual(dianteiroAbreviado.pedidos_ignorados.length, 0);
assert.ok(!dianteiroAbreviado.diagnostico.some(function (item) {
    return /Charque Kg DT/.test(item.textoLinha) || /Obs DT sem embalagem/.test(item.textoLinha);
}));
assert.ok(dianteiroAbreviado.diagnostico.some(function (item) {
    return /Dint\./.test(item.textoLinha) && item.corte === 'DIANTEIRO';
}));

assert.strictEqual(
    leitor.textoProgresso({ status: 'recognizing text', progress: 0.65 }),
    'Lendo imagem... 65%'
);
assert.strictEqual(
    leitor.textoProgresso({ status: 'loading language traineddata', progress: 0.4 }),
    'Preparando leitura... 40%'
);

console.log('leitor ok', frinense.celulas, cliente.celulas);
