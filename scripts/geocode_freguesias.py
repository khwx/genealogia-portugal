#!/usr/bin/env python3
"""Preenche parish_coords.json com coordenadas das freguesias em falta.

Usa a API pública Nominatim (OpenStreetMap) com 1 pedido/segundo, como manda a
política de utilização. Só aceita resultados cujo `display_name` contenha o
concelho esperado; tudo o resto fica marcado como incerto e não é escrito.

USO
  python3 scripts/geocode_freguesias.py --dry-run          # mostra o que faria
  python3 scripts/geocode_freguesias.py                    # escreve as certezas
  python3 scripts/geocode_freguesias.py --incluir-incertas # escreve também as incertas

Correr depois de `scripts/build_aggregates.py` (lê freguesia_stats do snapshot)
para apanhar freguesias novas.
"""
import argparse
import json
import sys
import time
import unicodedata
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
COORDS = ROOT / "parish_coords.json"
AGG = ROOT / "api" / "aggregates_data.py"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
UA = "obitos-genealogia/1.0 (+https://genealogia-portugal.vercel.app)"

# Só aceitamos resultados que sejam um lugar/divisão administrativa. Evita
# apanhar arruamentos, ribeiros ou estações com o mesmo nome.
TIPOS_OK = {
    "village", "hamlet", "town", "city", "administrative", "locality",
    "suburb", "neighbourhood", "place_of_worship", "historic", "yes",
}

# Coordenadas verificadas à mão (o geocoder devolve a estação ou uma rua).
MANUAIS = {
    "Celorico da Beira": [40.6320, -7.3930],  # centro da vila
}


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().strip()


def carregar_freguesias():
    import importlib.util

    spec = importlib.util.spec_from_file_location("agg", AGG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    stats = mod.DATA["freguesia_stats"]
    # Nome -> concelho (exclui a pseudo-freguesia "Other")
    return {
        f: st.get("concelho", "Celorico da Beira")
        for f, st in stats.items()
        if _norm(f) != "other"
    }


def geocodificar(freguesia, concelho, pausa=1.1):
    """Devolve (lat, lon, display_name, certa?) ou None."""
    tentativas = [
        f"{freguesia}, {concelho}, Guarda, Portugal",
        f"{freguesia}, {concelho}, Portugal",
        f"{freguesia}, Guarda, Portugal",
    ]
    # Nomes com parênteses (ex.: "Trancoso (Santa Maria)") também sem eles.
    if "(" in freguesia:
        tentativas.insert(1, f"{freguesia.split('(')[0].strip()}, {concelho}, Portugal")

    vistos = set()
    fallback = None
    for q in tentativas:
        if q in vistos:
            continue
        vistos.add(q)
        r = None
        for tentativa in range(3):
            try:
                r = requests.get(
                    NOMINATIM,
                    params={"q": q, "format": "jsonv2", "limit": 3, "accept-language": "pt"},
                    headers={"User-Agent": UA},
                    timeout=30,
                )
            except requests.RequestException as e:
                print(f"    ! erro de rede ({e})", file=sys.stderr)
                time.sleep(pausa)
                continue
            if r.status_code in (429, 629):
                if tentativa == 0:
                    print("    ! rate limit; a esperar 60s antes de tentar de novo", file=sys.stderr)
                    time.sleep(60)
                    continue
                sys.exit("Nominatim continua a bloquear (429/629). Tenta mais tarde.")
            if r.status_code >= 500 and tentativa < 2:
                time.sleep(pausa * 3)
                continue
            break
        if r is None or r.status_code != 200:
            if r is not None:
                print(f"    ! Nominatim {r.status_code}", file=sys.stderr)
            continue
        for item in r.json():
            display = item.get("display_name", "")
            tipo = (item.get("type") or "").lower()
            base = _norm(freguesia.split("(")[0].strip())
            certa = (
                _norm(concelho) in _norm(display)
                and (base in _norm(display) or _norm(freguesia) in _norm(display))
                and tipo in TIPOS_OK
            )
            try:
                lat, lon = float(item["lat"]), float(item["lon"])
            except (KeyError, ValueError):
                continue
            if certa:
                return lat, lon, display, True
            if fallback is None:
                fallback = (lat, lon, display, False)
    return fallback


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--incluir-incertas", action="store_true")
    ap.add_argument("--sleep", type=float, default=1.1)
    ap.add_argument("--limite", type=int, default=0, help="máximo de freguesias a geocodificar")
    args = ap.parse_args()

    coords = json.loads(COORDS.read_text(encoding="utf-8"))
    freguesias = carregar_freguesias()
    em_falta = [(f, c) for f, c in freguesias.items() if f not in coords]
    em_falta.sort(key=lambda x: (x[1], x[0]))
    if args.limite:
        em_falta = em_falta[: args.limite]
    print(f"{len(em_falta)} freguesias sem coordenadas\n")

    novas, incertas, falhadas = {}, [], []
    for i, (f, c) in enumerate(em_falta, 1):
        if f in MANUAIS:
            novas[f] = MANUAIS[f]
            print(f"[{i}/{len(em_falta)}] {f} ({c}) -> {MANUAIS[f][0]:.6f},{MANUAIS[f][1]:.6f}  (manual)")
            continue
        res = geocodificar(f, c, args.sleep)
        if res is None:
            falhadas.append((f, c))
            print(f"[{i}/{len(em_falta)}] {f} ({c}) -> SEM RESULTADO")
            time.sleep(args.sleep)
            continue
        lat, lon, display, certa = res
        if certa:
            novas[f] = [round(lat, 6), round(lon, 6)]
            print(f"[{i}/{len(em_falta)}] {f} ({c}) -> {lat:.6f},{lon:.6f}  {display[:90]}")
        else:
            incertas.append((f, c, lat, lon, display))
            print(f"[{i}/{len(em_falta)}] {f} ({c}) -> INCERTA {lat:.6f},{lon:.6f}  {display[:90]}")
            if args.incluir_incertas:
                novas[f] = [round(lat, 6), round(lon, 6)]
        time.sleep(args.sleep)

    print(f"\n{len(novas)} aceites · {len(incertas)} incertas · {len(falhadas)} sem resultado")
    if incertas:
        print("\nIncertas (não escritas sem --incluir-incertas):")
        for f, c, lat, lon, display in incertas:
            print(f"  {f} ({c}) -> {lat:.6f},{lon:.6f} | {display[:120]}")
    if falhadas:
        print("\nSem resultado:")
        for f, c in falhadas:
            print(f"  {f} ({c})")

    if args.dry_run:
        print("\n--dry-run: nada escrito.")
        return

    coords.update(novas)
    COORDS.write_text(
        json.dumps(dict(sorted(coords.items())), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"\nEscrito {COORDS} ({len(coords)} freguesias).")


if __name__ == "__main__":
    main()
