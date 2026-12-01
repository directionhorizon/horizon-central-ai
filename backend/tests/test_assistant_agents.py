"""Ajouter un agent à un système existant, et modifier un système existant.

Vérifie les règles réelles : aucune invention d'identifiant, un seul coordinateur,
classes de risque A/B, aucune écriture en cas de refus, et journal de chaque geste.
"""
from __future__ import annotations

from horizon.db import connect


def _system(client, name: str, status: str = "inactive") -> dict:
    created = client.post(
        "/api/v1/orchestrators",
        json={
            "name": name,
            "kind": "horizon",
            "status": status,
            "config": {"orchestration": "multi-agent", "max_steps": 3},
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _agents(client, system_id: str) -> list[dict]:
    return client.get("/api/v1/agents", params={"orchestrator_id": system_id}).json()["items"]


def _a_skill(client) -> str:
    items = client.get("/api/v1/skills").json()["items"]
    assert items, "catalogue de compétences vide"
    return items[0]["id"]


def _un_outil_risque_eleve(client) -> str | None:
    for tool in client.get("/api/v1/tools").json()["items"]:
        if str(tool.get("risk") or "").lower() == "high":
            return tool["id"]
    return None


def _journal(client, action: str) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT action,result,detail FROM operation_log WHERE action=?"
            " ORDER BY created_at DESC",
            (action,),
        ).fetchall()
    return [dict(row) for row in rows]


def test_proposition_agent_sans_aucune_ecriture(client):
    system = _system(client, "SYSTEME PROPOSITION AGENT")
    response = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents/proposition",
        json={"intention": "un analyste de donnees pour les rapports et mesures"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ecriture"] == "aucune"
    assert payload["agent"]["role"] == "specialist"
    assert payload["agent"]["outils"] == []
    assert payload["systeme"]["id"] == system["id"]
    assert _agents(client, system["id"]) == []


def test_ajout_agent_classe_a_sur_systeme_inactif(client):
    system = _system(client, "SYSTEME CLASSE A")
    skill = _a_skill(client)
    response = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={
            "agent": {
                "name": "Analyste",
                "role": "specialist",
                "description_fr": "Analyse les mesures.",
                "competences": [skill],
                "outils": [],
            }
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["applied"] is True
    assert payload["classe"] == "A"
    created = _agents(client, system["id"])
    assert [agent["id"] for agent in created] == [payload["agent"]["id"]]
    attached = client.get(f"/api/v1/agents/{payload['agent']['id']}/skills").json()["items"]
    assert skill in {item["id"] for item in attached}
    assert _journal(client, "assistant.add_agent")[0]["result"] == "success"


def test_ajout_agent_classe_b_sur_systeme_actif_exige_confirmation(client):
    system = _system(client, "SYSTEME CLASSE B", status="active")
    body = {"agent": {"name": "Veilleur", "role": "specialist", "competences": []}}
    refused = client.post(f"/api/v1/assistant/systemes/{system['id']}/agents", json=body)
    assert refused.status_code == 200, refused.text
    payload = refused.json()
    assert payload["applied"] is False
    assert payload["requires_confirmation"] is True
    assert payload["classe"] == "B"
    assert "actif" in payload["motif"]
    assert _agents(client, system["id"]) == [], "aucune écriture sans confirmation"
    assert _journal(client, "assistant.add_agent")[0]["result"] == "refused"

    confirmed = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={**body, "confirm": True},
    )
    assert confirmed.json()["applied"] is True
    assert len(_agents(client, system["id"])) == 1


def test_refus_identifiant_inconnu_et_outil_risque_eleve(client):
    system = _system(client, "SYSTEME REFUS IDENTIFIANTS")
    inconnu = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={
            "agent": {
                "name": "Fantome",
                "role": "specialist",
                "competences": ["inexistant-xyz"],
            }
        },
    )
    assert inconnu.status_code == 400
    assert "inexistant-xyz" in inconnu.json()["detail"]

    outil = _un_outil_risque_eleve(client)
    if outil:
        risque = client.post(
            f"/api/v1/assistant/systemes/{system['id']}/agents",
            json={"agent": {"name": "Bras droit", "role": "specialist", "outils": [outil]}},
        )
        assert risque.status_code == 400
        assert "risque élevé" in risque.json()["detail"]
    assert _agents(client, system["id"]) == []


def test_refus_second_coordinateur_et_nom_deja_pris(client):
    system = _system(client, "SYSTEME UN SEUL COORDINATEUR")
    first = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={"agent": {"name": "Chef", "role": "orchestrator"}},
    )
    assert first.json()["applied"] is True

    second = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={"agent": {"name": "Chef bis", "role": "orchestrator"}},
    )
    assert second.status_code == 400
    assert "coordinateur" in second.json()["detail"]

    doublon = client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={"agent": {"name": "Chef", "role": "specialist"}},
    )
    assert doublon.status_code == 400
    assert "existe déjà" in doublon.json()["detail"]


def test_modification_classe_a_sur_systeme_inactif(client):
    system = _system(client, "SYSTEME MODIF A")
    response = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"description": "Description corrigée par l'assistant."}},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["applied"] is True
    assert payload["classe"] == "A"
    assert payload["champs"] == ["description"]
    assert "description" in _journal(client, "assistant.update_system")[0]["detail"]


def test_activation_refusee_sans_coordinateur_actif(client):
    system = _system(client, "SYSTEME SANS COORDINATEUR")
    response = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"status": "active"}, "confirm": True},
    )
    assert response.status_code == 400
    assert "coordinateur" in response.json()["detail"]


def test_activation_avec_coordinateur_puis_plafonds_sous_confirmation(client):
    system = _system(client, "SYSTEME ACTIVATION")
    client.post(
        f"/api/v1/assistant/systemes/{system['id']}/agents",
        json={"agent": {"name": "Chef", "role": "orchestrator"}},
    )
    sans_accord = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"status": "active"}},
    )
    assert sans_accord.json()["applied"] is False
    assert sans_accord.json()["classe"] == "B"

    active = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"status": "active"}, "confirm": True},
    )
    assert active.json()["applied"] is True
    assert active.json()["systeme"]["status"] == "active"

    plafonds = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"config": {"max_steps": 5}}},
    )
    assert plafonds.json()["applied"] is False
    assert "plafonds" in plafonds.json()["motif"]

    applique = client.patch(
        f"/api/v1/assistant/systemes/{system['id']}",
        json={"modification": {"config": {"max_steps": 5}}, "confirm": True},
    )
    assert applique.json()["applied"] is True
    assert applique.json()["apres"]["config"]["max_steps"] == 5


def test_renommage_refuse_si_nom_pris_par_un_autre_systeme(client):
    premier = _system(client, "SYSTEME NOM A")
    second = _system(client, "SYSTEME NOM B")
    response = client.patch(
        f"/api/v1/assistant/systemes/{second['id']}",
        json={"modification": {"name": premier["name"]}},
    )
    assert response.status_code == 400
    assert "s'appelle déjà" in response.json()["detail"]

