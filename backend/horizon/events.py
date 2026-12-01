"""Événements d'exécution remontés à HORIZON CORE (contrat stable, append-only).

Un événement est un point de contrôle (`mission_checkpoints`, préfixe `event:`)
portant : identifiant stable, type, corrélation mission / orchestrateur / étape /
agent, horodatage, statut, preuve et erreur éventuelle.

Les statuts de mission et d'étape **restent la source de vérité** : ces événements
n'en sont qu'une projection lisible pour la supervision (aucun état concurrent).

Règles : l'émission ne fait jamais échouer une exécution, et un même événement
(même identifiant) n'est jamais écrit deux fois.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

from .db import now

LABEL_PREFIX = "event:"
EVENT_TYPES = (
    "mission.started",
    "mission.completed",
    "step.started",
    "step.completed",
    "step.failed",
    "step.paused",
    "step.resumed",
    "step.cancelled",
    "approval.requested",
    "approval.granted",
    "approval.rejected",
    "approval.expired",
)


def event_id_for(
    event_type: str, mission_id: str, step_id: str | None = None, run_id: str | None = None
) -> str:
    """Identifiant stable : un même fait ne produit jamais deux identifiants."""
    blob = f"{event_type}|{mission_id}|{step_id or ''}|{run_id or ''}"
    return "evt-" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:20]


def _exists(db: sqlite3.Connection, event_id: str) -> bool:
    """Déduplication : un identifiant déjà présent n'est jamais réécrit."""
    needle = f'"event_id": "{event_id}"'
    for row in db.execute(
        "SELECT state_json FROM mission_checkpoints WHERE label LIKE ?",
        (f"{LABEL_PREFIX}%",),
    ).fetchall():
        if needle in str(row["state_json"] or ""):
            return True
    return False


def emit(
    db: sqlite3.Connection,
    *,
    event_type: str,
    mission_id: str,
    orchestrator_id: str | None = None,
    step_id: str | None = None,
    agent_id: str | None = None,
    status: str = "",
    proof: dict[str, Any] | None = None,
    error: str = "",
    event_id: str | None = None,
) -> dict[str, Any] | None:
    """Émet un événement. Ne lève jamais : une panne d'événement n'arrête rien."""
    try:
        if event_type not in EVENT_TYPES:
            return None
        mission = str(mission_id or "").strip()
        if not mission:
            return None
        identifier = event_id or event_id_for(event_type, mission, step_id)
        if _exists(db, identifier):
            return None
        payload = {
            "event_id": identifier,
            "type": event_type,
            "mission_id": mission,
            "orchestrator_id": str(orchestrator_id or ""),
            "step_id": step_id,
            "agent_id": str(agent_id or ""),
            "status": str(status or ""),
            "occurred_at": now(),
            "proof": proof or {},
            "error": str(error or "")[:500],
        }
        db.execute(
            "INSERT INTO mission_checkpoints(id,mission_id,step_id,label,state_json,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (
                str(uuid.uuid4()),
                mission,
                step_id,
                f"{LABEL_PREFIX}{event_type}",
                json.dumps(payload, ensure_ascii=False, default=str),
                payload["occurred_at"],
            ),
        )
        db.commit()
        return payload
    except Exception:  # pragma: no cover - l'événement ne bloque jamais l'exécution
        return None


def list_events(
    db: sqlite3.Connection, mission_id: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    """Événements (les plus récents d'abord), filtrables par mission."""
    safe = max(1, min(int(limit or 200), 500))
    rows = db.execute(
        "SELECT id,mission_id,step_id,state_json,created_at FROM mission_checkpoints"
        " WHERE label LIKE ? ORDER BY created_at, id",
        (f"{LABEL_PREFIX}%",),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if mission_id and item["mission_id"] != mission_id:
            continue
        try:
            payload = json.loads(item.pop("state_json") or "{}")
        except ValueError:
            continue
        if isinstance(payload, dict):
            payload["_checkpoint_id"] = item["id"]
            items.append(payload)
    return items[::-1][:safe]
