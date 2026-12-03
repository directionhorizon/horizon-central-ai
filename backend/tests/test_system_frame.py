"""Le cadre d'un système (spécification, soul) est réellement vu à l'exécution.

Chaîne vérifiée de bout en bout : mémoire documentaire -> `native_engine.system_frame`
-> prompt du planificateur, des agents d'étape et de la consolidation. Sans ce
branchement, `spec.md` et `soul.md` ne seraient que des documents décoratifs.

Aucun appel réseau : le fournisseur est simulé, comme dans les autres tests.
"""
from __future__ import annotations

import json

import pytest

from horizon import llm, native_engine
from horizon.db import connect

SPEC_MARKER = "LIVRABLE-SPEC-9821"
SOUL_MARKER = "INTERDIT-REECRIRE-7719"
STEPS = 2


@pytest.fixture()
def provider(client):
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur cadre",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _nouveau_systeme(
    client, suffixe: str, documents: tuple[tuple[str, str], ...] = ()
) -> tuple[dict, list[dict]]:
    """Un système multi-agents isolé (2 étapes) et les documents de son cadre."""
    system = client.post(
        "/api/v1/orchestrators",
        json={
            "name": f"CADRE {suffixe}",
            "kind": "horizon",
            "config": {"orchestration": "multi-agent", "max_steps": STEPS},
        },
    ).json()
    agents = [
        client.post(
            "/api/v1/agents",
            json={
                "orchestrator_id": system["id"],
                "name": f"Coordinateur {suffixe}",
                "role": "orchestrator",
                "spec": "Tu coordonnes la mission.",
            },
        ).json(),
        client.post(
            "/api/v1/agents",
            json={
                "orchestrator_id": system["id"],
                "name": f"Specialiste {suffixe}",
                "role": "specialist",
                "spec": "Tu produis le livrable.",
            },
        ).json(),
    ]
    for tags, content in documents:
        created = client.post(
            "/api/v1/documents",
            json={
                "title": f"{tags} {suffixe}",
                "content": content,
                "tags": f"{tags},system:{system['id']}",
                "source": "test",
            },
        )
        assert created.status_code == 201, created.text
    return system, agents


def _fake_chat(agent_ids: list[str], captured: list[list[str]]):
    """Simule le fournisseur et garde chaque prompt réellement envoyé."""

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        captured.append([message["content"] for message in messages])
        system_prompt = messages[0]["content"]
        if "planificateur" in system_prompt:
            content = json.dumps(
                {
                    "steps": [
                        {
                            "title": f"Etape {index + 1}",
                            "agent_id": agent_ids[index % len(agent_ids)],
                        }
                        for index in range(STEPS)
                    ]
                }
            )
        else:
            content = f"Contribution {len(captured)}"
        return {
            "content": content,
            "model": model or "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"total_tokens": 3},
        }

    return _chat


def test_cadre_vu_par_le_planificateur_les_agents_et_la_consolidation(
    client, provider, monkeypatch
):
    system, agents = _nouveau_systeme(
        client,
        "COMPLET B",
        (
            ("spec", f"Perimetre du systeme et livrables attendus. {SPEC_MARKER}"),
            ("soul", f"Le systeme ne reecrit jamais un contenu existant. {SOUL_MARKER}"),
        ),
    )
    agent_ids = [agent["id"] for agent in agents]
    captured: list[list[str]] = []
    monkeypatch.setattr(llm, "chat", _fake_chat(agent_ids, captured))

    project = client.post("/api/v1/projects", json={"name": "Projet cadre"}).json()
    mission = client.post(
        "/api/v1/missions",
        json={
            "project_id": project["id"],
            "orchestrator_id": system["id"],
            "title": "Mission encadree",
            "description": "Verifier que le cadre du systeme est vu a l'execution.",
        },
    ).json()
    dispatched = client.post(
        f"/api/v1/missions/{mission['id']}/dispatch", json={"orchestrator_id": system["id"]}
    )
    assert dispatched.status_code == 202, dispatched.text
    assert client.get(f"/api/v1/missions/{mission['id']}").json()["status"] == "completed"

    planificateur = [call for call in captured if "planificateur" in call[0]]
    consolidation = [call for call in captured if "coordinateur du système" in call[0]]
    etapes = [
        call
        for call in captured
        if "planificateur" not in call[0] and "coordinateur du système" not in call[0]
    ]

    # Le planificateur : il ne peut pas planifier ce que le soul interdit.
    assert len(planificateur) == 1, captured
    assert SPEC_MARKER in planificateur[0][0]
    assert SOUL_MARKER in planificateur[0][0]

    # Chaque agent d'étape reçoit le cadre, et le soul est présenté comme tel.
    assert len(etapes) == STEPS, captured
    for call in etapes:
        assert SOUL_MARKER in call[0]
        assert "RÈGLES NON NÉGOCIABLES" in call[0]
        assert "SPÉCIFICATION DU SYSTÈME" in call[0]

    # La synthèse finale respecte elle aussi le cadre.
    assert len(consolidation) == 1, captured
    assert SOUL_MARKER in consolidation[0][0]


def test_le_cadre_prime_sur_les_competences_dans_le_prompt_agent(client):
    system, agents = _nouveau_systeme(client, "ORDRE F", (("soul", f"Regle. {SOUL_MARKER}"),))
    with connect() as db:
        frame = native_engine.system_frame(db, system["id"])
    prompt = native_engine._build_system_prompt(
        agents[0],
        [{"name": "Competence de test", "category": "analyse", "description": ""}],
        "",
        frame,
    )
    base = agents[0]["spec"]
    assert (
        prompt.index(base)
        < prompt.index("RÈGLES NON NÉGOCIABLES")
        < prompt.index("Compétences disponibles")
    )


def test_sans_spec_aucune_specification_n_est_inventee(client):
    system, _ = _nouveau_systeme(
        client, "SOUL SEUL C", (("soul", f"Regle unique. {SOUL_MARKER}"),)
    )
    with connect() as db:
        frame = native_engine.system_frame(db, system["id"])
    assert SOUL_MARKER in frame
    assert "NON NÉGOCIABLES" in frame
    assert "SPÉCIFICATION" not in frame


def test_le_cadre_est_borne_pour_maitriser_le_cout(client):
    system, _ = _nouveau_systeme(
        client,
        "BORNE D",
        (("spec", "S" * 9000 + "FIN-DE-SPEC"), ("soul", "O" * 9000 + "FIN-DE-SOUL")),
    )
    with connect() as db:
        frame = native_engine.system_frame(db, system["id"])
    assert "FIN-DE-SPEC" not in frame and "FIN-DE-SOUL" not in frame
    assert len(frame) <= native_engine.SPEC_LIMIT + native_engine.SOUL_LIMIT + 200


def test_systeme_sans_document_et_identifiant_inconnu_aucun_cadre(client):
    system, agents = _nouveau_systeme(client, "VIDE E")
    with connect() as db:
        frame = native_engine.system_frame(db, system["id"])
        inconnu = native_engine.system_frame(db, "system-inexistant-0000")
    assert frame == ""
    assert inconnu == ""
    prompt = native_engine._build_system_prompt(agents[0], [], "", frame)
    assert "SPÉCIFICATION DU SYSTÈME" not in prompt
    assert "NON NÉGOCIABLES" not in prompt
