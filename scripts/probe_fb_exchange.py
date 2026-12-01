"""Sonde NON destructive de la fonction social-facebook.

But : obtenir le message d'erreur exact de Meta a l'etape d'echange du code,
pour distinguer un App ID invalide d'un simple code OAuth expire.

Aucune donnee n'est modifiee : 'page_info' est en lecture, 'exchange' avec un
code bidon echoue forcement mais revele le diagnostic de Meta.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv("backend/.env")

BASE = os.getenv("HORIZON_MAYELA_SUPABASE_URL", "").rstrip("/")
ANON = os.getenv("HORIZON_MAYELA_SUPABASE_ANON_KEY", "").strip()
ORG = "125db1b4-230b-4661-84a7-5df1f50771fa"
FN = f"{BASE}/functions/v1/social-facebook"


def call(payload: dict) -> tuple[int, str]:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        FN,
        data=body,
        headers={
            "Content-Type": "application/json",
            "apikey": ANON,
            "Authorization": f"Bearer {ANON}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # reseau
        return -1, repr(e)


def main() -> int:
    if not BASE or not ANON:
        print("URL ou ANON_KEY absente de backend/.env")
        return 2

    print("--- 1) page_info (lecture) ---")
    st, txt = call({"action": "page_info", "org_id": ORG})
    print("HTTP", st, txt[:400])

    print("\n--- 2) exchange avec code bidon (diagnostic Meta) ---")
    st, txt = call(
        {
            "action": "exchange",
            "org_id": ORG,
            "code": "HORIZON_DIAGNOSTIC_CODE_INVALIDE",
            "redirect_uri": "https://app.mayela-crm.com/",
        }
    )
    print("HTTP", st, txt[:800])
    return 0


if __name__ == "__main__":
    sys.exit(main())
