#!/usr/bin/env python3
"""Limpa dados pessoais de um GEDCOM antes de partilhar ou guardar.

Remove, por omissão:
  - EMAIL e PHON (contactos de pessoas vivas);
  - blocos OBJE (ligações para fotografias, que expiram e podem mostrar vivos).

Opcionalmente remove também os blocos ADDR (moradas), com --sem-moradas.
Nomes, datas, relações e locais ficam intactos — é uma cópia fiel da árvore,
apenas sem contactos e sem fotos.

Uso:
    python3 scripts/gedcom_sanitize.py imports/myheritage.ged
    python3 scripts/gedcom_sanitize.py imports/myheritage.ged --sem-moradas
    python3 scripts/gedcom_sanitize.py imports/myheritage.ged --manter-fotos
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.gedcom_diff import ROOT, _decode_gedcom  # noqa: E402

_TAG_RE = re.compile(r"^(\d+)\s+(\S+)")

# Identificadores do export que não são genealogia e revelam a conta/árvore.
_HEADER_DROP = {"FILE", "_PROJECT_GUID", "_EXPORTED_FROM_SITE_ID"}


def sanitize_gedcom(text: str, remove_photos: bool = True,
                    remove_addresses: bool = False) -> tuple[str, Counter]:
    """Devolve (gedcom limpo, contagens do que foi removido)."""
    out: list[str] = []
    counts: Counter = Counter()
    skip_level: int | None = None
    in_head = False
    for line in text.splitlines():
        m = _TAG_RE.match(line)
        level = int(m.group(1)) if m else 0
        tag = m.group(2).upper() if m else ""
        if level == 0:
            in_head = tag == "HEAD"
        if skip_level is not None:
            if level > skip_level:
                continue
            skip_level = None
        if in_head and level == 1 and tag in _HEADER_DROP:
            counts["cabecalho"] += 1
            skip_level = level
            continue
        if level >= 1 and tag in ("EMAIL", "PHON"):
            counts[tag.lower()] += 1
            skip_level = level
            continue
        if level >= 1 and tag == "OBJE" and remove_photos:
            counts["obje"] += 1
            skip_level = level
            continue
        if level >= 1 and tag == "ADDR" and remove_addresses:
            counts["addr"] += 1
            skip_level = level
            continue
        out.append(line)
    return "\r\n".join(out) + "\r\n", counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Remove contactos/fotos de um GEDCOM")
    ap.add_argument("gedcom")
    ap.add_argument("--out", default="", help="ficheiro de saída (default: imports/<nome>_publico.ged)")
    ap.add_argument("--manter-fotos", action="store_true", help="não remover os blocos OBJE")
    ap.add_argument("--sem-moradas", action="store_true", help="remover também os blocos ADDR")
    args = ap.parse_args(argv)

    path = Path(args.gedcom)
    if not path.exists():
        sys.exit(f"Ficheiro não encontrado: {path}")
    raw = path.read_bytes()
    text = _decode_gedcom(raw)
    clean, counts = sanitize_gedcom(
        text, remove_photos=not args.manter_fotos,
        remove_addresses=args.sem_moradas,
    )

    out = Path(args.out) if args.out else ROOT / "imports" / f"{path.stem}_publico.ged"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(clean, encoding="utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass

    print(f"Entrada: {path}")
    print(f"Saída:   {out}")
    print("Removido: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nada"))
    print("Nomes, datas e relações mantidos. Não foi enviado para nenhum servidor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
