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
    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0):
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

