# Importar / cruzar a árvore do MyHeritage

Diagnóstico **read-only** entre um GEDCOM exportado do MyHeritage e a tabela
`pessoas` (registos paroquiais). Não escreve nada na base de dados: só produz
relatórios e planos de trabalho para decidires o que vale a pena juntar.

## 1. Exportar do MyHeritage

- **Árvore online:** gestão de árvores (*Manage trees*) → **Export to GEDCOM**.
- **Family Tree Builder (desktop):** File → Export → GEDCOM.
- O MyHeritage entrega um **.zip** com um `.ged` dentro (o script aceita os dois).

O GEDCOM leva nomes, datas, locais, notas, fontes e relações. As fotos são
ligações externas (`OBJE`/`FILE`) que **expiram** — dois exports, um com fotos e
outro sem, são iguais em tudo o resto.

## 2. Guardar e limpar

```bash
mkdir -p imports
mv ~/Downloads/myheritage*.zip imports/
chmod 600 imports/*
```

`imports/` e `*.ged` estão no `.gitignore` (o ficheiro contém pessoas vivas).

Antes de partilhar ou guardar uma cópia, remove contactos, fotos e os
identificadores do export:

```bash
python3 scripts/gedcom_sanitize.py imports/myheritage.ged
# -> imports/myheritage_publico.ged
# remove EMAIL, PHON, OBJE e FILE/_PROJECT_GUID/_EXPORTED_FROM_SITE_ID do cabeçalho

python3 scripts/gedcom_sanitize.py imports/myheritage.ged --sem-moradas
# remove também os blocos ADDR
```

Nomes, datas, relações e locais ficam intactos. O ficheiro gerado continua a
abrir no MyHeritage. **O sanitizador não esconde nomes de pessoas vivas** — para
partilhar um relatório usa a versão `relatorio_publico.*`; o GEDCOM em si é
sempre privado.

## 3. Correr o diagnóstico

```bash
# 1º resumo do ficheiro (sem rede)
python3 scripts/gedcom_diff.py imports/myheritage.zip --gedcom-only

# cruzamento com o Supabase (descarrega snapshot na 1ª vez e faz cache)
python3 scripts/gedcom_diff.py imports/myheritage.zip

# atualizar a BD mais tarde (ex.: após novos syncs)
python3 scripts/gedcom_diff.py imports/myheritage.zip --refresh-db

# usar um snapshot já guardado (offline)
python3 scripts/gedcom_diff.py imports/myheritage.zip --db-json output/gedcom_diff/db_snapshot.json

# só o relatório, sem os planos
python3 scripts/gedcom_diff.py imports/myheritage.zip --sem-plano
```

Saída em `output/gedcom_diff/` (tudo local, nada é enviado):

| Ficheiro | Para quê |
|---|---|
| `relatorio.csv` | versão completa, para uso local |
| `relatorio.html` | versão completa no browser, com filtros |
| `relatorio_publico.csv` / `.html` | **versão para partilhar**: pessoas potencialmente vivas ocultadas |
| `melhorias_arvore.csv` | sugestões de edição da árvore do MyHeritage |
| `sugestoes_bd.csv` / `.sql` | sugestões para a BD (só falecidos, staging) |
| `parentes_candidatos.csv` | irmãos, filhos e cônjuges encontrados na BD |
| `parentes_lote1.csv` | 1.º lote de parentes novos, confirmados e com data |
| `ligacoes_arvore.csv` | ligações em falta entre pessoas já existentes na árvore |
| `ligacoes_lote1.md` | checklist das ligações seguras para aplicar à mão |
| `ligacoes_ambiguas.csv` | nomes que existem mais do que uma vez na árvore |
| `duplicados_arvore.csv` | pares que parecem ser a mesma pessoa (fusão manual) |
| `db_snapshot.json` | cache da BD (não comitar) |

## 4. Como ler os baldes

| Balde | Score | Significado |
|---|---|---|
| `confirmado` | ≥ 65 | nome + data/freguesia/relações batem certo |
| `provavel` | 40–64 | vale a pena abrir o registo e confirmar à mão |
| `sem_match` | < 40 | ou não existe na BD, ou o nome é muito diferente |

A coluna **“o que juntar”** lista o que o GEDCOM tem e o registo da BD não tem
(ou tem diferente): datas em falta, locais, profissão, notas. Datas `ABT`/`BET`
são tratadas com tolerância — não aparecem como conflito.

O score combina: apelido (45), nome próprio (25), data de nascimento/óbito (20),
freguesia (10) e pai/mãe/cônjuge (6). Podes ver os motivos de cada match no
relatório. Um `confirmado` só o é quando o nome completo bate **e** há uma prova
independente (data, relação ou freguesia).

## 5. Privacidade

- O script só faz `SELECT` à Supabase; o GEDCOM nunca sai da máquina.
- `relatorio_publico.*` oculta quem pode estar vivo: sem óbito e nascido há
  menos de 100 anos, ou sem data nenhuma. Se um filho já nasceu há mais de 100
  anos, o pai/mãe também é considerado falecido.
- Nas linhas ocultadas desaparecem nome, datas, locais, relações e a referência
  ao registo da BD; fica só o balde e o score.
- `sugestoes_bd.*` só inclui pessoas com óbito no GEDCOM ou com registo
  histórico (≥ 100 anos) — nunca vivos.
- `melhorias_arvore.csv`, `parentes_candidatos.csv` e os ficheiros `ligacoes_*`
  são para uso local (têm nomes); não os publiques sem revisão.

## 6. Planos

### 6.1 Melhorar a árvore (`melhorias_arvore.csv`)

Uma linha por alteração sugerida:

| Coluna | Exemplo |
|---|---|
| `tipo` | `acrescentar`, `corrigir`, `verificar` |
| `campo` | `pai`, `mãe`, `nascimento`, `óbito`, `casamento`, `local`, `profissão`, `nome` |
| `valor_atual` / `valor_sugerido` | vazio → `Antonio dos Santos` |
| `confianca` | `confirmado` ou `provável` |
| `motivo` | “pai indicado no registo” |

Também assinala nomes com números (`Manuel 58 Lucas`), datas impossíveis
(óbito antes do nascimento, idade > 110) e datas que não foi possível ler.
O MyHeritage não tem importação de alterações por CSV: usa esta lista como
_checklist_ e edita à mão (ou usa o GEDCOM como base para uma árvore nova).

### 6.2 Melhorar a BD (`sugestoes_bd.csv` / `.sql`)

Só para `confirmado` e falecidos. Regras:

- `tipo=preencher` — o campo da BD está vazio e o GEDCOM tem valor;
- `tipo=conflito` — a BD já tem outro valor (não se sobrescreve nada);
- nunca inclui contactos, notas ou fotos.

O `.sql` cria uma tabela de staging `gedcom_sugestoes` e insere as sugestões
como `pendente`. **Não é executado** por este script. Depois de revisares,
aplicas campo a campo (há um exemplo comentado no fim do ficheiro).

### 6.3 Descobrir parentes (`parentes_candidatos.csv`)

Procura, nos 225 mil registos:

- **irmãos/irmãs** — mesmo pai, mesma mãe e mesma freguesia;
- **filhos/filhas** — registos em que a pessoa aparece como pai ou mãe;
- **cônjuges** — registos em que a pessoa aparece como cônjuge.

Só entram pessoas com apelido (um nome próprio isolado, como “Manoel”, gera
centenas de falsos positivos). Também ficam de fora:

- nomes repetidos da própria pessoa (são registos duplicados, não parentes);
- nomes que não são pessoas (“Viúva a 28-09-1745”, “Pobre mendigo”,
  “Egreja Católica”);
- variantes do mesmo parente em registos diferentes (fica o melhor registo,
  de preferência o nascimento).

As colunas `ja_na_arvore`, `vivo_provavel` e `confianca` ajudam a triagem.
Cada linha traz a freguesia, as datas e o motivo.

### 6.4 Ligações na árvore (`ligacoes_*`)

`ligacoes_arvore.csv` responde a outra pergunta: **que relações faltam entre
pessoas que já existem na árvore?** Junta duas fontes:

1. parentes que a BD associa a um registo já ligado a outra pessoa da árvore;
2. pai/mãe/cônjuge indicados no registo e que já existem na árvore.

Só propõe uma ligação quando o nome indicado corresponde a **uma única** pessoa
da árvore. Se houver várias (por exemplo, dezenas de “Maria”), a linha vai para
`ligacoes_ambiguas.csv` com todas as opções, para escolheres à mão.

`ligacoes_lote1.md` é a checklist do primeiro lote: só ligações `confirmado` e
sem conflitos, com o URL do registo no site e uma indicação de como identificar
a pessoa na árvore. Ligações com avisos (datas implausíveis, filho que já tem
outro pai, dois cônjuges candidatos) ficam no CSV com a coluna `verificar`
preenchida. O MyHeritage não importa alterações por CSV: marca as caixas à
medida que editas a árvore.

## 7. O que isto **não** faz

- Não escreve na BD nem cria pessoas novas automaticamente.
- Não importa fotos nem anexos do MyHeritage.
- A “árvore” do site é derivada dos registos paroquiais; as relações
  (`pai`/`mae`/`conjuge`) são nomes em texto, não IDs persistentes. Uma
  importação definitiva exige decidir a direção:
  - **MyHeritage → site:** enriquecer registos existentes com proveniência
    “MyHeritage”, ou guardar pessoas em falta numa camada separada.
  - **Site → MyHeritage:** exportar um GEDCOM por família/cluster (o
    `tools/archive/gedcom_export.py` atual exporta 1 indivíduo por registo de
    óbito, sem FAM — não serve para isto tal como está).

## Limitações práticas

- Nomes do MyHeritage podem ter apelidos de casada, alcunhas ou ordem diferente;
  o matcher usa variantes fonéticas históricas (`name_phonetics`) mas há casos
  que só se resolvem à vista.
- A BD tem **um registo por ato** (batismo/casamento/óbito), por isso a mesma
  pessoa pode aparecer em vários registos. O relatório mostra o melhor e conta
  quantos registos corresponderam.
- Pessoas nascidas há menos de ~100 anos podem não existir nos livros
  digitalizados — é normal caírem em `sem_match`.
- Os candidatos a parentes são sugestões: nomes comuns e OCR podem gerar
  falsos positivos. Confirma sempre no assento antes de editar a árvore.
