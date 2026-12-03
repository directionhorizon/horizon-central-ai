"""Test permanent du moteur d'orchestration multi-agents (rejeu de référence).

Hors ligne : le fournisseur LLM est simulé (aucun appel réseau, aucune dépense) et
aucune main n'est exécutée par la mission. Le rejeu reproduit la mission de
référence validée en production : plan → routage vers les agents → exécution par
agent → consolidation, avec le suivi persisté.
"""
from __future__ import annotations

import json

import pytest

from horizon import llm
from horizon.schema import FAS_SEED

SYSTEM_ID = FAS_SEED["id"]
STEPS = 4
TOKENS_PER_CALL = 15


@pytest.fixture()
def provider(client):
    """Fournisseur LLM enregistré ; jamais appelé réellement (le chat est simulé)."""
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur de test (moteur)",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _fake_chat(plan_agents: list[str], calls: dict):
    """Double déterministe : un plan pour le planificateur, un texte pour chaque étape."""

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        calls["n"] += 1
        system_prompt = messages[0]["content"]
        if "planificateur" in system_prompt:
            steps = [
                {"title": f"Etape {index + 1}", "agent_id": plan_agents[index % len(plan_agents)]}
                for index in range(STEPS)
            ]
            content = json.dumps({"steps": steps})
        else:
            content = f"Contribution hors ligne n°{calls['n']}"
        return {
            "content": content,
            "model": model or "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": TOKENS_PER_CALL,
            },
        }

    return _chat


def test_mission_multi_agents_de_bout_en_bout(client, provider, monkeypatch):
    agents = client.get(
        "/api/v1/agents", params={"orchestrator_id": SYSTEM_ID, "status": "active"}
    ).json()["items"]
    assert len(agents) >= STEPS, agents
    agent_ids = [agent["id"] for agent in agents][:STEPS]
    agent_names = {agent["name"] for agent in agents[:STEPS]}

    patched = client.patch(
        f"/api/v1/orchestrators/{SYSTEM_ID}",
        json={"config": {"orchestration": "multi-agent", "max_steps": STEPS}},
    )
    assert patched.status_code == 200, patched.text

    calls = {"n": 0}
    monkeypatch.setattr(llm, "chat", _fake_chat(agent_ids, calls))

    project_id = client.get("/api/v1/projects").json()["items"][0]["id"]
    created = client.post(
        "/api/v1/missions",
        json={
            "project_id": project_id,
            "orchestrator_id": SYSTEM_ID,
            "title": "Reference rejouee hors ligne",
            "description": "Campagne de lancement : positionnement, cible, canaux, calendrier.",
        },
    )
    assert created.status_code == 201, created.text
    mission_id = created.json()["id"]

    dispatched = client.post(
        f"/api/v1/missions/{mission_id}/dispatch", json={"orchestrator_id": SYSTEM_ID}
    )
    assert dispatched.status_code == 202, dispatched.text

    # --- Mission : statut, étapes, routage ---
    data = client.get(f"/api/v1/missions/{mission_id}").json()
    assert data["status"] == "completed"
    assert len(data["steps"]) == STEPS
    assert {step["status"] for step in data["steps"]} == {"completed"}
    assigned = [step["assigned_agent_id"] for step in data["steps"]]
    assert assigned == agent_ids, assigned
    assert len(set(assigned)) == STEPS, "les étapes doivent être réparties entre agents distincts"

    # --- Exécutions : une par étape, rattachée à un agent ---
    runs = client.get(f"/api/v1/missions/{mission_id}/runs").json()["items"]
    step_runs = [run for run in runs if run["step_id"]]
    dispatch_runs = [run for run in runs if not run["step_id"]]
    assert len(step_runs) == STEPS, runs
    assert all(run["agent_id"] for run in step_runs), "exécution sans agent"
    assert {run["status"] for run in step_runs} == {"completed"}

    # --- Exécution consolidée : moteur, mode, échecs, agents ---
    assert len(dispatch_runs) == 1, runs
    final = dispatch_runs[0]
    assert final["runtime"]["engine"] == "horizon-orchestrator"
    assert final["runtime"]["mode"] == "multi-agent"
    assert final["runtime"]["failures"] == 0
    assert final["runtime"]["steps"] == STEPS
    assert set(final["runtime"]["agents"]) == agent_names

    # --- Sortie finale consolidée ---
    assert final["output"].startswith("Contribution hors ligne")

    # --- Comptage de consommation : tous les appels LLM sont désormais comptés ---
    # planification + une exécution par étape + consolidation.
    assert final["usage"]["steps"] == STEPS
    assert final["usage"]["total_tokens"] == (STEPS + 2) * TOKENS_PER_CALL
    assert calls["n"] == STEPS + 2, "1 planification + une exécution par étape + 1 consolidation"
    assert final["runtime"]["stop_reason"] == ""

    # Remise en état : le système reste mono-agent pour les autres tests.
    client.patch(f"/api/v1/orchestrators/{SYSTEM_ID}", json={"config": {}})
