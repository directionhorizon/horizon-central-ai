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

import json
import os
import sqlite3
import uuid
from typing import Any

from .db import now

#: Nombre maximum de messages transmis au modèle (un aller-retour = 2 messages).
MAX_MESSAGES = 120
#: Budget de caractères de l'historique (borne le prompt → latence maîtrisée).
MAX_CHARS = 24000
#: Un message plus long que cela est tronqué à l'enregistrement.
MAX_MESSAGE_CHARS = 4000
#: Marqueur du résumé cumulatif (mémoire longue) stocké comme message `system`.
SUMMARY_TAG = "[RÉSUMÉ DE LA CONVERSATION]"
#: On condense les échanges sortis de la fenêtre dès que cet excédent est atteint.
SUMMARY_TRIGGER_MESSAGES = 40

#: Rôles acceptés par la table `messages`.
_ROLES = ("user", "assistant", "system")

#: Mémoire PARTAGÉE (profil durable) : des FAITS connus de tous les canaux.
#: Les fils de discussion, eux, restent **strictement séparés** (app ≠ Telegram).
#: Mettre `HORIZON_PROFILE_SESSION_ID` à vide pour désactiver la mémoire commune.
PROFILE_ENV = "HORIZON_PROFILE_SESSION_ID"
DEFAULT_PROFILE_SESSION = "profil-partage"
PROFILE_TITLE = "Profil partagé (faits connus de l'app et de Telegram)"
PROFILE_TAG = "[PROFIL PARTAGÉ]"


def profile_session_id() -> str:
    """Session technique qui porte le profil partagé ('' = mémoire non partagée)."""
    raw = os.getenv(PROFILE_ENV)
    return DEFAULT_PROFILE_SESSION if raw is None else raw.strip()


def record(
    db: sqlite3.Connection,
    sid: str,
    role: str,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
) -> None:
    """Enregistre un échange dans le fil de SON canal — **sans jamais le mélanger**.

    Chaque plateforme garde son propre fil de discussion. Seule la mémoire durable
    (le profil) est commune : voir `profile` et `remember_exchange`.
    """
    append(db, sid, role, content, attachments)


def _profile_row(db: sqlite3.Connection, sid: str):
    """Ligne du profil partagé (ou None)."""
    return db.execute(
        "SELECT rowid AS rid, id, content FROM messages "
        "WHERE session_id=? AND role='system' AND content LIKE ? "
        "ORDER BY rowid DESC LIMIT 1",
        (sid, f"{PROFILE_TAG}%"),
    ).fetchone()


def profile(db: sqlite3.Connection) -> str:
    """Profil durable partagé entre les canaux ('' si aucun)."""
    sid = profile_session_id()
    if not sid:
        return ""
    row = _profile_row(db, sid)
    if not row:
        return ""
    text = str(row["content"] or "")
    return text.split("\n", 1)[1].strip() if "\n" in text else ""


def save_profile(db: sqlite3.Connection, text: str) -> None:
    """Écrit (ou remplace) le profil durable partagé."""
    sid = profile_session_id()
    if not sid:
        return
    content = (f"{PROFILE_TAG}\n{text.strip()}")[:MAX_MESSAGE_CHARS]
    row = _profile_row(db, sid)
    if row:
        db.execute("UPDATE messages SET content=? WHERE id=?", (content, row["id"]))
    else:
        ensure_session(db, sid, PROFILE_TITLE)
        db.execute(
            "INSERT INTO messages(id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), sid, "system", content, now()),
        )
    db.commit()


def memory_for(db: sqlite3.Connection, sid: str) -> str:
    """Mémoire durable à injecter pour un canal = profil partagé + résumé de SON fil.

    Le libellé est explicite pour éviter toute confusion : les faits venus d'ailleurs
    sont des **connaissances**, pas des messages de la conversation en cours.
    """
    parts: list[str] = []
    shared = profile(db)
    if shared:
        parts.append(
            "Faits que tu connais déjà, toutes plateformes confondues (app ET Telegram). "
            "Ce ne sont PAS des messages de la conversation en cours : utilise-les comme "
            "connaissance, sans les présenter comme ce qui vient d'être dit.\n" + shared
        )
    own = summary(db, sid)
    if own:
        parts.append("Rappel des échanges antérieurs de CE fil de discussion :\n" + own)
    return "\n\n".join(parts)


async def remember_exchange(
    db: sqlite3.Connection,
    user_text: str,
    assistant_text: str,
) -> str | None:
    """Met à jour le PROFIL PARTAGÉ avec le dernier échange (mémoire inter-canaux).

    Appelé APRÈS l'envoi de la réponse : aucune latence perçue. On n'y met que des
    **faits durables**, jamais le dialogue — donc aucun mélange des fils.
    """
    if not profile_session_id():
        return None
    exchange = [
        {"role": "user", "content": user_text},
        {"role": "assistant", "content": assistant_text},
    ]
    from . import native_engine  # import tardif : évite tout cycle

    try:
        updated = await native_engine.summarize(
            db, previous=profile(db), messages=exchange, style="profile"
        )
    except Exception:  # noqa: BLE001 — la mémoire ne doit jamais casser la réponse
        return None
    if updated and updated.strip():
        save_profile(db, updated)
        return updated
    return None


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


def append(
    db: sqlite3.Connection,
    sid: str,
    role: str,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
) -> str:
    """Enregistre un message dans la session et renvoie son identifiant.

    ``attachments`` : **métadonnées** des pièces jointes (nom, type, taille,
    identifiant du document). Leur TEXTE vit dans la mémoire documentaire
    (`documents`) — on ne le duplique pas ici, l'historique reste léger.
    """
    if role not in _ROLES:
        raise ValueError(f"Rôle invalide : {role}")
    ensure_session(db, sid)
    mid, stamp = str(uuid.uuid4()), now()
    db.execute(
        "INSERT INTO messages(id,session_id,role,content,created_at,attachments)"
        " VALUES(?,?,?,?,?,?)",
        (
            mid,
            sid,
            role,
            (content or "")[:MAX_MESSAGE_CHARS],
            stamp,
            json.dumps(list(attachments or []), ensure_ascii=False),
        ),
    )
    db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (stamp, sid))
    db.commit()
    return mid


def history(
    db: sqlite3.Connection,
    sid: str,
    *,
    limit: int | None = None,
    max_chars: int | None = None,
) -> list[dict[str, str]]:
    """Derniers messages de la session, **du plus ancien au plus récent**.

    Bornage : on conserve les `limit` derniers messages, puis on remonte tant que
    le budget `max_chars` le permet. Le fil commence toujours par un message de
    l'utilisateur (jamais par une réponse orpheline de l'assistant).
    """
    # Bornes lues À L'APPEL (et non figées à la définition) : les constantes du
    # module restent la seule source de vérité, même si elles évoluent.
    limit = MAX_MESSAGES if limit is None else limit
    max_chars = MAX_CHARS if max_chars is None else max_chars
    rows = db.execute(
        "SELECT role, content FROM messages WHERE session_id=? AND role IN ('user','assistant') "
        "ORDER BY created_at, id",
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
    """Historique complet (avec horodatage) d'une session, pour l'affichage.

    Les pièces jointes sont relues depuis la colonne JSON : une valeur illisible
    donne une liste vide — l'historique ne casse jamais.
    """
    rows = db.execute(
        "SELECT id, role, content, created_at, attachments FROM messages WHERE session_id=? "
        "ORDER BY created_at, id",
        (sid,),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        brut = item.pop("attachments", "[]")
        try:
            parsed = json.loads(brut) if brut else []
        except (TypeError, ValueError):
            parsed = []
        item["attachments"] = parsed if isinstance(parsed, list) else []
        items.append(item)
    return items[-limit:] if limit > 0 else items


# --- Mémoire longue : résumé cumulatif --------------------------------------


def _summary_row(db: sqlite3.Connection, sid: str):
    """Ligne du résumé cumulatif courant (ou None), repérée par son rowid."""
    return db.execute(
        "SELECT rowid AS rid, id, content FROM messages "
        "WHERE session_id=? AND role='system' AND content LIKE ? "
        "ORDER BY rowid DESC LIMIT 1",
        (sid, f"{SUMMARY_TAG}%"),
    ).fetchone()


def summary(db: sqlite3.Connection, sid: str) -> str:
    """Résumé durable des échanges sortis de la fenêtre ('' si aucun)."""
    row = _summary_row(db, sid)
    if not row:
        return ""
    text = str(row["content"] or "")
    return text.split("\n", 1)[1].strip() if "\n" in text else ""


def save_summary(db: sqlite3.Connection, sid: str, text: str) -> None:
    """Écrit (ou remplace) le résumé cumulatif de la session."""
    content = (f"{SUMMARY_TAG}\n{text.strip()}")[:MAX_MESSAGE_CHARS]
    row = _summary_row(db, sid)
    if row:
        db.execute("UPDATE messages SET content=? WHERE id=?", (content, row["id"]))
    else:
        ensure_session(db, sid)
        db.execute(
            "INSERT INTO messages(id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), sid, "system", content, now()),
        )
    db.commit()


def unsummarized(db: sqlite3.Connection, sid: str) -> list[dict[str, str]]:
    """Échanges (user/assistant) POSTÉRIEURS au résumé courant, du plus ancien au plus récent."""
    row = _summary_row(db, sid)
    after = int(row["rid"]) if row else 0
    rows = db.execute(
        "SELECT role, content FROM messages WHERE session_id=? AND rowid > ? "
        "AND role IN ('user','assistant') ORDER BY rowid",
        (sid, after),
    ).fetchall()
    return [{"role": str(r["role"]), "content": str(r["content"])} for r in rows]


def foldable(db: sqlite3.Connection, sid: str) -> list[dict[str, str]]:
    """Échanges trop anciens pour la fenêtre et pas encore condensés (à résumer)."""
    items = unsummarized(db, sid)
    if len(items) <= MAX_MESSAGES + SUMMARY_TRIGGER_MESSAGES:
        return []
    return items[:-MAX_MESSAGES]


async def maybe_summarize(db: sqlite3.Connection, sid: str) -> str | None:
    """Condense en résumé durable les échanges sortis de la fenêtre (mémoire longue).

    Appelé APRÈS l'envoi de la réponse : aucun impact sur la latence perçue.
    Renvoie le nouveau résumé, ou None si rien à faire / modèle indisponible.
    """
    to_fold = foldable(db, sid)
    if not to_fold:
        return None
    from . import native_engine  # import tardif : évite tout cycle

    try:
        produced = await native_engine.summarize(
            db, previous=summary(db, sid), messages=to_fold
        )
    except Exception:  # noqa: BLE001 — la mémoire longue ne doit jamais casser la réponse
        return None
    if not produced:
        return None
    save_summary(db, sid, produced)
    return produced


# --- Rattrapage : import d'un export Telegram --------------------------------


def import_transcript(
    db: sqlite3.Connection,
    sid: str,
    items: list[dict[str, Any]],
    *,
    title: str = "",
) -> int:
    """Importe des échanges passés dans la session. Renvoie le nombre ajouté."""
    ensure_session(db, sid, title)
    added = 0
    for item in items or []:
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        append(db, sid, role, content)
        added += 1
    return added


def from_telegram_export(payload: Any, *, bot_names: tuple[str, ...] = ()) -> list[dict[str, str]]:
    """Convertit un export Telegram Desktop (`result.json`) en échanges user/assistant.

    Le Bot API ne permet **pas** de relire l'historique : seule cette voie permet de
    retrouver une conversation antérieure. Les messages du bot deviennent des
    réponses, tous les autres des messages de l'utilisateur.
    """
    known_bots = {name.strip().lower() for name in bot_names if name and str(name).strip()}
    items: list[dict[str, str]] = []
    messages = payload.get("messages") if isinstance(payload, dict) else None
    for entry in messages or []:
        if not isinstance(entry, dict) or entry.get("type") not in (None, "message"):
            continue
        text = entry.get("text")
        if isinstance(text, list):  # export « texte avec entités »
            text = "".join(
                part if isinstance(part, str) else str((part or {}).get("text") or "")
                for part in text
            )
        text = str(text or "").strip()
        if not text:
            continue
        author = str(entry.get("from") or "").strip().lower()
        items.append({
            "role": "assistant" if author and author in known_bots else "user",
            "content": text,
        })
    return items
