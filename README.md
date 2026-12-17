# Árvore Genealógica de Portugal

Pesquisa e exploração dos **livros paroquiais de Celorico da Beira, Trancoso e Pinhel** (batismos, casamentos e óbitos, séc. XVII–XX) com transcrição automática de manuscritos e árvore genealógica interativa.

🌐 **Site:** https://genealogia-portugal.vercel.app

## Estado atual (6 dez 2026)
- **Base de dados:** 225 139 registos — Celorico da Beira 126 056 · Trancoso 90 100 · Pinhel 8 983
- **Celorico da Beira:** óbitos, batismos e casamentos completos ✔
- **Trancoso:** 90 100 registos sincronizados (DEAT 13 451 · BIRT 50 773 · MARR 25 876) ✔
- **Pinhel:** DEAT 13 347/13 347 ✔ · BIRT 26 276/33 103 (79%) · MARR 7 061/10 442 (68%) — em curso

## Como funciona
1. **HTR** (`output/workers/`) — descarrega páginas do [Digitarq](https://digitarq.arquivos.pt), transcreve com a API Gemini e grava JSON em `output/htr_text*/` (workers por tipo e concelho: `deat_tcs.py`, `birt_tcs.py`, `marr_tcs.py` com `--codigo tcs|pnh`)
2. **Sync** (`sync_htr_supabase.py`) — envia os registos para o Supabase (tabela `pessoas`); `CONCELHO=Pinhel`/`Trancoso` escolhe a tabela/estado de sync. Casamentos geram 2 registos (noivo + noiva) cruzados em `conjuge`
3. **Web** (`api/index.py` + `templates/`) — Flask no Vercel: pesquisa, batismos, casamentos, árvore D3, mapa, cobertura. Agregados (mapa, séculos, apelidos) são pré-calculados por `scripts/build_aggregates.py` para evitar varrer a tabela em cada pedido
4. **Guardian autónomo** (`scripts/watch_deat_tcs.sh`, parametrizado por `TIPO`/`CONCELHO_CODIGO`) — mantém cada worker a correr 24/7: relança se cair, respeita o teto diário das chaves Gemini, descansa 8h quando a fila esgota e regista o estado em `output/daily_logs/`

## Cruzar com a tua árvore do MyHeritage
Exporta o GEDCOM e corre `python3 scripts/gedcom_diff.py imports/myheritage.zip`. Gera um relatório **read-only** (`output/gedcom_diff/relatorio.{csv,html}`) com os registos confirmados, prováveis e sem correspondência, o que há a juntar, uma versão pública com pessoas vivas ocultadas e vários planos de trabalho: melhorias da árvore, sugestões para a BD (só falecidos), parentes candidatos e as ligações em falta entre pessoas que já estão na árvore, com um primeiro lote em checklist. Antes de partilhar, limpa contactos/fotos com `python3 scripts/gedcom_sanitize.py`. Passo a passo em **[docs/IMPORT_MYHERITAGE.md](docs/IMPORT_MYHERITAGE.md)**.

## Estrutura
```
api/            Flask (rotas + API REST sobre o Supabase)
templates/      Páginas HTML (pesquisa, batismos, árvore, mapa, …)
index.html      Página inicial
scripts/        Testes, scanners de segredos, utilitários (get_images, gen_arquivo_refs, watch_deat_tcs, …)
output/workers/ Workers de transcrição HTR por tipo de registo
output/htr_text*/ JSON transcritos por página (file_id.json) — o "data warehouse" do pipeline (`htr_text/` Celorico, `htr_text_tcs/` Trancoso, `htr_text_pnh/` Pinhel)
tests/          Testes unitários (corridos por scripts/run_tests.sh)
migrations/     SQL do Supabase (tabela pessoas + RLS)
tools/archive/  Scripts exploratórios antigos (histórico, fora de uso)
docs/           PROGRESS.md (diário do bot), planos e documentação
```

## Desenvolvimento local
```bash
git clone https://github.com/khwx/genealogia-portugal.git
cd genealogia-portugal
pip install -r requirements.txt
cp .env.example .env   # preencher com valores próprios (Supabase + Gemini)
bash scripts/run_tests.sh   # tem de dar ALL TESTS PASSED
```

Queres ajudar? Lê **[CONTRIBUTING.md](CONTRIBUTING.md)** — cada colaborador usa a sua própria base de dados gratuita; ninguém precisa de acesso à nossa.

## Segurança
- `.env` nunca é comitado (o CI bloqueia PRs com segredos)
- Supabase com Row Level Security: leitura pública, escrita só com chave de serviço
- Dados 100% históricos (arquivos públicos) — sem dados de pessoas vivas
