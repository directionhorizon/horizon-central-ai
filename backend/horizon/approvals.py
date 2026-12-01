"""Approbations humaines délégables (décision tracée, non réutilisable).

Aucune table nouvelle : une approbation est un **journal append-only** de points de
contrôle (`mission_checkpoints`) ; chaque transition est une entrée immuable et
l'état courant est la dernière entrée de l'approbation.

Garanties : pas d'approbation implicite, pas de contournement, pas d'auto-approbation,
pas d'escalade de privilèges, pas de réutilisation, aucune exécution après refus ou
expiration. Une approbation ne fait qu'AUTORISER une action précise : le gate central
(P1-a) reste obligatoire et s'applique **après** elle.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import now

LABEL_PREFIX = "approval:"
DECISIONS = ("granted", "rejected")
DEFAULT_TTL_S = 900
SECRET_HINTS = ("token", "key", "secret", "password", "authorization", "cookie", "bearer")

#: Champs recopiés d'une transition à l'autre (traçabilité de l'action approuvée).
BASE_FIELDS = (
    "approval_id",
    "tool_id",
    "params_hash",
    "params_preview",
    "requested_by",
    "agent_id",
    "mission_id",
    "step_id",
    "requested_at",
    "expires_at",
    "reason",
)


class ApprovalError(RuntimeError):
    """Erreur d'approbation, message lisible et sans secret."""


def _ttl_s() -> int:
    try:
        return max(0, int(os.getenv("HORIZON_APPROVAL_TTL_S", str(DEFAULT_TTL_S))))
    except ValueError:
        return DEFAULT_TTL_S


def fingerprint(tool_id: str, params: dict[str, Any]) -> str:
    """Empreinte stable de l'action exacte demandée (outil + paramètres complets)."""
    blob = json.dumps({"tool": tool_id, "params": params or {}}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def redact(params: dict[str, Any]) -> dict[str, Any]:
    """Aperçu lisible pour la revue humaine : valeurs sensibles masquées."""
    shown: dict[str, Any] = {}
    for key, value in (params or {}).items():
        lowered = str(key).lower()
        if any(hint in lowered for hint in SECRET_HINTS):
            shown[key] = "***"
        elif isinstance(value, dict):
            shown[key] = redact(value)
        else:
            shown[key] = value
    return shown


def _base(state: dict[str, Any]) -> dict[str, Any]:
    return {field: state.get(field) for field in BASE_FIELDS}


def _append(
    db: sqlite3.Connection,
    *,
    mission_id: str,
    step_id: str | None,
    state: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    entry = dict(payload)
    entry["state"] = state
    entry["at"] = now()
    db.execute(
        "INSERT INTO mission_checkpoints(id,mission_id,step_id,label,state_json,created_at)"
        " VALUES(?,?,?,?,?,?)",
        (
            str(uuid.uuid4()),
            mission_id,
            step_id,
            f"{LABEL_PREFIX}{state}",
            json.dumps(entry, ensure_ascii=False, default=str),
            entry["at"],
        ),
    )
    db.commit()
    entry["_mission_id"] = mission_id
    entry["_step_id"] = step_id
    return entry


def _rows(db: sqlite3.Connection, mission_id: str | None = None) -> list[dict[str, Any]]:
    """Tous les points de contrôle d'approbation, dans l'ordre chronologique."""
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
            state = json.loads(item.pop("state_json") or "{}")
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            continue
        state["_mission_id"] = item["mission_id"]
        state["_step_id"] = item["step_id"]
        items.append(state)
    return items


def _expired(state: dict[str, Any]) -> bool:
    expires = str(state.get("expires_at") or "")
    return bool(expires) and expires < now()


def _view(state: dict[str, Any] | None) -> dict[str, Any] | None:
    if state is None:
        return None
    view = dict(state)
    view.pop("params", None)
    if view.get("state") == "requested" and _expired(view):
        view["state"] = "expired"
    return view


def current(db: sqlite3.Connection, approval_id: str) -> dict[str, Any] | None:
    """État courant d'une approbation (dernière transition), expiration calculée."""
    return _view(_current_raw(db, approval_id))


def _current_raw(db: sqlite3.Connection, approval_id: str) -> dict[str, Any] | None:
    latest = None
    for state in _rows(db):
        if state.get("approval_id") == approval_id:
            latest = state
    return latest


def request(
    db: sqlite3.Connection,
    *,
    mission_id: str,
    tool_id: str,
    params: dict[str, Any],
    requested_by: str,
    agent_id: str | None = None,
    step_id: str | None = None,
    reason: str = "",
    ttl_s: int | None = None,
) -> dict[str, Any]:
    """Ouvre une demande d'approbation pour une action précise d'une mission."""
    mission = str(mission_id or "").strip()
    if not mission:
        raise ApprovalError("Une approbation est rattachée à une mission : mission requise.")
    target = str(tool_id or "").strip()
    if not target:
        raise ApprovalError("Outil requis pour demander une approbation.")
    requester = str(requested_by or "").strip()
    if not requester:
        raise ApprovalError("Identité du demandeur requise.")

    digest = fingerprint(target, params)
    # Pas de doublon : une demande identique encore ouverte est renvoyée telle quelle.
    for state in _rows(db, mission):
        if (
            state.get("state") == "requested"
            and state.get("tool_id") == target
            and state.get("params_hash") == digest
            and state.get("requested_by") == requester
            and not _expired(state)
        ):
            return _view(state) or {}

    issued = datetime.now(timezone.utc)
    ttl = _ttl_s() if ttl_s is None else max(0, int(ttl_s))
    payload = {
        "approval_id": f"appr-{uuid.uuid4()}",
        "tool_id": target,
        "params_hash": digest,
        "params_preview": redact(params),
        "requested_by": requester,
        "agent_id": str(agent_id or ""),
        "mission_id": mission,
        "step_id": step_id,
        "requested_at": issued.isoformat(),
        "expires_at": (issued + timedelta(seconds=ttl)).isoformat(),
        "reason": str(reason or "")[:400],
    }
    entry = _append(db, mission_id=mission, step_id=step_id, state="requested", payload=payload)
    # La mission attend une décision humaine : statut explicite, aucune exécution implicite.
    db.execute(
        "UPDATE missions SET status='paused', updated_at=? WHERE id=?"
        " AND status IN ('draft','planned','running')",
        (now(), mission),
    )
    db.commit()
    return _view(entry) or {}


def decide(
    db: sqlite3.Connection,
    approval_id: str,
    *,
    decision: str,
    approver: str,
    comment: str = "",
) -> dict[str, Any]:
    """Enregistre une décision humaine (accord ou refus) sur une demande ouverte."""
    if decision not in DECISIONS:
        raise ApprovalError("Décision invalide (accord ou refus attendu).")
    who = str(approver or "").strip()
    if not who:
        raise ApprovalError("Identité de l'approbateur requise.")
    state = _current_raw(db, approval_id)
    if state is None:
        raise ApprovalError("Approbation introuvable.")
    view = _view(state) or {}
    if view.get("state") == "expired":
        _append(
            db,
            mission_id=state["_mission_id"],
            step_id=state.get("_step_id"),
            state="expired",
            payload=_base(state),
        )
        raise ApprovalError("Demande expirée : aucune décision possible.")
    if view.get("state") != "requested":
        raise ApprovalError("Cette demande n'est plus en attente : décision impossible.")
    if who == str(state.get("requested_by") or ""):
        raise ApprovalError("Auto-approbation interdite : un autre responsable doit décider.")

    payload = _base(state)
    payload["approver"] = who
    payload["comment"] = str(comment or "")[:400]
    payload["decided_at"] = now()
    entry = _append(
        db,
        mission_id=state["_mission_id"],
        step_id=state.get("_step_id"),
        state=decision,
        payload=payload,
    )
    if decision == "granted":
        db.execute(
            "UPDATE missions SET status='running', updated_at=? WHERE id=? AND status='paused'",
            (now(), state["_mission_id"]),
        )
        db.commit()
    return _view(entry) or {}


def inspect(
    db: sqlite3.Connection,
    approval_id: str | None,
    *,
    tool_id: str,
    params: dict[str, Any],
    agent_id: str | None = None,
) -> tuple[str, str, dict[str, Any] | None]:
    """Vérifie une approbation contre l'action EXACTE demandée (lecture seule)."""
    if not str(approval_id or "").strip():
        return ("approbation_absente", "Aucune approbation fournie pour cette action.", None)
    state = _current_raw(db, str(approval_id).strip())
    if state is None:
        return ("approbation_invalide", "Approbation inconnue.", None)
    current_state = (_view(state) or {}).get("state")
    if current_state == "rejected":
        return ("approbation_refusee", "Cette action a été refusée par un responsable.", state)
    if current_state == "expired":
        return ("approbation_expiree", "Cette approbation a expiré.", state)
    if current_state == "consumed":
        return ("approbation_deja_utilisee", "Cette approbation a déjà servi.", state)
    if current_state != "granted":
        return ("approbation_en_attente", "Cette demande n'est pas encore approuvée.", state)
    if state.get("tool_id") != str(tool_id) or state.get("params_hash") != fingerprint(
        str(tool_id), params
    ):
        return ("action_modifiee", "L'action demandée ne correspond pas à celle approuvée.", state)
    if state.get("agent_id") and str(agent_id or "") != str(state["agent_id"]):
        return ("approbation_autre_agent", "Cette approbation concerne un autre agent.", state)
    return ("ok", "Approbation valide pour cette action.", state)


def consume(
    db: sqlite3.Connection,
    approval_id: str,
    *,
    tool_id: str,
    params: dict[str, Any],
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Consomme une approbation (usage unique) juste avant l'exécution."""
    verdict, reason, state = inspect(
        db, approval_id, tool_id=tool_id, params=params, agent_id=agent_id
    )
    if verdict != "ok" or state is None:
        raise ApprovalError(f"{reason} ({verdict})")
    payload = _base(state)
    payload["consumed_at"] = now()
    return (
        _view(
            _append(
                db,
                mission_id=state["_mission_id"],
                step_id=state.get("_step_id"),
                state="consumed",
                payload=payload,
            )
        )
        or {}
    )


def list_pending(
    db: sqlite3.Connection, mission_id: str | None = None
) -> list[dict[str, Any]]:
    """Demandes encore ouvertes (et non expirées), les plus récentes d'abord."""
    latest: dict[str, dict[str, Any]] = {}
    for state in _rows(db, mission_id):
        approval_id = str(state.get("approval_id") or "")
        if approval_id:
            latest[approval_id] = state  # la dernière transition fait foi
    items = [
        _view(state) or {}
        for state in latest.values()
        if state.get("state") == "requested" and not _expired(state)
    ]
    return sorted(items, key=lambda item: str(item.get("requested_at") or ""), reverse=True)


def lifecycle(db: sqlite3.Connection, approval_id: str) -> list[dict[str, Any]]:
    """Toutes les transitions d'une approbation (traçabilité complète)."""
    return [
        _view(state) or {} for state in _rows(db) if state.get("approval_id") == approval_id
    ]
