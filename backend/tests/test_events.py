"""Tests des événements d'exécution remontés à HORIZON CORE (P2).

Hors ligne : fournisseur LLM simulé, aucune main exécutée, aucun réseau.
"""
from __future__ import annotations

import json

import pytest

from horizon import events, llm
from horizon.db import connect
from horizon.schema import FAS_SEED

SYSTEM_ID = FAS_SEED["id"]
STEPS = 3


@pytest.fixture()
def provider(client):
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur de test (evenements)",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _fake_chat(agents: list[str], calls: dict, fail_at: int | None = None):
    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        calls["n"] += 1
        prompt = messages[0]["content"]
        if "planificateur" in prompt:
            content = json.dumps(
                {
                    "steps": [
                        {"title": f"Etape {index + 1}", "agent_id": agents[index % len(agents)]}
                        for index in range(STEPS)
                    ]
                }
            )
        else:
            if fail_at is not None and calls["n"] == fail_at:
                raise llm.LLMError("échec simulé du fournisseur")
            content = f"Contribution {calls['n']}"
        return {
            "content": content,
            "model": model or "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    return _chat


def _mission(client, title: str = "Mission evenements") -> str:
    project_id = client.get("/api/v1/projects").json()["items"][0]["id"]
    created = client.post(
        "/api/v1/missions",
        json={
            "project_id": project_id,
            "orchestrator_id": SYSTEM_ID,
            "title": title,
            "description": "Vérifier la remontée d'événements.",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _run_mission(client, monkeypatch, *, fail_at: int | None = None) -> str:
    agents = client.get(
        "/api/v1/agents", params={"orchestrator_id": SYSTEM_ID, "status": "active"}
    ).json()["items"]
    agent_ids = [agent["id"] for agent in agents][:STEPS]
    assert len(agent_ids) == STEPS

    client.patch(
        f"/api/v1/orchestrators/{SYSTEM_ID}",
        json={"config": {"orchestration": "multi-agent", "max_steps": STEPS}},
    )
    calls = {"n": 0}
    monkeypatch.setattr(llm, "chat", _fake_chat(agent_ids, calls, fail_at))

    mission_id = _mission(client)
    dispatched = client.post(
        f"/api/v1/missions/{mission_id}/dispatch", json={"orchestrator_id": SYSTEM_ID}
    )
    assert dispatched.status_code == 202, dispatched.text
    client.patch(f"/api/v1/orchestrators/{SYSTEM_ID}", json={"config": {}})
    return mission_id


def _asc(client, mission_id: str) -> list[dict]:
    """Événements dans l'ordre d'émission (l'API renvoie le plus récent d'abord)."""
    items = client.get(
        "/api/v1/events", params={"mission_id": mission_id, "limit": 200}
    ).json()["items"]
    return list(reversed(items))


# --- 1. Génération et corrélation ------------------------------------------

def test_evenements_generes_et_correles(client, provider, monkeypatch):
    mission_id = _run_mission(client, monkeypatch)
    items = _asc(client, mission_id)
    types = [item["type"] for item in items]

    assert types[0] == "mission.started"
    assert types[-1] == "mission.completed"
    assert types.count("step.started") == STEPS
    assert types.count("step.completed") == STEPS

    for item in items:
        assert item["event_id"].startswith("evt-")
        assert item["mission_id"] == mission_id
        assert item["orchestrator_id"] == SYSTEM_ID
        assert item["occurred_at"]

    step_events = [item for item in items if item["type"].startswith("step.")]
    assert step_events
    assert all(item["step_id"] for item in step_events)
    assert all(item["agent_id"] for item in step_events)
    assert all(
        item["proof"].get("run_id") for item in items if item["type"] == "step.completed"
    )


# --- 2. Ordre des événements ----------------------------------------------

def test_ordre_des_evenements(client, provider, monkeypatch):
    mission_id = _run_mission(client, monkeypatch)
    items = _asc(client, mission_id)
    step_ids = {item["step_id"] for item in items if item["step_id"]}
    assert len(step_ids) == STEPS
    for step_id in step_ids:
        positions = [index for index, item in enumerate(items) if item["step_id"] == step_id]
        started = next(index for index in positions if items[index]["type"] == "step.started")
        completed = next(index for index in positions if items[index]["type"] == "step.completed")
        assert started < completed, f"ordre invalide pour {step_id}"


# --- 3. Événement d'échec -------------------------------------------------

def test_evenement_d_echec(client, provider, monkeypatch):
    mission_id = _run_mission(client, monkeypatch, fail_at=3)  # 1 plan, 2 étape 1, 3 étape 2
    items = _asc(client, mission_id)
    failed = [item for item in items if item["type"] == "step.failed"]
    assert len(failed) == 1, [item["type"] for item in items]
    assert failed[0]["status"] == "failed"
    assert failed[0]["error"]

    mission_event = items[-1]
    assert mission_event["type"] == "mission.completed"
    assert mission_event["proof"]["failures"] == 1


# --- 4. Événements du cycle d'approbation ---------------------------------

def test_evenements_du_cycle_d_approbation(client):
    mission_id = _mission(client, "Mission approbation evenements")
    created = client.post(
        "/api/v1/approvals",
        json={
            "mission_id": mission_id,
            "tool_id": "tool-payment",
            "params": {"amount": 100, "currency": "eur"},
            "agent_id": "agent-x",
        },
    )
    assert created.status_code == 201, created.text
    approval_id = created.json()["approval_id"]
    client.post(f"/api/v1/approvals/{approval_id}/grant", json={})

    items = _asc(client, mission_id)
    types = [item["type"] for item in items]
    assert "approval.requested" in types
    assert "approval.granted" in types
    requested = next(item for item in items if item["type"] == "approval.requested")
    assert requested["proof"]["approval_id"] == approval_id
    assert requested["status"] == "paused"


# --- 5. Déduplication -----------------------------------------------------

def test_deduplication(client):
    mission_id = _mission(client, "Mission deduplication")
    step = client.post(
        f"/api/v1/missions/{mission_id}/steps", json={"title": "Etape dedup"}
    )
    assert step.status_code == 201, step.text
    step_id = step.json()["steps"][-1]["id"]

    with connect() as db:
        first = events.emit(
            db, event_type="step.started", mission_id=mission_id, step_id=step_id, agent_id="a1"
        )
        second = events.emit(
            db, event_type="step.started", mission_id=mission_id, step_id=step_id, agent_id="a1"
        )
        rows = [
            item for item in events.list_events(db, mission_id) if item["step_id"] == step_id
        ]
    assert first is not None
    assert second is None, "un même fait ne doit pas produire deux événements"
    assert len(rows) == 1


# --- 6. Panne du puits d'événements --------------------------------------

def test_panne_du_puits_d_evenements_ne_bloque_pas(client, provider, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("puits d'événements indisponible")

    monkeypatch.setattr(events, "_exists", _boom)
    mission_id = _run_mission(client, monkeypatch)

    data = client.get(f"/api/v1/missions/{mission_id}").json()
    assert data["status"] == "completed", "l'échec d'événement ne doit pas bloquer l'exécution"
    assert len(_asc(client, mission_id)) == 0
