"""Routes des approbations humaines délégables.

Le demandeur ouvre une demande pour une action précise ; un responsable disposant
de l'autorité existante (`require_admin`) accorde ou refuse. Aucune route ne permet
d'approuver sa propre demande, et une approbation ne vaut que pour l'action exacte
revue (outil + paramètres) et un seul usage.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import approvals, events
from ..auth import require_admin
from ..db import connect
from ..repositories import missions as missions_repo
from ..repositories import operations

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


class ApprovalRequest(BaseModel):
    """Demande d'approbation liée à une action d'une mission."""

    mission_id: str = Field(min_length=1)
    tool_id: str = Field(min_length=1)
    params: dict = Field(default_factory=dict)
    agent_id: str | None = None
    step_id: str | None = None
    reason: str = Field(default="", max_length=400)
    ttl_s: int | None = None


class ApprovalDecision(BaseModel):
    """Décision humaine sur une demande."""

    comment: str = Field(default="", max_length=400)


@router.get("")
def list_approvals(mission_id: str | None = None, actor: str = Depends(require_admin)):
    """Demandes encore ouvertes (à décider), éventuellement filtrées par mission."""
    with connect() as db:
        items = approvals.list_pending(db, mission_id)
    return {"items": items}


@router.post("", status_code=201)
def request_approval(payload: ApprovalRequest, actor: str = Depends(require_admin)):
    """Ouvre une demande d'approbation (la mission passe en attente)."""
    with connect() as db:
        if missions_repo.get_mission(db, payload.mission_id) is None:
            raise HTTPException(404, "Mission introuvable.")
        try:
            item = approvals.request(
                db,
                mission_id=payload.mission_id,
                tool_id=payload.tool_id,
                params=payload.params,
                requested_by=f"agent:{payload.agent_id}" if payload.agent_id else actor,
                agent_id=payload.agent_id,
                step_id=payload.step_id,
                reason=payload.reason,
                ttl_s=payload.ttl_s,
            )
        except approvals.ApprovalError as error:
            raise HTTPException(400, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action="approval.request",
            target_type="approval",
            target_id=str(item.get("approval_id")),
            result="pending",
            detail=f"Demande d'approbation de {payload.tool_id} (mission {payload.mission_id}).",
        )
        events.emit(
            db,
            event_type="approval.requested",
            mission_id=payload.mission_id,
            step_id=payload.step_id,
            agent_id=payload.agent_id,
            status="paused",
            proof={
                "approval_id": item.get("approval_id"),
                "tool_id": payload.tool_id,
                "expires_at": item.get("expires_at"),
            },
        )
    return item


@router.get("/{approval_id}")
def read_approval(approval_id: str, actor: str = Depends(require_admin)):
    """État courant et cycle de vie complet (traçabilité)."""
    with connect() as db:
        item = approvals.current(db, approval_id)
        if item is None:
            raise HTTPException(404, "Approbation introuvable.")
        history = approvals.lifecycle(db, approval_id)
    return {"approval": item, "lifecycle": history}


def _decide(
    approval_id: str, payload: ApprovalDecision, actor: str, decision: str
) -> dict:
    with connect() as db:
        try:
            item = approvals.decide(
                db, approval_id, decision=decision, approver=actor, comment=payload.comment
            )
        except approvals.ApprovalError as error:
            raise HTTPException(409, str(error)) from error
        operations.log(
            db,
            actor=actor,
            action=f"approval.{decision}",
            target_type="approval",
            target_id=approval_id,
            result=decision,
            detail=f"Décision humaine enregistrée : {decision}.",
        )
        events.emit(
            db,
            event_type="approval.granted" if decision == "granted" else "approval.rejected",
            mission_id=str(item.get("mission_id") or ""),
            step_id=item.get("step_id"),
            agent_id=item.get("agent_id"),
            status="running" if decision == "granted" else "paused",
            proof={"approval_id": approval_id, "approver": actor},
        )
    return item


@router.post("/{approval_id}/grant")
def grant_approval(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    actor: str = Depends(require_admin),
):
    """Accorde l'approbation (la mission reprend son exécution)."""
    return _decide(approval_id, payload or ApprovalDecision(), actor, "granted")


@router.post("/{approval_id}/reject")
def reject_approval(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    actor: str = Depends(require_admin),
):
    """Refuse l'approbation : aucune exécution ne sera possible pour cette action."""
    return _decide(approval_id, payload or ApprovalDecision(), actor, "rejected")
