"""Routes de l'assistant d'enregistrement.

- **proposition** : aucune écriture, la fiche (système ou agent) est renvoyée ;
- **création** : écriture après validation humaine, journalisée ;
- **modification** : classe A appliquée, classe B (activation, plafonds d'un système
  actif) refusée sans `confirm: true`. Chaque refus est journalisé comme tel.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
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


# --------------------------------------------------------------------------- #
# Système EXISTANT : ajouter un agent, modifier la fiche
# --------------------------------------------------------------------------- #


class AgentPropositionRequest(BaseModel):
    """Intention décrite par le dirigeant (« un analyste de données… »)."""

    intention: str = Field(min_length=3, max_length=2000)


class AgentAdditionRequest(BaseModel):
    """Agent **validé** par un humain ; `confirm` lève les actions de classe B."""

    agent: dict
    confirm: bool = False


class SystemUpdateRequest(BaseModel):
    """Champs à modifier (`name`, `description`, `version`, `status`, `config`)."""

    modification: dict
    confirm: bool = False


@router.post("/systemes/{system_id}/agents/proposition")
def proposer_agent(
    system_id: str, payload: AgentPropositionRequest, actor: str = Depends(require_admin)
):
    """Propose un agent pour un système existant. **Aucune écriture.**"""
    with connect() as db:
        try:
            proposition = system_assistant.propose_agent(
                db, system_id=system_id, intention=payload.intention
            )
        except system_assistant.AssistantError as error:
            raise HTTPException(400, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action="assistant.propose_agent",
            target_type="agent",
            target_id=system_id,
            detail=(
                f"Proposition d'agent pour « {proposition['systeme']['name']} » "
                f"({len(proposition['agent']['competences'])} compétence(s) suggérée(s)) : "
                "aucune écriture."
            ),
        )
    return proposition


@router.post("/systemes/{system_id}/agents")
def ajouter_agent(
    system_id: str,
    payload: AgentAdditionRequest,
    response: Response,
    actor: str = Depends(require_admin),
):
    """Ajoute **un** agent à un système existant.

    Classe A (système inactif, aucune main à risque élevé) : appliqué.
    Classe B (système actif, ou main à risque élevé) : refusé sans `confirm: true`.
    Refus (400) : identifiant inconnu, nom déjà pris, second coordinateur, limite.
    """
    with connect() as db:
        try:
            result = system_assistant.add_agent(
                db, system_id=system_id, agent=payload.agent, confirm=payload.confirm
            )
        except system_assistant.AgentError as error:
            raise HTTPException(400, str(error)) from error
        applied = bool(result.get("applied"))
        agent = result.get("agent") or {}
        operations.log(
            db,
            actor=actor,
            action="assistant.add_agent",
            target_type="agent",
            target_id=str(agent.get("id") or system_id),
            result="success" if applied else "refused",
            detail=(
                f"Agent « {agent.get('name')} » ajouté à « {result['systeme']['name']} » "
                f"(classe {result['classe']})."
                if applied
                else f"Confirmation requise ({result.get('motif')}) : aucune écriture."
            ),
        )
        if not applied:
            response.status_code = 200
    return result


@router.post("/systemes/{system_id}/modification/proposition")
def proposer_modification(
    system_id: str, payload: SystemUpdateRequest, actor: str = Depends(require_admin)
):
    """Simule une modification : état avant/après, classe de risque. **Aucune écriture.**"""
    with connect() as db:
        try:
            simulation = system_assistant.propose_update(
                db, system_id=system_id, modification=payload.modification
            )
        except system_assistant.AssistantError as error:
            raise HTTPException(400, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action="assistant.propose_update",
            target_type="orchestrator",
            target_id=system_id,
            detail=(
                f"Simulation sur « {simulation['systeme']['name']} » : "
                f"{', '.join(simulation['champs'])} (classe {simulation['classe']}) — "
                "aucune écriture."
            ),
        )
    return simulation


@router.patch("/systemes/{system_id}")
def modifier_systeme(
    system_id: str,
    payload: SystemUpdateRequest,
    response: Response,
    actor: str = Depends(require_admin),
):
    """Applique une modification de système, journalisée (`assistant.update_system`)."""
    with connect() as db:
        try:
            result = system_assistant.update_system(
                db, system_id=system_id, modification=payload.modification, confirm=payload.confirm
            )
        except system_assistant.AssistantError as error:
            raise HTTPException(400, str(error)) from error
        applied = bool(result.get("applied"))
        operations.log(
            db,
            actor=actor,
            action="assistant.update_system",
            target_type="orchestrator",
            target_id=system_id,
            result="success" if applied else "refused",
            detail=(
                f"« {result['systeme']['name']} » modifié : {', '.join(result['champs'])} "
                f"(classe {result['classe']})."
                if applied
                else f"Confirmation requise ({result.get('motif')}) : aucune écriture."
            ),
        )
        if not applied:
            response.status_code = 200
    return result
