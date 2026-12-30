'use strict';

const express = require('express');
const nunjucks = require('nunjucks');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const namePhonetics = require('./utils/namePhonetics');

const ROOT = __dirname;

// Load .env if present (mirrors api/index.py behavior)
const envFile = path.join(ROOT, '.env');
if (fs.existsSync(envFile)) {
  const lines = fs.readFileSync(envFile, 'utf-8').split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim();
    if (line && !line.startsWith('#') && line.includes('=')) {
      const idx = line.indexOf('=');
      const k = line.slice(0, idx).trim();
      const v = line.slice(idx + 1).trim();
      if (!(k in process.env)) {
        process.env[k] = v;
      }
    }
  }
}

const SUPABASE_URL = process.env.SUPABASE_URL || 'https://qljopxbxgflozrcdblrl.supabase.co';
const HAS_WRITE_KEY = Boolean(
  process.env.SUPABASE_SECRET_KEY || process.env.SUPABASE_SERVICE_ROLE_KEY
);
// Uses scoped public publishable key from vercel.json/index.html when no secret key is configured via env.
const SUPABASE_KEY =
  process.env.SUPABASE_SECRET_KEY ||
  process.env.SUPABASE_SERVICE_ROLE_KEY ||
  process.env.SUPABASE_KEY ||
  process.env.SUPABASE_ANON_KEY ||
  'sb_publishable_-oWYfk9uhb5DIByIe7xUhw_jb_touP1';

const SUPABASE_HEADERS = {
  apikey: SUPABASE_KEY,
  Authorization: `Bearer ${SUPABASE_KEY}`,
  'Content-Type': 'application/json',
};

const WRITE_ATTEMPTS = new Map();
const WRITE_WINDOW_MS = 5 * 60 * 1000;
const WRITE_MAX_ATTEMPTS = 20;

function checkWriteRateLimit(req, res) {
  const fwd = String(req.headers['x-forwarded-for'] || '').split(',')[0].trim();
  const key = fwd || req.ip || 'unknown';
  const now = Date.now();
  const entry = WRITE_ATTEMPTS.get(key);
  if (!entry || now - entry.start > WRITE_WINDOW_MS) {
    WRITE_ATTEMPTS.set(key, { start: now, count: 1 });
    return true;
  }
  entry.count += 1;
  if (entry.count > WRITE_MAX_ATTEMPTS) {
    res.status(429).json({ error: 'Demasiadas tentativas. Aguarda alguns minutos.' });
    return false;
  }
  return true;
}

function requireWriteAccess(req, res, next) {
  if (!checkWriteRateLimit(req, res)) return undefined;
  if (!HAS_WRITE_KEY) {
    return res.status(403).json({
      error: 'Edição desativada: SUPABASE_SECRET_KEY não configurada no servidor.',
    });
  }
  const adminToken = process.env.ADMIN_WRITE_TOKEN;
  if (!adminToken) {
    return res.status(403).json({
      error: 'Edição desativada: configure ADMIN_WRITE_TOKEN no servidor para autorizar alterações.',
    });
  }
  const authHeader = String(req.headers.authorization || '');
  const provided = authHeader.startsWith('Bearer ') ? authHeader.slice(7).trim() : '';
  const bufA = Buffer.from(provided);
  const bufB = Buffer.from(adminToken);
  if (bufA.length !== bufB.length || !crypto.timingSafeEqual(bufA, bufB)) {
    return res.status(401).json({ error: 'Não autorizado.' });
  }
  return next();
}

// Load pre-computed aggregates snapshot extracted from api/aggregates_data.py
let AGGREGATES = null;
try {
  const aggPath = path.join(ROOT, 'data', 'aggregates_data.json');
  if (fs.existsSync(aggPath)) {
    AGGREGATES = JSON.parse(fs.readFileSync(aggPath, 'utf-8'));
  }
} catch (err) {
  console.warn('[server] Failed to load aggregates_data.json:', err.message);
}

// Cache parish coordinates once at startup
let PARISH_COORDS = {};
try {
  const coordsPath = path.join(ROOT, 'parish_coords.json');
  if (fs.existsSync(coordsPath)) {
    PARISH_COORDS = JSON.parse(fs.readFileSync(coordsPath, 'utf-8'));
  }
} catch (err) {
  console.warn('[server] Failed to load parish_coords.json:', err.message);
}

// Simple in-memory cache (TTL 10 min)
const CACHE = new Map();
const CACHE_TTL_MS = 600 * 1000;
function cacheGet(key) {
  const entry = CACHE.get(key);
  if (entry && Date.now() - entry.ts < CACHE_TTL_MS) return entry.data;
  return null;
}
function cacheSet(key, data) {
  CACHE.set(key, { ts: Date.now(), data });
}

const app = express();
app.disable('x-powered-by');
app.use((req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
  res.setHeader('Permissions-Policy', 'camera=(), microphone=(), geolocation=()');
  next();
});
app.use(express.json({ limit: '100kb' }));

function safeUrl(raw) {
  if (!raw) return '';
  const s = String(raw).trim();
  if (!s) return '';
  if (s.startsWith('/') && !s.startsWith('//')) return s;
  try {
    const parsed = new URL(s);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') return parsed.href;
  } catch {}
  return '';
}

// Configure Nunjucks (Jinja2-compatible) for existing templates/
const njkEnv = nunjucks.configure(path.join(ROOT, 'templates'), {
  autoescape: true,
  express: app,
  noCache: false,
});
njkEnv.addFilter('safeUrl', safeUrl);
njkEnv.addFilter('tojson', (value) =>
  njkEnv.filters.safe(
    JSON.stringify(value)
      .replace(/</g, '\\u003c')
      .replace(/>/g, '\\u003e')
      .replace(/&/g, '\\u0026')
      .replace(/'/g, '\\u0027')
  )
);
njkEnv.addFilter('int', (value) => {
  const n = parseInt(value, 10);
  return Number.isNaN(n) ? 0 : n;
});

function supabaseUrl(endpoint, params) {
  const url = new URL(SUPABASE_URL + endpoint);
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null) {
        url.searchParams.set(k, String(v));
      }
    }
  }
  return url.toString();
}

async function sbFetch(urlStr, options = {}) {
  const timeoutMs = options.timeoutMs || 30000;
  const { timeoutMs: _t, ...fetchOpts } = options;
  return fetch(urlStr, {
    ...fetchOpts,
    headers: { ...SUPABASE_HEADERS, ...(fetchOpts.headers || {}) },
    signal: AbortSignal.timeout(timeoutMs),
  });
}

function montarMapa(freguesiaStats) {
  const coords = PARISH_COORDS;
  const mapData = [];
  for (const [f, coord] of Object.entries(coords)) {
    const st = freguesiaStats[f] || {};
    mapData.push({
      freguesia: f,
      concelho: st.concelho || 'Celorico da Beira',
      coords: coord,
      has_coords: Array.isArray(coord) && coord.length === 2,
      count: st.count || 0,
      periodos: st.periodos || {},
      counts_tipo: st.tipos || {},
    });
  }
  for (const f of Object.keys(freguesiaStats).sort()) {
    if (!(f in coords)) {
      const st = freguesiaStats[f];
      mapData.push({
        freguesia: f,
        concelho: st.concelho || 'Celorico da Beira',
        coords: null,
        has_coords: false,
        count: st.count || 0,
        periodos: st.periodos || {},
        counts_tipo: st.tipos || {},
      });
    }
  }
  return mapData;
}

function validYear(v) {
  if (!/^\d{4}$/.test(v)) return false;
  const n = Number(v);
  return n >= 1000 && n <= 2999;
}

function validId(v) {
  return /^[a-zA-Z0-9_-]{1,64}$/.test(String(v || ''));
}

function sanitizePostgrestTerm(term) {
  // Strip characters that can break PostgREST filter syntax or inject operators/wildcards
  return String(term || '').replace(/[(),.*:%]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120);
}

function cleanTextField(value, maxLen = 300) {
  if (value === undefined || value === null) return undefined;
  return String(value).trim().slice(0, maxLen);
}

async function fetchPessoa(pid) {
  if (!validId(pid)) return null;
  try {
    const resp = await sbFetch(
      supabaseUrl('/rest/v1/pessoas', { select: '*', id: `eq.${pid}`, limit: 1 }),
      { timeoutMs: 15000 }
    );
    if (resp.ok) {
      const arr = await resp.json();
      if (Array.isArray(arr) && arr.length > 0) return arr[0];
    }
    return null;
  } catch {
    return null;
  }
}

// --- Page routes ---
app.get('/', (req, res) => {
  res.sendFile(path.join(ROOT, 'index.html'));
});

app.get('/family-tree', (req, res) => res.render('family_tree.html'));
app.get('/casamentos', (req, res) => res.render('casamentos.html'));
app.get('/batismos', (req, res) => res.render('batismos.html'));
app.get('/obitos', (req, res) => res.render('obitos.html'));
app.get('/favoritos', (req, res) => res.render('favoritos.html'));
app.get('/efemerides', (req, res) => res.render('efemerides.html'));
app.get('/padrinhos', (req, res) => res.render('padrinhos.html'));
app.get('/ligacoes', (req, res) => res.render('ligacoes.html'));
app.get('/guia', (req, res) => res.render('guia.html'));
app.get('/freguesia/:nome', (req, res) => res.render('freguesia_detail.html', { freguesia: req.params.nome }));
app.get('/mapa', (req, res) => res.render('map.html'));
app.get('/pessoas', (req, res) => res.render('pessoas.html'));
app.get('/pessoa/:pid', (req, res) => res.render('pessoa_detail.html'));
app.get('/arvore/:pid', (req, res) => res.render('arvore_pessoa.html'));
app.get('/apelidos', (req, res) => res.render('apelidos.html'));
app.get('/apelidos/:apelido', (req, res) => res.render('apelido_detail.html', { apelido: req.params.apelido }));
app.get('/timeline', (req, res) => res.render('timeline.html'));
app.get('/about', (req, res) => res.render('about.html'));

function escapeXml(val) {
  return String(val || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

app.get('/api/freguesias/:nome', (req, res) => {
  const requested = String(req.params.nome || '').trim();
  if (!requested || !AGGREGATES) {
    return res.status(404).json({ error: 'Freguesia não encontrada' });
  }
  const fStats = AGGREGATES.freguesia_stats || {};
  const matchKey = Object.keys(fStats).find(
    (k) => k.toLowerCase() === requested.toLowerCase()
  );
  if (!matchKey) {
    return res.status(404).json({ error: 'Freguesia não encontrada' });
  }
  const info = fStats[matchKey];
  const coords = Array.isArray(PARISH_COORDS[matchKey]) ? PARISH_COORDS[matchKey] : null;

  const topApelidos = [];
  const details = AGGREGATES.apelido_detalhes || {};
  for (const det of Object.values(details)) {
    const fList = Array.isArray(det.freguesias) ? det.freguesias : [];
    const hit = fList.find((f) => String(f.freguesia || '').toLowerCase() === matchKey.toLowerCase());
    if (hit && hit.count > 0) {
      topApelidos.push({ nome: det.nome, count: Number(hit.count || 0) });
    }
  }
  topApelidos.sort((a, b) => b.count - a.count);

  return res.json({
    freguesia: matchKey,
    concelho: info.concelho || 'Celorico da Beira',
    count: Number(info.count || 0),
    counts_tipo: info.tipos || {},
    periodos: info.periodos || {},
    coords,
    top_apelidos: topApelidos.slice(0, 15),
  });
});

app.get('/sitemap.xml', (req, res) => {
  const baseUrl = String(process.env.APP_URL || `${req.protocol}://${req.get('host')}`).replace(/\/+$/, '');
  const staticPaths = [
    '/',
    '/batismos',
    '/casamentos',
    '/obitos',
    '/favoritos',
    '/efemerides',
    '/pessoas',
    '/family-tree',
    '/apelidos',
    '/mapa',
    '/cobertura.html',
    '/timeline',
    '/stats',
    '/padrinhos',
    '/ligacoes',
    '/guia',
    '/gedcom.html',
    '/index_pages.html',
    '/about',
  ];
  const urls = staticPaths.map((p) => `${baseUrl}${p}`);
  if (AGGREGATES) {
    for (const freg of Object.keys(AGGREGATES.freguesia_stats || {})) {
      urls.push(`${baseUrl}/freguesia/${encodeURIComponent(freg)}`);
    }
    const aps = (AGGREGATES.apelidos && Array.isArray(AGGREGATES.apelidos.apelidos))
      ? AGGREGATES.apelidos.apelidos
      : [];
    for (const ap of aps.slice(0, 100)) {
      if (ap && ap.nome) urls.push(`${baseUrl}/apelidos/${encodeURIComponent(ap.nome)}`);
    }
  }
  const lastmod = (AGGREGATES && AGGREGATES.gerado_em ? String(AGGREGATES.gerado_em).slice(0, 10) : new Date().toISOString().slice(0, 10));
  const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls
    .map((u) => `  <url><loc>${escapeXml(u)}</loc><lastmod>${escapeXml(lastmod)}</lastmod></url>`)
    .join('\n')}\n</urlset>`;
  res.setHeader('Content-Type', 'application/xml; charset=utf-8');
  return res.send(xml);
});

app.get('/robots.txt', (req, res) => {
  const baseUrl = String(process.env.APP_URL || `${req.protocol}://${req.get('host')}`).replace(/\/+$/, '');
  res.setHeader('Content-Type', 'text/plain; charset=utf-8');
  return res.send(`User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: ${baseUrl}/sitemap.xml\n`);
});

app.get('/api/efemerides', async (req, res) => {
  const mes = Math.max(1, Math.min(12, parseInt(req.query.mes, 10) || (new Date().getMonth() + 1)));
  const dia = Math.max(1, Math.min(31, parseInt(req.query.dia, 10) || new Date().getDate()));
  const mm = String(mes).padStart(2, '0');
  const dd = String(dia).padStart(2, '0');
  const years = [1910, 1905, 1900, 1895, 1890, 1885, 1880, 1875, 1870, 1860, 1850, 1840, 1830, 1820, 1810, 1800, 1790, 1780, 1770, 1760, 1750, 1725, 1700];
  const dateList = years.map((y) => `${y}-${mm}-${dd}`).join(',');
  const cacheKey = `efemerides_${mm}_${dd}`;
  const cached = cacheGet(cacheKey);
  if (cached) return res.json(cached);

  const cols = 'id,nome,sobrenome,freguesia,concelho,tipo_registo,data_nascimento,data_casamento,data_obito,pai,mae,conjuge,fonte';
  try {
    const queries = [
      sbFetch(`${SUPABASE_URL}/rest/v1/pessoas?select=${cols}&data_nascimento=in.(${dateList})&limit=25`, { timeoutMs: 12000 }),
      sbFetch(`${SUPABASE_URL}/rest/v1/pessoas?select=${cols}&data_casamento=in.(${dateList})&limit=25`, { timeoutMs: 12000 }),
      sbFetch(`${SUPABASE_URL}/rest/v1/pessoas?select=${cols}&data_obito=in.(${dateList})&limit=25`, { timeoutMs: 12000 }),
    ];
    const results = await Promise.all(queries);
    const seen = new Set();
    const registos = [];
    for (let i = 0; i < results.length; i += 1) {
      const r = results[i];
      if (!r.ok) continue;
      const rows = await r.json();
      if (!Array.isArray(rows)) continue;
      for (const row of rows) {
        if (!row || seen.has(String(row.id))) continue;
        seen.add(String(row.id));
        const dStr = i === 0 ? row.data_nascimento : (i === 1 ? row.data_casamento : row.data_obito);
        const yr = dStr ? String(dStr).slice(0, 4) : '';
        registos.push({ ...row, _ano: yr });
      }
    }
    registos.sort((a, b) => (Number(a._ano) || 0) - (Number(b._ano) || 0));
    const payload = { mes, dia, anos_consultados: years.length, total: registos.length, registos };
    if (registos.length > 0) cacheSet(cacheKey, payload);
    return res.json(payload);
  } catch (err) {
    console.error('[/api/efemerides] error:', err.message);
    return res.status(502).json({ error: 'Não foi possível consultar as efemérides neste momento.' });
  }
});
function summarizeAggregates() {
  if (!AGGREGATES) {
    return {
      linhas: 0,
      freguesias: 0,
      concelhos: {},
      concelho_detalhes: {},
      tipos: {},
      seculos: {},
      por_freguesia: {},
      com_data: 0,
      sem_data: 0,
      completas_total: 0,
      incompletas_total: 0,
      incompletas_lista: [],
      sem_coords_total: 0,
      sem_coords_lista: [],
      gerado_em: null,
    };
  }
  const fStats = AGGREGATES.freguesia_stats || {};
  const concelhos = {};
  const concelhoDetalhes = {};
  const tipos = {};
  const porFreg = {};
  const incompletasLista = [];
  const semCoordsLista = [];
  let completasTotal = 0;

  for (const [freg, info] of Object.entries(fStats)) {
    const cnt = Number(info.count || 0);
    porFreg[freg] = cnt;
    const conc = info.concelho || 'Celorico da Beira';
    concelhos[conc] = (concelhos[conc] || 0) + cnt;

    if (!concelhoDetalhes[conc]) {
      concelhoDetalhes[conc] = {
        total: 0,
        freguesias: 0,
        tipos: { BIRT: 0, MARR: 0, DEAT: 0 },
        com_tipo: { BIRT: 0, MARR: 0, DEAT: 0 },
        completas: 0,
        incompletas: 0,
        sem_coords: 0,
      };
    }
    const cd = concelhoDetalhes[conc];
    cd.total += cnt;
    cd.freguesias += 1;

    const infoTipos = info.tipos || {};
    const birt = Number(infoTipos.BIRT || 0);
    const marr = Number(infoTipos.MARR || 0);
    const deat = Number(infoTipos.DEAT || 0);
    for (const [t, tv] of Object.entries(infoTipos)) {
      const n = Number(tv || 0);
      tipos[t] = (tipos[t] || 0) + n;
      if (t in cd.tipos) cd.tipos[t] += n;
    }
    if (birt > 0) cd.com_tipo.BIRT += 1;
    if (marr > 0) cd.com_tipo.MARR += 1;
    if (deat > 0) cd.com_tipo.DEAT += 1;

    const faltam = [];
    if (birt <= 0) faltam.push('BIRT');
    if (marr <= 0) faltam.push('MARR');
    if (deat <= 0) faltam.push('DEAT');
    if (faltam.length === 0) {
      completasTotal += 1;
      cd.completas += 1;
    } else {
      cd.incompletas += 1;
      incompletasLista.push({ freguesia: freg, concelho: conc, count: cnt, faltam });
    }

    const coord = PARISH_COORDS[freg];
    const hasCoords = Array.isArray(coord) && coord.length === 2;
    if (!hasCoords) {
      cd.sem_coords += 1;
      semCoordsLista.push({ freguesia: freg, concelho: conc, count: cnt });
    }
  }

  incompletasLista.sort((a, b) => b.count - a.count);
  semCoordsLista.sort((a, b) => b.count - a.count);

  const seculos = AGGREGATES.seculos || {};
  const comData = Object.values(seculos).reduce((acc, v) => acc + Number(v || 0), 0);
  const linhas = Number(AGGREGATES.linhas || 0);

  return {
    linhas,
    freguesias: Object.keys(fStats).length,
    concelhos,
    concelho_detalhes: concelhoDetalhes,
    tipos,
    seculos,
    por_freguesia: porFreg,
    com_data: comData,
    sem_data: Math.max(0, linhas - comData),
    completas_total: completasTotal,
    incompletas_total: incompletasLista.length,
    incompletas_lista: incompletasLista,
    sem_coords_total: semCoordsLista.length,
    sem_coords_lista: semCoordsLista,
    gerado_em: AGGREGATES.gerado_em || null,
  };
}

app.get('/api/resumo', (req, res) => {
  const s = summarizeAggregates();
  return res.json({
    linhas: s.linhas,
    freguesias: s.freguesias,
    concelhos: s.concelhos,
    concelho_detalhes: s.concelho_detalhes,
    tipos: s.tipos,
    seculos: s.seculos,
    com_data: s.com_data,
    sem_data: s.sem_data,
    completas_total: s.completas_total,
    incompletas_total: s.incompletas_total,
    incompletas_lista: s.incompletas_lista,
    sem_coords_total: s.sem_coords_total,
    sem_coords_lista: s.sem_coords_lista,
    gerado_em: s.gerado_em,
  });
});

app.get('/stats', (req, res) => {
  const s = summarizeAggregates();
  res.render('stats.html', {
    stats: {
      total: s.linhas,
      por_ano: s.seculos,
      por_freguesia: s.por_freguesia,
      concelhos: s.concelhos,
      tipos: s.tipos,
      gerado_em: s.gerado_em,
      com_familysearch: 0,
      com_transkribus: 0,
    },
  });
});

app.get('/validar', async (req, res) => {
  try {
    const filters = [
      { validado: 'eq.false', nome: 'not.is.null', filterIlegiveis: true, limit: 5 },
      { validado: 'eq.false', nome: 'not.is.null', filterIlegiveis: false, limit: 5 },
    ];
    for (const filt of filters) {
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', {
          validado: filt.validado,
          nome: filt.nome,
          limit: filt.limit,
          order: 'id.desc',
        }),
        { timeoutMs: 30000 }
      );
      if (resp.ok) {
        const batch = await resp.json();
        if (Array.isArray(batch) && batch.length > 0) {
          if (filt.filterIlegiveis) {
            const filtered = batch.filter((r) => {
              const nm = String(r.nome || '').toLowerCase();
              return !nm.includes('[ileg') && !nm.includes('[não');
            });
            if (filtered.length > 0) {
              return res.render('validate.html', { registo: filtered[0] });
            }
            continue;
          }
          return res.render('validate.html', { registo: batch[0] });
        }
      }
    }
    return res.render('validate.html', { registo: null });
  } catch (err) {
    console.warn('[/validar] error:', err.message);
    return res.render('validate.html', { registo: null });
  }
});

// --- API routes ---
app.get('/api/livros', async (req, res) => {
  try {
    const resp = await sbFetch(SUPABASE_URL + '/rest/v1/livros?order=freguesia.asc');
    if (!resp.ok) {
      console.error('[/api/livros] upstream status:', resp.status);
      return res.status(resp.status >= 500 ? 502 : resp.status).json({ error: 'Não foi possível carregar os livros.' });
    }
    const data = await resp.json();
    return res.json(data);
  } catch (err) {
    console.error('[/api/livros] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao consultar os livros.' });
  }
});

app.patch('/api/livros/:livroId', requireWriteAccess, async (req, res) => {
  const livroId = req.params.livroId;
  if (!/^\d+$/.test(livroId)) {
    return res.status(400).json({ error: 'ID inválido' });
  }
  const body = req.body && typeof req.body === 'object' ? req.body : {};
  const payload = {};
  if ('paginas_indice' in body) {
    payload.paginas_indice = cleanTextField(body.paginas_indice, 500) || '';
  }
  if ('status' in body) {
    const allowedStatuses = new Set(['processado', 'pendente', 'em_progresso', 'ignorado']);
    const status = cleanTextField(body.status, 40);
    if (!allowedStatuses.has(status)) {
      return res.status(400).json({ error: 'Estado inválido' });
    }
    payload.status = status;
  }
  if (Object.keys(payload).length === 0) {
    return res.status(400).json({ error: 'Nenhum campo válido para atualizar' });
  }
  try {
    const resp = await sbFetch(`${SUPABASE_URL}/rest/v1/livros?id=eq.${livroId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
    if (!resp.ok) {
      console.error('[PATCH /api/livros] upstream status:', resp.status);
      return res.status(resp.status >= 500 ? 502 : resp.status).json({ error: 'Falha ao atualizar livro' });
    }
    return res.json({ status: 'ok' });
  } catch (err) {
    console.error('[PATCH /api/livros] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao atualizar livro.' });
  }
});

app.get('/api/mapa', async (req, res) => {
  const cached = cacheGet('mapa');
  if (cached !== null) return res.json(cached);
  try {
    if (AGGREGATES) {
      const mapData = montarMapa(AGGREGATES.freguesia_stats || {});
      cacheSet('mapa', mapData);
      return res.json(mapData);
    }
    const counts = {};
    const countsByTipo = {};
    const countsByConcelho = {};
    const parishCenturies = {};
    let offset = 0;
    const page = 1000;
    while (true) {
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', {
          select: 'freguesia,concelho,tipo_registo,data_obito,data_nascimento',
          limit: page,
          offset,
        })
      );
      if (!resp.ok) break;
      const batch = await resp.json();
      if (!batch.length) break;
      for (const item of batch) {
        const f = item.freguesia || 'Outras';
        counts[f] = (counts[f] || 0) + 1;
        const t = String(item.tipo_registo || 'DEAT').toUpperCase();
        countsByTipo[f] = countsByTipo[f] || {};
        countsByTipo[f][t] = (countsByTipo[f][t] || 0) + 1;
        const c = item.concelho || 'Celorico da Beira';
        countsByConcelho[f] = countsByConcelho[f] || {};
        countsByConcelho[f][c] = (countsByConcelho[f][c] || 0) + 1;
        const d = item.data_obito || item.data_nascimento;
        if (d) {
          const year = parseInt(String(d).slice(0, 4), 10);
          if (year >= 1000) {
            const seculo = Math.floor((year - 1) / 100) + 1;
            parishCenturies[f] = parishCenturies[f] || {};
            parishCenturies[f][seculo] = (parishCenturies[f][seculo] || 0) + 1;
          }
        }
      }
      if (batch.length < page) break;
      offset += page;
    }
    const liveStats = {};
    for (const [f, n] of Object.entries(counts)) {
      const cc = countsByConcelho[f] || {};
      const topConcelho =
        Object.keys(cc).sort((a, b) => cc[b] - cc[a])[0] || 'Celorico da Beira';
      const pc = parishCenturies[f] || {};
      const periodos = {};
      for (const s of Object.keys(pc).sort((a, b) => Number(a) - Number(b))) {
        if (pc[s] > 0) periodos[String(s)] = pc[s];
      }
      liveStats[f] = {
        count: n,
        concelho: topConcelho,
        tipos: countsByTipo[f] || {},
        periodos,
      };
    }
    const mapData = montarMapa(liveStats);
    cacheSet('mapa', mapData);
    return res.json(mapData);
  } catch (err) {
    console.error('[/api/mapa] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao carregar o mapa.' });
  }
});

app.get('/api/seculos', async (req, res) => {
  const cached = cacheGet('seculos');
  if (cached !== null) return res.json(cached);
  if (AGGREGATES) {
    const payload = {
      seculos: Object.entries(AGGREGATES.seculos || {}).map(([seculo, count]) => ({
        seculo,
        count,
      })),
    };
    cacheSet('seculos', payload);
    return res.json(payload);
  }
  try {
    const centuries = {};
    let offset = 0;
    const page = 1000;
    while (true) {
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', { select: 'data_obito', limit: page, offset })
      );
      if (!resp.ok) break;
      const batch = await resp.json();
      if (!batch.length) break;
      for (const item of batch) {
        if (!item.data_obito) continue;
        const year = parseInt(String(item.data_obito).slice(0, 4), 10);
        if (year >= 1000) {
          const s = Math.floor((year - 1) / 100) + 1;
          centuries[s] = (centuries[s] || 0) + 1;
        }
      }
      if (batch.length < page) break;
      offset += page;
    }
    const payload = {
      seculos: Object.keys(centuries)
        .sort((a, b) => Number(a) - Number(b))
        .map((s) => ({ seculo: String(s), count: centuries[s] })),
    };
    cacheSet('seculos', payload);
    return res.json(payload);
  } catch (err) {
    console.error('[/api/seculos] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao carregar séculos.' });
  }
});

app.get('/api/decadas', async (req, res) => {
  const cached = cacheGet('decadas');
  if (cached !== null) return res.json(cached);
  if (AGGREGATES) {
    const payload = {
      decadas: Object.entries(AGGREGATES.decadas || {}).map(([decada, count]) => ({
        decada: parseInt(decada, 10),
        count,
      })),
    };
    cacheSet('decadas', payload);
    return res.json(payload);
  }
  try {
    const decadas = {};
    let offset = 0;
    const page = 1000;
    while (true) {
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', { select: 'data_obito', limit: page, offset })
      );
      if (!resp.ok) break;
      const batch = await resp.json();
      if (!batch.length) break;
      for (const item of batch) {
        if (!item.data_obito) continue;
        const year = parseInt(String(item.data_obito).slice(0, 4), 10);
        if (year >= 1000 && year <= 2100) {
          const dec = Math.floor(year / 10) * 10;
          decadas[dec] = (decadas[dec] || 0) + 1;
        }
      }
      if (batch.length < page) break;
      offset += page;
    }
    const payload = {
      decadas: Object.keys(decadas)
        .sort((a, b) => Number(a) - Number(b))
        .map((k) => ({ decada: Number(k), count: decadas[k] })),
    };
    cacheSet('decadas', payload);
    return res.json(payload);
  } catch (err) {
    console.error('[/api/decadas] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao carregar décadas.' });
  }
});

app.get('/api/apelidos', async (req, res) => {
  const cached = cacheGet('apelidos_top100');
  if (cached !== null) return res.json(cached);
  if (AGGREGATES) {
    const payload = AGGREGATES.apelidos || {};
    cacheSet('apelidos_top100', payload);
    return res.json(payload);
  }
  return res.json({ apelidos: [], total: 0 });
});

app.get('/api/apelidos/:nome', async (req, res) => {
  const nome = sanitizePostgrestTerm(req.params.nome);
  try {
    const cacheKey = `apelido_${nome.toLowerCase()}`;
    const cached = cacheGet(cacheKey);
    if (cached !== null) return res.json(cached);
    if (AGGREGATES) {
      const detalhe = (AGGREGATES.apelido_detalhes || {})[nome.toLowerCase()];
      if (detalhe) {
        cacheSet(cacheKey, detalhe);
        return res.json(detalhe);
      }
    }
    const fregCounts = {};
    const decadas = {};
    let total = 0;
    let offset = 0;
    const page = 1000;
    while (true) {
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', {
          select: 'freguesia,data_obito,data_nascimento,sobrenome',
          sobrenome: `ilike.*${nome}*`,
          limit: page,
          offset,
        })
      );
      if (!resp.ok) break;
      const batch = await resp.json();
      if (!batch.length) break;
      for (const r of batch) {
        total += 1;
        const f = r.freguesia || 'Desconhecida';
        fregCounts[f] = (fregCounts[f] || 0) + 1;
        const d = r.data_obito || r.data_nascimento;
        if (d) {
          const year = parseInt(String(d).slice(0, 4), 10);
          if (year >= 1000 && year <= 2100) {
            const dec = Math.floor(year / 10) * 10;
            decadas[dec] = (decadas[dec] || 0) + 1;
          }
        }
      }
      if (batch.length < page) break;
      offset += page;
      if (total > 5000) break;
    }
    const payload = {
      nome,
      total,
      freguesias: Object.entries(fregCounts)
        .map(([freguesia, count]) => ({ freguesia, count }))
        .sort((a, b) => b.count - a.count),
      decadas: Object.entries(decadas)
        .map(([decada, count]) => ({ decada: Number(decada), count }))
        .sort((a, b) => a.decada - b.decada),
    };
    cacheSet(cacheKey, payload);
    return res.json(payload);
  } catch (err) {
    console.error('[/api/apelidos/:nome] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao consultar o apelido.' });
  }
});

app.get('/api/stats-extras', (req, res) => {
  const cached = cacheGet('stats_extras');
  if (cached !== null) return res.json(cached);
  if (AGGREGATES) {
    const payload = AGGREGATES.stats_extras || {};
    cacheSet('stats_extras', payload);
    return res.json(payload);
  }
  return res.json({ top_sobrenomes: [], idade_dist: [] });
});

app.post('/api/validar', requireWriteAccess, async (req, res) => {
  try {
    const body = req.body && typeof req.body === 'object' ? req.body : {};
    const id = body.id;
    const acao = String(body.acao || 'aprovar').trim().toLowerCase();
    if (!validId(id)) {
      return res.status(400).json({ error: 'ID inválido' });
    }
    if (!['aprovar', 'rejeitar', 'ilegivel', 'saltar'].includes(acao)) {
      return res.status(400).json({ error: 'Ação inválida' });
    }
    if (acao === 'rejeitar' || acao === 'ilegivel' || acao === 'saltar') {
      const resp = await sbFetch(`${SUPABASE_URL}/rest/v1/pessoas?id=eq.${encodeURIComponent(id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ validado: true, qualidade: 0.0 }),
      });
      return res.json({ success: resp.status === 200 || resp.status === 204 });
    }
    const payload = { qualidade: 1.0, validado: true };
    for (const field of ['nome', 'pai', 'mae', 'conjuge', 'assinatura']) {
      if (field in body) {
        payload[field] = cleanTextField(body[field], 300) || '';
      }
    }
    if (!payload.nome) {
      return res.status(400).json({ error: 'Nome é obrigatório' });
    }
    if ('idade' in body && body.idade !== null && body.idade !== '') {
      const idadeNum = Number(body.idade);
      if (!Number.isInteger(idadeNum) || idadeNum < 0 || idadeNum > 130) {
        return res.status(400).json({ error: 'Idade inválida' });
      }
      payload.idade = idadeNum;
    }
    const resp = await sbFetch(`${SUPABASE_URL}/rest/v1/pessoas?id=eq.${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
    return res.json({ success: resp.status === 200 || resp.status === 204 });
  } catch (err) {
    console.error('[/api/validar] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao guardar validação.' });
  }
});

app.get('/api/pessoas', async (req, res) => {
  try {
    const query = sanitizePostgrestTerm(req.query.q || '');
    const freguesia = sanitizePostgrestTerm(req.query.freguesia || '');
    const concelho = sanitizePostgrestTerm(req.query.concelho || '');
    let sobrenome = String(req.query.sobrenome || '').trim();
    const fromYear = String(req.query.from_year || req.query.de || '').trim();
    const toYear = String(req.query.to_year || req.query.ate || '').trim();
    const tipo = String(req.query.tipo || req.query.tipo_registo || '').trim().toUpperCase();

    if (sobrenome.startsWith('ilike.')) {
      sobrenome = sobrenome.slice(6).replace(/^[*%]+|[*%]+$/g, '');
    }
    sobrenome = sanitizePostgrestTerm(sobrenome);

    let limit = parseInt(req.query.limit, 10);
    if (Number.isNaN(limit)) limit = 50;
    limit = Math.max(1, Math.min(limit, 100));

    let offset = parseInt(req.query.offset, 10);
    if (Number.isNaN(offset)) {
      const pageNum = parseInt(req.query.page, 10);
      offset = !Number.isNaN(pageNum) && pageNum > 1 ? (pageNum - 1) * limit : 0;
    }
    offset = Math.max(0, Math.min(offset, 500000));

    const LIST_COLS =
      'id,nome,sobrenome,freguesia,concelho,data_nascimento,data_casamento,' +
      'data_obito,tipo_registo,pai,mae,conjuge,numero_registo,' +
      'numero_assento,imagem_url,fonte,idade,legitimidade,' +
      'godfather,godmother,assinatura,criado_em';

    const conds = [];
    const qualityOr = 'or(qualidade.gt.0,qualidade.is.null)';
    const andParts = [qualityOr];

    if (query) {
      const phoneticCond = namePhonetics.buildPostgrestQueryCondition(query);
      const searchOr =
        phoneticCond ||
        `or(nome.ilike.*${query}*,sobrenome.ilike.*${query}*,freguesia.ilike.*${query}*)`;
      andParts.push(searchOr);
    }

    const hasFrom = validYear(fromYear);
    const hasTo = validYear(toYear);
    if (hasFrom || hasTo) {
      const buildDateClause = (col) => {
        const parts = [];
        if (hasFrom) parts.push(`${col}.gte.${fromYear}-01-01`);
        if (hasTo) parts.push(`${col}.lte.${toYear}-12-31`);
        return parts.length === 1 ? parts[0] : `and(${parts.join(',')})`;
      };
      if (tipo === 'BIRT') {
        andParts.push(buildDateClause('data_nascimento'));
      } else if (tipo === 'MARR') {
        andParts.push(buildDateClause('data_casamento'));
      } else if (tipo === 'DEAT') {
        andParts.push(buildDateClause('data_obito'));
      } else {
        andParts.push(
          `or(${buildDateClause('data_nascimento')},${buildDateClause('data_casamento')},${buildDateClause('data_obito')})`
        );
      }
    }

    if (andParts.length > 1) {
      conds.push('and=' + encodeURIComponent(`(${andParts.join(',')})`));
    } else {
      conds.push('or=(qualidade.gt.0,qualidade.is.null)');
    }
    if (concelho) conds.push(`concelho=eq.${encodeURIComponent(concelho)}`);
    if (freguesia) conds.push(`freguesia=ilike.*${encodeURIComponent(freguesia)}*`);
    if (sobrenome) conds.push(`sobrenome=ilike.*${encodeURIComponent(sobrenome)}*`);
    if (['DEAT', 'MARR', 'BIRT'].includes(tipo)) conds.push(`tipo_registo=eq.${tipo}`);

    const url = `${SUPABASE_URL}/rest/v1/pessoas?select=${LIST_COLS}&${conds.join('&')}&order=id.desc&limit=${limit}&offset=${offset}`;
    const resp = await sbFetch(url, { timeoutMs: 30000 });
    if (!resp.ok) {
      const text = await resp.text();
      console.error('[/api/pessoas] upstream status:', resp.status, text.slice(0, 200));
      return res.status(resp.status >= 500 ? 502 : resp.status).json({ error: 'Erro ao consultar registos na base de dados.' });
    }
    const data = await resp.json();

    if ((!data || !data.length) && query && query.length >= 3) {
      const phon = namePhonetics
        .removeAccents(query)
        .toLowerCase()
        .replace(/ph/g, 'f')
        .replace(/y/g, 'i')
        .replace(/w/g, 'v')
        .replace(/ck/g, 'k')
        .replace(/th/g, 't')
        .replace(/joam/g, 'joao')
        .replace(/theresa/g, 'teresa')
        .replace(/thereza/g, 'teresa');
      if (phon !== query.toLowerCase()) {
        const cond2 =
          'or=' +
          encodeURIComponent(`(nome.ilike.*${phon}*,sobrenome.ilike.*${phon}*,freguesia.ilike.*${phon}*)`);
        const url2 = `${SUPABASE_URL}/rest/v1/pessoas?select=${LIST_COLS}&${cond2}&order=id.desc&limit=${limit}&offset=${offset}`;
        const r2 = await sbFetch(url2, { timeoutMs: 30000 });
        if (r2.ok) {
          const data2 = await r2.json();
          if (Array.isArray(data2) && data2.length > 0) return res.json(data2);
        }
      }
    }
    return res.json(data);
  } catch (err) {
    console.error('[/api/pessoas] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao pesquisar registos.' });
  }
});

app.get('/api/pessoa/:pid', async (req, res) => {
  const p = await fetchPessoa(req.params.pid);
  if (!p) return res.status(404).json({ error: 'Pessoa não encontrada' });
  return res.json(p);
});

app.get('/api/pessoa/:pid/familia', async (req, res) => {
  const pid = req.params.pid;
  const p = await fetchPessoa(pid);
  if (!p) return res.status(404).json({ error: 'Pessoa não encontrada' });

  const pais = [];
  const filhos = [];

  try {
    for (const [parentName, rel] of [
      [p.pai, 'pai'],
      [p.mae, 'mae'],
    ]) {
      if (!parentName || String(parentName).trim().length < 3) continue;
      const cleanParent = sanitizePostgrestTerm(parentName);
      const tokens = cleanParent.split(/\s+/).filter(Boolean);
      const q = tokens[0] && tokens[0].length >= 3 ? tokens[0] : cleanParent;
      const resp = await sbFetch(
        supabaseUrl('/rest/v1/pessoas', {
          select: 'id,nome,sobrenome,freguesia,data_obito,data_nascimento,tipo_registo',
          nome: `ilike.*${q}*`,
          limit: 5,
        }),
        { timeoutMs: 10000 }
      );
      if (resp.ok) {
        const arr = await resp.json();
        for (const cand of arr) {
          if (String(cand.id) === String(pid)) continue;
          cand.relacao = rel;
          cand.nome_completo = `${cand.nome || ''} ${cand.sobrenome || ''}`.trim();
          cand.nome = cand.nome_completo || cand.nome;
          pais.push(cand);
          break;
        }
      }
    }
  } catch {}

  try {
    const nomeCentral = String(p.nome || '').trim();
    if (nomeCentral && nomeCentral.length >= 3) {
      const first = sanitizePostgrestTerm(nomeCentral.split(/\s+/)[0]);
      if (first) {
        const resp = await sbFetch(
          supabaseUrl('/rest/v1/pessoas', {
            select: 'id,nome,sobrenome,freguesia,data_obito,data_nascimento,tipo_registo,pai,mae',
            or: `(pai.ilike.*${first}*,mae.ilike.*${first}*)`,
            limit: 20,
          }),
          { timeoutMs: 10000 }
        );
        if (resp.ok) {
          const batch = await resp.json();
          const centralLower = nomeCentral.toLowerCase();
          const firstLower = first.toLowerCase();
          for (const cand of batch) {
            if (String(cand.id) === String(pid)) continue;
            const pai = String(cand.pai || '').toLowerCase();
            const mae = String(cand.mae || '').toLowerCase();
            if (
              pai.includes(firstLower) ||
              mae.includes(firstLower) ||
              pai.includes(centralLower) ||
              mae.includes(centralLower)
            ) {
              cand.nome = `${cand.nome || ''} ${cand.sobrenome || ''}`.trim() || cand.nome;
              filhos.push(cand);
            }
          }
        }
      }
    }
  } catch {}

  return res.json({
    pessoa: p,
    pais,
    filhos: filhos.slice(0, 30),
    conjuge: p.conjuge ? { nome: p.conjuge } : null,
    conjuges: p.conjuge ? [{ nome: p.conjuge }] : [],
    avos: {
      avo_paterno: p.avo_paterno || null,
      avo_paterna: p.avo_paterna || null,
      avo_materno: p.avo_materno || null,
      avo_materna: p.avo_materna || null,
    },
  });
});

app.get('/api/variantes', (req, res) => {
  try {
    const q = String(req.query.q || '').trim().slice(0, 120);
    if (!q) return res.json({ query: q, variants: [], soundex: '' });
    return res.json({
      query: q,
      variants: namePhonetics.expandNameVariants(q),
      soundex: namePhonetics.soundexPt(q),
    });
  } catch (err) {
    console.error('[/api/variantes] error:', err.message);
    return res.status(500).json({ error: 'Erro interno ao gerar variantes.' });
  }
});

// Serve public static assets and allowed root static files
app.use(express.static(path.join(ROOT, 'public')));

const ALLOWED_ROOT_FILES = new Set([
  'cobertura.html',
  'gedcom.html',
  'index.html',
  'index_pages.html',
  'review.html',
  'manifest.json',
  'arquivo_refs.json',
  'parish_coords.json',
]);

app.get('/:filename', (req, res) => {
  const name = req.params.filename;
  if (ALLOWED_ROOT_FILES.has(name)) {
    const fullPath = path.join(ROOT, name);
    if (fs.existsSync(fullPath)) {
      return res.sendFile(fullPath);
    }
  }
  return res.status(404).render('404.html', { path: req.originalUrl });
});

app.use((req, res) => {
  if (req.path.startsWith('/api/')) {
    return res.status(404).json({ error: 'Rota não encontrada' });
  }
  return res.status(404).render('404.html', { path: req.originalUrl });
});

const PORT = Number(process.env.PORT) || 3000;
if (require.main === module) {
  app.listen(PORT, '0.0.0.0', () => {
    console.log(`Genealogia Portugal server listening on http://0.0.0.0:${PORT}`);
  });
}

module.exports = app;
