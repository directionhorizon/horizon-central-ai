"""Tests de la boucle d'appel d'outils par les agents (v1).

Hors ligne : le fournisseur LLM est un double scripté ; les mains utilisées sont
locales (lecture de fichier dans l'espace de travail temporaire). Aucun réseau.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from horizon import llm, native_engine
from horizon.db import connect, now
from horizon.repositories import missions as missions_repo

SYSTEM_ID = "system-first-agentic"
TOKENS = 15


@pytest.fixture()
def provider(client):
    """Fournisseur LLM enregistré ; jamais appelé réellement (chat simulé)."""
    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur boucle",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(autouse=True)
def _database_prete(client, provider):
    """Démarre l'application (migrations) et garantit un fournisseur LLM."""
    return client


def _agent() -> str:
    agent_id = f"agent-loop-{uuid.uuid4().hex[:10]}"
    stamp = now()
    with connect() as db:
        db.execute(
            "INSERT INTO agents(id,orchestrator_id,name,role,description,spec,status,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (agent_id, SYSTEM_ID, f"Loop {agent_id[-6:]}", "specialist", "test", "", "active", stamp, stamp),
        )
        db.commit()
    return agent_id


def _grant(agent_id: str, tool_id: str) -> None:
    with connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO agent_tools(agent_id,tool_id,created_at) VALUES(?,?,?)",
            (agent_id, tool_id, now()),
        )
        db.commit()


def _workspace_file(name: str = "loop_test.txt", content: str = "CONTENU-REEL-42") -> str:
    workspace = Path(os.environ["HORIZON_WORKSPACE_DIR"])
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / name).write_text(content, encoding="utf-8")
    return name


def _mission() -> str:
    with connect() as db:
        project_id = db.execute("SELECT id FROM projects ORDER BY created_at LIMIT 1").fetchone()["id"]
        mission = missions_repo.create_mission(
            db,
            {
                "project_id": project_id,
                "orchestrator_id": SYSTEM_ID,
                "title": "Mission boucle d'outils",
                "description": "Utiliser une main réelle.",
            },
        )
    return mission["id"]


def _system(max_calls: int) -> dict:
    return {"id": SYSTEM_ID, "name": "FIRST AGENTIC SYSTEM", "config": {"max_tool_calls": max_calls}}


def _scripted(script: list[str], seen: list[dict]):
    """Double : renvoie les réponses dans l'ordre et mémorise les messages reçus."""

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append({"messages": list(messages)})
        content = script.pop(0) if script else "Terminé."
        return {
            "content": content,
            "model": "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": TOKENS},
        }

    return _chat


def _run(agent_id: str, max_calls: int) -> dict:
    mission_id = _mission()
    with connect() as db:
        mission = missions_repo.get_mission(db, mission_id)
        return asyncio.run(
            native_engine.run_mission(
                db, _system(max_calls), mission, {"title": "Etape unique"}, agent_id
            )
        )


def _denials(tool_id: str) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT action,result,target_id FROM operation_log"
            " WHERE target_type='tool' AND target_id=? AND action='tool.denied'",
            (tool_id,),
        ).fetchall()
    return [dict(row) for row in rows]


# --- 1. L'agent utilise réellement une main -------------------------------

def test_outil_reellement_utilise_par_lagent(monkeypatch):
    agent = _agent()
    _grant(agent, "tool-file-read")
    name = _workspace_file()

    seen: list[dict] = []
    monkeypatch.setattr(
        llm,
        "chat",
        _scripted(
            [
                json.dumps({"tool_call": {"tool_id": "tool-file-read", "params": {"path": name}}}),
                "Réponse finale après lecture.",
            ],
            seen,
        ),
    )

    result = _run(agent, max_calls=2)

    assert result["output"] == "Réponse finale après lecture."
    assert result["runtime"]["tools_available"] >= 1
    assert result["runtime"]["tools"] == [
        {"tool_id": "tool-file-read", "ok": True, "refused": False, "code": ""}
    ]
    # La sortie réelle de l'outil a bien été réinjectée dans la conversation.
    last_user = seen[-1]["messages"][-1]["content"]
    assert "CONTENU-REEL-42" in last_user
    assert len(seen) == 2
    # Traçabilité : l'exécution de l'agent est journalisée (pas seulement les refus).
    with connect() as db:
        entries = db.execute(
            "SELECT action,actor FROM operation_log WHERE target_type='tool'"
            " AND target_id='tool-file-read' AND action='tool.run' AND actor=?",
            (f"agent:{agent}",),
        ).fetchall()
    assert entries, "exécution d'outil par un agent non journalisée"


# --- 2. Main non attribuée : refus annoncé, aucune lecture ----------------

def test_outil_non_attribue_refuse_et_annonce(monkeypatch):
    agent = _agent()  # aucune attribution
    name = _workspace_file("refus.txt", "SECRET-A-NE-PAS-LIRE")

    seen: list[dict] = []
    monkeypatch.setattr(
        llm,
        "chat",
        _scripted(
            [
                json.dumps({"tool_call": {"tool_id": "tool-file-read", "params": {"path": name}}}),
                "Je n'ai pas pu lire le fichier.",
            ],
            seen,
        ),
    )

    result = _run(agent, max_calls=2)

    assert result["runtime"]["tools"][0]["refused"] is True
    assert result["runtime"]["tools"][0]["code"] == "main_non_attribuee"
    assert "SECRET-A-NE-PAS-LIRE" not in seen[-1]["messages"][-1]["content"]
    assert "REFUSÉ" in seen[-1]["messages"][-1]["content"]
    assert _denials("tool-file-read")


# --- 3. Plafond d'appels respecté ----------------------------------------

def test_plafond_d_appels_respecte(monkeypatch):
    agent = _agent()
    _grant(agent, "tool-file-read")
    name = _workspace_file("cap.txt", "X")

    call = json.dumps({"tool_call": {"tool_id": "tool-file-read", "params": {"path": name}}})
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _scripted([call, call, call], seen))

    result = _run(agent, max_calls=1)

    assert len(result["runtime"]["tools"]) == 1, "un seul appel autorisé"
    assert len(seen) == 2, "1 appel d'outil puis 1 réponse finale forcée"


# --- 4. Boucle désactivée par défaut -------------------------------------

def test_boucle_desactivee_par_defaut(monkeypatch):
    agent = _agent()
    _grant(agent, "tool-file-read")
    name = _workspace_file("off.txt", "Y")

    call = json.dumps({"tool_call": {"tool_id": "tool-file-read", "params": {"path": name}}})
    seen: list[dict] = []
    monkeypatch.setattr(llm, "chat", _scripted([call], seen))

    result = _run(agent, max_calls=0)

    assert len(seen) == 1, "aucun tour supplémentaire quand la boucle est désactivée"
    assert result["runtime"]["tools"] == []
    assert result["runtime"]["tools_max"] == 0


# --- 5. Échec d'outil : annoncé, sans plantage ---------------------------

def test_echec_d_outil_annonce_sans_crash(monkeypatch):
    agent = _agent()
    _grant(agent, "tool-file-read")

    seen: list[dict] = []
    monkeypatch.setattr(
        llm,
        "chat",
        _scripted(
            [
                json.dumps(
                    {"tool_call": {"tool_id": "tool-file-read", "params": {"path": "inexistant.txt"}}}
                ),
                "Fichier absent, je le signale.",
            ],
            seen,
        ),
    )

    result = _run(agent, max_calls=2)

    assert result["runtime"]["tools"][0]["ok"] is False
    assert result["runtime"]["tools"][0]["refused"] is False
    assert "échoué" in seen[-1]["messages"][-1]["content"]
    assert result["output"] == "Fichier absent, je le signale."


# --- 6. Consommation cumulée sur plusieurs tours -------------------------

def test_consommation_cumulee_sur_plusieurs_tours(monkeypatch):
    agent = _agent()
    _grant(agent, "tool-file-read")
    name = _workspace_file("usage.txt", "Z")

    seen: list[dict] = []
    monkeypatch.setattr(
        llm,
        "chat",
        _scripted(
            [
                json.dumps({"tool_call": {"tool_id": "tool-file-read", "params": {"path": name}}}),
                "Fin.",
            ],
            seen,
        ),
    )

    result = _run(agent, max_calls=2)
    assert result["usage"]["total_tokens"] == 2 * TOKENS, "la consommation couvre tous les tours"


# --- 7. Appel de fonction NATIF (Gemini & co) ----------------------------

def test_appel_de_fonction_natif(monkeypatch):
    """Le modèle demande une main via un appel de fonction NATIF (format OpenAI)."""
    agent = _agent()
    _grant(agent, "tool-file-read")
    name = _workspace_file("natif.txt", "NATIF-OK-99")

    seen: list[dict] = []

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append({"messages": list(messages), "tools": tools})
        if len(seen) == 1:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "tool-file-read", "arguments": json.dumps({"path": name})},
                    }
                ],
                "model": "m", "provider_id": "p", "provider_name": "P", "usage": {},
            }
        return {"content": "Lu grâce à l'appel natif.", "tool_calls": [], "model": "m",
                "provider_id": "p", "provider_name": "P", "usage": {}}

    monkeypatch.setattr(llm, "chat", _chat)

    result = _run(agent, max_calls=2)

    assert result["output"] == "Lu grâce à l'appel natif."
    assert result["runtime"]["tools"] == [
        {"tool_id": "tool-file-read", "ok": True, "refused": False, "code": ""}
    ]
    # Les fonctions ont bien été déclarées NATIVEMENT au modèle.
    assert seen[0]["tools"] and seen[0]["tools"][0]["function"]["name"] == "tool-file-read"
    # Le résultat réel de l'outil revient dans un message « tool ».
    assert seen[-1]["messages"][-1]["role"] == "tool"
    assert "NATIF-OK-99" in seen[-1]["messages"][-1]["content"]

