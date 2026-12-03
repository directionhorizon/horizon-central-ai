"""Tests des plafonds d'exécution d'une mission (arrêt propre « plafond atteint »).

Hors ligne : fournisseur LLM simulé, aucune main exécutée, aucun réseau.
"""
from __future__ import annotations

import json

import pytest

from horizon import llm
from horizon.schema import FAS_SEED

SYSTEM_ID = FAS_SEED["id"]
STEPS = 3
TOKENS = 15


@pytest.fixture()
def provider(client):
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur plafonds",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _fake_chat(agents: list[str]):
    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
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
            content = "Contribution"
        return {
            "content": content,
            "model": model or "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": TOKENS},
        }

    return _chat


def _run(client, monkeypatch, config: dict) -> str:
    agents = client.get(
        "/api/v1/agents", params={"orchestrator_id": SYSTEM_ID, "status": "active"}
    ).json()["items"]
    agent_ids = [agent["id"] for agent in agents][:STEPS]
    assert len(agent_ids) == STEPS

    client.patch(f"/api/v1/orchestrators/{SYSTEM_ID}", json={"config": config})
    monkeypatch.setattr(llm, "chat", _fake_chat(agent_ids))

    project_id = client.get("/api/v1/projects").json()["items"][0]["id"]
    mission = client.post(
        "/api/v1/missions",
        json={
            "project_id": project_id,
            "orchestrator_id": SYSTEM_ID,
            "title": "Mission plafonds",
            "description": "Vérifier l'arrêt propre.",
        },
    ).json()
    dispatched = client.post(
        f"/api/v1/missions/{mission['id']}/dispatch", json={"orchestrator_id": SYSTEM_ID}
    )
    assert dispatched.status_code == 202, dispatched.text
    client.patch(f"/api/v1/orchestrators/{SYSTEM_ID}", json={"config": {}})
    return mission["id"]


def test_plafond_de_tokens_arrete_proprement(client, provider, monkeypatch):
    mission_id = _run(
        client,
        monkeypatch,
        {"orchestration": "multi-agent", "max_steps": STEPS, "max_tokens": 20},
    )

    data = client.get(f"/api/v1/missions/{mission_id}").json()
    # La mission est arrêtée proprement et mise en pause (statut autorisé en base) ;
    # le motif exact « plafond atteint » est porté par l'exécution et les événements.
    assert data["status"] == "paused"
    statuses = [step["status"] for step in data["steps"]]
    assert statuses.count("completed") == 1
    assert statuses.count("skipped") == STEPS - 1

    runs = client.get(f"/api/v1/missions/{mission_id}/runs").json()["items"]
    final = next(run for run in runs if not run["step_id"])
    assert final["status"] == "limit_reached"
    assert final["runtime"]["stop_reason"]

    items = client.get(
        "/api/v1/events", params={"mission_id": mission_id, "limit": 100}
    ).json()["items"]
    cancelled = [item for item in items if item["type"] == "step.cancelled"]
    assert len(cancelled) == STEPS - 1
    assert cancelled[0]["proof"]["reason"]
    mission_event = next(item for item in items if item["type"] == "mission.completed")
    assert mission_event["status"] == "limit_reached"


def test_sans_plafond_la_mission_termine(client, provider, monkeypatch):
    mission_id = _run(
        client, monkeypatch, {"orchestration": "multi-agent", "max_steps": STEPS}
    )

    data = client.get(f"/api/v1/missions/{mission_id}").json()
    assert data["status"] == "completed"
    assert {step["status"] for step in data["steps"]} == {"completed"}

    runs = client.get(f"/api/v1/missions/{mission_id}/runs").json()["items"]
    final = next(run for run in runs if not run["step_id"])
    assert final["runtime"]["stop_reason"] == ""
    # la planification est désormais comptée : (étapes + planification + consolidation)
    assert final["usage"]["total_tokens"] == (STEPS + 2) * TOKENS
