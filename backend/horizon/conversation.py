"""Continuité conversationnelle — le fil n'est JAMAIS coupé.

Un **seul** magasin pour tous les canaux (chat web, Telegram) : les tables
`sessions` + `messages` déjà en place. Chaque canal dispose d'une session stable
(`web:<id>`, `telegram:<chat_id>`), donc l'agent retrouve TOUJOURS les échanges
précédents — et la conversation Telegram apparaît aussi dans l'app web.

L'historique transmis au modèle est **détaillé mais borné** (budget de
caractères) : le fil reste cohérent, tandis que le prompt ne grossit pas
indéfiniment — ce qui garde les réponses rapides.
"""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from .db import now

#: Nombre maximum de messages transmis au modèle (un aller-retour = 2 messages).
MAX_MESSAGES = 40
#: Budget de caractères de l'historique (borne le prompt → latence maîtrisée).
MAX_CHARS = 8000
#: Un message plus long que cela est tronqué à l'enregistrement.
MAX_MESSAGE_CHARS = 4000

#: Rôles acceptés par la table `messages`.
_ROLES = ("user", "assistant", "system")


def session_id(channel: str, key: Any) -> str:
    """Identifiant de session stable et lisible : ``<canal>:<clé>``."""
    return f"{(channel or 'chat').strip().lower()}:{str(key).strip()}"


def ensure_session(db: sqlite3.Connection, sid: str, title: str = "") -> None:
    """Crée la session si elle n'existe pas (idempotent, sans écraser le titre)."""
    if db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
        return
    stamp = now()
    db.execute(
        "INSERT INTO sessions(id,title,created_at,updated_at) VALUES(?,?,?,?)",
        (sid, (title or sid)[:160], stamp, stamp),
    )
    db.commit()


def append(db: sqlite3.Connection, sid: str, role: str, content: str) -> str:
    """Enregistre un message dans la session et renvoie son identifiant."""
    if role not in _ROLES:
        raise ValueError(f"Rôle invalide : {role}")
    ensure_session(db, sid)
    mid, stamp = str(uuid.uuid4()), now()
    db.execute(
        "INSERT INTO messages(id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
        (mid, sid, role, (content or "")[:MAX_MESSAGE_CHARS], stamp),
    )
    db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (stamp, sid))
    db.commit()
    return mid


def history(
    db: sqlite3.Connection,
    sid: str,
    *,
    limit: int = MAX_MESSAGES,
    max_chars: int = MAX_CHARS,
) -> list[dict[str, str]]:
    """Derniers messages de la session, **du plus ancien au plus récent**.

    Bornage : on conserve les `limit` derniers messages, puis on remonte tant que
    le budget `max_chars` le permet. Le fil commence toujours par un message de
    l'utilisateur (jamais par une réponse orpheline de l'assistant).
    """
    rows = db.execute(
        "SELECT role, content FROM messages WHERE session_id=? ORDER BY created_at, id",
        (sid,),
    ).fetchall()
    if limit > 0:
        rows = rows[-limit:]
    kept: list[dict[str, str]] = []
    total = 0
    for row in reversed(rows):
        role = str(row["role"])
        content = str(row["content"] or "")
        if role not in ("user", "assistant") or not content:
            continue
        if kept and total + len(content) > max_chars:
            break
        kept.append({"role": role, "content": content})
        total += len(content)
    kept.reverse()
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


def transcript(db: sqlite3.Connection, sid: str, *, limit: int = MAX_MESSAGES) -> list[dict[str, Any]]:
    """Historique complet (avec horodatage) d'une session, pour l'affichage."""
    rows = db.execute(
        "SELECT id, role, content, created_at FROM messages WHERE session_id=? "
        "ORDER BY created_at, id",
        (sid,),
    ).fetchall()
    items = [dict(row) for row in rows]
    return items[-limit:] if limit > 0 else items
