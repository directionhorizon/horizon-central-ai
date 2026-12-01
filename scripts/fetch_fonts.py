"""Recupere les polices de l'identite industrielle en local (aucune dependance a l'execution).

Usage :
    python scripts/fetch_fonts.py

Ce que fait le script (stdlib uniquement) :
1. demande a Google Fonts la feuille `@font-face` des familles retenues ;
2. ne conserve que les sous-ensembles **latin** et **latin-ext** (le reste est inutile
   pour HORIZON et alourdirait le depot) ;
3. telecharge les `.woff2` dans `public/fonts/` et reecrit les `src:` vers `/fonts/...` ;
4. ecrit `src/fonts.css`, importe par `src/index.css`.

Resultat : les polices sont servies par l'application elle-meme. Chargement plus
rapide que depuis un CDN tiers, aucune requete vers Google au runtime, et le rendu
ne depend pas de la disponibilite d'un service externe.

Licences : Rajdhani et JetBrains Mono sont sous SIL Open Font License 1.1
(embarquement autorise, y compris commercial).
"""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONTS_DIR = ROOT / "public" / "fonts"
OUT_CSS = ROOT / "src" / "fonts.css"

#: Familles de l'identite : titres techniques + chasse fixe pour la telemetrie.
FAMILIES = (
    ("Rajdhani", "400;500;600;700"),
    ("JetBrains+Mono", "400;500;600"),
)
KEEP_SUBSETS = {"latin", "latin-ext"}

CSS_URL = (
    "https://fonts.googleapis.com/css2?"
    + "&".join(f"family={name}:wght@{weights}" for name, weights in FAMILIES)
    + "&display=swap"
)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

BLOCK = re.compile(r"/\*\s*([a-z0-9-]+)\s*\*/\s*(@font-face\s*\{.*?\})", re.S)
URL = re.compile(r"url\((https://fonts\.gstatic\.com/[^)]+\.woff2)\)")


def fetch(url: str, *, binary: bool = False):
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read() if binary else response.read().decode("utf-8")


def main() -> int:
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    css = fetch(CSS_URL)

    kept: list[str] = []
    total = 0
    seen: dict[str, str] = {}
    for subset, block in BLOCK.findall(css):
        if subset not in KEEP_SUBSETS:
            continue
        for remote in URL.findall(block):
            name = remote.rsplit("/", 1)[-1]
            target = FONTS_DIR / name
            if name not in seen:
                if not target.is_file():
                    target.write_bytes(fetch(remote, binary=True))
                seen[name] = name
                total += target.stat().st_size
            block = block.replace(remote, f"/fonts/{name}")
        kept.append(block)

    header = (
        "/* Polices servies par l'application (aucune requete vers un tiers).\n"
        "   Genere par scripts/fetch_fonts.py — ne pas editer a la main.\n"
        "   Rajdhani (titres, interfaces) · JetBrains Mono (telemetrie, logs).\n"
        "   Licences SIL OFL 1.1. */\n\n"
    )
    OUT_CSS.write_text(header + "\n".join(kept) + "\n", encoding="utf-8")

    print(f"fichiers woff2 : {len(seen)} ({total / 1024:.0f} Ko)")
    print(f"blocs @font-face conserves : {len(kept)}")
    print(f"feuille ecrite : {OUT_CSS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
