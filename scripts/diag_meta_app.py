"""Diagnostic NON destructif de l'app Meta de MAYELA.

Objectif : dire si l'App ID / App Secret enregistres dans social_accounts sont
valides, sans jamais afficher les secrets.

Etapes :
  1. lit social_accounts (platform=facebook) via l'API REST Supabase
  2. demande un app access token a Graph API (client_credentials)
  3. si le token est obtenu, lit /{app_id}?fields=id,name,link

Usage :
  python scripts/diag_meta_app.py
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / "backend" / ".env"
GRAPH = "https://graph.facebook.com/v21.0"


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 25):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace")), None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(body), None
        except Exception:
            return None, f"HTTP {exc.code}: {body[:400]}"
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def mask(value: str | None) -> str:
    if not value:
        return "(absent)"
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:2]}...{value[-2:]} (len={len(value)})"


def main() -> int:
    env = load_env(ENV_FILE)
    base = env.get("HORIZON_MAYELA_SUPABASE_URL", "").rstrip("/")
    token = env.get("HORIZON_MAYELA_SUPABASE_TOKEN", "")
    if not base or not token:
        print("ERREUR : HORIZON_MAYELA_SUPABASE_URL / TOKEN absents de backend/.env")
        return 2

    url = (
        f"{base}/rest/v1/social_accounts"
        "?select=id,platform,display_name,config,created_at"
        "&platform=eq.facebook"
    )
    rows, err = get_json(
        url,
        headers={
            "apikey": token,
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    if err:
        print(f"ERREUR lecture social_accounts : {err}")
        return 3
    if not isinstance(rows, list) or not rows:
        print("Aucune ligne social_accounts pour platform=facebook.")
        return 4

    row = rows[0]
    cfg = row.get("config") or {}
    app_id = cfg.get("client_id") or ""
    app_secret = cfg.get("client_secret") or ""

    print("=== LIGNE social_accounts (facebook) ===")
    print(f"id           : {row.get('id')}")
    print(f"display_name : {row.get('display_name')}")
    print(f"created_at   : {row.get('created_at')}")
    print(f"cles config  : {sorted(cfg.keys())}")
    print(f"client_id    : {mask(app_id)}")
    print(f"client_secret: {mask(app_secret)}")
    print(f"jetons       : access_token={'oui' if cfg.get('access_token') else 'non'}"
          f" user_access_token={'oui' if cfg.get('user_access_token') else 'non'}"
          f" marketing={'oui' if cfg.get('marketing_access_token') else 'non'}")
    print()

    if not app_id or not app_secret:
        print("CONCLUSION : App ID ou App Secret absent de la ligne.")
        return 0

    print("=== 1) Validation du couple App ID / App Secret (client_credentials) ===")
    qs = urllib.parse.urlencode(
        {
            "client_id": app_id,
            "client_secret": app_secret,
            "grant_type": "client_credentials",
        }
    )
    data, gerr = get_json(f"{GRAPH}/oauth/access_token?{qs}")
    if gerr:
        print(f"  -> erreur transport : {gerr}")
        return 0
    if isinstance(data, dict) and data.get("error"):
        e = data["error"]
        print("  -> REFUSE par Meta")
        print(f"     message : {e.get('message')}")
        print(f"     code    : {e.get('code')} / subcode : {e.get('error_subcode')}")
        print(f"     type    : {e.get('type')}")
        print()
        print("CONCLUSION : le couple App ID / App Secret enregistre est invalide.")
        return 0

    app_token = (data or {}).get("access_token") or ""
    print(f"  -> OK, app access token obtenu ({mask(app_token)})")
    print()

    print("=== 2) Identite de l'app ===")
    d2, gerr2 = get_json(
        f"{GRAPH}/{urllib.parse.quote(app_id)}?fields=id,name,link,app_type"
        f"&access_token={urllib.parse.quote(app_token)}"
    )
    if gerr2:
        print(f"  -> erreur : {gerr2}")
    elif isinstance(d2, dict) and d2.get("error"):
        e = d2["error"]
        print(f"  -> refus : {e.get('message')} (code {e.get('code')})")
    else:
        print(f"  nom  : {d2.get('name')}")
        print(f"  type : {d2.get('app_type')}")
        print(f"  lien : {d2.get('link')}")
    print()

    print("=== 3) Verdict ===")
    print("Credentials valides. Si la connexion echoue encore, la cause est")
    print("en aval : redirect_uri non autorisee dans l'app, app en mode")
    print("Developpement, code expire/reutilise, ou compte sans role sur l'app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
