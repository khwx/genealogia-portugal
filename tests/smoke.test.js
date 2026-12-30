'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const app = require('../server');
const phon = require('../utils/namePhonetics');

function startServer() {
  return new Promise((resolve) => {
    const server = app.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${addr.port}` });
    });
  });
}

test('namePhonetics normalizes and expands historic Portuguese names', () => {
  assert.equal(phon.removeAccents('João António'), 'Joao Antonio');
  assert.equal(phon.soundexPt('Theresa'), phon.soundexPt('Teresa'));
  const variants = phon.expandNameVariants('Joao');
  assert.ok(Array.isArray(variants) && variants.length >= 2);
  assert.ok(variants.some((v) => v.toLowerCase().includes('joam') || v.toLowerCase().includes('joão')));
  const cond = phon.buildPostgrestQueryCondition('Teresa');
  assert.ok(typeof cond === 'string' && cond.includes('or('));
});

test('Express routes, SEO endpoints, headers, and write guards work as expected', async () => {
  const { server, baseUrl } = await startServer();
  try {
    const pagePaths = [
      '/',
      '/batismos',
      '/casamentos',
      '/obitos',
      '/favoritos',
      '/efemerides',
      '/padrinhos',
      '/ligacoes',
      '/guia',
      '/freguesia/Rapa',
      '/mapa',
      '/stats',
      '/cobertura.html',
      '/apelidos',
      '/apelidos/Silva',
      '/timeline',
      '/about',
      '/favicon.svg',
      '/manifest.json',
    ];
    for (const p of pagePaths) {
      const res = await fetch(`${baseUrl}${p}`);
      assert.equal(res.status, 200, `Expected 200 for ${p}, got ${res.status}`);
      assert.equal(res.headers.get('x-content-type-options'), 'nosniff');
      assert.equal(res.headers.get('x-powered-by'), null);
    }

    const resumo = await (await fetch(`${baseUrl}/api/resumo`)).json();
    assert.ok(resumo.linhas > 0);
    assert.ok(resumo.freguesias > 0);
    assert.ok(resumo.concelhos && resumo.concelhos['Celorico da Beira'] > 0);
    assert.ok(resumo.concelhos['Trancoso'] > 0);
    assert.ok(resumo.concelhos['Pinhel'] > 0);
    assert.ok(resumo.tipos && resumo.tipos.BIRT > 0 && resumo.tipos.MARR > 0 && resumo.tipos.DEAT > 0);
    assert.ok(resumo.concelho_detalhes && resumo.concelho_detalhes['Pinhel']);
    assert.ok(resumo.concelho_detalhes['Pinhel'].tipos.BIRT > 0);
    assert.ok(resumo.concelho_detalhes['Pinhel'].tipos.MARR > 0);
    assert.ok(resumo.concelho_detalhes['Pinhel'].tipos.DEAT > 0);
    assert.ok(resumo.com_data > 0);
    assert.equal(typeof resumo.incompletas_total, 'number');
    assert.equal(typeof resumo.sem_coords_total, 'number');

    const mapa = await (await fetch(`${baseUrl}/api/mapa`)).json();
    assert.ok(Array.isArray(mapa) && mapa.length > 0);
    assert.equal(typeof mapa[0].has_coords, 'boolean');

    const rapa = await (await fetch(`${baseUrl}/api/freguesias/Rapa`)).json();
    assert.equal(rapa.freguesia, 'Rapa');
    assert.ok(rapa.count > 0);
    assert.ok(Array.isArray(rapa.top_apelidos));

    const sitemapRes = await fetch(`${baseUrl}/sitemap.xml`);
    assert.equal(sitemapRes.status, 200);
    const sitemap = await sitemapRes.text();
    assert.ok(sitemap.includes('<urlset'));
    assert.ok(sitemap.includes('/favoritos'));
    assert.ok(sitemap.includes('/efemerides'));
    const locCount = (sitemap.match(/<loc>/g) || []).length;
    assert.ok(locCount >= 100, `Expected >= 100 sitemap URLs, got ${locCount}`);

    const robotsRes = await fetch(`${baseUrl}/robots.txt`);
    assert.equal(robotsRes.status, 200);
    assert.ok((await robotsRes.text()).includes('Sitemap:'));

    const notFoundPage = await fetch(`${baseUrl}/rota-inexistente-teste`);
    assert.equal(notFoundPage.status, 404);
    assert.ok((await notFoundPage.text()).includes('Folha não encontrada'));

    const notFoundApi = await fetch(`${baseUrl}/api/rota-inexistente-teste`);
    assert.equal(notFoundApi.status, 404);
    const nfJson = await notFoundApi.json();
    assert.ok(nfJson.error);

    const writeValidar = await fetch(`${baseUrl}/api/validar`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: '1', nome: 'Teste' }),
    });
    assert.ok([401, 403].includes(writeValidar.status));

    const writeLivro = await fetch(`${baseUrl}/api/livros/1`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'processado' }),
    });
    assert.ok([401, 403].includes(writeLivro.status));
  } finally {
    await new Promise((r) => server.close(r));
  }
});
