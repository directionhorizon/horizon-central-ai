"""Routes de l'assistant d'enregistrement d'un système (proposition seule).

**Aucune écriture** : la route renvoie une proposition (fiche système + fiches
agents + attachements + documents `spec`/`soul`), et rien n'est créé en base.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import native_engine, system_assistant
from ..auth import require_admin
from ..db import connect
from ..repositories import operations

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])


class SystemPropositionRequest(BaseModel):
    """Domaine décrit par le dirigeant, avec `spec`/`soul` existants si disponibles."""

    domain: str = Field(min_length=10, max_length=4000)
    spec_md: str = Field(default="", max_length=20000)
    soul_md: str = Field(default="", max_length=20000)


@router.post("/systemes/proposition")
async def proposer_systeme(
    payload: SystemPropositionRequest, actor: str = Depends(require_admin)
):
    """Propose un système complet, au format des systèmes existants. Ne crée rien."""
    with connect() as db:
        try:
            provider = native_engine.choose_provider(db)
        except native_engine.NativeEngineError as error:
            raise HTTPException(400, str(error)) from error
        try:
            proposition = await system_assistant.propose(
                db,
                domain=payload.domain,
                provider=provider,
                spec_md=payload.spec_md,
                soul_md=payload.soul_md,
            )
        except system_assistant.AssistantError as error:
            raise HTTPException(400, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action="assistant.propose",
            target_type="orchestrator",
            target_id=None,
            detail=(
                f"Proposition pour « {payload.domain[:80]} » : "
                f"{len(proposition['agents'])} agent(s), aucune écriture."
            ),
        )
    return proposition
