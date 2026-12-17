#!/usr/bin/env python3
"""
Diagnóstico de um GEDCOM (ex.: export do MyHeritage) contra a base `pessoas`.

Lê o ficheiro .ged (ou .zip), extrai indivíduos/famílias e cruza cada pessoa
com os registos paroquiais do Supabase usando nome (com variantes fonéticas
históricas de `name_phonetics`), datas (tolerância de anos), freguesia e
relações (pai/mãe/cônjuge). Produz:

  - output/gedcom_diff/relatorio.csv   (para Excel/Sheets)
  - output/gedcom_diff/relatorio.html  (filtro por balde/nome)

Não escreve nada na base de dados: é 100% read-only.

Uso:
    python3 scripts/gedcom_diff.py imports/myheritage.ged
    python3 scripts/gedcom_diff.py imports/myheritage.zip --refresh-db
    python3 scripts/gedcom_diff.py imports/myheritage.ged --gedcom-only
    python3 scripts/gedcom_diff.py imports/myheritage.ged --db-json snapshot.json

O snapshot da BD fica em cache (output/gedcom_diff/db_snapshot.json); usa
--refresh-db para o atualizar. Sem rede, --gedcom-only resume só o ficheiro.
"""
from __future__ import annotations

import argparse
import csv
import html
import io
import json
import os
import re
import sys
import time
import unicodedata
import zipfile
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import name_phonetics
except Exception:  # pragma: no cover - módulo é local, mas nunca bloquear
    name_phonetics = None

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------
DB_COLS = (
    "id,nome,sobrenome,pai,mae,conjuge,data_nascimento,data_obito,"
    "data_casamento,freguesia,tipo_registo,profissao,naturalidade"
)
PAGE = 1000

BUCKET_OK = "confirmado"
BUCKET_MAYBE = "provavel"
BUCKET_NONE = "sem_match"
SCORE_OK = 65
SCORE_MAYBE = 40

PARTICLES = {
    "da", "de", "do", "das", "dos", "d", "e", "del", "della", "di",
    "du", "la", "le", "van", "von", "y", "no", "na", "nos", "nas",
}

# Registos de OCR que não identificam ninguém (não devem "apanhar" matches).
JUNK_NAME_RE = re.compile(
    r"anonym|an[oô]nim|desconhecid|ileg[ií]vel|sem\s+nome|\(no\.?|\bno\.?\s*\d|\d\s*\)",
    re.IGNORECASE,
)

MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
    "JANUARY": 1, "FEBRUARY": 2, "MARCH": 3, "APRIL": 4, "JUNE": 6,
    "JULY": 7, "AUGUST": 8, "SEPTEMBER": 9, "OCTOBER": 10,
    "NOVEMBER": 11, "DECEMBER": 12,
}

EVENT_TAGS = {
    "BIRT", "CHR", "BAPM", "DEAT", "BURI", "CREM", "MARR", "DIV",
    "RESI", "OCCU", "PROB", "WILL", "ADOP", "EMIG", "IMMI",
}

# ---------------------------------------------------------------------------
# Normalização (cacheada)
# ---------------------------------------------------------------------------
@lru_cache(maxsize=200_000)
def _norm(text: str | None) -> str:
    if not text:
        return ""
    if name_phonetics:
        return name_phonetics.normalize_token(text)
    nfkd = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in nfkd if not unicodedata.combining(c)).lower())


@lru_cache(maxsize=200_000)
def _soundex(word: str) -> str:
    if not word:
        return "0000"
    if name_phonetics:
        return name_phonetics.soundex_pt(word)
    return _norm(word)[:4].ljust(4, "0")


@lru_cache(maxsize=200_000)
def _variants_norm(token: str) -> frozenset[str]:
    if not name_phonetics or not token:
        return frozenset([_norm(token)])
    return frozenset(_norm(v) for v in name_phonetics.get_token_variants(token) if v)


@lru_cache(maxsize=500_000)
def token_eq(a: str, b: str) -> bool:
    """Igualdade tolerante, mas conservadora, entre dois tokens de nome.

    Aceita: igualdade, variantes históricas conhecidas e grafias muito próximas
    com o mesmo código Soundex (ex.: Silva/Sylva, Conceição/Conceiçam).
    Rejeita: Soundex igual mas palavras diferentes (Pichel/Paschoal) e pares
    masculino/feminino do mesmo nome (Antonio/Antonia).
    """
    if not a or not b:
        return False
    # Números/sufixos ("3", "74)") não são nomes e o Soundex dá-lhes "0000".
    if not re.search(r"[a-z]", a) or not re.search(r"[a-z]", b):
        return False
    if a == b:
        return True
    if b in _variants_norm(a) or a in _variants_norm(b):
        return True
    # Antonia/Antonio, Francisco/Francisca, Maria/Mario… são pessoas distintas.
    if len(a) == len(b) and a[:-1] == b[:-1] and {a[-1], b[-1]} == {"a", "o"}:
        return False
    if b == a + "a" or a == b + "a":
        return False
    if _soundex(a) != _soundex(b):
        return False
    ratio = SequenceMatcher(None, a, b).ratio()
    if ratio >= 0.85:
        return True
    # Variantes ortográficas curtas com a mesma terminação (Silva/Sylva).
    return abs(len(a) - len(b)) <= 1 and a[-1] == b[-1]


def name_tokens(text: str | None) -> list[str]:
    """Tokens normalizados de um nome, sem partículas (da/de/do...) nem números."""
    if not text:
        return []
    raw = re.split(r"[\s,/]+", text)
    out = []
    for r in raw:
        n = _norm(r)
        if n and n not in PARTICLES and re.search(r"[a-z]", n):
            out.append(n)
    return out


def overlap_stats(tokens_a: list[str], tokens_b: list[str]) -> tuple[float, float, int]:
    """(recall, precision, matched) do emparelhamento greedy entre dois nomes."""
    if not tokens_a or not tokens_b:
        return 0.0, 0.0, 0
    used: set[int] = set()
    matched = 0
    for a in tokens_a:
        for i, b in enumerate(tokens_b):
            if i in used:
                continue
            if token_eq(a, b):
                used.add(i)
                matched += 1
                break
    return matched / len(tokens_a), matched / len(tokens_b), matched


def overlap_ratio(tokens_a: list[str], tokens_b: list[str]) -> float:
    """Fração de tokens emparelhados (greedy) sobre o maior dos conjuntos."""
    if not tokens_a or not tokens_b:
        return 0.0
    rec, prec, _ = overlap_stats(tokens_a, tokens_b)
    return max(rec, prec)


# ---------------------------------------------------------------------------
# Parser GEDCOM 5.5.1 (subconjunto suficiente para diagnóstico)
# ---------------------------------------------------------------------------
_XREF_RE = re.compile(r"^@[^@]+@$")


def _decode_gedcom(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _parse_record_lines(text: str) -> list[dict[str, Any]]:
    """Divide o GEDCOM em registos de nível 0, guardando as linhas filhas."""
    records: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        m = re.match(r"^\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        level = int(m.group(1))
        rest = m.group(2).strip()
        if not rest:
            continue
        parts = rest.split(" ", 1)
        tag = parts[0]
        value = parts[1] if len(parts) > 1 else ""
        xref = None
        # "0 @I1@ INDI" → xref=@I1@, tag=INDI
        if _XREF_RE.match(tag):
            xref = tag
            if value:
                sub = value.split(" ", 1)
                tag = sub[0]
                value = sub[1] if len(sub) > 1 else ""
        if level == 0:
            cur = {"xref": xref, "type": tag, "value": value, "lines": []}
            records.append(cur)
        elif cur is not None:
            cur["lines"].append((level, tag, value))
    return records


def _event_blocks(lines: list[tuple[int, str, str]]) -> dict[str, list[dict[str, Any]]]:
    """Agrupa eventos (BIRT/DEAT/MARR/...) com os filhos DATE/PLAC/ADDR."""
    events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    cur_tag = None
    cur: dict[str, Any] | None = None
    for level, tag, value in lines:
        if level == 1:
            cur = None
            if tag in EVENT_TAGS:
                cur = {"date": None, "place": None, "addr": None, "value": value}
                events[tag].append(cur)
                cur_tag = tag
            else:
                cur_tag = None
        elif level >= 2 and cur is not None:
            if tag == "DATE":
                cur["date"] = value
            elif tag == "PLAC":
                cur["place"] = value
            elif tag == "ADDR":
                cur["addr"] = value
    return events


def _split_name(value: str) -> tuple[str, str]:
    """'João /Silva/' → ('João', 'Silva')."""
    m = re.match(r"^(.*?)/\s*(.*?)\s*/", value or "")
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return (value or "").strip(), ""


def parse_gedcom_date(value: str | None) -> dict[str, Any] | None:
    """Interpreta datas GEDCOM comuns: '15 JAN 1864', 'ABT 1864', 'BET 1850 AND 1860'."""
    if not value:
        return None
    s = re.sub(r"@#[A-Z]+@\s*", "", value.strip()).strip()
    if not s:
        return None
    out: dict[str, Any] = {"raw": value.strip(), "qualifier": None, "year": None,
                           "month": None, "day": None, "year2": None}
    upper = s.upper()
    for q in ("ABT", "CAL", "EST", "BEF", "AFT"):
        if upper.startswith(q):
            out["qualifier"] = q
            s = s[len(q):].strip()
            upper = s.upper()
            break
    m = re.match(r"BET\s+(.+?)\s+AND\s+(.+)$", s, re.IGNORECASE)
    if m:
        a, b = parse_gedcom_date(m.group(1)), parse_gedcom_date(m.group(2))
        if a and b:
            out.update(qualifier="BET", year=a["year"], year2=b["year"],
                       month=a["month"], day=a["day"])
            return out
        return None
    m = re.search(r"\b(\d{3,4})\b", s)
    if not m:
        return None
    out["year"] = int(m.group(1))
    month = None
    for tok in re.split(r"[\s/-]+", s.upper()):
        if tok in MONTHS:
            month = MONTHS[tok]
            break
        if tok.isdigit() and len(tok) <= 2 and month is None:
            n = int(tok)
            if 1 <= n <= 12 and n != out["year"]:
                month = n
    out["month"] = month
    dm = re.match(r"^(\d{1,2})\b", s)
    if dm:
        d = int(dm.group(1))
        if 1 <= d <= 31:
            out["day"] = d
    return out


def _fmt_date(d: dict[str, Any] | None) -> str:
    if not d:
        return ""
    if d.get("year") and d.get("month") and d.get("day"):
        return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"
    if d.get("year") and d.get("month"):
        return f"{d['year']:04d}-{d['month']:02d}"
    if d.get("year"):
        prefix = f"{d['qualifier']} " if d.get("qualifier") in ("ABT", "BEF", "AFT") else ""
        return f"{prefix}{d['year']}"
    return d.get("raw", "")


def parse_gedcom(data: bytes | str) -> dict[str, Any]:
    """Devolve {'individuos': [...], 'familias': {...}, 'meta': {...}}."""
    text = _decode_gedcom(data) if isinstance(data, bytes) else data
    records = _parse_record_lines(text)

    individuals: dict[str, dict[str, Any]] = {}
    families: dict[str, dict[str, Any]] = {}
    meta: dict[str, Any] = {"charset": None, "source": None}

    for rec in records:
        if rec["type"] != "HEAD":
            continue
        for level, tag, value in rec["lines"]:
            if level == 1 and tag == "CHAR" and value:
                meta["charset"] = value
            if level == 1 and tag == "SOUR" and value:
                meta["source"] = meta["source"] or value

    for rec in records:
        xref = rec["xref"]
        if not xref:
            continue
        if rec["type"] == "INDI":
            ind: dict[str, Any] = {
                "id": xref, "nomes": [], "given": "", "surname": "",
                "sex": "", "events": defaultdict(list), "famc": [], "fams": [],
                "notas": [], "fontes": [], "uid": "", "casamentos": [],
            }
            cur_note: list[str] | None = None
            for level, tag, value in rec["lines"]:
                if level == 1:
                    cur_note = None
                    if tag == "NAME":
                        ind["nomes"].append(value)
                        g, s = _split_name(value)
                        if not ind["given"] and g:
                            ind["given"], ind["surname"] = g, s
                    elif tag == "SEX":
                        ind["sex"] = value.strip().upper()
                    elif tag == "FAMC":
                        ind["famc"].append(value.strip())
                    elif tag == "FAMS":
                        ind["fams"].append(value.strip())
                    elif tag == "_UID":
                        ind["uid"] = value.strip()
                    elif tag in ("NOTE", "TEXT"):
                        cur_note = [value] if value else []
                        ind["notas"].append("".join(cur_note) if cur_note else "")
                    elif tag == "SOUR" and value:
                        ind["fontes"].append(value.strip())
                elif level == 2 and cur_note is not None:
                    if tag == "CONT":
                        cur_note.append("\n" + value)
                        ind["notas"][-1] = "".join(cur_note)
                    elif tag == "CONC":
                        cur_note.append(value)
                        ind["notas"][-1] = "".join(cur_note)
                elif level == 2 and tag == "DATE" and ind["events"]:
                    pass  # eventos tratados abaixo
            ind["events"] = _event_blocks(rec["lines"])
            ind["nome"] = " ".join(x for x in (ind["given"], ind["surname"]) if x) or \
                (ind["nomes"][0] if ind["nomes"] else xref)
            individuals[xref] = ind

        elif rec["type"] == "FAM":
            fam: dict[str, Any] = {"id": xref, "husband": None, "wife": None,
                                   "children": [], "events": defaultdict(list)}
            for level, tag, value in rec["lines"]:
                if level == 1:
                    if tag == "HUSB":
                        fam["husband"] = value.strip()
                    elif tag == "WIFE":
                        fam["wife"] = value.strip()
                    elif tag == "CHIL":
                        fam["children"].append(value.strip())
            fam["events"] = _event_blocks(rec["lines"])
            families[xref] = fam

    _link_families(individuals, families)
    return {"individuos": list(individuals.values()), "familias": families, "meta": meta}


def _person_name(individuals: dict[str, dict[str, Any]], xref: str | None) -> str:
    if not xref:
        return ""
    ind = individuals.get(xref)
    return ind["nome"] if ind else ""


def _link_families(individuals: dict[str, dict[str, Any]],
                   families: dict[str, dict[str, Any]]) -> None:
    """Preenche pai/mãe/cônjuges/filhos em cada indivíduo."""
    for ind in individuals.values():
        ind["pai"] = ""
        ind["mae"] = ""
        ind["conjuges"] = []
        ind["filhos"] = []
        ind["casamentos"] = []
        for famc in ind.get("famc", []):
            fam = families.get(famc)
            if not fam:
                continue
            ind["pai"] = ind["pai"] or _person_name(individuals, fam.get("husband"))
            ind["mae"] = ind["mae"] or _person_name(individuals, fam.get("wife"))
        for fams in ind.get("fams", []):
            fam = families.get(fams)
            if not fam:
                continue
            for ev in fam.get("events", {}).get("MARR", []):
                ind["casamentos"].append({"date": ev.get("date"), "place": ev.get("place")})
            spouse_xref = fam["wife"] if fam.get("husband") == ind["id"] else fam.get("husband")
            spouse = _person_name(individuals, spouse_xref)
            if spouse and spouse not in ind["conjuges"]:
                ind["conjuges"].append(spouse)
            for child in fam.get("children", []):
                name = _person_name(individuals, child)
                if name and name not in ind["filhos"]:
                    ind["filhos"].append(name)


# ---------------------------------------------------------------------------
# Datas da BD (YYYY-MM-DD)
# ---------------------------------------------------------------------------
def _db_year(value: str | None) -> int | None:
    if not value:
        return None
    m = re.search(r"\b(\d{4})\b", str(value))
    return int(m.group(1)) if m else None


def _first_year(ind: dict[str, Any], tags: Iterable[str]) -> int | None:
    for tag in tags:
        for ev in ind["events"].get(tag, []):
            d = parse_gedcom_date(ev.get("date"))
            if d and d.get("year"):
                return d["year"]
    return None


def _event_date(ind: dict[str, Any], tag: str) -> dict[str, Any] | None:
    for ev in ind["events"].get(tag, []):
        d = parse_gedcom_date(ev.get("date"))
        if d:
            return d
    return None


def _first_marriage(ind: dict[str, Any]) -> dict[str, Any] | None:
    for ev in ind.get("casamentos", []):
        d = parse_gedcom_date(ev.get("date"))
        if d:
            return d
    return None


def _marriage_place(ind: dict[str, Any]) -> str:
    for ev in ind.get("casamentos", []):
        if ev.get("place"):
            return ev["place"]
    return ""


def _event_place(ind: dict[str, Any], tags: Iterable[str]) -> str:
    for tag in tags:
        for ev in ind["events"].get(tag, []):
            if ev.get("place"):
                return ev["place"]
    return ""


def _first_event_date(ind: dict[str, Any], tags: Iterable[str]) -> dict[str, Any] | None:
    for tag in tags:
        d = _event_date(ind, tag)
        if d:
            return d
    return None


# ---------------------------------------------------------------------------
# Privacidade: quem pode estar vivo?
# ---------------------------------------------------------------------------
def is_living_person(ind: dict[str, Any], individuals_by_id: dict[str, Any] | None = None,
                     current_year: int | None = None) -> bool:
    """Heurística conservadora: sem óbito e nascido há menos de 100 anos (ou sem data).

    Se um filho já nasceu há mais de 100 anos, o pai/mãe também já faleceu.
    """
    current_year = current_year or time.localtime().tm_year
    cutoff = current_year - 100
    if _first_year(ind, ("DEAT", "BURI")):
        return False
    birth = _first_year(ind, ("BIRT", "CHR", "BAPM"))
    if birth and birth <= cutoff:
        return False
    if individuals_by_id:
        by_name = {p["nome"]: p for p in individuals_by_id.values()}
        for child_name in ind.get("filhos", []):
            child = by_name.get(child_name)
            if child:
                child_birth = _first_year(child, ("BIRT", "CHR", "BAPM"))
                if child_birth and child_birth <= cutoff:
                    return False
    return True


def public_rows(rows: list[dict[str, Any]], individuals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cópia do relatório própria para partilhar: esconde pessoas que podem estar vivas."""
    by_id = {p["id"]: p for p in individuals}
    living = {pid for pid, p in by_id.items() if is_living_person(p, by_id)}
    out: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        if r["gedcom_id"] in living:
            r["vivo"] = True
            r["nome"] = "Privado"
            for key in ("nascimento", "falecimento", "local", "pai_ged", "mae_ged",
                        "conjuge_ged", "a_juntar", "db_id", "db_nome", "db_nasc",
                        "db_obito", "db_casamento", "db_freguesia", "db_pai",
                        "db_mae", "db_conjuge", "db_profissao", "db_naturalidade"):
                r[key] = ""
            r["motivos"] = "pessoa potencialmente viva — dados ocultados"
            r["alternativas"] = []
        else:
            r["vivo"] = False
        out.append(r)
    return out


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def date_score(ged_year: int | None, db_year: int | None) -> int:
    """0..20 (negativo em conflito forte)."""
    if not ged_year or not db_year:
        return 0
    diff = abs(ged_year - db_year)
    if diff == 0:
        return 20
    if diff <= 1:
        return 18
    if diff <= 2:
        return 15
    if diff <= 5:
        return 9
    if diff <= 10:
        return 3
    return -20


def _db_name_parts(rec: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Devolve (tokens do nome próprio, tokens do apelido) para um registo."""
    given = name_tokens(rec.get("nome"))
    surname = name_tokens(rec.get("sobrenome"))
    if not surname and len(given) > 1:
        surname = [given[-1]]
        given = given[:-1]
    # Em muitos registos `nome` já inclui o apelido; não contar duas vezes.
    if surname:
        given = [g for g in given if not any(token_eq(g, s) for s in surname)]
    return given, surname


def is_junk_record(rec: dict[str, Any]) -> bool:
    """Registos de OCR que não identificam ninguém não devem gerar matches."""
    raw = f"{rec.get('nome') or ''} {rec.get('sobrenome') or ''}".strip()
    if not re.search(r"[A-Za-zÀ-ÿ]", raw):
        return True
    return bool(JUNK_NAME_RE.search(raw))


def _ged_name_parts(ind: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(nome próprio, apelido) do GEDCOM.

    Muitos exports do MyHeritage escrevem o nome todo na parte antes de `//`
    (ex.: `Maria dos Anjos //`); nesse caso o último token faz de apelido.
    """
    given = name_tokens(ind.get("given"))
    surname = name_tokens(ind.get("surname"))
    if not surname:
        toks = name_tokens(ind.get("nome"))
        if len(toks) > 1:
            surname, given = [toks[-1]], toks[:-1]
    return given, surname


def _relation_compatible(ged_name: str | None, db_name: str | None) -> bool:
    """Nomes de pai/mãe/cônjuge compatíveis, com o nome próprio como âncora.

    Sem esta âncora, "Manuel Martins" e "Mathias Martins" ou "Maria Adelaide
    Cordeiro" e "Maria Joaquina" passariam só por partilharem um apelido.
    """
    a, b = name_tokens(ged_name), name_tokens(db_name)
    if len(a) < 2 or len(b) < 2:
        return False
    if not token_eq(a[0], b[0]):
        return False
    rec, prec, _ = overlap_stats(a, b)
    if rec == 1.0 or prec == 1.0:
        return True
    return token_eq(a[-1], b[-1]) and max(rec, prec) >= 0.5


def _spouse_compatible(ged_names: list[str], db_name: str | None) -> bool:
    return any(_relation_compatible(name, db_name) for name in ged_names)


def evaluate(ind: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any]:
    """Avalia um par GEDCOM↔registo e devolve score, motivos e evidência."""
    reasons: list[str] = []
    ged_given, ged_surname = _ged_name_parts(ind)
    db_given, db_surname = _db_name_parts(rec)

    sur_recall, sur_prec, _ = overlap_stats(ged_surname, db_surname)
    giv_recall, giv_prec, _ = overlap_stats(ged_given, db_given)
    # Para confirmar: apelido completo dos dois lados e nome próprio contido
    # no GEDCOM (o MyHeritage costuma ter nomes do meio a mais).
    full_sur = bool(ged_surname) and sur_recall >= 0.99 and sur_prec >= 0.99
    good_giv = bool(ged_given) and giv_prec >= 0.99 and giv_recall >= 0.5
    name_strong = full_sur and good_giv

    name_points = round(
        45 * sur_recall * (0.6 + 0.4 * sur_prec)
        + 25 * giv_recall * (0.6 + 0.4 * giv_prec)
    )
    if full_sur:
        reasons.append("apelido igual")
    elif sur_recall > 0:
        reasons.append(f"apelido parcial ({sur_recall:.0%})")
    if giv_recall >= 0.99 and giv_prec >= 0.99:
        reasons.append("nome próprio igual")
    elif giv_recall > 0:
        reasons.append(f"nome próprio parcial ({giv_recall:.0%})")

    ged_birth = _first_year(ind, ("BIRT", "CHR", "BAPM"))
    ged_death = _first_year(ind, ("DEAT", "BURI"))
    ged_marr = _first_marriage(ind)
    ged_marr_year = ged_marr.get("year") if ged_marr else None
    db_birth = _db_year(rec.get("data_nascimento"))
    db_death = _db_year(rec.get("data_obito"))
    db_marr = _db_year(rec.get("data_casamento"))

    # Comparar só eventos do mesmo tipo (nascimento↔nascimento, etc.).
    d_options = []
    if ged_birth and db_birth:
        d_options.append(date_score(ged_birth, db_birth))
    if ged_death and db_death:
        d_options.append(date_score(ged_death, db_death))
    if ged_marr_year and db_marr:
        d_options.append(date_score(ged_marr_year, db_marr))
    d_points = max(d_options) if d_options else 0
    if d_points >= 20:
        reasons.append("data exata")
    elif d_points >= 9:
        reasons.append("data próxima")
    elif d_points < 0:
        reasons.append("datas em conflito")

    place_points = 0
    ged_place = _event_place(ind, ("BIRT", "CHR", "BAPM", "DEAT", "BURI", "RESI"))
    db_place = (rec.get("freguesia") or "").strip()
    if ged_place and db_place:
        if _norm(ged_place) in _norm(db_place) or _norm(db_place) in _norm(ged_place):
            place_points = 10
            reasons.append("freguesia compatível")

    rel_points = 0
    for label, ged_name in (("pai", ind.get("pai")), ("mãe", ind.get("mae"))):
        db_name = rec.get("mae" if label == "mãe" else "pai") or ""
        if ged_name and db_name and _relation_compatible(ged_name, db_name):
            rel_points = max(rel_points, 6)
            reasons.append(f"{label} compatível")
    if ind.get("conjuges") and rec.get("conjuge"):
        if _spouse_compatible(ind["conjuges"], rec["conjuge"]):
            rel_points = max(rel_points, 6)
            reasons.append("cônjuge compatível")

    conflict = bool(d_options) and max(d_options) < 0
    corroborated = d_points >= 9 or rel_points > 0
    total = name_points + max(0, d_points) + place_points + rel_points
    # Não deixar um nome parcial passar por confirmado só com data/local.
    if not full_sur:
        total = min(total, 60)
    if not good_giv:
        total = min(total, 55)
    if conflict:
        total = max(0, total - 30)
    total = max(0, min(100, total))

    if conflict:
        bucket = BUCKET_MAYBE if total >= SCORE_MAYBE else BUCKET_NONE
    elif total >= SCORE_OK and name_strong and corroborated:
        bucket = BUCKET_OK
    elif total >= SCORE_MAYBE:
        bucket = BUCKET_MAYBE
    else:
        bucket = BUCKET_NONE

    if name_strong and corroborated:
        level = "forte"
    elif name_strong or (full_sur and d_points >= 9):
        level = "média"
    else:
        level = "fraca"

    return {
        "score": total,
        "reasons": reasons,
        "bucket": bucket,
        "level": level,
        "name_strong": name_strong,
        "corroborated": corroborated,
        "conflict": conflict,
        "sur_recall": sur_recall,
        "giv_recall": giv_recall,
    }


def score_match(ind: dict[str, Any], rec: dict[str, Any]) -> tuple[int, list[str]]:
    """Compatibilidade: devolve (score, motivos)."""
    e = evaluate(ind, rec)
    return e["score"], e["reasons"]


def bucket_for(score: int) -> str:
    if score >= SCORE_OK:
        return BUCKET_OK
    if score >= SCORE_MAYBE:
        return BUCKET_MAYBE
    return BUCKET_NONE


# ---------------------------------------------------------------------------
# Índice / candidatos
# ---------------------------------------------------------------------------
def build_index(records: list[dict[str, Any]]) -> dict[str, set[int]]:
    """Índice Soundex token → ids de registos (bloqueio do cruzamento)."""
    index: dict[str, set[int]] = defaultdict(set)
    for i, rec in enumerate(records):
        toks = set(name_tokens(rec.get("nome"))) | set(name_tokens(rec.get("sobrenome")))
        for t in toks:
            index[_soundex(t)].add(i)
        g, s = _db_name_parts(rec)
        if g and s:
            index[f"{_soundex(g[0])}|{_soundex(s[-1])}"].add(i)
    return index


def _candidates(ind: dict[str, Any], records: list[dict[str, Any]],
                index: dict[str, set[int]], year: int | None,
                max_candidates: int = 8000) -> list[int]:
    """Conjunto reduzido de registos plausíveis para comparar com a pessoa."""
    given, surname = _ged_name_parts(ind)

    sur_sets = [index.get(_soundex(t), set()) for t in surname]
    giv_sets = [index.get(_soundex(t), set()) for t in given]
    sur = set().union(*sur_sets) if sur_sets else set()
    giv = set().union(*giv_sets) if giv_sets else set()

    pair = set()
    if given and surname:
        pair = set(index.get(f"{_soundex(given[0])}|{_soundex(surname[-1])}", set()))

    inter = (sur & giv) if (sur and giv) else set()
    cand = pair | inter
    if not cand:
        cand = sur or giv
    if not surname:
        max_candidates = min(max_candidates, 3000)
    if year and len(cand) > max_candidates:
        narrowed = {i for i in cand
                    if date_score(year, _db_year(records[i].get("data_nascimento"))) >= -20
                    or date_score(year, _db_year(records[i].get("data_obito"))) >= -20}
        cand = narrowed or cand
    if len(cand) > max_candidates:
        cand = set(list(cand)[:max_candidates])
    return list(cand)


# ---------------------------------------------------------------------------
# Diff de campos (o que o MyHeritage tem e a BD não)
# ---------------------------------------------------------------------------
def _norm_place(p: str | None) -> str:
    return _norm(p or "")


def _date_conflicts(d: dict[str, Any] | None, db_iso: str | None) -> bool:
    """Conflito real? Datas ABT/EST/BET toleram a imprecisão do GEDCOM."""
    if not d or not d.get("year"):
        return False
    dy = _db_year(db_iso)
    if not dy:
        return False
    gy = d["year"]
    q = d.get("qualifier")
    if q in ("ABT", "CAL", "EST"):
        return abs(gy - dy) > 2
    if q == "BET" and d.get("year2"):
        return not (d["year"] <= dy <= d["year2"])
    if q == "BEF":
        return dy > gy
    if q == "AFT":
        return dy < gy
    return gy != dy


_HTML_TAG_RE = re.compile(r"<[^>]*>")
_HTML_TAIL_RE = re.compile(r"(?:/p>|/>|</\s*\w+)")
_STYLE_ATTR_RE = re.compile(
    r"""\b(?:style|bgcolor|border|class|width|height|align|valign|cellspacing|cellpadding|colspan|rowspan|href|src|face|size|lang|dir|title|alt)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""",
    re.I,
)
# Só declarações CSS: propriedade com hífen, ou qualquer propriedade terminada em `;`.
# (Assim horas como "08:00h" não são confundidas com `propriedade: valor`.)
_CSS_DECL_RE = re.compile(
    r"(?:[a-z]+(?:-[a-z]+)+\s*:[^;{}]*;?|[a-z]{2,}\s*:[^;{}]*;)", re.I
)
_CSS_LEFTOVER_RE = re.compile(
    r"(?:#[0-9a-f]{3,8}\b|\b\d+(?:\.\d+)?(?:px|pt|em|rem|%)\b|\b[a-z]+=\"[^\"]*\"|"
    r"\b(?:ms-[a-z-]+|bgcolor|verdana|arial|helvetica|sans-serif|serif)\b)",
    re.I,
)


def _looks_like_markup(txt: str) -> bool:
    if re.search(r"[<>#{}]|=\"|\bpx;|\bstyle\b|\bbgcolor\b", txt, re.I):
        return True
    letters = sum(1 for c in txt if c.isalpha() or c.isspace() or c.isdigit())
    return not txt or letters / len(txt) < 0.6


def clean_note(text: str | None) -> str:
    """Limpa notas do MyHeritage (HTML partido, entidades, fragmentos de CSS)."""
    txt = html.unescape(text or "")
    for _ in range(3):
        txt = _STYLE_ATTR_RE.sub(" ", txt)
        txt = _HTML_TAG_RE.sub(" ", txt)
        txt = _HTML_TAIL_RE.sub(" ", txt)
        txt = re.sub(r"\b/?p>\s*", " ", txt)  # restos de </p> truncado
        txt = re.sub(r"<\s*/?\s*[a-zA-Z][^>]*$", " ", txt)  # tag truncada no fim
        txt = _CSS_DECL_RE.sub(" ", txt)
        txt = _CSS_LEFTOVER_RE.sub(" ", txt)
    txt = re.sub(r"\s+", " ", txt).strip().strip("\"' ")
    if len(txt) < 12 or _looks_like_markup(txt):
        return ""
    return txt


def extras_for(ind: dict[str, Any], rec: dict[str, Any]) -> list[str]:
    extras: list[str] = []
    birth = _event_date(ind, "BIRT")
    death = _event_date(ind, "DEAT")
    db_birth = (rec.get("data_nascimento") or "").strip()
    db_death = (rec.get("data_obito") or "").strip()

    if birth and birth.get("year"):
        g = _fmt_date(birth)
        if not db_birth:
            extras.append(f"nascimento {g} (BD vazia)")
        elif _date_conflicts(birth, db_birth):
            extras.append(f"nascimento divergente: BD={db_birth} GED={g}")
    if death and death.get("year"):
        g = _fmt_date(death)
        if not db_death:
            extras.append(f"óbito {g} (BD vazia)")
        elif _date_conflicts(death, db_death):
            extras.append(f"óbito divergente: BD={db_death} GED={g}")
    marr = _first_marriage(ind)
    db_marr = (rec.get("data_casamento") or "").strip()
    if marr and marr.get("year"):
        g = _fmt_date(marr)
        if not db_marr:
            extras.append(f"casamento {g} (BD vazia)")
        elif _date_conflicts(marr, db_marr):
            extras.append(f"casamento divergente: BD={db_marr} GED={g}")

    place = _event_place(ind, ("BIRT", "CHR", "BAPM", "DEAT", "BURI", "RESI"))
    if place and _norm_place(place) not in _norm_place(rec.get("freguesia")):
        extras.append(f"local '{place}' (BD: '{rec.get('freguesia') or ''}')")

    for tag, label in (("OCCU", "profissão"), ("RESI", "residência")):
        for ev in ind["events"].get(tag, []):
            val = (ev.get("value") or ev.get("place") or "").strip()
            if val and _norm(val) not in _norm(rec.get("profissao")):
                extras.append(f"{label} '{val}'")

    for note in ind.get("notas", []):
        txt = clean_note(note)
        if txt and re.search(r"[a-zA-ZÀ-ÿ]{3}", txt):
            extras.append("nota: " + (txt[:120] + ("…" if len(txt) > 120 else "")))
            break
    return extras


# ---------------------------------------------------------------------------
# Carregamento da BD (Supabase) + cache local
# ---------------------------------------------------------------------------
def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def fetch_db_snapshot() -> list[dict[str, Any]]:
    try:
        import requests
    except ImportError:
        sys.exit("Falta o pacote 'requests'. Instala com: pip install requests")
    load_env()
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = (os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get("SUPABASE_KEY")
           or os.environ.get("SUPABASE_ANON_KEY") or "")
    if not url or not key:
        sys.exit("SUPABASE_URL/SUPABASE_KEY não configurados no .env")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    rows: list[dict[str, Any]] = []
    last_id = 0
    t0 = time.time()
    while True:
        resp = requests.get(
            f"{url}/rest/v1/pessoas",
            headers=headers,
            params={"select": DB_COLS, "id": f"gt.{last_id}", "limit": PAGE, "order": "id.asc"},
            timeout=120,
        )
        if resp.status_code != 200:
            sys.exit(f"Supabase {resp.status_code}: {resp.text[:300]}")
        batch = resp.json()
        if not batch:
            break
        rows.extend(batch)
        last_id = batch[-1]["id"]
        if len(rows) % 20000 < PAGE:
            print(f"  … {len(rows):,} registos ({time.time() - t0:.0f}s)".replace(",", " "))
    return rows


def load_db(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.db_json:
        path = Path(args.db_json)
        return json.loads(path.read_text(encoding="utf-8"))
    cache = Path(args.db_cache)
    if cache.exists() and not args.refresh_db:
        print(f"BD: cache {cache} (usa --refresh-db para atualizar)")
        return json.loads(cache.read_text(encoding="utf-8"))
    print("BD: a descarregar snapshot do Supabase…")
    rows = fetch_db_snapshot()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(f"BD: {len(rows)} registos guardados em {cache}")
    return rows


# ---------------------------------------------------------------------------
# Relatório
# ---------------------------------------------------------------------------
def _base_row(ind: dict[str, Any]) -> dict[str, Any]:
    return {
        "gedcom_id": ind["id"],
        "nome": ind["nome"],
        "nascimento": _fmt_date(_event_date(ind, "BIRT")),
        "falecimento": _fmt_date(_event_date(ind, "DEAT")),
        "local": _event_place(ind, ("BIRT", "CHR", "BAPM", "DEAT", "BURI", "RESI")),
        "pai_ged": ind.get("pai", ""),
        "mae_ged": ind.get("mae", ""),
        "conjuge_ged": "; ".join(ind.get("conjuges", [])),
        "score": 0,
        "balde": BUCKET_NONE,
        "evidencia": "",
        "motivos": "",
        "vivo": False,
        "registos_correspondentes": 0,
        "db_id": "", "db_nome": "", "db_nasc": "", "db_obito": "",
        "db_casamento": "", "db_freguesia": "", "db_tipo": "",
        "db_pai": "", "db_mae": "", "db_conjuge": "",
        "db_profissao": "", "db_naturalidade": "", "a_juntar": "",
        "alternativas": [],
    }


def _empty_row(ind: dict[str, Any], motivo: str) -> dict[str, Any]:
    row = _base_row(ind)
    row["motivos"] = motivo
    return row


def _dedupe_db_matches(rows: list[dict[str, Any]]) -> None:
    """Um registo da BD só pode ser o melhor match de uma pessoa.

    Sem isto, nomes comuns fazem o mesmo registo aparecer como "confirmado"
    para dezenas de pessoas. Mantém-se o melhor e os restantes descem para
    "provável", com nota — para revisão manual.
    """
    by_db: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["db_id"] and r["balde"] != BUCKET_NONE:
            by_db[str(r["db_id"])].append(r)
    for matches in by_db.values():
        if len(matches) < 2:
            continue
        matches.sort(key=lambda r: (r["score"], r["balde"] == BUCKET_OK), reverse=True)
        keep = matches[0]
        for r in matches[1:]:
            if r["balde"] == BUCKET_OK:
                r["balde"] = BUCKET_MAYBE
            note = f"mesmo registo que {keep['nome']} (score {keep['score']})"
            r["motivos"] = (r["motivos"] + "; " + note) if r["motivos"] else note
            r["evidencia"] = "fraca"


def match_all(individuals: list[dict[str, Any]], records: list[dict[str, Any]],
              top_n: int = 3) -> list[dict[str, Any]]:
    records = [r for r in records if not is_junk_record(r)]
    index = build_index(records)
    out: list[dict[str, Any]] = []
    for ind in individuals:
        year = _first_year(ind, ("BIRT", "CHR", "BAPM", "DEAT", "BURI"))
        # Só nome próprio, sem datas nem relações: não há forma honesta de
        # distinguir homónimos (ex.: milhares de "Maria"); não vale a pena pontuar.
        if (len(name_tokens(ind.get("nome"))) < 2 and not year
                and not ind.get("pai") and not ind.get("mae")
                and not ind.get("conjuges")):
            out.append(_empty_row(ind, "dados insuficientes (só nome próprio, sem datas nem relações)"))
            continue
        cand_ids = _candidates(ind, records, index, year)
        scored: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for i in cand_ids:
            e = evaluate(ind, records[i])
            if e["score"] >= SCORE_MAYBE - 10:
                scored.append((e, records[i]))
        scored.sort(key=lambda x: x[0]["score"], reverse=True)
        best = scored[0] if scored else None
        row = _base_row(ind)
        row["score"] = best[0]["score"] if best else 0
        row["balde"] = best[0]["bucket"] if best else BUCKET_NONE
        row["motivos"] = "; ".join(best[0]["reasons"]) if best else ""
        row["evidencia"] = best[0]["level"] if best else ""
        row["registos_correspondentes"] = len(scored)
        if best and best[0]["score"] >= SCORE_MAYBE:
            rec = best[1]
            row.update({
                "db_id": rec.get("id", ""),
                "db_nome": f"{rec.get('nome', '')} {rec.get('sobrenome', '')}".strip(),
                "db_nasc": rec.get("data_nascimento") or "",
                "db_obito": rec.get("data_obito") or "",
                "db_casamento": rec.get("data_casamento") or "",
                "db_freguesia": rec.get("freguesia") or "",
                "db_tipo": rec.get("tipo_registo") or "",
                "db_pai": rec.get("pai") or "",
                "db_mae": rec.get("mae") or "",
                "db_conjuge": rec.get("conjuge") or "",
                "db_profissao": rec.get("profissao") or "",
                "db_naturalidade": rec.get("naturalidade") or "",
                "a_juntar": "; ".join(extras_for(ind, rec)[:6]),
            })
            row["alternativas"] = [
                {"score": e["score"], "id": r.get("id"),
                 "nome": f"{r.get('nome','')} {r.get('sobrenome','')}".strip()}
                for e, r in scored[1:top_n] if e["score"] >= SCORE_MAYBE
            ]
        out.append(row)
    _dedupe_db_matches(out)
    out.sort(key=lambda r: (-r["score"], r["nome"]))
    return out


IMPROVEMENT_FIELDS = [
    "gedcom_id", "nome", "tipo", "campo", "valor_atual", "valor_sugerido",
    "confianca", "motivo", "db_id", "db_tipo",
]

DB_SUGGESTION_FIELDS = [
    "db_id", "db_nome", "db_tipo", "db_freguesia", "campo", "valor_atual",
    "valor_sugerido", "tipo", "gedcom_id", "gedcom_nome", "confianca", "fonte",
]

RELATIVE_FIELDS = [
    "relacao", "pessoa_gedcom", "pessoa_nome", "candidato_id", "candidato_nome",
    "candidato_tipo", "candidato_nasc", "candidato_obito", "candidato_casamento",
    "candidato_freguesia", "motivo", "ja_na_arvore", "vivo_provavel", "confianca",
]

LINK_FIELDS = [
    "relacao", "pessoa_a_id", "pessoa_a_nome", "pessoa_b_id", "pessoa_b_nome",
    "acao", "registo_id", "evidencia", "confianca", "verificar", "notas",
]

AMBIGUOUS_FIELDS = [
    "relacao", "pessoa_a_id", "pessoa_a_nome", "campo", "nome_indicado",
    "opcoes", "evidencia", "confianca",
]

DUPLICATE_FIELDS = [
    "pessoa_a_id", "pessoa_a_nome", "pessoa_a_nasc", "pessoa_b_id",
    "pessoa_b_nome", "pessoa_b_nasc", "motivo",
]


def _iso_date(d: dict[str, Any] | None) -> str:
    """Data GEDCOM → ISO, só quando exata (evita transformar 'ABT 1837' em certeza)."""
    if not d or not d.get("year"):
        return ""
    if d.get("qualifier") in ("ABT", "CAL", "EST", "BEF", "AFT", "BET"):
        return ""
    if d.get("month") and d.get("day"):
        return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"
    if d.get("month"):
        return f"{d['year']:04d}-{d['month']:02d}"
    return f"{d['year']:04d}"


def _norm_name(text: str | None) -> str:
    return " ".join(name_tokens(text))


def _same_name_loose(a: str | None, b: str | None) -> bool:
    """Nomes iguais ou variantes ortográficas prováveis (José/Joze, Jesus/Jezus)."""
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or len(ta) != len(tb):
        return False
    return all(token_eq(x, y) for x, y in zip(ta, tb))


_OCR_JUNK_RE = re.compile(
    r"ileg[ií]vel|desconhecid|anonym|an[oô]nim|sem\s+nome|\[[^\]]*\]", re.I)

# Nomes que não são pessoas: viúvas, expostos, registos sem identificação.
_NOT_A_NAME_RE = re.compile(
    r"\bvi[uú]v[ao]s?\b|\bexpost[oa]s?\b|enjeitad[oa]|\bfilho d[eao]\b|"
    r"\bfilha d[eao]\b|\bnet[oa] d[eao]\b|\bherdeir[oa]s? d[eao]\b|"
    r"\bcriatura de deus\b|\b(?:egreja|igreja|freguesia|concelho|bispado|"
    r"diocese|hospital|cemit[eé]rio|miseric[oó]rdia)\b|"
    r"\bpobres?\b|\bmendig[oa]s?\b|\bescrav[oa]s?\b|"
    r"\binc[oó]gnit[oa]s?\b|\bignorad[oa]s?\b|"
    r"\bsem\s+(?:declara[cç][aã]o|conhecimento)\b|"
    r"\bcelorico da beira\b", re.I)


def _is_junk_text(text: str | None) -> bool:
    return bool(_OCR_JUNK_RE.search(text or "")
                or _NOT_A_NAME_RE.search(text or ""))


def _clean_name(text: str | None) -> str:
    """Remove números de desambiguação do MyHeritage ('Manuel 58 Lucas')."""
    return re.sub(r"\s+", " ", re.sub(r"\b\d+\b", " ", text or "")).strip()


def _gedcom_profession(ind: dict[str, Any]) -> str:
    for ev in ind["events"].get("OCCU", []):
        val = (ev.get("value") or ev.get("place") or "").strip()
        if val:
            return val
    return ""


def _is_deceased_for_db(ind: dict[str, Any], row: dict[str, Any],
                        current_year: int | None = None) -> bool:
    """Só se pode mexer na BD pública quando a pessoa já faleceu com segurança."""
    current_year = current_year or time.localtime().tm_year
    if _first_year(ind, ("DEAT", "BURI")):
        return True
    if (row.get("db_tipo") or "").upper() in ("DEAT", "BURI"):
        return True
    years = [_db_year(row.get(k)) for k in ("db_nasc", "db_obito", "db_casamento")]
    years = [y for y in years if y]
    return bool(years) and max(years) <= current_year - 100


def build_tree_improvements(rows: list[dict[str, Any]],
                            individuals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sugestões de edição da árvore do MyHeritage (nunca aplicadas automaticamente)."""
    by_id = {p["id"]: p for p in individuals}
    out: list[dict[str, Any]] = []

    def add(row: dict[str, Any], tipo: str, campo: str, atual: Any,
            sugerido: Any, motivo: str) -> None:
        sugerido = ("" if sugerido is None else str(sugerido)).strip()
        atual = ("" if atual is None else str(atual)).strip()
        if not sugerido and tipo != "verificar":
            return
        if atual and sugerido and _norm(atual) == _norm(sugerido):
            return
        out.append({
            "gedcom_id": row["gedcom_id"], "nome": row["nome"], "tipo": tipo,
            "campo": campo, "valor_atual": atual, "valor_sugerido": sugerido,
            "confianca": "confirmado" if row["balde"] == BUCKET_OK else "provável",
            "motivo": motivo, "db_id": row.get("db_id", ""),
            "db_tipo": row.get("db_tipo", ""),
        })

    for row in rows:
        if row["balde"] == BUCKET_NONE:
            continue
        ind = by_id.get(row["gedcom_id"])
        if not ind:
            continue

        if not ind.get("pai"):
            add(row, "acrescentar", "pai", "", _clean_name(row.get("db_pai")),
                "pai indicado no registo")
        if not ind.get("mae"):
            add(row, "acrescentar", "mãe", "", _clean_name(row.get("db_mae")),
                "mãe indicada no registo")
        if not ind.get("conjuges"):
            add(row, "acrescentar", "cônjuge", "", _clean_name(row.get("db_conjuge")),
                "cônjuge indicado no registo")

        birth = _first_event_date(ind, ("BIRT", "CHR", "BAPM"))
        if not birth:
            add(row, "acrescentar", "nascimento", "", row.get("db_nasc"),
                "data de nascimento/batismo no registo")
        death = _first_event_date(ind, ("DEAT", "BURI"))
        if not death:
            add(row, "acrescentar", "óbito", "", row.get("db_obito"),
                "data de óbito no registo")
        marriage = _first_marriage(ind)
        if not marriage:
            add(row, "acrescentar", "casamento", "", row.get("db_casamento"),
                "data de casamento no registo")

        place = _event_place(ind, ("BIRT", "CHR", "BAPM", "DEAT", "BURI", "RESI"))
        if not place:
            add(row, "acrescentar", "local", "", row.get("db_freguesia"),
                "freguesia do registo")

        if not _gedcom_profession(ind):
            add(row, "acrescentar", "profissão", "", row.get("db_profissao"),
                "profissão no registo")

        clean = _clean_name(ind["nome"])
        if clean and clean != ind["nome"]:
            add(row, "corrigir", "nome", ind["nome"], clean,
                "remover número usado para desambiguar homónimos")

        birth_year = _first_year(ind, ("BIRT", "CHR", "BAPM"))
        death_year = _first_year(ind, ("DEAT", "BURI"))
        if birth_year and death_year:
            if death_year < birth_year:
                add(row, "verificar", "datas", f"{birth_year}–{death_year}", "",
                    "óbito anterior ao nascimento")
            elif death_year - birth_year > 110:
                add(row, "verificar", "datas", f"{birth_year}–{death_year}", "",
                    f"idade implausível ({death_year - birth_year} anos)")

        for tag, events in ind["events"].items():
            for ev in events:
                raw = ev.get("date")
                if raw and not parse_gedcom_date(raw):
                    add(row, "verificar", f"data {tag}", raw, "",
                        "data que não foi possível interpretar")

    return out


def build_db_suggestions(rows: list[dict[str, Any]],
                         individuals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sugestões para a BD pública — só falecidos e só campos vazios (ou conflitos)."""
    by_id = {p["id"]: p for p in individuals}
    out: list[dict[str, Any]] = []

    def add(row: dict[str, Any], campo: str, atual: Any, sugerido: Any, tipo: str,
            nota: str = "") -> None:
        sugerido = ("" if sugerido is None else str(sugerido)).strip()
        atual = ("" if atual is None else str(atual)).strip()
        if not sugerido:
            return
        if tipo == "preencher" and atual:
            return
        if tipo == "conflito" and _norm(atual) == _norm(sugerido):
            return
        db_freq = row.get("db_freguesia", "")
        out.append({
            "db_id": row.get("db_id", ""),
            "db_nome": row.get("db_nome", ""),
            "db_tipo": row.get("db_tipo", ""),
            "db_freguesia": db_freq,
            "campo": campo,
            "valor_atual": atual,
            "valor_sugerido": sugerido,
            "tipo": tipo,
            "gedcom_id": row["gedcom_id"],
            "gedcom_nome": row["nome"],
            "confianca": "confirmado",
            "fonte": f"{row.get('db_tipo', '')} {row.get('db_id', '')} · {db_freq}".strip(),
        })

    for row in rows:
        if row["balde"] != BUCKET_OK or not row.get("db_id"):
            continue
        ind = by_id.get(row["gedcom_id"])
        if not ind or not _is_deceased_for_db(ind, row):
            continue

        birth = _first_event_date(ind, ("BIRT", "CHR", "BAPM"))
        death = _first_event_date(ind, ("DEAT", "BURI"))
        marriage = _first_marriage(ind)

        if birth:
            iso = _iso_date(birth)
            if iso:
                add(row, "data_nascimento", row.get("db_nasc", ""), iso,
                    "conflito" if row.get("db_nasc") else "preencher")
        if death:
            iso = _iso_date(death)
            if iso:
                add(row, "data_obito", row.get("db_obito", ""), iso,
                    "conflito" if row.get("db_obito") else "preencher")
        if marriage:
            iso = _iso_date(marriage)
            if iso:
                add(row, "data_casamento", row.get("db_casamento", ""), iso,
                    "conflito" if row.get("db_casamento") else "preencher")

        if not row.get("db_profissao"):
            add(row, "profissao", "", _gedcom_profession(ind), "preencher")
        if not row.get("db_freguesia"):
            add(row, "freguesia", "", _event_place(ind, ("BIRT", "CHR", "BAPM",
                                                         "DEAT", "BURI", "RESI")),
                "preencher")
        # Relações: só quando a BD não tem nada; marcadas como revisão alta.
        if not row.get("db_pai") and ind.get("pai"):
            add(row, "pai", "", _clean_name(ind["pai"]), "preencher", "revisão alta")
        if not row.get("db_mae") and ind.get("mae"):
            add(row, "mae", "", _clean_name(ind["mae"]), "preencher", "revisão alta")

    return out


def _sql_str(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text.replace("'", "''") + "'"


def write_db_suggestions_sql(suggestions: list[dict[str, Any]], path: Path) -> None:
    """Gera SQL de staging. Não é executado por este script."""
    lines = [
        "-- Sugestões GEDCOM -> BD (staging). NÃO executar sem revisão.",
        "-- Este ficheiro é gerado localmente e não é enviado para a Supabase.",
        "create table if not exists gedcom_sugestoes (",
        "  id bigserial primary key,",
        "  db_id bigint not null,",
        "  campo text not null,",
        "  valor_sugerido text not null,",
        "  gedcom_id text,",
        "  gedcom_nome text,",
        "  confianca text,",
        "  fonte text,",
        "  estado text not null default 'pendente',",
        "  criado_em timestamptz not null default now()",
        ");",
        "",
        "-- Exemplo de aplicação manual, depois de aprovar:",
        "-- update pessoas p set data_nascimento = s.valor_sugerido",
        "-- from gedcom_sugestoes s",
        "-- where p.id = s.db_id and s.campo = 'data_nascimento' and s.estado = 'aprovado';",
        "",
    ]
    for s in suggestions:
        if s["tipo"] != "preencher":
            continue
        lines.append(
            "insert into gedcom_sugestoes "
            "(db_id, campo, valor_sugerido, gedcom_id, gedcom_nome, confianca, fonte) "
            f"values ({int(s['db_id'])}, {_sql_str(s['campo'])}, "
            f"{_sql_str(s['valor_sugerido'])}, {_sql_str(s['gedcom_id'])}, "
            f"{_sql_str(s['gedcom_nome'])}, {_sql_str(s['confianca'])}, "
            f"{_sql_str(s['fonte'])});"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_relative_candidates(rows: list[dict[str, Any]], individuals: list[dict[str, Any]],
                              records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Procura irmãos, filhos e cônjuges de pessoas confirmadas nos registos da BD."""
    by_id = {p["id"]: p for p in individuals}
    recs = {r["id"]: r for r in records if not is_junk_record(r)}
    current_year = time.localtime().tm_year
    cutoff = current_year - 100

    by_parents: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    by_parent: dict[str, list[Any]] = defaultdict(list)
    by_spouse: dict[str, list[Any]] = defaultdict(list)
    used: set[Any] = set()
    db_owner: dict[Any, set[str]] = defaultdict(set)
    for row in rows:
        if row.get("db_id"):
            used.add(row["db_id"])
            db_owner[row["db_id"]].add(row["gedcom_id"])
    for rid, rec in recs.items():
        par = _norm_name(rec.get("pai"))
        mor = _norm_name(rec.get("mae"))
        freq = _norm(rec.get("freguesia") or "")
        if _is_junk_text(rec.get("pai")) or _is_junk_text(rec.get("mae")):
            par = mor = ""
        if par and mor:
            by_parents[(freq, par, mor)].append(rid)
        if par:
            by_parent[par].append(rid)
        if mor:
            by_parent[mor].append(rid)
        conj = _norm_name(rec.get("conjuge"))
        if conj and not _is_junk_text(rec.get("conjuge")):
            by_spouse[conj].append(rid)

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, Any, Any]] = set()

    def year_of(rec: dict[str, Any]) -> int | None:
        for key in ("data_nascimento", "data_casamento", "data_obito"):
            y = _db_year(rec.get(key))
            if y:
                return y
        return None

    def add(rel: str, row: dict[str, Any], cand: dict[str, Any], motivo: str) -> None:
        # Um registo já ligado à mesma pessoa não é um parente novo.
        if row["gedcom_id"] in db_owner.get(cand["id"], set()):
            return
        cand_name = f"{cand.get('nome', '')} {cand.get('sobrenome', '')}".strip()
        if _is_junk_text(cand_name):
            return
        # Homónimo exato do próprio: quase sempre é a mesma pessoa ou um registo
        # duplicado, não um irmão/filho novo.
        if _same_name_loose(cand_name, row["nome"]):
            return
        # Um nome próprio sozinho ("Joaquim") não identifica uma pessoa nova.
        if cand["id"] not in used and len(name_tokens(cand_name)) < 2:
            return
        key = (rel, row["gedcom_id"], cand["id"])
        if key in seen:
            return
        seen.add(key)
        y = year_of(cand)
        out.append({
            "relacao": rel,
            "pessoa_gedcom": row["gedcom_id"],
            "pessoa_nome": row["nome"],
            "candidato_id": cand["id"],
            "candidato_nome": cand_name,
            "candidato_tipo": cand.get("tipo_registo") or "",
            "candidato_nasc": cand.get("data_nascimento") or "",
            "candidato_obito": cand.get("data_obito") or "",
            "candidato_casamento": cand.get("data_casamento") or "",
            "candidato_freguesia": cand.get("freguesia") or "",
            "motivo": motivo,
            "ja_na_arvore": "sim" if cand["id"] in used else "não",
            "vivo_provavel": "sim" if (not cand.get("data_obito") and y and y > cutoff) else "não",
            "confianca": "confirmado" if row["balde"] == BUCKET_OK else "provável",
        })

    for row in rows:
        if row["balde"] not in (BUCKET_OK, BUCKET_MAYBE) or not row.get("db_id"):
            continue
        ind = by_id.get(row["gedcom_id"])
        rec = recs.get(row["db_id"])
        if not ind or not rec:
            continue
        # Sem apelido, um nome próprio (ex.: "Manoel") não identifica ninguém:
        # geraria centenas de falsos irmãos/filhos/cônjuges.
        _given, surname = _ged_name_parts(ind)
        if not surname:
            continue
        ref = (_first_year(ind, ("BIRT", "CHR", "BAPM"))
               or _first_year(ind, ("DEAT", "BURI")) or year_of(rec))
        rec_parish = _norm(rec.get("freguesia") or "")

        # Irmãos: mesmos pai e mãe no registo + mesma freguesia.
        par, mor = _norm_name(rec.get("pai")), _norm_name(rec.get("mae"))
        if par and mor:
            key = (_norm(rec.get("freguesia") or ""), par, mor)
            siblings = [x for x in by_parents.get(key, []) if x != rec["id"]]
            for rid in siblings[:10]:
                cand = recs[rid]
                cy = year_of(cand)
                if ref and cy and abs(cy - ref) > 35:
                    continue
                add("irmão/irmã", row, cand, f"mesmos pais ({rec.get('pai')} / {rec.get('mae')})")

        # Filhos: registos onde a pessoa aparece como pai ou mãe.
        pname = _norm_name(ind["nome"])
        if pname:
            for rid in by_parent.get(pname, [])[:10]:
                cand = recs[rid]
                cy = year_of(cand)
                if _norm(cand.get("freguesia") or "") != rec_parish:
                    continue
                if ref and cy and (cy < ref + 12 or cy - ref > 60):
                    continue
                add("filho/filha", row, cand, "pessoa indicada como pai/mãe no registo")

        # Cônjuges: só registos de casamento provam o casamento.
        if pname:
            for rid in by_spouse.get(pname, [])[:5]:
                cand = recs[rid]
                if cand.get("tipo_registo") != "MARR":
                    continue
                cy = year_of(cand)
                if _norm(cand.get("freguesia") or "") != rec_parish:
                    continue
                if ref and cy and abs(cy - ref) > 50:
                    continue
                add("cônjuge", row, cand, "pessoa indicada como cônjuge no registo")

    # O mesmo parente pode aparecer em vários registos (nascimento, casamento,
    # óbito) com grafias diferentes: fica só o melhor registo.
    def _quality(r: dict[str, Any]) -> tuple[bool, bool, bool, bool]:
        return (r["confianca"] != "confirmado",
                not r["candidato_nasc"][:4].isdigit(),
                r["candidato_tipo"] != "BIRT",
                not r["candidato_casamento"][:4].isdigit())

    out.sort(key=_quality)
    deduped: list[dict[str, Any]] = []
    for r in out:
        y = int(r["candidato_nasc"][:4]) if r["candidato_nasc"][:4].isdigit() else None
        duplicate = False
        for k in deduped:
            if (k["relacao"] != r["relacao"]
                    or k["pessoa_gedcom"] != r["pessoa_gedcom"]):
                continue
            if _same_name_loose(k["candidato_nome"], r["candidato_nome"]):
                ky = int(k["candidato_nasc"][:4]) if k["candidato_nasc"][:4].isdigit() else None
                if not ky or not y or abs(ky - y) <= 3:
                    duplicate = True
                    break
                continue
            # Variantes do mesmo cônjuge no mesmo casamento (Pinhel/Firchel).
            ka = name_tokens(k["candidato_nome"])
            ra = name_tokens(r["candidato_nome"])
            if (k["relacao"] == "cônjuge" and len(ka) >= 2 and len(ra) >= 2
                    and token_eq(ka[0], ra[0])):
                km = k["candidato_casamento"][:4]
                rm = r["candidato_casamento"][:4]
                if km and rm and km == rm:
                    duplicate = True
                    break
                if (not km or not rm) and token_eq(ka[-1], ra[-1]):
                    duplicate = True
                    break
                if (not km or not rm) and \
                        SequenceMatcher(None, ka[-1], ra[-1]).ratio() >= 0.6:
                    duplicate = True
                    break
        if not duplicate:
            deduped.append(r)
    out = deduped
    out.sort(key=lambda r: (r["confianca"] != "confirmado", r["relacao"],
                            r["pessoa_nome"], r["candidato_nome"]))
    return out


def build_tree_links(rows: list[dict[str, Any]],
                     individuals: list[dict[str, Any]],
                     relatives: list[dict[str, Any]],
                     ambiguous: list[dict[str, Any]] | None = None,
                     ) -> list[dict[str, Any]]:
    """Ligações em falta entre pessoas que já existem na árvore do MyHeritage.

    Fontes:
      - parentes candidatos cujo registo já está associado a outra pessoa da árvore;
      - pai/mãe/cônjuge indicados na BD que correspondem a alguém já na árvore.
    Só devolve ligações que ainda não existem no GEDCOM.
    """
    by_id = {p["id"]: p for p in individuals}
    by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for person in individuals:
        by_name[_norm_name(person["nome"])].append(person)
    db_to_people: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("db_id"):
            db_to_people[row["db_id"]].append(row)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def same(a: Any, b: Any) -> bool:
        return _norm_name(a) == _norm_name(b)

    def already_spouse(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return (any(same(x, b["nome"]) for x in a.get("conjuges", []))
                or any(same(x, a["nome"]) for x in b.get("conjuges", [])))

    def already_parent(parent: dict[str, Any], child: dict[str, Any]) -> bool:
        return (any(same(x, child["nome"]) for x in parent.get("filhos", []))
                or same(child.get("pai"), parent["nome"])
                or same(child.get("mae"), parent["nome"]))

    def already_sibling(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return bool(a.get("pai") and b.get("pai")
                    and same(a["pai"], b["pai"]) and same(a.get("mae"), b.get("mae")))

    def add(a: dict[str, Any], b: dict[str, Any], relacao: str, acao: str,
            evidencia: str, confianca: str, verificar: str = "",
            notas: str = "", registo_id: Any = "") -> None:
        key = (relacao, *sorted([a["id"], b["id"]]))
        if key in seen:
            return
        seen.add(key)
        out.append({
            "relacao": relacao,
            "pessoa_a_id": a["id"], "pessoa_a_nome": a["nome"],
            "pessoa_b_id": b["id"], "pessoa_b_nome": b["nome"],
            "acao": acao, "registo_id": registo_id, "evidencia": evidencia,
            "confianca": confianca, "verificar": verificar, "notas": notas,
        })

    # 1) Parentes que o registo da BD já associa a outra pessoa da árvore.
    for rel in relatives:
        if rel.get("ja_na_arvore") != "sim":
            continue
        a = by_id.get(rel["pessoa_gedcom"])
        if not a or _is_junk_text(a["nome"]):
            continue
        for cand_row in db_to_people.get(rel["candidato_id"], []):
            b = by_id.get(cand_row["gedcom_id"])
            if not b or b["id"] == a["id"]:
                continue
            conf = "confirmado" if cand_row.get("balde") == BUCKET_OK else "provável"
            ev = (f"{rel['motivo']}; registo {rel['candidato_id']} "
                  f"({rel['candidato_tipo']}, {rel['candidato_freguesia']})")
            if rel["relacao"] == "cônjuge":
                if already_spouse(a, b):
                    continue
                if b.get("conjuges"):
                    add(a, b, "casamento",
                        f"adicionar casamento entre {a['nome']} e {b['nome']}", ev,
                        conf, notas="um dos dois já tem outro cônjuge na árvore",
                        registo_id=rel["candidato_id"])
                    continue
                add(a, b, "casamento",
                    f"adicionar casamento entre {a['nome']} e {b['nome']}", ev, conf,
                    registo_id=rel["candidato_id"])
            elif rel["relacao"] == "filho/filha":
                if already_parent(a, b):
                    continue
                verificar = ""
                if a.get("sex") == "M" and b.get("pai") and not same(b["pai"], a["nome"]):
                    verificar = "o filho já tem outro pai na árvore"
                elif a.get("sex") == "F" and b.get("mae") and not same(b["mae"], a["nome"]):
                    verificar = "o filho já tem outra mãe na árvore"
                add(a, b, "filiação",
                    f"adicionar {b['nome']} como filho/a de {a['nome']}", ev, conf,
                    verificar, registo_id=rel["candidato_id"])
            else:
                if already_sibling(a, b):
                    continue
                pais = a.get("pai") or b.get("pai")
                mae = a.get("mae") or b.get("mae")
                alvo = " e ".join(x for x in (pais, mae) if x) or "os mesmos pais"
                add(a, b, "irmandade",
                    f"ligar {a['nome']} e {b['nome']} como irmãos (filhos de {alvo})",
                    ev, conf, registo_id=rel["candidato_id"])

    # 2) Pai/mãe/cônjuge indicados na BD que já existem na árvore.
    for row in rows:
        if row["balde"] == BUCKET_NONE or not row.get("db_id"):
            continue
        a = by_id.get(row["gedcom_id"])
        if not a or _is_junk_text(a["nome"]):
            continue
        conf = "confirmado" if row["balde"] == BUCKET_OK else "provável"
        ev_base = (f"registo {row['db_id']} ({row.get('db_tipo', '')}, "
                   f"{row.get('db_freguesia', '')})")
        for campo, atual, db_value, relacao, acao_tpl in (
            ("pai", a.get("pai"), row.get("db_pai"), "filiação", "adicionar {b} como pai de {a}"),
            ("mãe", a.get("mae"), row.get("db_mae"), "filiação", "adicionar {b} como mãe de {a}"),
            ("cônjuge", a.get("conjuges"), row.get("db_conjuge"), "casamento",
             "adicionar casamento entre {a} e {b}"),
        ):
            if campo == "cônjuge":
                if atual:
                    continue
            elif atual:
                continue
            nome = _clean_name(db_value)
            if not nome or _is_junk_text(nome):
                continue
            matches = [b for b in by_name.get(_norm_name(nome), [])
                       if b["id"] != a["id"]]
            if not matches:
                continue
            # Um nome próprio isolado ("Maria", "José") não identifica ninguém.
            if len(matches) > 1:
                if ambiguous is not None:
                    ambiguous.append({
                        "relacao": relacao,
                        "pessoa_a_id": a["id"], "pessoa_a_nome": a["nome"],
                        "campo": campo, "nome_indicado": nome,
                        "opcoes": "; ".join(f"{p['nome']} ({p['id']})" for p in matches),
                        "evidencia": ev_base, "confianca": conf,
                    })
                continue
            b = matches[0]
            if relacao == "filiação":
                if campo == "pai" and b.get("sex") == "F":
                    continue
                if campo == "mãe" and b.get("sex") == "M":
                    continue
            if relacao == "casamento" and already_spouse(a, b):
                continue
            if relacao == "filiação" and already_parent(b, a):
                continue
            # Plausibilidade: um pai/mãe tem de ser pelo menos ~12 anos mais velho.
            verificar = ""
            notas = ""
            a_birth = _first_year(a, ("BIRT", "CHR", "BAPM"))
            b_birth = _first_year(b, ("BIRT", "CHR", "BAPM"))
            if relacao == "filiação" and same(a["nome"], b["nome"]):
                notas = ("pai/mãe e filho/a com o mesmo nome: cria uma pessoa "
                         "separada, não ligues ao próprio perfil")
            elif relacao == "filiação" and a_birth and b_birth and b_birth > a_birth - 12:
                verificar = "datas pouco plausíveis para pai/mãe"
            elif relacao == "filiação" and not b_birth:
                notas = "sem data de nascimento do pai/mãe"
            elif relacao == "casamento" and b.get("conjuges"):
                notas = "já tem outro cônjuge na árvore"
            elif (relacao == "casamento" and a_birth and b_birth
                  and abs(a_birth - b_birth) > 40):
                verificar = "grande diferença de idades entre os cônjuges"
            add(a, b, relacao, acao_tpl.format(a=a["nome"], b=b["nome"]),
                f"{ev_base}; {campo} indicado: {nome}", conf, verificar, notas,
                registo_id=row["db_id"])

    # Vários registos podem apontar para o mesmo par (pessoas duplicadas na
    # árvore com o mesmo nome): fica só a melhor evidência por par de nomes.
    best: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in out:
        key = (r["relacao"], _norm_name(r["pessoa_a_nome"]),
               _norm_name(r["pessoa_b_nome"]))
        prev = best.get(key)
        rank = (r["confianca"] != "confirmado", bool(r["verificar"]))
        if prev is None or rank < (prev["confianca"] != "confirmado",
                                   bool(prev["verificar"])):
            best[key] = r
    out = list(best.values())

    # A mesma pessoa com dois cônjuges candidatos diferentes: um deles estará mal.
    por_conjuge: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in out:
        if r["relacao"] == "casamento":
            por_conjuge[r["pessoa_a_id"]].append(r)
    for lst in por_conjuge.values():
        if len(lst) > 1:
            for r in lst:
                r["verificar"] = "mais do que um cônjuge candidato"

    if ambiguous is not None:
        uniq: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for r in ambiguous:
            uniq[(r["relacao"], r["pessoa_a_id"], r["campo"],
                  _norm_name(r["nome_indicado"]))] = r
        ambiguous[:] = sorted(
            uniq.values(),
            key=lambda r: (r["confianca"] != "confirmado", r["relacao"],
                           r["pessoa_a_nome"], r["nome_indicado"]))

    out.sort(key=lambda r: (r["confianca"] != "confirmado", r["relacao"],
                            r["pessoa_a_nome"], r["pessoa_b_nome"]))
    return out


SITE_URL = "https://genealogia-portugal.vercel.app"


def build_duplicate_pairs(individuals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pares da árvore que parecem ser a mesma pessoa (para fusão manual).

    Só propõe quando, além do nome compatível, há uma prova: data de nascimento
    próxima, os mesmos pais ou o mesmo cônjuge. Nomes próprios isolados e
    marcadores como "Incógnito" ficam de fora.
    """
    def birth(p: dict[str, Any]) -> int | None:
        return _first_year(p, ("BIRT", "CHR", "BAPM"))

    out: list[dict[str, Any]] = []
    for i, a in enumerate(individuals):
        if len(name_tokens(a["nome"])) < 2 or _is_junk_text(a["nome"]):
            continue
        for b in individuals[i + 1:]:
            if not _same_name_loose(a["nome"], b["nome"]):
                continue
            ya, yb = birth(a), birth(b)
            motivo = ""
            if ya and yb and abs(ya - yb) <= 2:
                motivo = "mesmo nome e data de nascimento próxima"
            elif (a.get("pai") and b.get("pai")
                  and _same_name_loose(a["pai"], b["pai"])
                  and a.get("mae") and b.get("mae")
                  and _same_name_loose(a["mae"], b["mae"])):
                motivo = "mesmo nome e mesmos pais"
            elif any(_same_name_loose(x, y)
                     for x in a.get("conjuges", []) for y in b.get("conjuges", [])):
                motivo = "mesmo nome e mesmo cônjuge"
            if not motivo:
                continue
            out.append({
                "pessoa_a_id": a["id"], "pessoa_a_nome": a["nome"],
                "pessoa_a_nasc": ya or "",
                "pessoa_b_id": b["id"], "pessoa_b_nome": b["nome"],
                "pessoa_b_nasc": yb or "", "motivo": motivo,
            })
    return out


def write_links_checklist(links: list[dict[str, Any]], path: Path,
                          rows_by_id: dict[str, dict[str, Any]] | None = None) -> int:
    """Checklist local (não partilhar: pode conter pessoas vivas)."""
    ready = [r for r in links if r["confianca"] == "confirmado" and not r["verificar"]]
    rows_by_id = rows_by_id or {}
    path.parent.mkdir(parents=True, exist_ok=True)
    linhas = [
        "# Ligações a aplicar na árvore do MyHeritage",
        "",
        "> **Uso local.** Pode conter nomes de pessoas potencialmente vivas.",
        "> Não publicar nem enviar para fora do computador.",
        "",
        f"{len(ready)} ligações confirmadas e sem conflitos, entre pessoas que já",
        "existem na árvore. Abre o registo indicado, confirma os nomes e só depois",
        "editas o MyHeritage. No fim, exporta um GEDCOM novo e corre outra vez",
        "`scripts/gedcom_diff.py` para ver o que ficou.",
        "",
    ]
    titulos = {"filiação": "Pais e filhos", "casamento": "Casamentos",
               "irmandade": "Irmãos"}
    instrucoes = {
        "filiação": "No perfil de **{a}**, usa *Adicionar pai/mãe* e escolhe **{b}**.",
        "casamento": "No perfil de **{a}**, usa *Adicionar cônjuge/parceiro* e escolhe **{b}**.",
        "irmandade": "Liga **{a}** e **{b}** ao mesmo casal de pais.",
    }
    for relacao in ("filiação", "casamento", "irmandade"):
        grupo = [r for r in ready if r["relacao"] == relacao]
        if not grupo:
            continue
        linhas += [f"## {titulos[relacao]} ({len(grupo)})", ""]
        for r in grupo:
            row = rows_by_id.get(r["pessoa_a_id"], {})
            linhas.append(f"- [ ] **{r['acao']}**")
            linhas.append("  - " + instrucoes[relacao].format(
                a=r["pessoa_a_nome"], b=r["pessoa_b_nome"]))
            if row:
                atual = " · ".join(x for x in (
                    f"nasc. {row['nascimento']}" if row.get("nascimento") else "",
                    f"óbito {row['falecimento']}" if row.get("falecimento") else "",
                    f"local {row['local']}" if row.get("local") else "",
                    f"cônjuge {row['conjuge_ged']}" if row.get("conjuge_ged") else "",
                    f"pai {row['pai_ged']}" if row.get("pai_ged") else "",
                    f"mãe {row['mae_ged']}" if row.get("mae_ged") else "",
                ) if x)
                if atual:
                    linhas.append(f"  - como identificar **{r['pessoa_a_nome']}**: {atual}")
            linhas.append(f"  - evidência: {r['evidencia']}")
            if r.get("registo_id"):
                linhas.append(f"  - registo: {SITE_URL}/pessoa/{r['registo_id']}")
            if r["notas"]:
                linhas.append(f"  - nota: {r['notas']}")
        linhas.append("")
    path.write_text("\n".join(linhas), encoding="utf-8")
    return len(ready)


def write_table(rows: list[dict[str, Any]], path: Path,
                fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


CSV_FIELDS = [
    "gedcom_id", "nome", "nascimento", "falecimento", "local", "balde", "score",
    "evidencia", "vivo", "pai_ged", "mae_ged", "conjuge_ged", "registos_correspondentes",
    "db_id", "db_nome", "db_nasc", "db_obito", "db_casamento", "db_freguesia",
    "db_tipo", "db_pai", "db_mae", "db_conjuge", "db_profissao", "db_naturalidade",
    "motivos", "a_juntar",
]


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _esc(text: Any) -> str:
    return (str(text if text is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def write_html(rows: list[dict[str, Any]], path: Path, meta: dict[str, Any],
               privado: bool = False) -> None:
    counts = {b: sum(1 for r in rows if r["balde"] == b)
              for b in (BUCKET_OK, BUCKET_MAYBE, BUCKET_NONE)}
    body = []
    for r in rows:
        body.append(
            "<tr data-bucket='{b}' data-nome='{n}'>"
            "<td><span class='badge {b}'>{b}</span></td>"
            "<td class='num'>{s}</td>"
            "<td><b>{nome}</b><br><small>{life}</small><br><small class='muted'>{local}</small></td>"
            "<td><b>{dbnome}</b><br><small>{dblife}</small><br><small class='muted'>{dblocal} · {dbtipo}</small></td>"
            "<td><small class='muted'>{ev}</small><br><small>{motivos}</small><br><small class='warn'>{juntar}</small></td>"
            "<td><small>{alt}</small></td>"
            "</tr>".format(
                b=_esc(r["balde"]), n=_esc(r["nome"].lower()),
                s=r["score"], nome=_esc(r["nome"]),
                life=_esc(" / ".join(x for x in (r["nascimento"], r["falecimento"]) if x)),
                local=_esc(r["local"]),
                dbnome=_esc(r["db_nome"] or "—"),
                dblife=_esc(" / ".join(x for x in (r["db_nasc"], r["db_obito"]) if x)),
                dblocal=_esc(r["db_freguesia"]), dbtipo=_esc(r["db_tipo"]),
                ev=_esc(r.get("evidencia", "")),
                motivos=_esc(r["motivos"]),
                juntar=_esc(r["a_juntar"]),
                alt=_esc(" | ".join(f"{a['score']} {a['nome']}" for a in r.get("alternativas", []))),
            )
        )
    html = f"""<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MyHeritage × registos paroquiais — diagnóstico</title>
<style>
:root{{--bg:#0f1117;--bg2:#1a1d27;--bg3:#22263a;--bd:#2e3347;--tx:#e8eaf6;--tx2:#8b93b8;--ac:#6c63ff}}
*{{box-sizing:border-box}}body{{margin:0;font-family:system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--tx)}}
header{{padding:24px 28px;background:var(--bg2);border-bottom:1px solid var(--bd)}}
h1{{margin:0 0 6px;font-size:1.3rem}}p{{margin:0;color:var(--tx2);font-size:.85rem}}
.cards{{display:flex;gap:12px;padding:18px 28px;flex-wrap:wrap}}
.card{{background:var(--bg2);border:1px solid var(--bd);border-radius:10px;padding:12px 18px;min-width:150px}}
.card b{{display:block;font-size:1.5rem}}.card span{{font-size:.75rem;color:var(--tx2)}}
.tools{{display:flex;gap:10px;padding:0 28px 12px;flex-wrap:wrap}}
input,select{{background:var(--bg3);border:1px solid var(--bd);color:var(--tx);border-radius:8px;padding:8px 12px;font-size:.85rem}}
table{{width:100%;border-collapse:collapse;font-size:.82rem}}
th,td{{text-align:left;padding:9px 12px;border-bottom:1px solid var(--bd);vertical-align:top}}
th{{position:sticky;top:0;background:var(--bg3);font-size:.72rem;text-transform:uppercase;letter-spacing:.04em;color:var(--tx2)}}
tbody tr:hover{{background:#191c26}}
.badge{{padding:2px 8px;border-radius:99px;font-size:.68rem;font-weight:700;text-transform:uppercase}}
.badge.confirmado{{background:#10331f;color:#4ade80}}
.badge.provavel{{background:#33290f;color:#fbbf24}}
.badge.sem_match{{background:#331518;color:#f87171}}
.num{{font-weight:700}}.muted{{color:var(--tx2)}}.warn{{color:#fbbf24}}
td small{{line-height:1.45}}
</style></head><body>
<header><h1>MyHeritage × registos paroquiais</h1>
<p>{len(rows)} pessoas no GEDCOM · fonte: {_esc(meta.get('source') or 'GEDCOM')} · gerado {time.strftime('%Y-%m-%d %H:%M')}</p>
{'<p class="warn">Versão pública: pessoas potencialmente vivas estão ocultadas.</p>' if privado else ''}</header>
<div class="cards">
<div class="card"><b>{counts[BUCKET_OK]}</b><span>confirmados</span></div>
<div class="card"><b>{counts[BUCKET_MAYBE]}</b><span>prováveis (rever)</span></div>
<div class="card"><b>{counts[BUCKET_NONE]}</b><span>sem correspondência</span></div>
</div>
<div class="tools">
<input id="q" placeholder="filtrar por nome…" oninput="apply()">
<select id="b" onchange="apply()"><option value="">todos os baldes</option>
<option value="confirmado">confirmados</option><option value="provavel">prováveis</option>
<option value="sem_match">sem correspondência</option></select>
<span id="n" class="muted" style="align-self:center"></span>
</div>
<table><thead><tr><th>Balde</th><th>Score</th><th>MyHeritage (GEDCOM)</th><th>Registo na BD</th><th>Motivos / o que juntar</th><th>Alternativas</th></tr></thead>
<tbody>{''.join(body)}</tbody></table>
<script>
function apply(){{const q=document.getElementById('q').value.toLowerCase(),b=document.getElementById('b').value;
let n=0;document.querySelectorAll('tbody tr').forEach(tr=>{{const ok=(!q||tr.dataset.nome.includes(q))&&(!b||tr.dataset.bucket===b);
tr.style.display=ok?'':'none';if(ok)n++;}});document.getElementById('n').textContent=n+' linhas';}}
apply();
</script></body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def read_gedcom(path: Path) -> tuple[bytes, str]:
    """Aceita .ged ou .zip (o export do MyHeritage vem num zip)."""
    data = path.read_bytes()
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            geds = [n for n in zf.namelist() if n.lower().endswith(".ged")]
            if not geds:
                sys.exit("O zip não contém nenhum ficheiro .ged")
            return zf.read(geds[0]), geds[0]
    return data, path.name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnóstico GEDCOM (MyHeritage) × registos paroquiais")
    ap.add_argument("gedcom", help="ficheiro .ged ou .zip exportado do MyHeritage")
    ap.add_argument("--out", default=str(ROOT / "output" / "gedcom_diff"),
                    help="pasta de saída (default: output/gedcom_diff)")
    ap.add_argument("--db-cache", default=str(ROOT / "output" / "gedcom_diff" / "db_snapshot.json"))
    ap.add_argument("--db-json", default="", help="usar um snapshot JSON local em vez do Supabase")
    ap.add_argument("--refresh-db", action="store_true", help="voltar a descarregar a BD")
    ap.add_argument("--gedcom-only", action="store_true", help="não cruzar; só resumir o GEDCOM")
    ap.add_argument("--top", type=int, default=3, help="nº de candidatos alternativos no relatório")
    ap.add_argument("--sem-plano", action="store_true",
                    help="não gerar os CSV de melhorias da árvore/BD/parentes")
    args = ap.parse_args(argv)

    path = Path(args.gedcom)
    if not path.exists():
        sys.exit(f"Ficheiro não encontrado: {path}")

    raw, inner_name = read_gedcom(path)
    parsed = parse_gedcom(raw)
    inds = parsed["individuos"]
    fams = parsed["familias"]
    print(f"GEDCOM: {inner_name}")
    print(f"  meta: {parsed['meta']}")
    print(f"  indivíduos: {len(inds)}  famílias: {len(fams)}")
    with_dates = sum(1 for i in inds if _first_year(i, ("BIRT", "CHR", "BAPM", "DEAT", "BURI")))
    print(f"  com data de nascimento/óbito: {with_dates} ({with_dates * 100 // max(1, len(inds))}%)")
    if not inds:
        sys.exit("Nenhum indivíduo encontrado — o ficheiro é mesmo um GEDCOM?")

    if args.gedcom_only:
        print("\n--gedcom-only: sem cruzamento.")
        return 0

    records = load_db(args)
    print(f"A cruzar {len(inds)} pessoas com {len(records)} registos…")
    t0 = time.time()
    rows = match_all(inds, records, top_n=args.top)
    print(f"Cruzamento concluído em {time.time() - t0:.1f}s")

    out = Path(args.out)
    write_csv(rows, out / "relatorio.csv")
    write_html(rows, out / "relatorio.html", parsed["meta"])

    public = public_rows(rows, inds)
    write_csv(public, out / "relatorio_publico.csv")
    write_html(public, out / "relatorio_publico.html", parsed["meta"], privado=True)
    mascarados = sum(1 for r in public if r.get("vivo"))
    print(f"\nRelatório público: {mascarados} pessoas potencialmente vivas ocultadas")

    counts = {b: sum(1 for r in rows if r["balde"] == b)
              for b in (BUCKET_OK, BUCKET_MAYBE, BUCKET_NONE)}
    print("\nResultado:")
    print(f"  confirmados .......... {counts[BUCKET_OK]}")
    print(f"  prováveis ............ {counts[BUCKET_MAYBE]}")
    print(f"  sem correspondência .. {counts[BUCKET_NONE]}")
    with_extra = sum(1 for r in rows if r["a_juntar"])
    print(f"  com informação a juntar {with_extra}")
    print(f"\nRelatórios:\n  {out / 'relatorio.csv'}\n  {out / 'relatorio.html'}\n"
          f"  {out / 'relatorio_publico.html'} (para partilhar)")

    if not args.sem_plano:
        improvements = build_tree_improvements(rows, inds)
        write_table(improvements, out / "melhorias_arvore.csv", IMPROVEMENT_FIELDS)
        suggestions = build_db_suggestions(rows, inds)
        write_table(suggestions, out / "sugestoes_bd.csv", DB_SUGGESTION_FIELDS)
        write_db_suggestions_sql(suggestions, out / "sugestoes_bd.sql")
        relatives = build_relative_candidates(rows, inds, records)
        write_table(relatives, out / "parentes_candidatos.csv", RELATIVE_FIELDS)
        ambiguous: list[dict[str, Any]] = []
        links = build_tree_links(rows, inds, relatives, ambiguous)
        write_table(links, out / "ligacoes_arvore.csv", LINK_FIELDS)
        write_table(ambiguous, out / "ligacoes_ambiguas.csv", AMBIGUOUS_FIELDS)
        prontas = write_links_checklist(
            links, out / "ligacoes_lote1.md",
            {r["gedcom_id"]: r for r in rows})
        novos = [r for r in relatives if r["ja_na_arvore"] == "não"
                 and r["confianca"] == "confirmado"
                 and (r["candidato_nasc"] or r["candidato_obito"]
                      or r["candidato_tipo"] == "MARR")]
        write_table(novos, out / "parentes_lote1.csv", RELATIVE_FIELDS)
        dup = build_duplicate_pairs(inds)
        write_table(dup, out / "duplicados_arvore.csv", DUPLICATE_FIELDS)
        print("\nPlanos (ficheiros locais, não enviados):")
        print(f"  melhorias da árvore ..... {len(improvements)} sugestões -> melhorias_arvore.csv")
        print(f"  sugestões para a BD ..... {len(suggestions)} (só falecidos) -> sugestoes_bd.csv/.sql")
        print(f"  parentes candidatos ..... {len(relatives)} -> parentes_candidatos.csv")
        print(f"  ligações na árvore ...... {len(links)} em falta -> ligacoes_arvore.csv")
        print(f"  ligações ambíguas ....... {len(ambiguous)} a confirmar -> ligacoes_ambiguas.csv")
        print(f"  lote 1 (ligações) ....... {prontas} prontas -> ligacoes_lote1.md")
        print(f"  lote 1 (parentes novos) . {len(novos)} com data -> parentes_lote1.csv")
        print(f"  duplicados na árvore .... {len(dup)} pares -> duplicados_arvore.csv")

    top = [r for r in rows if r["balde"] == BUCKET_OK
           and (r["falecimento"] or (r["nascimento"][:4].isdigit() and int(r["nascimento"][:4]) <= 1920))][:10]
    if top:
        print("\nPrimeiros confirmados:")
        for r in top:
            print(f"  [{r['score']:>3}] {r['nome']}  ≈  {r['db_nome']} ({r['db_freguesia']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
