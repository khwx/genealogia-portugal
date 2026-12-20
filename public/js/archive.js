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
        const key = activeKey || (
            path === '/' ? 'home' :
            path.startsWith('/batismos') ? 'batismos' :
            path.startsWith('/casamentos') ? 'casamentos' :
            path.startsWith('/mapa') ? 'mapa' :
            path.startsWith('/cobertura') ? 'cobertura' : ''
        );
        const links = [
            { key: 'home', href: '/', label: 'Pesquisa' },
            { key: 'batismos', href: '/batismos', label: 'Batismos' },
            { key: 'casamentos', href: '/casamentos', label: 'Casamentos' },
            { key: 'mapa', href: '/mapa', label: 'Mapa' },
            { key: 'cobertura', href: '/cobertura.html', label: 'Cobertura' }
        ];
        el.innerHTML = `
<header class="topbar">
    <div class="topbar-inner">
        <a href="/" class="brand">Genealogia <span>Portugal</span></a>
        <nav class="nav-links" id="gp-nav" aria-label="Navegação principal">
            ${links.map(l => `<a href="${l.href}" class="nav-link${key === l.key ? ' active' : ''}">${l.label}</a>`).join('')}
        </nav>
        <a href="/#pesquisa" class="nav-cta">Pesquisar registos</a>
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
                <a href="/pessoas">Pessoas</a>
                <a href="/family-tree">Árvore genealógica</a>
                <a href="/apelidos">Apelidos</a>
                <a href="/timeline">Linha do tempo</a>
            </div>
            <div class="footer-col">
                <h4>Dados</h4>
                <a href="/mapa">Mapa das freguesias</a>
                <a href="/cobertura.html">Cobertura</a>
                <a href="/stats">Estatísticas</a>
                <a href="/gedcom.html">Exportar GEDCOM</a>
            </div>
            <div class="footer-col">
                <h4>Projeto</h4>
                <a href="/index_pages.html">Livros e índices</a>
                <a href="/validar">Validação</a>
                <a href="/review.html">Revisão</a>
                <a href="/about">Sobre o projeto</a>
            </div>
        </div>
    </div>
    <div class="footer-bottom">
        <span>Fontes públicas: Digitarq / Arquivo Distrital da Guarda e Tombo.pt</span>
        <span>Transcrições automáticas sujeitas a revisão — confirme sempre no livro original.</span>
    </div>
</footer>`;
    }

    function mountShell(activeKey) {
        renderHeader(activeKey);
        renderFooter();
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
