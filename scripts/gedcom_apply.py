#!/usr/bin/env python3
"""Aplica à árvore GEDCOM as melhorias confirmadas nos registos paroquiais.

Lê o GEDCOM original e os planos gerados por `scripts/gedcom_diff.py`:

  - output/gedcom_diff/melhorias_arvore.csv   (só `confirmado`)
  - output/gedcom_diff/parentes_candidatos.csv (só `confirmado` e novos)
  - output/gedcom_diff/ligacoes_arvore.csv     (só `confirmado` e sem aviso)
  - output/gedcom_diff/db_snapshot.json       (datas/locais dos assentos)

Escreve:

  - output/gedcom_diff/myheritage_atualizado.ged  (privado, chmod 600)
  - output/gedcom_diff/atualizacao_gedcom.csv     (detalhe, privado)
  - output/gedcom_diff/atualizacao_gedcom.md      (resumo, sem nomes)

O ficheiro produzido é uma proposta: deve ser revisto/importado no MyHeritage.
Nunca é enviado para a base de dados pública nem commitado para o repositório.

Uso:
    python3 scripts/gedcom_apply.py imports/myheritage.ged
    python3 scripts/gedcom_apply.py imports/myheritage.ged --dry-run
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import OrderedDict, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import gedcom_diff as gd  # noqa: E402

DEFAULT_DIR = ROOT / "output" / "gedcom_diff"
MONTHS_GEDCOM = {
    1: "JAN", 2: "FEB", 3: "MAR", 4: "APR", 5: "MAY", 6: "JUN",
    7: "JUL", 8: "AUG", 9: "SEP", 10: "OCT", 11: "NOV", 12: "DEC",
}

LOG_FIELDS = [
    "categoria", "estado", "gedcom_id", "pessoa", "acao", "campo",
    "valor", "fonte", "motivo",
]

CONFIRMED = "confirmado"


# ---------------------------------------------------------------------------
# Datas e nomes
# ---------------------------------------------------------------------------
def iso_to_gedcom_date(value: str | None) -> str:
    """'1825-12-15' -> '15 DEC 1825'; deixa datas GEDCOM como estão."""
    text = (value or "").strip()
    if not text:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{day:02d} {MONTHS_GEDCOM[month]} {year:04d}"
    m = re.match(r"^(\d{4})-(\d{2})$", text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return f"{MONTHS_GEDCOM[month]} {year:04d}"
    if re.match(r"^\d{4}$", text):
        return text
    return text


def split_display_name(full: str) -> tuple[str, str]:
    """Divide um nome completo em (nome próprio, apelido) para GEDCOM.

    Usa a última partícula (de/da/do/dos/das) como início do apelido. Sem
    partículas, o último token é o apelido. Mantém a grafia original.
    """
    parts = [p for p in re.split(r"\s+", (full or "").strip()) if p]
    if not parts:
        return "", ""
    for i in range(len(parts) - 1, 0, -1):
        if gd._norm(parts[i]) in gd.PARTICLES:
            return " ".join(parts[:i]), " ".join(parts[i:])
    if len(parts) >= 2:
        return " ".join(parts[:-1]), parts[-1]
    return parts[0], ""


_FEMALE_NAMES = {
    "maria", "ana", "anna", "antonia", "joana", "joaquina", "francisca",
    "isabel", "ines", "teresa", "theresa", "catarina", "catharina",
    "margarida", "rita", "rosa", "luzia", "luiza", "luisa", "carolina",
    "carlota", "josefa", "josefina", "manuela", "marta", "matilde",
    "beatriz", "branca", "clara", "constanca", "doroteia", "delfina",
    "eulalia", "evangelina", "filomena", "floriana", "genoveva", "gloria",
    "gracinda", "guilhermina", "herminia", "hipolita", "ignacia", "irene",
    "jacinta", "julia", "leonor", "lidia", "lilia", "lina", "lucia",
    "mafalda", "monica", "narcisa", "natalia", "olivia", "paula",
    "perpetua", "rosalia", "salome", "sofia", "susana", "teodora",
    "ursula", "valentina", "veronica", "virginia", "amelia", "emilia",
    "cecilia", "celia", "elisa", "elvira", "ester", "esther", "eva",
    "fatima", "helena", "irma", "laura", "lurdes", "madalena", "marcia",
    "nadia", "noemia", "priscila", "raquel", "rebeca", "rute", "sara",
    "silvia", "socorro", "solange", "sonia", "tatiana", "vera", "zulmira",
}
_MALE_NAMES = {
    "joao", "jose", "antonio", "manoel", "manuel", "francisco", "joaquim",
    "pedro", "paulo", "lucas", "mateus", "marcos", "marcus", "miguel",
    "gabriel", "rafael", "daniel", "samuel", "tomas", "simao", "sebastiao",
    "domingos", "goncalo", "rodrigo", "duarte", "diogo", "afonso", "alberto",
    "alexandre", "andre", "artur", "augusto", "bento", "bernardo", "carlos",
    "cesar", "cristiano", "david", "eduardo", "elias", "ernesto", "estevao",
    "fabio", "felix", "fernando", "filipe", "frederico", "gerardo",
    "gil", "guilherme", "henrique", "hugo", "ivo", "jacinto", "jeronimo",
    "jorge", "julio", "leandro", "leonardo", "luis", "luiz", "mario",
    "martinho", "matias", "nelson", "nicolau", "nuno", "oscar", "otavio",
    "raimundo", "ricardo", "roberto", "rogerio", "rui", "salvador",
    "santiago", "serafim", "silvestre", "teodoro", "tiago", "vasco",
    "vicente", "vitor", "walter",
}


def guess_sex(full: str) -> str:
    """Adivinha o sexo pelo primeiro nome, de forma conservadora.

    Devolve "" quando não há evidência suficiente: é melhor não gravar SEX do
    que gravar um sexo errado.
    """
    parts = [p for p in re.split(r"\s+", (full or "").strip()) if p]
    if not parts:
        return ""
    first = gd._norm(parts[0])
    if first in _FEMALE_NAMES:
        return "F"
    if first in _MALE_NAMES:
        return "M"
    if first.endswith("a"):
        return "F"
    if first.endswith("o"):
        return "M"
    return ""


# ---------------------------------------------------------------------------
# Editor GEDCOM de baixo nível
# ---------------------------------------------------------------------------
class Record:
    __slots__ = ("xref", "rtype", "lines")

    def __init__(self, xref: str | None, rtype: str, lines: list[str]):
        self.xref = xref
        self.rtype = rtype
        self.lines = lines


def _tag_value(line: str) -> tuple[str, str]:
    parts = line.split(None, 2)
    if len(parts) < 2:
        return "", ""
    return parts[1], (parts[2] if len(parts) > 2 else "")


def split_records(text: str) -> list[Record]:
    records: list[Record] = []
    cur: Record | None = None
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("0 "):
            m = re.match(r"^0\s+(@[^@]+@)\s+(\w+)", line)
            if m:
                cur = Record(m.group(1), m.group(2), [line])
            else:
                parts = line.split(None, 2)
                cur = Record(None, parts[1] if len(parts) > 1 else "", [line])
            records.append(cur)
        elif cur is not None:
            cur.lines.append(line)
    return records


class GedcomEditor:
    def __init__(self, text: str):
        self.newline = "\r\n" if "\r\n" in text else "\n"
        if text.startswith("\ufeff"):
            text = text[1:]
        self.records = split_records(text)
        self.by_xref: dict[str, Record] = {
            r.xref: r for r in self.records if r.xref
        }
        self.new_individuals: set[str] = set()
        self._next_indi_id = self._max_id("@I", 500001)
        self._next_fam_id = self._max_id("@F", 500001)

    def _max_id(self, prefix: str, start: int) -> int:
        best = start - 1
        pat = re.compile(r"^" + re.escape(prefix) + r"(\d+)@$")
        for xref in self.by_xref:
            m = pat.match(xref)
            if m:
                best = max(best, int(m.group(1)))
        return best + 1

    def _new_id(self, prefix: str, attr: str) -> str:
        value = getattr(self, attr)
        while f"{prefix}{value}@" in self.by_xref:
            value += 1
        setattr(self, attr, value + 1)
        return f"{prefix}{value}@"

    def serialize(self) -> str:
        lines: list[str] = []
        for rec in self.records:
            lines.extend(rec.lines)
        return self.newline.join(lines) + self.newline

    def add_record(self, rec: Record) -> None:
        for i, existing in enumerate(self.records):
            if existing.rtype == "TRLR":
                self.records.insert(i, rec)
                break
        else:
            self.records.append(rec)
        if rec.xref:
            self.by_xref[rec.xref] = rec

    # -- linhas -------------------------------------------------------------
    @staticmethod
    def _event_block(rec: Record, tag: str) -> tuple[int, int] | None:
        for i, line in enumerate(rec.lines):
            if not line.startswith("1 "):
                continue
            if _tag_value(line)[0] == tag:
                end = i + 1
                while end < len(rec.lines) and not rec.lines[end].startswith(("0 ", "1 ")):
                    end += 1
                return i, end
        return None

    @staticmethod
    def _event_sub(rec: Record, tag: str, sub: str) -> str | None:
        block = GedcomEditor._event_block(rec, tag)
        if not block:
            return None
        start, end = block
        for line in rec.lines[start + 1:end]:
            if line.startswith(f"2 {sub} "):
                return line[len(f"2 {sub} "):]
            if line == f"2 {sub}":
                return ""
        return None

    @staticmethod
    def set_event_sub(rec: Record, tag: str, sub: str, value: str) -> bool:
        if not value:
            return False
        block = GedcomEditor._event_block(rec, tag)
        if not block:
            rec.lines.append(f"1 {tag}")
            rec.lines.append(f"2 {sub} {value}")
            return True
        start, end = block
        for i in range(start + 1, end):
            line = rec.lines[i]
            if line == f"2 {sub}" or line.startswith(f"2 {sub} "):
                old = line[len(f"2 {sub}"):].strip()
                if old == value:
                    return False
                rec.lines[i] = f"2 {sub} {value}"
                return True
        rec.lines.insert(end, f"2 {sub} {value}")
        return True

    @staticmethod
    def get_name(rec: Record) -> str:
        for line in rec.lines:
            if line.startswith("1 NAME "):
                return gd._split_name(line[len("1 NAME "):])[0] + " " + \
                    gd._split_name(line[len("1 NAME "):])[1]
        return ""

    @staticmethod
    def set_name(rec: Record, full_name: str) -> None:
        given, surname = split_display_name(full_name)
        new_line = f"1 NAME {given} /{surname}/"
        for i, line in enumerate(rec.lines):
            if not line.startswith("1 NAME "):
                continue
            rec.lines[i] = new_line
            end = i + 1
            while end < len(rec.lines) and not rec.lines[end].startswith(("0 ", "1 ")):
                end += 1
            # Atualiza GIVN/SURN imediatos, se existirem.
            seen = set()
            insert_at = i + 1
            j = i + 1
            while j < end:
                tag, _ = _tag_value(rec.lines[j])
                if tag in ("GIVN", "SURN"):
                    seen.add(tag)
                    value = given if tag == "GIVN" else surname
                    rec.lines[j] = f"2 {tag} {value}".rstrip()
                    insert_at = j + 1
                j += 1
            if "GIVN" not in seen:
                rec.lines.insert(i + 1, f"2 GIVN {given}")
                insert_at = i + 2
                end += 1
            if "SURN" not in seen and surname:
                rec.lines.insert(insert_at, f"2 SURN {surname}")
            return

    @staticmethod
    def add_famc(rec: Record, fam_id: str) -> None:
        if f"1 FAMC {fam_id}" not in rec.lines:
            rec.lines.append(f"1 FAMC {fam_id}")

    @staticmethod
    def add_fams(rec: Record, fam_id: str) -> None:
        if f"1 FAMS {fam_id}" not in rec.lines:
            rec.lines.append(f"1 FAMS {fam_id}")

    @staticmethod
    def add_child(fam: Record, child_id: str) -> None:
        if f"1 CHIL {child_id}" not in fam.lines:
            # Insere antes de MARR/NOTE para manter os filhos juntos.
            insert_at = len(fam.lines)
            for i, line in enumerate(fam.lines):
                tag, _ = _tag_value(line)
                if tag in ("MARR", "NOTE", "SOUR", "RIN", "_UID"):
                    insert_at = i
                    break
            fam.lines.insert(insert_at, f"1 CHIL {child_id}")

    @staticmethod
    def get_spouse(fam: Record, role: str) -> str:
        for line in fam.lines:
            if line.startswith(f"1 {role} "):
                return line[len(f"1 {role} "):].strip()
        return ""

    @staticmethod
    def set_spouse(fam: Record, role: str, ind_id: str) -> bool:
        current = GedcomEditor.get_spouse(fam, role)
        if current:
            return current == ind_id
        fam.lines.append(f"1 {role} {ind_id}")
        return True

    @staticmethod
    def add_occurrence(rec: Record, value: str) -> None:
        rec.lines.append(f"1 OCCU {value}")

    # -- novos registos -----------------------------------------------------
    def add_individual(self, name: str, sex: str = "", birt: tuple[str, str] | None = None,
                       deat: tuple[str, str] | None = None, note: str = "",
                       key: str = "") -> str:
        iid = self._new_id("@I", "_next_indi_id")
        given, surname = split_display_name(name)
        lines = [f"0 {iid} INDI", f"1 NAME {given} /{surname}/"]
        if surname:
            lines.append(f"2 GIVN {given}")
            lines.append(f"2 SURN {surname}")
        else:
            lines.append(f"2 GIVN {given}")
        if sex:
            lines.append(f"1 SEX {sex}")
        for tag, event in (("BIRT", birt), ("DEAT", deat)):
            if not event:
                continue
            lines.append(f"1 {tag}")
            date, place = event
            if date:
                lines.append(f"2 DATE {date}")
            if place:
                lines.append(f"2 PLAC {place}")
        if note:
            lines.append(f"1 NOTE {note}")
        if key:
            lines.append(f"1 _OBITOS_KEY {key}")
        rec = Record(iid, "INDI", lines)
        self.add_record(rec)
        self.new_individuals.add(iid)
        return iid

    def add_family(self, husb: str = "", wife: str = "", children: list[str] | None = None,
                   marr: tuple[str, str] | None = None, note: str = "",
                   key: str = "") -> str:
        fid = self._new_id("@F", "_next_fam_id")
        lines = [f"0 {fid} FAM"]
        if husb:
            lines.append(f"1 HUSB {husb}")
        if wife:
            lines.append(f"1 WIFE {wife}")
        for child in children or []:
            lines.append(f"1 CHIL {child}")
        if marr:
            lines.append("1 MARR")
            date, place = marr
            if date:
                lines.append(f"2 DATE {date}")
            if place:
                lines.append(f"2 PLAC {place}")
        if note:
            lines.append(f"1 NOTE {note}")
        if key:
            lines.append(f"1 _OBITOS_KEY {key}")
        rec = Record(fid, "FAM", lines)
        self.add_record(rec)
        return fid


# ---------------------------------------------------------------------------
# Estado da árvore (recalculado depois de cada alteração)
# ---------------------------------------------------------------------------
class TreeState:
    def __init__(self, parsed: dict[str, Any]):
        self.inds: dict[str, dict[str, Any]] = {
            p["id"]: p for p in parsed["individuos"]
        }
        self.fams: dict[str, dict[str, Any]] = parsed["familias"]
        self.by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in self.inds.values():
            self.by_name[gd._norm_name(p["nome"])].append(p)

    def family_spouse_id(self, fam_id: str, role: str) -> str:
        return (self.fams.get(fam_id) or {}).get(
            "husband" if role == "HUSB" else "wife") or ""

    def children(self, fam_id: str) -> list[str]:
        return list((self.fams.get(fam_id) or {}).get("children") or [])

    def is_parent(self, parent_id: str, child_id: str) -> bool:
        child = self.inds.get(child_id)
        if not child:
            return False
        for fam_id in child.get("famc", []):
            fam = self.fams.get(fam_id) or {}
            if parent_id in (fam.get("husband"), fam.get("wife")):
                return True
        return False

    def is_spouse(self, a_id: str, b_id: str) -> bool:
        a = self.inds.get(a_id)
        if not a:
            return False
        for fam_id in a.get("fams", []):
            fam = self.fams.get(fam_id) or {}
            if {a_id, b_id} <= {fam.get("husband"), fam.get("wife")}:
                return True
        return False

    def is_sibling(self, a_id: str, b_id: str) -> bool:
        if a_id == b_id:
            return False
        a = self.inds.get(a_id)
        b = self.inds.get(b_id)
        if not a or not b:
            return False
        return bool(set(a.get("famc", [])) & set(b.get("famc", [])))

    def ancestors(self, ind_id: str) -> set[str]:
        out: set[str] = set()
        stack = [ind_id]
        while stack:
            current = stack.pop()
            ind = self.inds.get(current)
            if not ind:
                continue
            for fam_id in ind.get("famc", []):
                fam = self.fams.get(fam_id) or {}
                for parent in (fam.get("husband"), fam.get("wife")):
                    if parent and parent not in out:
                        out.add(parent)
                        stack.append(parent)
        return out

    def is_ancestor(self, ancestor_id: str, ind_id: str) -> bool:
        return ancestor_id in self.ancestors(ind_id)

    def family_for_spouse(self, ind_id: str, spouse_name: str) -> str:
        """Família de `ind_id` cujo cônjuge tem o nome indicado."""
        target = gd._norm_name(spouse_name)
        candidates: list[str] = []
        for fam_id in self.inds.get(ind_id, {}).get("fams", []):
            fam = self.fams.get(fam_id) or {}
            for role in ("husband", "wife"):
                other = fam.get(role)
                if other and other != ind_id and other in self.inds:
                    if gd._norm_name(self.inds[other]["nome"]) == target:
                        candidates.append(fam_id)
        return candidates[0] if len(candidates) == 1 else ""


# ---------------------------------------------------------------------------
# Registo de ações
# ---------------------------------------------------------------------------
class Log:
    def __init__(self):
        self.rows: list[dict[str, str]] = []

    def add(self, categoria: str, estado: str, gedcom_id: str = "",
            pessoa: str = "", acao: str = "", campo: str = "",
            valor: str = "", fonte: str = "", motivo: str = "") -> None:
        self.rows.append({
            "categoria": categoria,
            "estado": estado,
            "gedcom_id": gedcom_id,
            "pessoa": pessoa,
            "acao": acao,
            "campo": campo,
            "valor": valor,
            "fonte": fonte,
            "motivo": motivo,
        })

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = OrderedDict()
        for row in self.rows:
            cat = row["categoria"]
            state = row["estado"]
            out.setdefault(cat, {"aplicado": 0, "ignorado": 0, "conflito": 0})
            out[cat][state] = out[cat].get(state, 0) + 1
        return out


def _new_state(editor: GedcomEditor) -> TreeState:
    return TreeState(gd.parse_gedcom(editor.serialize()))


# ---------------------------------------------------------------------------
# Operações de ligação
# ---------------------------------------------------------------------------
def link_parent(editor: GedcomEditor, state: TreeState, child: dict[str, Any],
                parent_id: str, role: str) -> bool:
    """Liga `parent_id` como pai/mãe de `child`, usando a família existente."""
    role_tag = "HUSB" if role == "pai" else "WIFE"
    other_tag = "WIFE" if role_tag == "HUSB" else "HUSB"
    child_rec = editor.by_xref.get(child["id"])
    if not child_rec:
        return False

    famc = list(child.get("famc") or [])
    # Já ligado?
    for fam_id in famc:
        if state.family_spouse_id(fam_id, role_tag) == parent_id:
            return True

    chosen = ""
    for fam_id in famc:
        fam = state.fams.get(fam_id) or {}
        current = fam.get("husband" if role_tag == "HUSB" else "wife")
        if not current:
            # Prefere famílias que já têm o outro progenitor.
            other = fam.get("wife" if role_tag == "HUSB" else "husband")
            if not chosen or other:
                chosen = fam_id
                if other:
                    break

    if chosen:
        fam_rec = editor.by_xref.get(chosen)
        if not fam_rec:
            return False
        if not editor.set_spouse(fam_rec, role_tag, parent_id):
            return False
    else:
        fam_id = editor.add_family(
            husb=parent_id if role_tag == "HUSB" else "",
            wife=parent_id if role_tag == "WIFE" else "",
            children=[child["id"]],
        )
        editor.add_famc(child_rec, fam_id)
        chosen = fam_id

    parent_rec = editor.by_xref.get(parent_id)
    if parent_rec:
        editor.add_fams(parent_rec, chosen)
    editor.add_famc(child_rec, chosen)
    return True


def link_child(editor: GedcomEditor, state: TreeState, parent: dict[str, Any],
               child_id: str, child_year: int | None = None) -> bool:
    """Acrescenta `child_id` como filho de `parent`, escolhendo a família."""
    if state.is_parent(parent["id"], child_id):
        return True
    if state.is_ancestor(child_id, parent["id"]) or state.is_spouse(parent["id"], child_id):
        return False

    fams = list(parent.get("fams") or [])
    chosen = ""
    if len(fams) == 1:
        chosen = fams[0]
    elif fams:
        # Escolhe o casamento anterior mais próximo da data do filho.
        best: tuple[int, str] | None = None
        for fam_id in fams:
            fam = state.fams.get(fam_id) or {}
            marr = None
            for ev in (fam.get("events") or {}).get("MARR", []):
                marr = gd.parse_gedcom_date(ev.get("date"))
                break
            marr_year = marr.get("year") if marr else None
            if child_year and marr_year and marr_year <= child_year:
                dist = child_year - marr_year
            elif child_year and marr_year:
                dist = 1000 + (marr_year - child_year)
            else:
                dist = 5000
            if best is None or dist < best[0]:
                best = (dist, fam_id)
        chosen = best[1] if best else fams[0]

    if not chosen:
        role = "HUSB" if (parent.get("sex") or "").upper() == "M" else "WIFE"
        chosen = editor.add_family(
            husb=parent["id"] if role == "HUSB" else "",
            wife=parent["id"] if role == "WIFE" else "",
            children=[child_id],
        )
        editor.add_fams(editor.by_xref[parent["id"]], chosen)
        editor.add_famc(editor.by_xref[child_id], chosen)
        return True

    fam_rec = editor.by_xref.get(chosen)
    if not fam_rec:
        return False
    editor.add_child(fam_rec, child_id)
    editor.add_famc(editor.by_xref[child_id], chosen)
    editor.add_fams(editor.by_xref[parent["id"]], chosen)
    return True


def link_sibling(editor: GedcomEditor, state: TreeState, anchor: dict[str, Any],
                 sibling_id: str) -> bool:
    """Acrescenta `sibling_id` como irmão/irmã de `anchor`."""
    if state.is_sibling(anchor["id"], sibling_id):
        return True
    if (state.is_parent(anchor["id"], sibling_id)
            or state.is_parent(sibling_id, anchor["id"])
            or state.is_spouse(anchor["id"], sibling_id)):
        return False
    sibling_rec = editor.by_xref.get(sibling_id)
    anchor_rec = editor.by_xref.get(anchor["id"])
    if not sibling_rec or not anchor_rec:
        return False

    famc = list(anchor.get("famc") or [])
    if famc:
        chosen = famc[0]
        fam_rec = editor.by_xref.get(chosen)
        if not fam_rec:
            return False
        editor.add_child(fam_rec, sibling_id)
        editor.add_famc(sibling_rec, chosen)
        return True

    # Sem pais conhecidos: cria uma família só com os irmãos.
    fam_id = editor.add_family(children=[anchor["id"], sibling_id],
                               note="Irmãos sem pais identificados")
    editor.add_famc(anchor_rec, fam_id)
    editor.add_famc(sibling_rec, fam_id)
    return True


def create_spouse_family(editor: GedcomEditor, state: TreeState, anchor: dict[str, Any],
                         spouse_id: str, marr_date: str = "", marr_place: str = "",
                         note: str = "", key: str = "") -> str:
    """Cria uma família/casamento e devolve o id, ou "" se não for possível."""
    a_sex = (anchor.get("sex") or "").upper()
    b_sex = (state.inds.get(spouse_id, {}).get("sex") or "").upper()
    if a_sex == "M":
        husb, wife = anchor["id"], spouse_id
    elif a_sex == "F":
        husb, wife = spouse_id, anchor["id"]
    elif b_sex == "M":
        husb, wife = spouse_id, anchor["id"]
    elif b_sex == "F":
        husb, wife = anchor["id"], spouse_id
    else:
        husb, wife = anchor["id"], spouse_id

    fam_id = editor.add_family(
        husb=husb, wife=wife,
        marr=(marr_date, marr_place) if (marr_date or marr_place) else None,
        note=note, key=key,
    )
    for iid in (husb, wife):
        rec = editor.by_xref.get(iid)
        if rec:
            editor.add_fams(rec, fam_id)
    return fam_id


def _existing_by_name(state: TreeState, name: str,
                      exclude_id: str = "",
                      exclude_ids: set[str] | None = None) -> list[dict[str, Any]]:
    clean = gd._clean_name(name)
    excluded = set(exclude_ids or ())
    matches = [p for p in state.by_name.get(gd._norm_name(clean), [])
               if p["id"] != exclude_id and p["id"] not in excluded]
    if matches:
        return matches
    return [p for p in state.inds.values()
            if p["id"] != exclude_id and p["id"] not in excluded
            and gd._same_name_loose(p["nome"], clean)]


def _already_relative(state: TreeState, anchor: dict[str, Any], name: str,
                      relacao: str) -> bool:
    """Já existe uma pessoa com este nome ligada ao anchor nesta relação?"""
    candidates = _existing_by_name(state, name, exclude_id=anchor["id"])
    for person in candidates:
        if relacao == "cônjuge" and state.is_spouse(anchor["id"], person["id"]):
            return True
        if relacao == "filho/filha" and state.is_parent(anchor["id"], person["id"]):
            return True
        if relacao == "irmão/irmã" and state.is_sibling(anchor["id"], person["id"]):
            return True
    return False


# ---------------------------------------------------------------------------
# Aplicação das melhorias
# ---------------------------------------------------------------------------
def apply_name_corrections(editor: GedcomEditor, improvements: list[dict[str, str]],
                           log: Log) -> None:
    for row in improvements:
        if row["campo"] != "nome":
            continue
        rec = editor.by_xref.get(row["gedcom_id"])
        if not rec:
            log.add("nome", "ignorado", row["gedcom_id"], row["nome"],
                    "pessoa não encontrada no GEDCOM", row["campo"],
                    row["valor_sugerido"], row["db_tipo"], row["db_id"])
            continue
        old = GedcomEditor.get_name(rec)
        new = row["valor_sugerido"]
        if old == new:
            log.add("nome", "ignorado", row["gedcom_id"], row["nome"],
                    "nome já está limpo", row["campo"], new,
                    row["db_tipo"], row["db_id"])
            continue
        GedcomEditor.set_name(rec, new)
        log.add("nome", "aplicado", row["gedcom_id"], row["nome"],
                "nome corrigido", row["campo"], new,
                row["db_tipo"], row["db_id"])


def apply_parent(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                 log: Log) -> None:
    child = state.inds.get(row["gedcom_id"])
    role = "pai" if row["campo"] == "pai" else "mãe"
    if not child:
        log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                "pessoa não encontrada", row["campo"], row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return
    if child.get(role):
        log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                f"já tem {role} na árvore", row["campo"], row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return

    name = gd._clean_name(row["valor_sugerido"])
    if not name:
        log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                "nome vazio", row["campo"], "", row["db_tipo"], row["db_id"])
        return

    expected_sex = "M" if role == "pai" else "F"
    # Pai/mãe com o mesmo nome do filho: o MyHeritage costuma ter homónimos e
    # ligar ao próprio perfil (ou a um parente errado) criaria um ciclo. A
    # checklist manda criar uma pessoa separada.
    same_name = (gd._norm_name(child["nome"]) == gd._norm_name(name)
                 or gd._same_name_loose(child["nome"], name))
    if same_name:
        matches: list[dict[str, Any]] = []
    else:
        matches = _existing_by_name(state, name, exclude_id=child["id"],
                                    exclude_ids=editor.new_individuals)
    if len(matches) > 1:
        log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                f"nome com {len(matches)} homónimos na árvore; não ligado automaticamente",
                row["campo"], name, row["db_tipo"], row["db_id"])
        return

    if len(matches) == 1:
        parent = matches[0]
        if parent.get("sex") and parent["sex"] != expected_sex:
            log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                    "sexo incompatível com a relação", row["campo"], name,
                    row["db_tipo"], row["db_id"])
            return
        if state.is_parent(parent["id"], child["id"]):
            log.add(role, "ignorado", row["gedcom_id"], row["nome"],
                    f"já é {role}", row["campo"], name, row["db_tipo"], row["db_id"])
            return
        if state.is_ancestor(child["id"], parent["id"]):
            # Homónimo que criaria um ciclo: não liga, mas cria uma pessoa nova.
            matches = []
        else:
            parent_id = parent["id"]
            if link_parent(editor, state, child, parent_id, role):
                log.add(role, "aplicado", row["gedcom_id"], row["nome"],
                        f"ligado a pessoa existente ({parent_id})", row["campo"],
                        name, row["db_tipo"], row["db_id"])
            else:
                log.add(role, "conflito", row["gedcom_id"], row["nome"],
                        "não foi possível ligar à família existente", row["campo"],
                        name, row["db_tipo"], row["db_id"])
            return

    # Não existe (ou é homónimo do filho): cria uma pessoa nova.
    parent_id = editor.add_individual(
        name, sex=expected_sex,
        note=f"Fonte: registo {row['db_id']} ({row['db_tipo']})",
        key=f"IMP:{row['db_id']}:{role}:{child['id']}",
    )
    if link_parent(editor, state, child, parent_id, role):
        motivo = "criado novo homónimo do filho" if same_name else "criado novo"
        log.add(role, "aplicado", row["gedcom_id"], row["nome"],
                f"{motivo} {role} ({parent_id})", row["campo"], name,
                row["db_tipo"], row["db_id"])
    else:
        log.add(role, "conflito", row["gedcom_id"], row["nome"],
                f"criado {parent_id}, mas não foi possível ligar à família",
                row["campo"], name, row["db_tipo"], row["db_id"])


def apply_spouse_improvement(editor: GedcomEditor, state: TreeState,
                             row: dict[str, str], db: dict[int, dict[str, Any]],
                             log: Log) -> None:
    anchor = state.inds.get(row["gedcom_id"])
    if not anchor:
        log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                "pessoa não encontrada", "cônjuge", row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return

    name = gd._clean_name(row["valor_sugerido"])
    rec = db.get(int(row["db_id"])) if row["db_id"].isdigit() else None
    date = iso_to_gedcom_date(rec.get("data_casamento")) if rec else ""
    place = (rec or {}).get("freguesia") or ""
    if not name:
        log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                "nome vazio", "cônjuge", "", row["db_tipo"], row["db_id"])
        return

    # Um cônjuge já existente pode ser uma segunda núpcia. Só avança se o
    # assento tiver data e essa data ainda não estiver na árvore.
    second_marriage = bool(anchor.get("conjuges"))
    if second_marriage:
        if not date:
            log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                    "já tem cônjuge e o assento não tem data para distinguir "
                    "uma segunda núpcia", "cônjuge", name,
                    row["db_tipo"], row["db_id"])
            return
        wanted = gd.parse_gedcom_date(date)
        for fam_id in anchor.get("fams", []):
            fam = state.fams.get(fam_id) or {}
            for ev in (fam.get("events") or {}).get("MARR", []):
                existing = gd.parse_gedcom_date(ev.get("date"))
                if (existing and wanted and existing.get("year") == wanted.get("year")
                        and existing.get("month") == wanted.get("month")
                        and existing.get("day") == wanted.get("day")):
                    log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                            "casamento já existe na árvore", "cônjuge", name,
                            row["db_tipo"], row["db_id"])
                    return

    matches = _existing_by_name(state, name, exclude_id=anchor["id"],
                                exclude_ids=editor.new_individuals)
    if len(matches) > 1:
        log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                f"nome com {len(matches)} homónimos na árvore; não ligado automaticamente",
                "cônjuge", name, row["db_tipo"], row["db_id"])
        return

    if len(matches) == 1:
        spouse = matches[0]
        if state.is_spouse(anchor["id"], spouse["id"]):
            log.add("cônjuge", "ignorado", row["gedcom_id"], row["nome"],
                    "já são cônjuges", "cônjuge", name, row["db_tipo"], row["db_id"])
            return
        if (state.is_parent(anchor["id"], spouse["id"])
                or state.is_parent(spouse["id"], anchor["id"])
                or state.is_ancestor(anchor["id"], spouse["id"])
                or state.is_ancestor(spouse["id"], anchor["id"])):
            log.add("cônjuge", "conflito", row["gedcom_id"], row["nome"],
                    "ligação criaria uma relação impossível", "cônjuge", name,
                    row["db_tipo"], row["db_id"])
            return
        spouse_id = spouse["id"]
        acao = f"ligado a pessoa existente ({spouse_id})"
    else:
        sex = "F" if (anchor.get("sex") or "").upper() == "M" else \
              "M" if (anchor.get("sex") or "").upper() == "F" else guess_sex(name)
        spouse_id = editor.add_individual(
            name, sex=sex,
            note=f"Fonte: registo {row['db_id']} ({row['db_tipo']})",
            key=f"IMP:{row['db_id']}:cônjuge:{anchor['id']}",
        )
        acao = f"criado novo cônjuge ({spouse_id})"

    note = f"Fonte: registo {row['db_id']} ({row['db_tipo']})"
    if second_marriage:
        note += "; possível segunda núpcia, confirmar data"
        acao += " (possível segunda núpcia)"
    create_spouse_family(
        editor, state, anchor, spouse_id, date, place,
        note=note,
        key=f"IMP:{row['db_id']}:cônjuge:{anchor['id']}",
    )
    log.add("cônjuge", "aplicado", row["gedcom_id"], row["nome"], acao,
            "cônjuge", name, row["db_tipo"], row["db_id"])


def apply_marriage_date(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                        db: dict[int, dict[str, Any]], log: Log) -> None:
    anchor = state.inds.get(row["gedcom_id"])
    if not anchor:
        log.add("casamento", "ignorado", row["gedcom_id"], row["nome"],
                "pessoa não encontrada", "casamento", row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return
    date = iso_to_gedcom_date(row["valor_sugerido"])
    if not date:
        log.add("casamento", "ignorado", row["gedcom_id"], row["nome"],
                "data inválida", "casamento", row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return

    rec = db.get(int(row["db_id"])) if row["db_id"].isdigit() else None
    fam_id = ""
    if rec and rec.get("conjuge"):
        fam_id = state.family_for_spouse(anchor["id"], rec["conjuge"])
    fams = list(anchor.get("fams") or [])
    if not fam_id and len(fams) == 1:
        fam_id = fams[0]
    if not fam_id:
        log.add("casamento", "ignorado", row["gedcom_id"], row["nome"],
                "não foi possível identificar a família/cônjuge", "casamento",
                date, row["db_tipo"], row["db_id"])
        return

    fam = state.fams.get(fam_id) or {}
    marr = next(iter((fam.get("events") or {}).get("MARR", [])), None)
    if marr and marr.get("date"):
        existing = gd.parse_gedcom_date(marr.get("date"))
        wanted = gd.parse_gedcom_date(date)
        if (existing and wanted
                and existing.get("year") == wanted.get("year")
                and existing.get("month") == wanted.get("month")
                and existing.get("day") == wanted.get("day")):
            log.add("casamento", "ignorado", row["gedcom_id"], row["nome"],
                    "data já aplicada (mesmo casamento, registo do outro cônjuge)",
                    "casamento", date, row["db_tipo"], row["db_id"])
        else:
            log.add("casamento", "conflito", row["gedcom_id"], row["nome"],
                    f"família já tem outra data de casamento: {marr.get('date')}",
                    "casamento", date, row["db_tipo"], row["db_id"])
        return

    fam_rec = editor.by_xref.get(fam_id)
    if not fam_rec:
        log.add("casamento", "conflito", row["gedcom_id"], row["nome"],
                "família não encontrada no GEDCOM", "casamento", date,
                row["db_tipo"], row["db_id"])
        return
    GedcomEditor.set_event_sub(fam_rec, "MARR", "DATE", date)
    log.add("casamento", "aplicado", row["gedcom_id"], row["nome"],
            "data de casamento acrescentada", "casamento", date,
            row["db_tipo"], row["db_id"])


def _place_target(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                  db: dict[int, dict[str, Any]]) -> tuple[Record | None, str, str]:
    """Devolve (registo, tag do evento, subcampo) para a localidade."""
    tipo = (row["db_tipo"] or "").upper()
    anchor = state.inds.get(row["gedcom_id"])
    if not anchor:
        return None, "", ""
    rec = editor.by_xref.get(anchor["id"])
    if tipo == "MARR":
        db_rec = db.get(int(row["db_id"])) if row["db_id"].isdigit() else None
        fam_id = ""
        if db_rec and db_rec.get("conjuge"):
            fam_id = state.family_for_spouse(anchor["id"], db_rec["conjuge"])
        fams = list(anchor.get("fams") or [])
        if not fam_id and len(fams) == 1:
            fam_id = fams[0]
        if fam_id:
            return editor.by_xref.get(fam_id), "MARR", "PLAC"
        return None, "", ""
    if tipo == "DEAT":
        tags = ("DEAT", "BURI")
    else:
        tags = ("BIRT", "CHR", "BAPM")
    for tag in tags:
        if GedcomEditor._event_block(rec, tag):
            return rec, tag, "PLAC"
    return rec, tags[0], "PLAC"


def apply_place(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                db: dict[int, dict[str, Any]], log: Log) -> None:
    place = (row["valor_sugerido"] or "").strip()
    if not place:
        log.add("local", "ignorado", row["gedcom_id"], row["nome"],
                "local vazio", "local", "", row["db_tipo"], row["db_id"])
        return
    rec, tag, sub = _place_target(editor, state, row, db)
    if rec is None:
        log.add("local", "ignorado", row["gedcom_id"], row["nome"],
                "não foi possível identificar o evento", "local", place,
                row["db_tipo"], row["db_id"])
        return
    current = GedcomEditor._event_sub(rec, tag, sub)
    if current is not None:
        if current.strip() == place:
            log.add("local", "ignorado", row["gedcom_id"], row["nome"],
                    "local já preenchido", "local", place, row["db_tipo"], row["db_id"])
        else:
            log.add("local", "conflito", row["gedcom_id"], row["nome"],
                    f"local já diferente: {current}", "local", place,
                    row["db_tipo"], row["db_id"])
        return
    GedcomEditor.set_event_sub(rec, tag, sub, place)
    log.add("local", "aplicado", row["gedcom_id"], row["nome"],
            "local acrescentado", "local", place, row["db_tipo"], row["db_id"])


def apply_profession(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                     log: Log) -> None:
    anchor = state.inds.get(row["gedcom_id"])
    value = (row["valor_sugerido"] or "").strip()
    if not anchor:
        log.add("profissão", "ignorado", row["gedcom_id"], row["nome"],
                "pessoa não encontrada", "profissão", value,
                row["db_tipo"], row["db_id"])
        return
    if gd._gedcom_profession(anchor):
        log.add("profissão", "ignorado", row["gedcom_id"], row["nome"],
                "já tem profissão", "profissão", value, row["db_tipo"], row["db_id"])
        return
    rec = editor.by_xref.get(anchor["id"])
    if not rec:
        log.add("profissão", "conflito", row["gedcom_id"], row["nome"],
                "registo não encontrado", "profissão", value,
                row["db_tipo"], row["db_id"])
        return
    GedcomEditor.add_occurrence(rec, value)
    log.add("profissão", "aplicado", row["gedcom_id"], row["nome"],
            "profissão acrescentada", "profissão", value,
            row["db_tipo"], row["db_id"])


def apply_death(editor: GedcomEditor, state: TreeState, row: dict[str, str],
                log: Log) -> None:
    anchor = state.inds.get(row["gedcom_id"])
    date = iso_to_gedcom_date(row["valor_sugerido"])
    if not anchor or not date:
        log.add("óbito", "ignorado", row["gedcom_id"], row["nome"],
                "pessoa ou data inválida", "óbito", row["valor_sugerido"],
                row["db_tipo"], row["db_id"])
        return
    current = gd._first_event_date(anchor, ("DEAT", "BURI"))
    if current:
        log.add("óbito", "ignorado", row["gedcom_id"], row["nome"],
                "já tem data de óbito", "óbito", date,
                row["db_tipo"], row["db_id"])
        return
    rec = editor.by_xref.get(anchor["id"])
    if not rec:
        log.add("óbito", "conflito", row["gedcom_id"], row["nome"],
                "registo não encontrado", "óbito", date,
                row["db_tipo"], row["db_id"])
        return
    GedcomEditor.set_event_sub(rec, "DEAT", "DATE", date)
    log.add("óbito", "aplicado", row["gedcom_id"], row["nome"],
            "data de óbito acrescentada", "óbito", date,
            row["db_tipo"], row["db_id"])


def apply_link(editor: GedcomEditor, state: TreeState, row: dict[str, str],
               db: dict[int, dict[str, Any]], log: Log) -> None:
    """Aplica as 9 ligações confirmadas entre pessoas já existentes."""
    rel = row["relacao"]
    a = state.inds.get(row["pessoa_a_id"])
    b = state.inds.get(row["pessoa_b_id"])
    if not a or not b:
        log.add("ligação", "ignorado", row["pessoa_a_id"], row["pessoa_a_nome"],
                "pessoa não encontrada", rel, "", "ligações", row["registo_id"])
        return

    if rel == "casamento":
        if state.is_spouse(a["id"], b["id"]):
            log.add("ligação", "ignorado", a["id"], a["nome"],
                    "já são cônjuges", rel, row["pessoa_b_nome"],
                    "ligações", row["registo_id"])
            return
        if (state.is_parent(a["id"], b["id"]) or state.is_parent(b["id"], a["id"])
                or state.is_ancestor(a["id"], b["id"])
                or state.is_ancestor(b["id"], a["id"])):
            log.add("ligação", "conflito", a["id"], a["nome"],
                    "ligação criaria uma relação impossível", rel,
                    row["pessoa_b_nome"], "ligações", row["registo_id"])
            return
        db_rec = db.get(int(row["registo_id"])) if row["registo_id"].isdigit() else None
        date = iso_to_gedcom_date((db_rec or {}).get("data_casamento"))
        place = (db_rec or {}).get("freguesia") or ""
        create_spouse_family(
            editor, state, a, b["id"], date, place,
            note=f"Fonte: registo {row['registo_id']} ({rel})",
            key=f"LIG:{row['registo_id']}:{a['id']}:{b['id']}",
        )
        log.add("ligação", "aplicado", a["id"], a["nome"],
                f"casamento com {b['nome']} ({b['id']})", rel,
                row["pessoa_b_nome"], "ligações", row["registo_id"])
        return

    # Filiação/irmandade: as 7 ligações de pais já foram tratadas nas
    # melhorias `pai`/`mãe`. Se alguma não estiver aplicada, fica para revisão.
    if rel in ("filiação", "irmandade"):
        if rel == "filiação":
            if (state.is_parent(a["id"], b["id"]) or state.is_parent(b["id"], a["id"])):
                log.add("ligação", "ignorado", a["id"], a["nome"],
                        "filiação já existe", rel, row["pessoa_b_nome"],
                        "ligações", row["registo_id"])
                return
        elif state.is_sibling(a["id"], b["id"]):
            log.add("ligação", "ignorado", a["id"], a["nome"],
                    "irmandade já existe", rel, row["pessoa_b_nome"],
                    "ligações", row["registo_id"])
            return
        log.add("ligação", "ignorado", a["id"], a["nome"],
                "não aplicada automaticamente; rever na checklist", rel,
                row["pessoa_b_nome"], "ligações", row["registo_id"])


def _candidate_events(row: dict[str, str]) -> tuple[tuple[str, str] | None,
                                                    tuple[str, str] | None]:
    tipo = (row["candidato_tipo"] or "").upper()
    freg = row["candidato_freguesia"] or ""
    birth = iso_to_gedcom_date(row["candidato_nasc"])
    death = iso_to_gedcom_date(row["candidato_obito"])
    birt = (birth, freg if tipo == "BIRT" else "") if birth else None
    deat = (death, freg if tipo == "DEAT" else "") if death else None
    return birt, deat


def apply_relative_group(editor: GedcomEditor, state: TreeState, candidate_id: str,
                         rows: list[dict[str, str]], log: Log) -> None:
    """Cria uma pessoa nova e liga-a como cônjuge/filho/irmão dos anchors."""
    # Remove linhas já ligadas (idempotência e proteção contra duplicados).
    pending: list[dict[str, str]] = []
    for row in rows:
        anchor = state.inds.get(row["pessoa_gedcom"])
        if not anchor:
            log.add("parente", "ignorado", row["pessoa_gedcom"], row["pessoa_nome"],
                    "pessoa não encontrada", row["relacao"],
                    row["candidato_nome"], "parentes", candidate_id)
            continue
        if _already_relative(state, anchor, row["candidato_nome"], row["relacao"]):
            log.add("parente", "ignorado", row["pessoa_gedcom"], row["pessoa_nome"],
                    "já existe parente com este nome nesta relação", row["relacao"],
                    row["candidato_nome"], "parentes", candidate_id)
            continue
        pending.append(row)

    if not pending:
        return
    # O mesmo candidato em duas pessoas: se uma já estava ligada, não criar
    # uma segunda pessoa com o mesmo nome.
    if len(pending) < len(rows):
        for row in pending:
            log.add("parente", "ignorado", row["pessoa_gedcom"], row["pessoa_nome"],
                    "outro registo do mesmo parente já estava ligado", row["relacao"],
                    row["candidato_nome"], "parentes", candidate_id)
        return

    first = pending[0]
    name = gd._clean_name(first["candidato_nome"])
    if not name:
        return
    birt, deat = _candidate_events(first)
    rel = first["relacao"]
    if rel == "cônjuge":
        anchor_sex = (state.inds[first["pessoa_gedcom"]].get("sex") or "").upper()
        sex = "F" if anchor_sex == "M" else "M" if anchor_sex == "F" else guess_sex(name)
    else:
        sex = guess_sex(name)

    person_id = editor.add_individual(
        name, sex=sex, birt=birt, deat=deat,
        note=f"Fonte: registo {candidate_id} ({first['candidato_tipo']}, "
             f"{first['candidato_freguesia']})",
        key=f"REL:{candidate_id}",
    )

    for row in pending:
        anchor = state.inds[row["pessoa_gedcom"]]
        rel = row["relacao"]
        ok = False
        if rel == "cônjuge":
            date = iso_to_gedcom_date(row["candidato_casamento"])
            place = row["candidato_freguesia"] or ""
            create_spouse_family(
                editor, state, anchor, person_id, date, place,
                note=f"Fonte: registo {candidate_id} ({row['candidato_tipo']}, "
                     f"{row['candidato_freguesia']})",
                key=f"REL:{candidate_id}",
            )
            ok = True
        elif rel == "filho/filha":
            year = None
            for value in (row["candidato_nasc"], row["candidato_obito"],
                          row["candidato_casamento"]):
                parsed = gd.parse_gedcom_date(iso_to_gedcom_date(value))
                if parsed and parsed.get("year"):
                    year = parsed["year"]
                    break
            ok = link_child(editor, state, anchor, person_id, year)
        elif rel == "irmão/irmã":
            ok = link_sibling(editor, state, anchor, person_id)

        if ok:
            log.add("parente", "aplicado", row["pessoa_gedcom"], row["pessoa_nome"],
                    f"{rel} criado ({person_id})", rel, row["candidato_nome"],
                    "parentes", candidate_id)
        else:
            log.add("parente", "conflito", row["pessoa_gedcom"], row["pessoa_nome"],
                    f"{rel} não foi possível ligar", rel, row["candidato_nome"],
                    "parentes", candidate_id)


# ---------------------------------------------------------------------------
# Saída
# ---------------------------------------------------------------------------
def write_log(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def write_summary(editor: GedcomEditor, log: Log, path: Path, source: Path,
                  output: Path) -> None:
    counts = log.counts()
    total_new_i = sum(1 for r in editor.records if r.rtype == "INDI")
    total_new_f = sum(1 for r in editor.records if r.rtype == "FAM")
    ignored = sum(c.get("ignorado", 0) for c in counts.values())
    conflicts = sum(c.get("conflito", 0) for c in counts.values())
    lines = [
        "# Atualização da árvore — GEDCOM",
        "",
        f"- Entrada: `{source}`",
        f"- Saída: `{output}`",
        f"- Registos no ficheiro final: **{total_new_i}** pessoas, **{total_new_f}** famílias",
        "",
        "## Ações por categoria",
        "",
        "| Categoria | Aplicado | Ignorado | Conflito |",
        "|---|---:|---:|---:|",
    ]
    for cat, c in counts.items():
        lines.append(f"| {cat} | {c.get('aplicado', 0)} | "
                     f"{c.get('ignorado', 0)} | {c.get('conflito', 0)} |")
    lines += [
        "",
        f"Total: **{sum(c.get('aplicado', 0) for c in counts.values())}** aplicadas, "
        f"**{ignored}** ignoradas, **{conflicts}** conflitos.",
        "",
        "## Privacidade",
        "",
        "O GEDCOM atualizado e o detalhe CSV contêm dados de pessoas vivas. "
        "Ficam apenas em `output/` (ignorado pelo git), com permissões restritas. "
        "Não partilhar sem rever a versão pública.",
        "",
        "## Próximos passos",
        "",
        "1. Abrir o GEDCOM no MyHeritage (importar como árvore nova ou usar o "
        "Family Tree Builder para juntar).",
        "2. Confirmar as ligações com homónimos e os casamentos assinalados.",
        "3. Fundir manualmente os pares de `duplicados_arvore.csv`, se existirem.",
        "4. Exportar de novo e correr `python3 scripts/gedcom_diff.py` para "
        "confirmar que as sugestões desapareceram.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def load_db(path: Path) -> dict[int, dict[str, Any]]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {int(r["id"]): r for r in data if r.get("id") is not None}


def run(source: Path, directory: Path, output: Path, dry_run: bool = False) -> int:
    text = source.read_text(encoding="utf-8-sig")
    editor = GedcomEditor(text)

    improvements = [r for r in read_csv(directory / "melhorias_arvore.csv")
                    if r.get("confianca") == CONFIRMED]
    relatives = [r for r in read_csv(directory / "parentes_candidatos.csv")
                 if r.get("confianca") == CONFIRMED
                 and r.get("ja_na_arvore") == "não"]
    links = [r for r in read_csv(directory / "ligacoes_arvore.csv")
             if r.get("confianca") == CONFIRMED and not (r.get("verificar") or "").strip()]
    db = load_db(directory / "db_snapshot.json")

    log = Log()

    # 1. Nomes (primeiro, para os restantes matches usarem o nome limpo).
    apply_name_corrections(editor, improvements, log)

    # 2. Pai/mãe. Recalcula o estado depois de cada alteração para manter
    #    as famílias e os ciclos consistentes.
    for row in improvements:
        if row["campo"] in ("pai", "mãe"):
            apply_parent(editor, _new_state(editor), row, log)

    # 3. Cônjuges indicados no registo (antes das datas de casamento).
    for row in improvements:
        if row["campo"] == "cônjuge":
            apply_spouse_improvement(editor, _new_state(editor), row, db, log)

    # 4. Datas de casamento.
    for row in improvements:
        if row["campo"] == "casamento":
            apply_marriage_date(editor, _new_state(editor), row, db, log)

    # 5. Locais, profissões e óbitos.
    for row in improvements:
        if row["campo"] == "local":
            apply_place(editor, _new_state(editor), row, db, log)
    for row in improvements:
        if row["campo"] == "profissão":
            apply_profession(editor, _new_state(editor), row, log)
    for row in improvements:
        if row["campo"] == "óbito":
            apply_death(editor, _new_state(editor), row, log)

    # 6. As 9 ligações confirmadas entre pessoas que já existem.
    for row in links:
        apply_link(editor, _new_state(editor), row, db, log)

    # 7. Parentes novos, agrupados pelo registo de origem (o mesmo assento
    #    pode indicar o mesmo filho para o pai e para a mãe).
    groups: OrderedDict[str, list[dict[str, str]]] = OrderedDict()
    for row in relatives:
        groups.setdefault(row["candidato_id"], []).append(row)
    for candidate_id, rows in groups.items():
        apply_relative_group(editor, _new_state(editor), candidate_id, rows, log)

    # 8. Cabeçalho: data de atualização e nota de proveniência.
    for rec in editor.records:
        if rec.rtype == "HEAD":
            for i, line in enumerate(rec.lines):
                if line.startswith("1 DATE "):
                    rec.lines[i] = "1 DATE 13 DEC 2026"
                    break
            else:
                rec.lines.append("1 DATE 13 DEC 2026")
            rec.lines.append(
                "1 NOTE Atualizado com registos paroquiais; ver atualizacao_gedcom.md"
            )
            break

    if dry_run:
        print("Dry-run: nenhum ficheiro escrito.")
        counts = log.counts()
        for cat, c in counts.items():
            print(f"  {cat}: {c}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(editor.serialize(), encoding="utf-8-sig", newline="")
    os.chmod(output, 0o600)

    log_path = directory / "atualizacao_gedcom.csv"
    summary_path = directory / "atualizacao_gedcom.md"
    write_log(log.rows, log_path)
    os.chmod(log_path, 0o600)
    write_summary(editor, log, summary_path, source, output)

    counts = log.counts()
    print(f"GEDCOM atualizado: {output}")
    print(f"Detalhe: {log_path}")
    print(f"Resumo: {summary_path}")
    for cat, c in counts.items():
        print(f"  {cat}: aplicado={c.get('aplicado', 0)} "
              f"ignorado={c.get('ignorado', 0)} conflito={c.get('conflito', 0)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gedcom", type=Path, help="GEDCOM de origem")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR,
                        help="diretório com os planos do gedcom_diff")
    parser.add_argument("--output", type=Path,
                        default=DEFAULT_DIR / "myheritage_atualizado.ged")
    parser.add_argument("--dry-run", action="store_true",
                        help="não escreve ficheiros; só mostra contagens")
    args = parser.parse_args(argv)
    return run(args.gedcom, args.dir, args.output, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
