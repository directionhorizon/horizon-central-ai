"""Routes des BOUCHES autorisées — les voies par lesquelles on commande HORIZON.

Les bouches (app web, bot Telegram, et toute autre à venir) sont décrites en base :
elles ne sont **pas figées dans le code**. On peut donc en régler l'état et l'accès
**sans redéployer**, et en ajouter d'autres plus tard.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_admin
from ..channels import STATUSES, get_channel, list_channels, update_channel
from ..db import connect
from ..repositories import operations

router = APIRouter(prefix="/api/v1/channels", tags=["channels"])


class ChannelUpdate(BaseModel):
    """Champs modifiables d'une bouche (les autres sont laissés intacts)."""

    name: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=1000)
    status: str | None = Field(default=None, description="active | paused | disabled")
    allowed_chat_ids: list[str] | str | None = None


@router.get("")
def read_channels() -> dict[str, Any]:
    """Liste les bouches autorisées (source de vérité : la base)."""
    with connect() as db:
        return {"items": list_channels(db), "statuses": list(STATUSES)}


@router.get("/{channel_id}")
def read_channel(channel_id: str) -> dict[str, Any]:
    with connect() as db:
        item = get_channel(db, channel_id)
    if item is None:
        raise HTTPException(404, "Bouche introuvable.")
    return item


@router.patch("/{channel_id}")
def patch_channel(
    channel_id: str, payload: ChannelUpdate, actor: str = Depends(require_admin)
) -> dict[str, Any]:
    """Règle une bouche (état, description, accès). Aucune bouche n'est créée au passage."""
    changes = payload.model_dump(exclude_none=True)
    with connect() as db:
        try:
            updated = update_channel(db, channel_id, changes)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        if updated is None:
            raise HTTPException(404, "Bouche introuvable.")
        operations.log(
            db, actor=actor, action="channel.update", target_type="channel",
            target_id=channel_id, result="success",
            detail=f"Bouche réglée : {', '.join(sorted(changes)) or 'aucun champ'}.",
        )
    return updated
