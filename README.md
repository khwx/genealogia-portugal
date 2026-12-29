# Genealogia Portugal

Pesquisa e exploração dos **livros paroquiais de Celorico da Beira, Trancoso e Pinhel** (batismos, casamentos e óbitos, séc. XVI–XX), com pesquisa fonética de nomes portugueses antigos, perfis de freguesia, árvores genealógicas e exportação GEDCOM.

**Site:** https://genealogia-portugal.vercel.app

## Arquivo atual
- **Base de dados pública (leitura):** 297.755 registos · 105 freguesias · 3 concelhos
  - **Celorico da Beira:** 126.056 registos (69.058 batismos · 21.293 casamentos · 35.705 óbitos)
  - **Trancoso:** 90.145 registos (50.773 batismos · 25.876 casamentos · 13.496 óbitos)
  - **Pinhel:** 81.554 registos (52.321 batismos · 20.183 casamentos · 9.050 óbitos)
- **Tipos:** Batismos (`BIRT`), Casamentos (`MARR`) e Óbitos (`DEAT`)

## Páginas disponíveis
- `/` — Pesquisa principal e apresentação do projeto
- `/batismos`, `/casamentos`, `/obitos` — Arquivos dedicados por tipo de assento
- `/pessoas` e `/pessoa/:id` — Pesquisa avançada (nome, tipo, concelho, freguesia, anos) e ficha completa com **cópia de citação**, **impressão** e **exportação GEDCOM**
- `/freguesia/:nome` — Perfil de freguesia (totais, séculos, mapa, top apelidos e amostra de registos)
- `/favoritos` — Caderno pessoal de investigação (localStorage) com notas e exportação conjunta em GEDCOM/CSV
- `/efemerides` — Registos históricos ocorridos no mesmo dia e mês em séculos passados
- `/padrinhos` — Pesquisa de padrinhos, madrinhas e testemunhas
- `/ligacoes` — Possíveis ligações entre batismo, casamento e óbito
- `/guia` — Testador interativo de variantes fonéticas e glossário de termos antigos
- `/mapa`, `/cobertura.html`, `/apelidos`, `/timeline`, `/stats` — Visualizações geográficas, inventário, onomástica e estatísticas
- `/family-tree` e `/arvore/:id` — Árvore genealógica D3
- `/gedcom.html`, `/index_pages.html`, `/about` — Exportação, catálogo Digitarq e metodologia
- `Ctrl+K` / `Cmd+K` — Pesquisa rápida global em todas as páginas
- `/sitemap.xml` e `/robots.txt` — Indexação SEO dinâmica

## Arquitetura web
Aplicação **Node.js + Express + Nunjucks**, preparada para a Vercel através de `api/index.js` e `vercel.json`:

```text
server.js            Servidor Express, rotas de páginas, API e sitemap dinâmico
api/index.js         Entrypoint serverless para a Vercel (module.exports = app)
utils/               namePhonetics.js (variantes fonéticas e Soundex PT)
public/              CSS unificado (archive.css), JS partilhado (archive.js), favicon e manifest
templates/           Templates HTML/Nunjucks (inclui 404.html)
data/                Snapshot de agregados (aggregates_data.json)
parish_coords.json   Coordenadas das freguesias
```

## Desenvolvimento local
```bash
git clone https://github.com/khwx/genealogia-portugal.git
cd genealogia-portugal
npm install
cp .env.example .env
npm run dev      # http://localhost:3000
npm run build    # verifica sintaxe de server.js e utils/namePhonetics.js
```

## Variáveis de ambiente (Vercel)
- `APP_URL` — URL público de produção (usado em `/sitemap.xml` e `/robots.txt`)
- `SUPABASE_URL` e `SUPABASE_KEY` — Opcionais (usa por defeito a leitura pública do arquivo)
- `SUPABASE_SECRET_KEY` e `ADMIN_WRITE_TOKEN` — Necessárias apenas se quiser ativar as rotas de escrita/validação (`/api/validar` e `PATCH /api/livros/:livroId`)

## Segurança
- `.env` e `node_modules/` nunca são enviados para o GitHub
- Rotas de escrita protegidas por `SUPABASE_SECRET_KEY` + `ADMIN_WRITE_TOKEN` (desativadas por defeito se não configuradas)
- Fontes 100% históricas de arquivo público (Digitarq / Arquivo Distrital da Guarda e Tombo.pt)
