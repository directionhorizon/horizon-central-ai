"""Bouches autorisées — les voies par lesquelles l'administrateur commande HORIZON.

Les bouches (app web, bot Telegram, et toute autre à venir) sont **décrites en base**,
jamais figées dans le code : on peut en ajouter une, en désactiver une ou régler son
accès **sans redéployer**. Le seed initial ne sert qu'à amorcer la table — il n'écrase
jamais un réglage existant.

Règle : la base est la **source de vérité** ; les variables d'environnement ne servent
que d'amorçage et de repli.
"""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Iterable

from .db import now

#: États possibles d'une bouche.
STATUSES = ("active", "paused", "disabled")

#: Bouches connues d'HORIZON, amorcées une seule fois.
SEEDS: tuple[dict[str, str], ...] = (
    {
        "id": "app",
        "name": "Application web (HORIZON)",
        "kind": "app",
        "description": "Interface web : conversation avec l'administrateur.",
        "capabilities": "conversation,outils",
    },
    {
        "id": "telegram",
        "name": "Bot Telegram (HORIZON CENTRAL AI)",
        "kind": "telegram",
        "description": "Bot Telegram : porte d'entrée conversationnelle mobile.",
        "capabilities": "conversation,outils,notifications",
    },
)


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    try:
        item["config"] = json.loads(item.pop("config_json") or "{}")
    except ValueError:
        item["config"] = {}
    return item


def ensure_table(db: sqlite3.Connection) -> None:
    """Crée la table des bouches si besoin (idempotent)."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS channels (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            capabilities TEXT NOT NULL DEFAULT '',
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _env_chat_ids() -> list[str]:
    raw = _env("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS") or _env("HORIZON_TELEGRAM_CHAT_ID")
    return [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]


def seed(db: sqlite3.Connection) -> list[str]:
    """Amorce les bouches connues **sans jamais écraser** un réglage existant.

    L'accès Telegram initial vient de l'environnement, mais une fois en base il fait
    foi : on peut ensuite le modifier sans redéployer.
    """
    ensure_table(db)
    created: list[str] = []
    stamp = now()
    for item in SEEDS:
        row = db.execute("SELECT id FROM channels WHERE id=?", (item["id"],)).fetchone()
        if row is not None:
            continue
        config: dict[str, Any] = (
            {"allowed_chat_ids": _env_chat_ids()} if item["id"] == "telegram" else {}
        )
        db.execute(
            "INSERT INTO channels(id,name,kind,status,description,capabilities,config_json,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                item["id"], item["name"], item["kind"], "active",
                item["description"], item["capabilities"],
                json.dumps(config, ensure_ascii=False), stamp, stamp,
            ),
        )
        created.append(item["id"])
    db.commit()
    return created


def list_channels(db: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = db.execute("SELECT * FROM channels ORDER BY kind, id").fetchall()
    return [item for item in (_row_to_dict(row) for row in rows) if item]


def get_channel(db: sqlite3.Connection, channel_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM channels WHERE id=?", (str(channel_id).strip(),)).fetchone()
    return _row_to_dict(row)


def is_active(db: sqlite3.Connection, channel_id: str) -> bool:
    """Vrai si la bouche peut commander HORIZON (par défaut : oui, si inconnue)."""
    item = get_channel(db, channel_id)
    if item is None:
        return True
    return str(item.get("status") or "") == "active"


def _as_list(value: Any) -> list[str]:
    """Normalise une liste d'identifiants (liste, ou chaîne séparée par , ; espaces)."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.replace(";", ",").replace(" ", ",").split(",")
    elif isinstance(value, Iterable):
        parts = [str(item) for item in value]
    else:
        parts = [str(value)]
    return [part.strip() for part in parts if part.strip()]


def update_channel(
    db: sqlite3.Connection, channel_id: str, changes: dict[str, Any]
) -> dict[str, Any] | None:
    """Règle une bouche (état, description, accès). Ne crée jamais de bouche par erreur."""
    current = get_channel(db, channel_id)
    if current is None:
        return None
    assignments: list[str] = []
    params: list[Any] = []
    if changes.get("name"):
        assignments.append("name=?")
        params.append(str(changes["name"])[:160])
    if changes.get("description") is not None:
        assignments.append("description=?")
        params.append(str(changes["description"])[:1000])
    status = str(changes.get("status") or "").strip().lower()
    if status:
        if status not in STATUSES:
            raise ValueError(f"État invalide : {status} (attendu : {', '.join(STATUSES)}).")
        assignments.append("status=?")
        params.append(status)
    if "allowed_chat_ids" in changes:
        config = dict(current.get("config") or {})
        config["allowed_chat_ids"] = _as_list(changes.get("allowed_chat_ids"))
        assignments.append("config_json=?")
        params.append(json.dumps(config, ensure_ascii=False))
    if not assignments:
        return current
    assignments.append("updated_at=?")
    params.append(now())
    params.append(channel_id)
    db.execute(f"UPDATE channels SET {', '.join(assignments)} WHERE id=?", tuple(params))
    db.commit()
    return get_channel(db, channel_id)


def allowed_chat_ids(db: sqlite3.Connection, channel_id: str = "telegram") -> set[str]:
    """Chats autorisés d'une bouche : **la base d'abord**, l'environnement en repli."""
    item = get_channel(db, channel_id)
    config = (item or {}).get("config") or {}
    ids = set(_as_list(config.get("allowed_chat_ids")))
    if ids:
        return ids
    if channel_id == "telegram":
        return set(_env_chat_ids())
    return set()
