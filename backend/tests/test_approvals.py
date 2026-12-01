"""Tests des approbations humaines délégables (P3).

Aucun appel réseau, aucun paiement : la main `tool-payment` est appelée **sans**
`confirm`, donc son handler renvoie `requires_human_validation` sans contacter
aucun fournisseur. Le gate central (P1-a) reste actif pendant tous ces tests.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from horizon import approvals, tool_runtime
from horizon.db import connect, now
from horizon.repositories import tools as tools_repo

SYSTEM_ID = "system-first-agentic"
TOOL = "tool-payment"  # risque « high » dans le catalogue
PARAMS = {"amount": 1000, "currency": "eur"}  # sans confirm : aucun réseau


def _agent() -> str:
    agent_id = f"agent-appr-{uuid.uuid4().hex[:10]}"
    stamp = now()
    with connect() as db:
        db.execute(
            "INSERT INTO agents(id,orchestrator_id,name,role,description,spec,status,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (agent_id, SYSTEM_ID, f"Appr {agent_id[-6:]}", "specialist", "test", "", "active", stamp, stamp),
        )
        db.commit()
    return agent_id


def _grant_tool(agent_id: str, tool_id: str = TOOL) -> None:
    with connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO agent_tools(agent_id,tool_id,created_at) VALUES(?,?,?)",
            (agent_id, tool_id, now()),
        )
        db.commit()


def _tool(tool_id: str = TOOL) -> dict:
    with connect() as db:
        row = tools_repo.get_tool(db, tool_id)
    assert row is not None
    return row


def _mission(client, title: str = "Mission approbation") -> str:
    project_id = client.get("/api/v1/projects").json()["items"][0]["id"]
    created = client.post(
        "/api/v1/missions",
        json={
            "project_id": project_id,
            "orchestrator_id": SYSTEM_ID,
            "title": title,
            "description": "Action nécessitant une décision humaine.",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _mission_status(client, mission_id: str) -> str:
    return client.get(f"/api/v1/missions/{mission_id}").json()["status"]


def _request(client, mission_id: str, *, agent_id: str | None = None, params: dict | None = None, ttl_s: int | None = None) -> dict:
    body: dict = {"mission_id": mission_id, "tool_id": TOOL, "params": params or PARAMS}
    if agent_id:
        body["agent_id"] = agent_id
    if ttl_s is not None:
        body["ttl_s"] = ttl_s
    response = client.post("/api/v1/approvals", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _run(params: dict | None = None, **context):
    with connect() as db:
        return asyncio.run(tool_runtime.run_tool(db, _tool(), params or PARAMS, **context))


# --- 1. Approbation requise -------------------------------------------------

def test_approbation_requise(client):
    agent = _agent()
    _grant_tool(agent)
    try:
        _run(agent_id=agent, actor="local-admin")
        raise AssertionError("action à risque élevé exécutée sans approbation")
    except tool_runtime.ToolDenied as error:
        assert error.code == "autorite_requise"


# --- 2. Approbation accordée puis exécution --------------------------------

def test_approbation_accordee_puis_execution(client):
    agent = _agent()
    _grant_tool(agent)
    approval = _request(client, _mission(client), agent_id=agent)
    granted = client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})
    assert granted.status_code == 200, granted.text
    assert granted.json()["state"] == "granted"

    result = _run(agent_id=agent, actor="local-admin", approval_id=approval["approval_id"])
    assert result["status"] == "requires_human_validation"  # handler réellement exécuté


# --- 3. Approbation refusée ------------------------------------------------

def test_approbation_refusee(client):
    agent = _agent()
    _grant_tool(agent)
    approval = _request(client, _mission(client), agent_id=agent)
    rejected = client.post(
        f"/api/v1/approvals/{approval['approval_id']}/reject", json={"comment": "non"}
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "rejected"

    try:
        _run(agent_id=agent, actor="local-admin", approval_id=approval["approval_id"])
        raise AssertionError("action exécutée après refus")
    except tool_runtime.ToolDenied as error:
        assert error.code == "approbation_refusee"


# --- 4. Approbation expirée ------------------------------------------------

def test_approbation_expiree(client):
    agent = _agent()
    _grant_tool(agent)
    approval = _request(client, _mission(client), agent_id=agent, ttl_s=0)

    decision = client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})
    assert decision.status_code == 409, decision.text

    try:
        _run(agent_id=agent, actor="local-admin", approval_id=approval["approval_id"])
        raise AssertionError("action exécutée après expiration")
    except tool_runtime.ToolDenied as error:
        assert error.code == "approbation_expiree"


# --- 5. Approbateur non autorisé -------------------------------------------

def test_approbateur_non_autorise(client):
    approval = _request(client, _mission(client))  # demandé par l'autorité locale
    with connect() as db:
        with pytest.raises(approvals.ApprovalError):
            approvals.decide(db, approval["approval_id"], decision="granted", approver="")
    with connect() as db:
        assert approvals.current(db, approval["approval_id"])["state"] == "requested"


# --- 6. Auto-approbation interdite ----------------------------------------

def test_auto_approbation_interdite(client):
    approval = _request(client, _mission(client))  # requested_by = autorité locale
    with connect() as db:
        with pytest.raises(approvals.ApprovalError) as error:
            approvals.decide(
                db, approval["approval_id"], decision="granted", approver="local-admin"
            )
    assert "Auto-approbation" in str(error.value)

    # Même refus par la route (la décision reste impossible).
    refused = client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})
    assert refused.status_code == 409, refused.text


# --- 7. Paramètres modifiés après approbation -----------------------------

def test_parametres_modifies_apres_approbation(client):
    agent = _agent()
    _grant_tool(agent)
    approval = _request(client, _mission(client), agent_id=agent)
    client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})

    try:
        _run(
            {"amount": 2000, "currency": "eur"},
            agent_id=agent,
            actor="local-admin",
            approval_id=approval["approval_id"],
        )
        raise AssertionError("action modifiée exécutée")
    except tool_runtime.ToolDenied as error:
        assert error.code == "action_modifiee"


# --- 8. Approbation non réutilisable --------------------------------------

def test_approbation_non_reutilisable(client):
    agent = _agent()
    _grant_tool(agent)
    approval = _request(client, _mission(client), agent_id=agent)
    client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})

    assert _run(agent_id=agent, actor="local-admin", approval_id=approval["approval_id"])
    try:
        _run(agent_id=agent, actor="local-admin", approval_id=approval["approval_id"])
        raise AssertionError("approbation réutilisée")
    except tool_runtime.ToolDenied as error:
        assert error.code == "approbation_deja_utilisee"


# --- 9. Mission en pause puis reprise -------------------------------------

def test_mission_en_pause_puis_reprise(client):
    agent = _agent()
    _grant_tool(agent)
    mission = _mission(client)
    assert _mission_status(client, mission) == "draft"

    approval = _request(client, mission, agent_id=agent)
    assert _mission_status(client, mission) == "paused"

    client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})
    assert _mission_status(client, mission) == "running"


# --- 10. Le gate reste appliqué après approbation -------------------------

def test_gate_toujours_applique_apres_approbation(client):
    agent_a = _agent()
    _grant_tool(agent_a)
    approval = _request(client, _mission(client), agent_id=agent_a)
    client.post(f"/api/v1/approvals/{approval['approval_id']}/grant", json={})

    # Un autre agent ne peut pas utiliser l'approbation d'un pair.
    agent_b = _agent()
    _grant_tool(agent_b)
    try:
        _run(agent_id=agent_b, actor="local-admin", approval_id=approval["approval_id"])
        raise AssertionError("approbation utilisée par un autre agent")
    except tool_runtime.ToolDenied as error:
        assert error.code == "approbation_autre_agent"

    # Même l'agent demandeur reste soumis à l'attribution de la main.
    with connect() as db:
        db.execute(
            "DELETE FROM agent_tools WHERE agent_id=? AND tool_id=?", (agent_a, TOOL)
        )
        db.commit()
    try:
        _run(agent_id=agent_a, actor="local-admin", approval_id=approval["approval_id"])
        raise AssertionError("l'approbation a contourné l'attribution de la main")
    except tool_runtime.ToolDenied as error:
        assert error.code == "main_non_attribuee"

