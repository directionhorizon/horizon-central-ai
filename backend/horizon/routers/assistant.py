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


class SystemCreationRequest(BaseModel):
    """Proposition **validée** par un humain : c'est elle qui est créée."""

    systeme: dict
    agents: list = Field(default_factory=list)
    documents_proposes: dict = Field(default_factory=dict)
    project_id: str | None = None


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


@router.post("/systemes/creation", status_code=201)
def creer_systeme(payload: SystemCreationRequest, actor: str = Depends(require_admin)):
    """Crée le système validé : système + agents + attributions + documents `spec`/`soul`.

    Refuse (400) toute proposition non conforme : nom déjà pris, identifiant de
    compétence/outil inexistant, outil à risque élevé pour un spécialiste, ou
    absence de coordinateur unique.
    """
    with connect() as db:
        try:
            result = system_assistant.create_from_proposition(
                db,
                proposition={
                    "systeme": payload.systeme,
                    "agents": payload.agents,
                    "documents_proposes": payload.documents_proposes,
                },
                project_id=payload.project_id,
            )
        except system_assistant.CreationError as error:
            raise HTTPException(400, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action="assistant.create",
            target_type="orchestrator",
            target_id=result["systeme"]["id"],
            detail=(
                f"Système « {result['systeme']['name']} » créé avec "
                f"{len(result['agents'])} agent(s) et {len(result['documents'])} document(s)."
            ),
        )
    return result
