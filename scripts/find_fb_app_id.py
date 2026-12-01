"""Recherche l'App ID Meta utilise par le frontend MAYELA (valeur publique).

Objectif : retrouver le vrai App ID de l'app Facebook, car celui enregistre
dans social_accounts (17 chiffres) n'existe pas chez Meta.
Aucune valeur secrete n'est lue ni affichee.
"""
from __future__ import annotations

import re
import sys
import urllib.request
from collections import Counter

URL = "https://app.mayela-crm.com"

PATTERNS = {
    "client_id": r"client_id[\"'=:\s]*([0-9]{12,20})",
    "appId": r"app_?[Ii]d[\"'=:\s]*([0-9]{12,20})",
    "fb_context": r"facebook[^\n]{0,160}?([0-9]{15,17})",
    "any_15_17": r"\b([0-9]{15,17})\b",
}


def main() -> int:
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "ignore")
    print(f"page={URL} taille={len(html)} octets")

    for name, pattern in PATTERNS.items():
        found = re.findall(pattern, html)
        top = Counter(found).most_common(8)
        print(f"{name:12s} -> {top if top else 'aucun'}")

    # Contexte autour de "facebook" pour voir comment l'OAuth est amorce.
    for m in re.finditer(r"facebook", html, re.I):
        start = max(0, m.start() - 120)
        snippet = html[start : m.start() + 200].replace("\n", " ")
        print("\n--- contexte ---")
        print(snippet[:320])
        if m.start() > 400000:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
