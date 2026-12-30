(function () {
    'use strict';

    const SUPABASE_URL = 'https://qljopxbxgflozrcdblrl.supabase.co';
    const SUPABASE_KEY = 'sb_publishable_-oWYfk9uhb5DIByIe7xUhw_jb_touP1';

    function escapeHtml(val) {
        if (val === null || val === undefined) return '';
        return String(val)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function safeUrl(url) {
        if (!url) return '';
        const s = String(url).trim();
        if (!s) return '';
        if (s.startsWith('/')) return s;
        try {
            const parsed = new URL(s);
            if (parsed.protocol === 'https:' || parsed.protocol === 'http:') return parsed.href;
        } catch (e) {
            return '';
        }
        return '';
    }

    function sanitizeFilterTerm(str) {
        return String(str || '').replace(/[(),.*:%]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120);
    }

    function formatNumber(n) {
        const num = Number(n);
        if (!Number.isFinite(num)) return '—';
        return Math.round(num).toLocaleString('pt-PT');
    }

    function formatDate(raw) {
        if (!raw) return '—';
        const s = String(raw).trim();
        const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (m) return `${m[3]}/${m[2]}/${m[1]}`;
        return s;
    }

    function tipoLabel(tipo) {
        const t = String(tipo || 'DEAT').toUpperCase();
        if (t === 'BIRT') return 'Batismo';
        if (t === 'MARR') return 'Casamento';
        return 'Óbito';
    }

    function tipoMark(tipo) {
        const t = ['BIRT', 'MARR', 'DEAT'].includes(String(tipo || '').toUpperCase())
            ? String(tipo).toUpperCase()
            : 'DEAT';
        return `<span class="type-mark ${t}"><span class="type-dot"></span>${tipoLabel(t)}</span>`;
    }

    let toastTimer = null;
    function toast(message, kind) {
        let el = document.getElementById('gp-toast');
        if (!el) {
            el = document.createElement('div');
            el.id = 'gp-toast';
            el.setAttribute('role', 'status');
            el.setAttribute('aria-live', 'polite');
            document.body.appendChild(el);
        }
        el.textContent = String(message || '');
        el.className = kind ? `show ${kind}` : 'show';
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { el.className = ''; }, 3400);
    }

    function setProgress(pct) {
        let bar = document.getElementById('topProgress');
        if (!bar) {
            bar = document.createElement('div');
            bar.id = 'topProgress';
            document.body.appendChild(bar);
        }
        if (pct <= 0) {
            bar.style.opacity = '0';
            bar.style.width = '0%';
            return;
        }
        bar.style.opacity = '1';
        bar.style.width = `${Math.min(100, pct)}%`;
        if (pct >= 100) {
            setTimeout(() => {
                bar.style.opacity = '0';
                setTimeout(() => { bar.style.width = '0%'; }, 250);
            }, 220);
        }
    }

    function sbHeaders(extra) {
        return Object.assign({
            apikey: SUPABASE_KEY,
            Authorization: `Bearer ${SUPABASE_KEY}`
        }, extra || {});
    }

    function csvCell(v) {
        const s = String(v === null || v === undefined ? '' : v);
        return `"${s.replace(/"/g, '""')}"`;
    }

    function downloadText(filename, content, mime) {
        const blob = new Blob([content], { type: mime || 'text/plain;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function renderHeader(activeKey) {
        const el = document.getElementById('gp-header');
        if (!el) return;
        const path = window.location.pathname;
        const explorePaths = [
            '/efemerides', '/padrinhos', '/ligacoes', '/apelidos', '/timeline',
            '/family-tree', '/arvore', '/stats', '/index_pages', '/gedcom',
            '/favoritos', '/guia', '/about', '/validar', '/review'
        ];
        const key = activeKey || (
            path === '/' ? 'home' :
            path.startsWith('/batismos') ? 'batismos' :
            path.startsWith('/casamentos') ? 'casamentos' :
            path.startsWith('/obitos') ? 'obitos' :
            path.startsWith('/mapa') ? 'mapa' :
            path.startsWith('/cobertura') || path.startsWith('/freguesia') ? 'cobertura' :
            explorePaths.some(p => path.startsWith(p)) ? 'explorar' : ''
        );
        const links = [
            { key: 'home', href: '/', label: 'Pesquisa' },
            { key: 'batismos', href: '/batismos', label: 'Batismos' },
            { key: 'casamentos', href: '/casamentos', label: 'Casamentos' },
            { key: 'obitos', href: '/obitos', label: 'Óbitos' },
            { key: 'mapa', href: '/mapa', label: 'Mapa' },
            { key: 'cobertura', href: '/cobertura.html', label: 'Cobertura' }
        ];
        const isCurrent = (href) => {
            const base = href.split('#')[0];
            return path === base || (base.length > 1 && path.startsWith(base + '/'));
        };
        const exploreItems = [
            { href: '/efemerides', label: 'Efemérides', meta: 'Neste dia' },
            { href: '/padrinhos', label: 'Padrinhos e testemunhas', meta: 'Compadrio' },
            { href: '/ligacoes', label: 'Possíveis ligações', meta: 'Cruzar' },
            { href: '/apelidos', label: 'Apelidos', meta: 'Top 100' },
            { href: '/timeline', label: 'Linha do tempo', meta: 'Séculos' },
            { href: '/family-tree', label: 'Árvore genealógica', meta: 'Diagrama' }
        ];
        const dataItems = [
            { href: '/stats', label: 'Estatísticas', meta: 'Indicadores' },
            { href: '/index_pages.html', label: 'Livros e índices', meta: 'Digitarq' },
            { href: '/gedcom.html', label: 'Exportar GEDCOM', meta: 'CSV' },
            { href: '/favoritos', label: 'Caderno de favoritos', id: 'gp-fav-nav-link', meta: '' },
            { href: '/guia', label: 'Guia e glossário', meta: 'Ajuda' },
            { href: '/about', label: 'Sobre o projeto', meta: 'Fontes' }
        ];
        el.innerHTML = `
<header class="topbar">
    <div class="topbar-inner">
        <a href="/" class="brand">Genealogia <span>Portugal</span></a>
        <nav class="nav-links" id="gp-nav" aria-label="Navegação principal">
            ${links.map(l => `<a href="${l.href}" class="nav-link${key === l.key ? ' active' : ''}">${l.label}</a>`).join('')}
            <div class="nav-dropdown" id="gp-explore-dd">
                <button type="button" class="nav-dropdown-btn${key === 'explorar' ? ' active' : ''}" id="gp-explore-btn" aria-expanded="false" aria-haspopup="menu" aria-controls="gp-explore-menu">
                    <span>Explorar</span><span class="caret" aria-hidden="true">&#9662;</span>
                </button>
                <div class="nav-dropdown-menu" id="gp-explore-menu" role="menu">
                    <div class="nav-dropdown-group">
                        <div class="nav-dropdown-label">Explorar</div>
                        ${exploreItems.map(it => `<a href="${it.href}" class="nav-dropdown-item${isCurrent(it.href) ? ' active' : ''}" role="menuitem"><span>${it.label}</span><span class="nav-dropdown-item-meta">${it.meta}</span></a>`).join('')}
                    </div>
                    <div class="nav-dropdown-group">
                        <div class="nav-dropdown-label">Dados e ajuda</div>
                        ${dataItems.map(it => `<a href="${it.href}"${it.id ? ` id="${it.id}"` : ''} class="nav-dropdown-item${isCurrent(it.href) ? ' active' : ''}" role="menuitem"><span>${it.label}</span><span class="nav-dropdown-item-meta"${it.id ? ' id="gp-fav-nav-count"' : ''}>${it.meta}</span></a>`).join('')}
                    </div>
                </div>
            </div>
        </nav>
        <div style="display:flex;align-items:center;gap:10px;flex-shrink:0">
            <button type="button" class="qk-trigger" id="gp-qk-btn" aria-label="Pesquisa rápida">
                <span>Procurar...</span>
                <span class="qk-kbd">Ctrl K</span>
            </button>
            <a href="/#pesquisa" class="nav-cta">Pesquisar</a>
        </div>
        <button class="menu-toggle" type="button" id="gp-menu-btn" aria-label="Abrir menu" aria-expanded="false" aria-controls="gp-nav">&#9776;</button>
    </div>
</header>`;
        const btn = document.getElementById('gp-menu-btn');
        const nav = document.getElementById('gp-nav');
        if (btn && nav) {
            btn.addEventListener('click', () => {
                const open = nav.classList.toggle('open');
                btn.setAttribute('aria-expanded', String(open));
            });
        }
        const dd = document.getElementById('gp-explore-dd');
        const ddBtn = document.getElementById('gp-explore-btn');
        if (dd && ddBtn) {
            ddBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                const open = dd.classList.toggle('open');
                ddBtn.setAttribute('aria-expanded', String(open));
            });
            document.addEventListener('click', (e) => {
                if (!dd.contains(e.target)) {
                    dd.classList.remove('open');
                    ddBtn.setAttribute('aria-expanded', 'false');
                }
            });
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape' && dd.classList.contains('open')) {
                    dd.classList.remove('open');
                    ddBtn.setAttribute('aria-expanded', 'false');
                }
            });
        }
        const qkBtn = document.getElementById('gp-qk-btn');
        if (qkBtn) qkBtn.addEventListener('click', openQuickSearch);
        updateFavFooterCount();
    }

    function renderFooter() {
        const el = document.getElementById('gp-footer');
        if (!el) return;
        el.innerHTML = `
<footer class="site-footer">
    <div class="footer-inner">
        <div class="footer-brand">
            <a href="/" class="brand">Genealogia <span>Portugal</span></a>
            <p>Arquivo aberto de transcrição histórica dos registos paroquiais de Celorico da Beira, Trancoso e Pinhel (séculos XVI–XX).</p>
        </div>
        <div class="footer-cols">
            <div class="footer-col">
                <h4>Explorar</h4>
                <a href="/obitos">Óbitos</a>
                <a href="/efemerides">Neste dia na história</a>
                <a href="/padrinhos">Padrinhos e testemunhas</a>
                <a href="/ligacoes">Possíveis ligações</a>
                <a href="/family-tree">Árvore genealógica</a>
                <a href="/apelidos">Apelidos</a>
                <a href="/timeline">Linha do tempo</a>
            </div>
            <div class="footer-col">
                <h4>Dados</h4>
                <a href="/pessoas">Índice de pessoas</a>
                <a href="/favoritos" id="gp-fav-footer-link">Caderno de favoritos</a>
                <a href="/mapa">Mapa das freguesias</a>
                <a href="/cobertura.html">Cobertura</a>
                <a href="/stats">Estatísticas</a>
                <a href="/gedcom.html">Exportar GEDCOM</a>
            </div>
            <div class="footer-col">
                <h4>Projeto</h4>
                <a href="/guia">Guia e glossário</a>
                <a href="/index_pages.html">Livros e índices</a>
                <a href="/validar">Validação</a>
                <a href="/review.html">Revisão</a>
                <a href="/about">Sobre o projeto</a>
            </div>
        </div>
    </div>
    <div class="footer-bottom">
        <span>Fontes públicas: Digitarq / Arquivo Distrital da Guarda e Tombo.pt</span>
        <span>Atalho: <span class="mono">Ctrl+K</span> para pesquisa rápida · Confirme sempre no livro original.</span>
    </div>
</footer>`;
        updateFavFooterCount();
    }

    const FAV_KEY = 'gp_favoritos_v1';

    function readFavs() {
        try {
            const raw = localStorage.getItem(FAV_KEY);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
            return [];
        }
    }

    function writeFavs(list) {
        try {
            localStorage.setItem(FAV_KEY, JSON.stringify(list.slice(0, 500)));
        } catch (e) {}
        updateFavFooterCount();
        try {
            window.dispatchEvent(new CustomEvent('gp:favorites', { detail: { count: list.length } }));
        } catch (e) {}
    }

    function updateFavFooterCount() {
        const n = readFavs().length;
        const el = document.getElementById('gp-fav-footer-link');
        if (el) {
            el.textContent = n > 0 ? `Caderno de favoritos (${n})` : 'Caderno de favoritos';
        }
        const navCount = document.getElementById('gp-fav-nav-count');
        if (navCount) {
            navCount.textContent = n > 0 ? String(n) : '';
        }
    }

    const favorites = {
        getAll() { return readFavs(); },
        count() { return readFavs().length; },
        has(id) {
            const sid = String(id || '');
            return readFavs().some(item => String(item.id) === sid);
        },
        toggle(record) {
            if (!record || record.id === undefined || record.id === null) return false;
            const sid = String(record.id);
            const list = readFavs();
            const idx = list.findIndex(item => String(item.id) === sid);
            if (idx >= 0) {
                list.splice(idx, 1);
                writeFavs(list);
                return false;
            }
            list.unshift({
                id: record.id,
                nome: record.nome || '',
                sobrenome: record.sobrenome || '',
                tipo_registo: record.tipo_registo || 'DEAT',
                data_nascimento: record.data_nascimento || '',
                data_casamento: record.data_casamento || '',
                data_obito: record.data_obito || '',
                freguesia: record.freguesia || '',
                concelho: record.concelho || '',
                pai: record.pai || '',
                mae: record.mae || '',
                conjuge: record.conjuge || '',
                fonte: record.fonte || '',
                livro: record.livro_id || record.livro || '',
                pagina: record.pagina || '',
                nota: '',
                guardado_em: new Date().toISOString()
            });
            writeFavs(list);
            return true;
        },
        setNote(id, note) {
            const sid = String(id || '');
            const list = readFavs();
            const item = list.find(x => String(x.id) === sid);
            if (!item) return;
            item.nota = String(note || '').slice(0, 1000);
            writeFavs(list);
        },
        remove(id) {
            const sid = String(id || '');
            writeFavs(readFavs().filter(x => String(x.id) !== sid));
        },
        clear() {
            writeFavs([]);
        }
    };

    const QK_PAGES = [
        { label: 'Pesquisa principal', sub: 'Página inicial', href: '/#pesquisa' },
        { label: 'Caderno de favoritos', sub: 'Pessoas guardadas e exportação GEDCOM', href: '/favoritos' },
        { label: 'Neste dia na história', sub: 'Efemérides dos livros paroquiais', href: '/efemerides' },
        { label: 'Batismos', sub: 'Registos de nascimento e batismo', href: '/batismos' },
        { label: 'Casamentos', sub: 'Registos de matrimónio', href: '/casamentos' },
        { label: 'Óbitos', sub: 'Registos de óbito e idades', href: '/obitos' },
        { label: 'Padrinhos e testemunhas', sub: 'Redes de compadrio', href: '/padrinhos' },
        { label: 'Possíveis ligações', sub: 'Cruzar batismo, casamento e óbito', href: '/ligacoes' },
        { label: 'Guia e glossário antigo', sub: 'Grafias históricas e termos', href: '/guia' },
        { label: 'Árvore genealógica', sub: 'Diagrama hierárquico', href: '/family-tree' },
        { label: 'Apelidos', sub: 'Top 100 apelidos', href: '/apelidos' },
        { label: 'Mapa das freguesias', sub: 'Celorico, Trancoso e Pinhel', href: '/mapa' },
        { label: 'Cobertura por freguesia', sub: 'Totais e inventário de livros', href: '/cobertura.html' },
        { label: 'Linha do tempo', sub: 'Séculos e décadas', href: '/timeline' },
        { label: 'Estatísticas', sub: 'Indicadores do arquivo', href: '/stats' },
        { label: 'Exportar GEDCOM / CSV', sub: 'Gramps, MyHeritage e Excel', href: '/gedcom.html' },
        { label: 'Livros e índices', sub: 'Catálogo Digitarq', href: '/index_pages.html' },
        { label: 'Sobre o projeto', sub: 'Fontes e metodologia', href: '/about' }
    ];
    let qkCache = null;

    async function ensureQkData() {
        if (qkCache) return qkCache;
        try {
            const [mRes, aRes] = await Promise.all([fetch('/api/mapa'), fetch('/api/apelidos')]);
            const fregs = mRes.ok ? await mRes.json() : [];
            const apsJson = aRes.ok ? await aRes.json() : {};
            const aps = Array.isArray(apsJson.apelidos) ? apsJson.apelidos : [];
            qkCache = {
                fregs: (Array.isArray(fregs) ? fregs : []).map(f => ({
                    label: f.freguesia,
                    sub: `${f.concelho || ''} · ${formatNumber(f.count || 0)} registos`,
                    href: `/freguesia/${encodeURIComponent(f.freguesia)}`
                })),
                apelidos: aps.slice(0, 100).map(a => ({
                    label: a.nome,
                    sub: `${formatNumber(a.count || 0)} ocorrências`,
                    href: `/apelidos/${encodeURIComponent(a.nome)}`
                }))
            };
        } catch (e) {
            qkCache = { fregs: [], apelidos: [] };
        }
        return qkCache;
    }

    function ensureQkOverlay() {
        let ov = document.getElementById('gp-qk-overlay');
        if (ov) return ov;
        ov = document.createElement('div');
        ov.id = 'gp-qk-overlay';
        ov.className = 'qk-overlay';
        ov.setAttribute('role', 'dialog');
        ov.setAttribute('aria-modal', 'true');
        ov.setAttribute('aria-label', 'Pesquisa rápida');
        ov.innerHTML = `
<div class="qk-dialog">
    <div class="qk-input-row">
        <input type="search" id="gp-qk-input" class="qk-input" placeholder="Pesquisar pessoa, freguesia, apelido ou página..." autocomplete="off">
        <button type="button" class="btn btn-ghost btn-sm" id="gp-qk-close">Esc</button>
    </div>
    <div class="qk-results" id="gp-qk-results"></div>
    <div class="qk-foot">
        <span>Enter para pesquisar ou abrir</span>
        <span>↑ ↓ para navegar · Esc para fechar</span>
    </div>
</div>`;
        document.body.appendChild(ov);
        ov.addEventListener('click', e => { if (e.target === ov) closeQuickSearch(); });
        document.getElementById('gp-qk-close').addEventListener('click', closeQuickSearch);
        const inp = document.getElementById('gp-qk-input');
        inp.addEventListener('input', () => renderQuickResults(inp.value));
        inp.addEventListener('keydown', e => {
            const items = [...document.querySelectorAll('#gp-qk-results .qk-item')];
            const idx = items.findIndex(x => x.classList.contains('focused'));
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                if (!items.length) return;
                const next = (idx + 1) % items.length;
                items.forEach(x => x.classList.remove('focused'));
                items[next].classList.add('focused');
                items[next].scrollIntoView({ block: 'nearest' });
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                if (!items.length) return;
                const prev = idx <= 0 ? items.length - 1 : idx - 1;
                items.forEach(x => x.classList.remove('focused'));
                items[prev].classList.add('focused');
                items[prev].scrollIntoView({ block: 'nearest' });
            } else if (e.key === 'Enter') {
                e.preventDefault();
                const active = items[idx >= 0 ? idx : 0];
                if (active && active.href) window.location.href = active.href;
            }
        });
        return ov;
    }

    async function renderQuickResults(raw) {
        const box = document.getElementById('gp-qk-results');
        if (!box) return;
        const q = String(raw || '').trim();
        const ql = q.toLowerCase();
        const data = await ensureQkData();

        const groups = [];
        if (q) {
            groups.push({
                title: 'Pesquisar nos registos',
                items: [
                    { label: `Pesquisar "${q}" em todas as pessoas`, sub: 'Abrir pesquisa geral', href: `/?q=${encodeURIComponent(q)}#pesquisa` },
                    { label: `Pesquisar "${q}" em padrinhos/testemunhas`, sub: 'Redes de compadrio', href: `/padrinhos?q=${encodeURIComponent(q)}` }
                ]
            });
        }
        const fMatches = data.fregs.filter(x => !ql || x.label.toLowerCase().includes(ql) || x.sub.toLowerCase().includes(ql)).slice(0, q ? 6 : 4);
        if (fMatches.length) groups.push({ title: 'Freguesias', items: fMatches });

        const aMatches = data.apelidos.filter(x => !ql || x.label.toLowerCase().includes(ql)).slice(0, q ? 6 : 0);
        if (aMatches.length) groups.push({ title: 'Apelidos', items: aMatches });

        const pMatches = QK_PAGES.filter(x => !ql || x.label.toLowerCase().includes(ql) || x.sub.toLowerCase().includes(ql)).slice(0, q ? 5 : 6);
        if (pMatches.length) groups.push({ title: 'Páginas', items: pMatches });

        let first = true;
        box.innerHTML = groups.map(g => `
            <div class="qk-group-label">${escapeHtml(g.title)}</div>
            ${g.items.map(it => {
                const cls = first ? 'qk-item focused' : 'qk-item';
                first = false;
                return `<a class="${cls}" href="${escapeHtml(it.href)}">
                    <span>${escapeHtml(it.label)}</span>
                    <span class="qk-item-sub">${escapeHtml(it.sub)}</span>
                </a>`;
            }).join('')}
        `).join('');
    }

    function openQuickSearch() {
        const ov = ensureQkOverlay();
        ov.classList.add('open');
        const inp = document.getElementById('gp-qk-input');
        if (inp) {
            inp.value = '';
            renderQuickResults('');
            setTimeout(() => inp.focus(), 20);
        }
    }

    function closeQuickSearch() {
        const ov = document.getElementById('gp-qk-overlay');
        if (ov) ov.classList.remove('open');
    }

    document.addEventListener('keydown', e => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            const ov = document.getElementById('gp-qk-overlay');
            if (ov && ov.classList.contains('open')) closeQuickSearch();
            else openQuickSearch();
        } else if (e.key === 'Escape') {
            closeQuickSearch();
        }
    });

    function mountShell(activeKey) {
        renderHeader(activeKey);
        renderFooter();
    }

    function favButtonHtml(id, compact) {
        const saved = favorites.has(id);
        const cls = compact ? 'btn-text' : `btn ${saved ? 'btn-secondary' : 'btn-ghost'} btn-sm`;
        return `<button type="button" class="${cls}" data-gp-fav="${escapeHtml(id)}" aria-pressed="${saved}">${saved ? 'Guardado' : 'Guardar'}</button>`;
    }

    function bindFavButtons(container, getRows) {
        if (!container) return;
        container.querySelectorAll('[data-gp-fav]').forEach(btn => {
            btn.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                const id = btn.getAttribute('data-gp-fav');
                const rows = typeof getRows === 'function' ? getRows() : [];
                const rec = (Array.isArray(rows) ? rows : []).find(x => String(x.id) === String(id));
                if (!rec) return;
                const added = favorites.toggle(rec);
                btn.textContent = added ? 'Guardado' : 'Guardar';
                btn.setAttribute('aria-pressed', String(added));
                if (!btn.classList.contains('btn-text')) {
                    btn.className = `btn ${added ? 'btn-secondary' : 'btn-ghost'} btn-sm`;
                }
                toast(added ? 'Guardado no caderno de favoritos.' : 'Removido dos favoritos.', added ? 'success' : '');
            });
        });
    }

    window.GP = {
        SUPABASE_URL,
        SUPABASE_KEY,
        escapeHtml,
        safeUrl,
        sanitizeFilterTerm,
        formatNumber,
        formatDate,
        tipoLabel,
        tipoMark,
        toast,
        setProgress,
        sbHeaders,
        csvCell,
        downloadText,
        renderHeader,
        renderFooter,
        openQuickSearch,
        favorites,
        favButtonHtml,
        bindFavButtons,
        mountShell
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => {
            if (document.getElementById('gp-header')) renderHeader();
            if (document.getElementById('gp-footer')) renderFooter();
        });
    } else {
        if (document.getElementById('gp-header')) renderHeader();
        if (document.getElementById('gp-footer')) renderFooter();
    }
})();
