"""Lit les journaux de l'Edge Function social-facebook via l'API Management.

But : retrouver le message d'erreur exact renvoye par Meta lors de l'echec
d'echange du code OAuth. Lecture seule, aucun secret affiche.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

REF = "ymqdmfsqtkmlmwffqskt"
TOKEN = os.getenv("SUPABASE_ACCESS_TOKEN", "").strip()

SQL = """
SELECT timestamp, event_message FROM logs LIMIT 1
"""


def main() -> int:
    if not TOKEN:
        print("SUPABASE_ACCESS_TOKEN absent")
        return 2
    import datetime as _dt

    now = _dt.datetime.now(_dt.timezone.utc)
    start = (now - _dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    qs = urllib.parse.urlencode(
        {
            "sql": SQL,
            "iso_timestamp_start": start,
            "iso_timestamp_end": end,
        }
    )
    url = f"https://api.supabase.com/v1/projects/{REF}/analytics/endpoints/logs?{qs}"
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        print("HTTPERR", e.code, e.read().decode()[:600])
        return 1
    except Exception as e:
        print("ERR", repr(e))
        return 1

    print("RAW:", json.dumps(data)[:1200])
    rows = data.get("result") or data.get("data") or []
    print("lignes:", len(rows))
    for row in rows:
        msg = str(row.get("event_message", ""))[:400]
        print(f"[{row.get('timestamp','')}] {msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
