'use strict';

/**
 * Portuguese historical name phonetics & spelling variant expansion.
 * Located in utils/ to avoid legacy Python .gitignore exclusions on lib/.
 */

function removeAccents(str) {
  return String(str || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

function normalizeToken(token) {
  return removeAccents(token)
    .toLowerCase()
    .replace(/[^a-z0-9]/g, '')
    .trim();
}

const EQUIVALENT_GROUPS = [
  ['joao', 'joam', 'joão', 'joannes'],
  ['manuel', 'manoel'],
  ['teresa', 'theresa', 'thereza', 'tereza'],
  ['isabel', 'izabel', 'ysabel'],
  ['ines', 'inez', 'ynês', 'ynez'],
  ['jose', 'joze', 'joseph', 'josef'],
  ['antonio', 'anthonio', 'antónio'],
  ['francisco', 'franscisco'],
  ['joaquim', 'joaquym', 'joachin'],
  ['sebastiao', 'sebastiam'],
  ['jeronimo', 'jeronymo', 'geronimo'],
  ['guilherme', 'guilhermo'],
  ['luis', 'luiz', 'luyz'],
  ['miguel', 'myguel'],
  ['rafael', 'raphael'],
  ['tiago', 'thiago', 'diogo'],
  ['filipe', 'philippe', 'felipe'],
  ['catarina', 'catharina', 'katarina'],
  ['margarida', 'marguarida'],
  ['helena', 'elena'],
  ['henrique', 'enrique', 'anrique'],
  ['beatriz', 'biatriz'],
  ['rita', 'ritta'],
  ['ana', 'anna'],
  ['maria', 'marya'],
  ['souza', 'sousa'],
  ['azevedo', 'azeuedo'],
  ['rodrigues', 'rodrigz', 'rodriguez'],
  ['fernandes', 'fernandez'],
  ['goncalves', 'gonçalvez', 'goncalvez'],
  ['mendes', 'mendez'],
  ['nunes', 'nunez'],
  ['lopes', 'lopez'],
  ['alves', 'alvez', 'alvares'],
  ['simoes', 'simoens'],
  ['martins', 'martinez'],
  ['santos', 'sanctos'],
  ['fonseca', 'fonceca'],
  ['teixeira', 'teixeyra'],
  ['ribeiro', 'rybeiro', 'ribeyro'],
  ['ferreira', 'ferreyra'],
  ['pereira', 'pereyra'],
  ['oliveira', 'oliveyra'],
  ['carvalho', 'carualho'],
  ['tavares', 'tauares'],
  ['costa', 'acosta'],
  ['silva', 'sylva'],
  ['matos', 'mattos'],
  ['mota', 'motta'],
  ['neto', 'netto'],
  ['pinto', 'pynto'],
  ['faria', 'farias'],
  ['sequeira', 'siqueira'],
  ['figueiredo', 'figueredo'],
  ['mesquita', 'mesquitta'],
  ['baptista', 'batista'],
];

const VARIANT_MAP = new Map();
for (const group of EQUIVALENT_GROUPS) {
  const normGroup = [...new Set(group.map(normalizeToken).filter(Boolean))];
  for (const tok of normGroup) {
    const existing = VARIANT_MAP.get(tok) || new Set();
    for (const alt of normGroup) existing.add(alt);
    VARIANT_MAP.set(tok, existing);
  }
}

function getTokenVariants(token) {
  const raw = String(token || '').trim();
  const norm = normalizeToken(raw);
  if (!norm) return [];

  const variants = new Set([raw.toLowerCase(), norm]);
  const group = VARIANT_MAP.get(norm);
  if (group) {
    for (const g of group) variants.add(g);
  }

  // Common historical Portuguese orthographic substitutions
  const rules = [
    [norm, norm.replace(/ph/g, 'f')],
    [norm, norm.replace(/th/g, 't')],
    [norm, norm.replace(/y/g, 'i')],
    [norm, norm.replace(/z$/g, 's')],
    [norm, norm.replace(/s$/g, 'z')],
    [norm, norm.replace(/tt/g, 't')],
    [norm, norm.replace(/ll/g, 'l')],
    [norm, norm.replace(/nn/g, 'n')],
    [norm, norm.replace(/mm/g, 'm')],
    [norm, norm.replace(/ff/g, 'f')],
    [norm, norm.replace(/pp/g, 'p')],
    [norm, norm.replace(/cc/g, 'c')],
  ];
  for (const [, alt] of rules) {
    if (alt && alt !== norm) variants.add(alt);
  }

  return [...variants].slice(0, 8);
}

function expandNameVariants(query) {
  const tokens = String(query || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (!tokens.length) return [];

  const all = new Set();
  for (const tok of tokens) {
    for (const v of getTokenVariants(tok)) {
      all.add(v);
    }
  }
  return [...all].slice(0, 12);
}

function soundexPt(str) {
  const s = normalizeToken(str).toUpperCase();
  if (!s) return '';

  const mapped = s
    .replace(/^PH/, 'F')
    .replace(/^TH/, 'T')
    .replace(/^Y/, 'I')
    .replace(/CH/g, 'X')
    .replace(/LH/g, 'L')
    .replace(/NH/g, 'N');

  const codes = {
    B: '1', F: '1', P: '1', V: '1',
    C: '2', G: '2', J: '2', K: '2', Q: '2', S: '2', X: '2', Z: '2',
    D: '3', T: '3',
    L: '4',
    M: '5', N: '5',
    R: '6',
  };

  let out = mapped[0];
  let prev = codes[mapped[0]] || '';
  for (let i = 1; i < mapped.length && out.length < 4; i++) {
    const ch = mapped[i];
    const code = codes[ch] || '';
    if (code && code !== prev) {
      out += code;
    }
    prev = code;
  }
  return out.padEnd(4, '0').slice(0, 4);
}

function phoneticMatch(a, b) {
  const sa = soundexPt(a);
  const sb = soundexPt(b);
  return Boolean(sa && sb && sa === sb);
}

function sanitizeTerm(term) {
  return String(term || '').replace(/[(),.*:%]/g, '').trim().slice(0, 80);
}

function buildPostgrestQueryCondition(query) {
  const clean = sanitizeTerm(query);
  if (!clean) return '';

  const variants = new Set([clean]);
  for (const v of expandNameVariants(clean)) {
    const sv = sanitizeTerm(v);
    if (sv && sv.length >= 2) variants.add(sv);
  }

  // Keep PostgREST URL length bounded while preserving key variants
  const terms = [...variants].slice(0, 6);
  const parts = [];
  for (const t of terms) {
    parts.push(`nome.ilike.*${t}*`);
    parts.push(`sobrenome.ilike.*${t}*`);
  }
  parts.push(`freguesia.ilike.*${clean}*`);
  return `or(${parts.join(',')})`;
}

module.exports = {
  removeAccents,
  normalizeToken,
  getTokenVariants,
  expandNameVariants,
  soundexPt,
  phoneticMatch,
  buildPostgrestQueryCondition,
};
