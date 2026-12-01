"""Routes de lecture des événements d'exécution (supervision par HORIZON CORE).

Lecture seule : les événements ne modifient jamais l'état d'une mission ni d'une
étape (les statuts restent la source de vérité).
"""
from __future__ import annotations

from fastapi import APIRouter

from .. import events
from ..db import connect

router = APIRouter(prefix="/api/v1/events", tags=["events"])


@router.get("")
def list_events(mission_id: str | None = None, limit: int = 200):
    """Événements d'exécution, les plus récents d'abord (filtrables par mission)."""
    with connect() as db:
        items = events.list_events(db, mission_id, limit)
    return {"items": items}
