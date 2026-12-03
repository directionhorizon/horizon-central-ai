"""Tests de l'assistant d'enregistrement (incrément 1 : proposition seule).

Hors ligne : le modèle est simulé ; aucune écriture n'est attendue en base.
"""
from __future__ import annotations

import json

import pytest

from horizon import llm
from horizon.db import connect

DOMAIN = "Service client : reclamations produit, remboursements et suivi de commande."


@pytest.fixture()
def provider(client):
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur assistant",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(autouse=True)
def _database_prete(client, provider):
    return client


def _proposal() -> dict:
    return {
        "systeme": {
            "name": "support client",
            "description_fr": "Système d'orchestration du service client : réclamations, "
            "remboursements et suivi de commande.",
            "max_steps": 4,
            "max_tool_calls": 2,
        },
        "agents": [
            {
                "name": "Support Orchestrator",
                "role": "orchestrator",
                "description_fr": "Coordonne la demande client jusqu'à la résolution finale.",
                "description_en": "Coordinates the customer request to final resolution.",
                "spec_fr": "Tu coordonnes le support. Tu ne promets aucun remboursement.",
                "spec_en": "You coordinate support. Never promise a refund.",
                "competences": [],
                "outils": [],
            },
            {
                "name": "Reclamations",
                "role": "specialist",
                "description_fr": "Analyse une réclamation et propose une résolution sans engagement.",
                "description_en": "Analyses a complaint and proposes a resolution without commitment.",
                "spec_fr": "Tu qualifies la réclamation. Interdit : promettre un remboursement.",
                "spec_en": "You qualify complaints. Forbidden: promising a refund.",
                "competences": ["skill-inexistant-xyz"],
                "outils": ["tool-file-read", "tool-inexistant-abc"],
            },
        ],
        "lacunes": [],
    }


def _fake(seen: list[dict], proposal: dict | None = None):
    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append({"messages": list(messages)})
        return {
            "content": json.dumps(proposal or _proposal(), ensure_ascii=False),
            "model": "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 100, "completion_tokens": 200, "total_tokens": 300},
        }

    return _chat


def _ask(client, **payload):
    body = {"domain": payload.pop("domain", DOMAIN), **payload}
    response = client.post("/api/v1/assistant/systemes/proposition", json=body)
    assert response.status_code == 200, response.text
    return response.json()


# --- 1. Forme conforme aux systèmes existants ----------------------------

def test_proposition_conforme_a_la_forme_marketing_360(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client)

    system = result["systeme"]
    assert system["name"] == "SUPPORT CLIENT"  # capitales, comme MARKETING 360
    assert system["kind"] == "horizon"
    assert system["version"] == "1.0.0"
    assert system["status"] == "inactive"  # décision : inactive jusqu'à activation
    assert system["config"]["orchestration"] == "multi-agent"
    assert system["config"]["max_tool_calls"] == 2
    assert system["description_fr"]

    agents = result["agents"]
    assert sum(1 for agent in agents if agent["role"] == "orchestrator") == 1
    assert sum(1 for agent in agents if agent["role"] == "specialist") >= 1
    for agent in agents:
        assert agent["name"] and agent["description_fr"] and agent["description_en"]
        assert agent["spec"]
    assert result["ecriture"].startswith("aucune")


# --- 2. Aucun identifiant inventé ---------------------------------------

def test_aucun_identifiant_invente(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client)

    specialist = next(a for a in result["agents"] if a["name"] == "Reclamations")
    assert specialist["competences"] == [], "compétence inexistante conservée"
    assert "tool-file-read" in specialist["outils"], "outil réel refusé à tort"
    assert "tool-inexistant-abc" not in specialist["outils"]

    joined = " ".join(result["lacunes"])
    assert "skill-inexistant-xyz" in joined
    assert "tool-inexistant-abc" in joined


# --- 3. Bilingue ---------------------------------------------------------

def test_fiches_bilingues(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client)

    for agent in result["agents"]:
        assert agent["description_fr"] != agent["description_en"]
        assert "\n\n---\n\n" in agent["spec"], "mandat non bilingue"


# --- 4. spec.md / soul.md pris en compte --------------------------------

def test_spec_et_soul_pris_en_compte(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client, spec_md="SPEC-MARKER-42", soul_md="SOUL-MARKER-77")

    prompt = seen[0]["messages"][-1]["content"]
    assert "SPEC-MARKER-42" in prompt
    assert "SOUL-MARKER-77" in prompt
    assert result["fournis"] == {"spec_md": True, "soul_md": True}
    assert "SPÉCIFICATION" in result["documents_proposes"]["spec_md"]
    assert "Interdits non négociables" in result["documents_proposes"]["soul_md"]


# --- 5. Doublon signalé -------------------------------------------------

def test_doublon_signale(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client, domain="strategie marketing et veille marche pour une marque locale")

    ids = [item["system_id"] for item in result["doublons_possible"]]
    assert "system-marketing-360" in ids, result["doublons_possible"]


# --- 6. Aucune écriture en base ----------------------------------------

def test_aucune_ecriture(client, monkeypatch):
    monkeypatch.setattr(llm, "chat", _fake([]))
    with connect() as db:
        before = (
            db.execute("SELECT COUNT(*) AS n FROM orchestrators").fetchone()["n"],
            db.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"],
        )
    _ask(client)
    with connect() as db:
        after = (
            db.execute("SELECT COUNT(*) AS n FROM orchestrators").fetchone()["n"],
            db.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"],
        )
    assert before == after, "la proposition a écrit en base"


# --- 7. Coût borné ------------------------------------------------------

def test_un_seul_appel_au_modele(client, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _fake(seen))
    result = _ask(client)
    assert len(seen) == 1, "la proposition doit tenir en un seul appel"
    assert result["usage"]["total_tokens"] == 300


# --- Incrément 2 : création après validation -----------------------------

def _creation_payload(name: str = "SUPPORT CLIENT", agents: list | None = None, docs: dict | None = None):
    return {
        "systeme": {
            "name": name,
            "description_fr": "Service client : reclamations, remboursements et suivi.",
            "status": "inactive",
            "config": {"max_steps": 3, "max_tool_calls": 1},
        },
        "agents": agents
        if agents is not None
        else [
            {
                "name": "Support Orchestrator",
                "role": "orchestrator",
                "description_fr": "Coordonne la demande client.",
                "spec": "Tu coordonnes. Tu ne promets rien.",
            },
            {
                "name": "Reclamations",
                "role": "specialist",
                "description_fr": "Analyse une reclamation produit.",
                "spec": "Tu qualifies la reclamation.",
                "competences": [],
                "outils": ["tool-file-read"],
            },
        ],
        "documents_proposes": docs
        if docs is not None
        else {"spec_md": "# SUPPORT CLIENT — SPEC\nmission", "soul_md": "# SOUL\nvaleurs"},
    }


def _create(client, **overrides):
    return client.post("/api/v1/assistant/systemes/creation", json=_creation_payload(**overrides))


def _counts() -> tuple[int, int, int]:
    with connect() as db:
        return (
            db.execute("SELECT COUNT(*) AS n FROM orchestrators").fetchone()["n"],
            db.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"],
            db.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"],
        )


def test_creation_complete(client):
    response = _create(client, name="SUPPORT CLIENT ALPHA")
    assert response.status_code == 201, response.text
    body = response.json()

    system = body["systeme"]
    assert system["name"] == "SUPPORT CLIENT ALPHA"
    assert system["kind"] == "horizon"
    assert system["status"] == "inactive"
    assert system["config"]["max_steps"] == 3
    assert system["config"]["max_tool_calls"] == 1

    assert len(body["agents"]) == 2
    assert sum(1 for agent in body["agents"] if agent["role"] == "orchestrator") == 1
    specialist = next(agent for agent in body["agents"] if agent["role"] == "specialist")
    assert specialist["outils"] == ["tool-file-read"]

    assert len(body["documents"]) == 2
    tags = " ".join(document["tags"] for document in body["documents"])
    assert f"system:{system['id']}" in tags
    assert any("SPÉCIFICATION" in document["title"] for document in body["documents"])
    assert any("SOUL" in document["title"] for document in body["documents"])

    # Vérification par l'API : agents et attributions réellement présents
    agents = client.get(
        "/api/v1/agents", params={"orchestrator_id": system["id"]}
    ).json()["items"]
    assert len(agents) == 2
    granted = client.get(f"/api/v1/agents/{specialist['id']}/tools").json()["items"]
    assert [tool["id"] for tool in granted] == ["tool-file-read"]
    documents = client.get("/api/v1/documents").json()["items"]
    assert any(document["source"] == "assistant" for document in documents)


def test_creation_refusee_nom_deja_pris(client):
    before = _counts()
    response = _create(client, name="MARKETING 360")
    assert response.status_code == 400
    assert "existe déjà" in response.json()["detail"]
    assert _counts() == before


def test_creation_refusee_identifiant_inconnu(client):
    before = _counts()
    agents = [
        {"name": "Support Orchestrator", "role": "orchestrator", "spec": "x"},
        {"name": "Fantome", "role": "specialist", "competences": ["skill-fantome"]},
    ]
    response = _create(client, name="SYSTEME FANTOME", agents=agents)
    assert response.status_code == 400
    assert "skill-fantome" in response.json()["detail"]
    assert _counts() == before


def test_creation_refusee_sans_coordinateur(client):
    before = _counts()
    agents = [{"name": "Reclamations", "role": "specialist", "spec": "x"}]
    response = _create(client, name="SYSTEME SANS COORD", agents=agents)
    assert response.status_code == 400
    assert "coordinateur" in response.json()["detail"]
    assert _counts() == before


def test_creation_refusee_outil_risque_eleve_pour_specialiste(client):
    before = _counts()
    agents = [
        {"name": "Support Orchestrator", "role": "orchestrator", "spec": "x"},
        {
            "name": "Remboursements",
            "role": "specialist",
            "spec": "x",
            "outils": ["tool-payment"],
        },
    ]
    response = _create(client, name="SYSTEME RISQUE", agents=agents)
    assert response.status_code == 400
    assert "risque élevé" in response.json()["detail"]
    assert _counts() == before


def test_creation_journalisee(client):
    created = _create(client, name="SYSTEME JOURNAL").json()
    with connect() as db:
        rows = db.execute(
            "SELECT actor,action,target_id FROM operation_log WHERE action='assistant.create'"
        ).fetchall()
    assert rows, "création non journalisée"
    assert rows[-1]["target_id"] == created["systeme"]["id"]
    assert rows[-1]["actor"] == "local-admin"


def test_systeme_cree_utilisable(client, monkeypatch):
    """Le système produit par l'assistant travaille réellement, avec ses propres agents."""
    created = _create(client, name="SYSTEME UTILISABLE").json()
    system_id = created["systeme"]["id"]
    agent_ids = [agent["id"] for agent in created["agents"]]

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        prompt = messages[0]["content"]
        if "planificateur" in prompt:
            content = json.dumps(
                {
                    "steps": [
                        {"title": f"Etape {index + 1}", "agent_id": agent_ids[index]}
                        for index in range(len(agent_ids))
                    ]
                }
            )
        else:
            content = "Contribution du systeme cree."
        return {
            "content": content,
            "model": "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
        }

    monkeypatch.setattr(llm, "chat", _chat)

    project_id = client.get("/api/v1/projects").json()["items"][0]["id"]
    mission = client.post(
        "/api/v1/missions",
        json={
            "project_id": project_id,
            "orchestrator_id": system_id,
            "title": "Mission du systeme cree",
            "description": "Verifier que le systeme produit fonctionne.",
        },
    ).json()
    dispatched = client.post(
        f"/api/v1/missions/{mission['id']}/dispatch", json={"orchestrator_id": system_id}
    )
    assert dispatched.status_code == 202, dispatched.text

    data = client.get(f"/api/v1/missions/{mission['id']}").json()
    assert data["status"] == "completed"
    assert len(data["steps"]) == len(agent_ids)
    assert {step["assigned_agent_id"] for step in data["steps"]} == set(agent_ids)


