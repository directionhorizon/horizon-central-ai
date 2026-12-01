"""Tests du gate central d'exécution et de la politique contextuelle.

Aucun appel réseau réel, aucune dépense : les mains réseau/coûteuses sont
remplacées par des doubles (stubs de handler) ou jamais atteintes.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

from horizon import scheduler, tool_policy, tool_runtime
from horizon.db import connect, now
from horizon.repositories import tools as tools_repo

SYSTEM_ID = "system-first-agentic"


# --- Outils de test ----------------------------------------------------------

def _tool(tool_id: str) -> dict:
    with connect() as db:
        row = tools_repo.get_tool(db, tool_id)
    assert row is not None, f"outil absent du registre : {tool_id}"
    return row


def _new_agent(status: str = "active") -> str:
    """Crée un agent isolé (nom unique) pour éviter toute dépendance entre tests."""
    agent_id = f"agent-test-gate-{uuid.uuid4().hex[:10]}"
    stamp = now()
    with connect() as db:
        db.execute(
            "INSERT INTO agents(id,orchestrator_id,name,role,description,spec,status,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (agent_id, SYSTEM_ID, f"Gate {agent_id[-6:]}", "specialist", "test", "", status, stamp, stamp),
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


def _workspace_file(name: str = "gate_test.txt") -> str:
    """Crée un fichier réel dans l'espace de travail de test et renvoie son chemin relatif."""
    workspace = Path(os.environ["HORIZON_WORKSPACE_DIR"])
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / name).write_text("contenu de test", encoding="utf-8")
    return name


def _denials(tool_id: str) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT action,result,target_id,detail,actor FROM operation_log "
            "WHERE target_type='tool' AND target_id=? ORDER BY created_at DESC",
            (tool_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _run(tool: dict, params: dict | None = None, **context):
    """Appelle le gate central en direct (aucun HTTP)."""
    with connect() as db:
        return asyncio.run(
            tool_runtime.run_tool(db, tool, params or {}, **context)
        )


# --- 1. Outil prêt et appel autorisé ----------------------------------------

def test_main_prete_et_admin_autorise(client):
    _workspace_file()  # garantit l'existence de l'espace de travail
    response = client.post("/api/v1/tools/tool-file-list/run", json={"params": {"path": "."}})
    assert response.status_code == 200, response.text
    assert "result" in response.json()

    direct = _run(_tool("tool-file-list"), {"path": "."}, actor="local-admin")
    assert isinstance(direct, dict)  # autorisé et réellement exécuté


# --- 2. Outil indisponible ou non prêt --------------------------------------

def test_main_non_branchee_refusee(client):
    # Via l'API : la main n'est pas branchée (comportement existant conservé).
    response = client.post("/api/v1/tools/tool-phone-call/run", json={"params": {}})
    assert response.status_code == 501

    # Au niveau du gate : refus explicite, y compris pour un appel sans HTTP.
    try:
        _run({"id": "tool-phone-call", "status": "planned"}, {}, actor="local-admin")
        raise AssertionError("exécution d'une main non branchée autorisée")
    except tool_runtime.ToolDenied as error:
        assert error.code == "outil_non_branche"
    assert any(item["action"] == "tool.denied" for item in _denials("tool-phone-call"))


def test_main_desactivee_refusee():
    with connect() as db:
        decision = tool_policy.authorize(
            db,
            {"id": "tool-file-read", "status": "disabled", "risk": "low"},
            executable=True,
            actor="local-admin",
        )
    assert decision.allowed is False
    assert decision.code == "outil_desactive"


# --- 3. Agent non autorisé à utiliser l'outil -------------------------------

def test_agent_non_autorise_refuse_au_gate():
    agent = _new_agent()
    tool = _tool("tool-file-read")

    try:
        _run(tool, {"path": "."}, agent_id=agent, actor="local-admin")
        raise AssertionError("agent non attribué autorisé")
    except tool_runtime.ToolDenied as error:
        assert error.code == "main_non_attribuee"

    # Après attribution réelle : la même main est autorisée (risque faible).
    _grant(agent, "tool-file-read")
    existing = _workspace_file("gate_agent.txt")
    assert _run(tool, {"path": existing}, agent_id=agent, actor="local-admin") is not None


# --- 4. Identité absente ou invalide : aucun contournement ------------------

def test_identite_absente_ou_invalide_bloque():
    tool = _tool("tool-file-read")

    # Aucune identité du tout.
    try:
        _run(tool, {"path": "."})
        raise AssertionError("appel sans identité autorisé")
    except tool_runtime.ToolDenied as error:
        assert error.code == "identite_absente"

    # Agent inexistant.
    try:
        _run(tool, {"path": "."}, agent_id="agent-inexistant", actor="local-admin")
        raise AssertionError("agent inconnu autorisé")
    except tool_runtime.ToolDenied as error:
        assert error.code == "agent_inconnu"

    # Agent existant mais inactif.
    inactive = _new_agent(status="inactive")
    try:
        _run(tool, {"path": "."}, agent_id=inactive, actor="local-admin")
        raise AssertionError("agent inactif autorisé")
    except tool_runtime.ToolDenied as error:
        assert error.code == "agent_inactif"

    # Le refus est journalisé pour chacun des cas.
    assert len([item for item in _denials("tool-file-read") if item["action"] == "tool.denied"]) >= 3


# --- 5. Refus d'autorisation correctement journalisé ------------------------

def test_refus_journalise(client):
    agent = _new_agent()
    tool = _tool("tool-pdf-read")  # main non attribuée à cet agent

    try:
        _run(tool, {"path": "x.pdf"}, agent_id=agent, actor="local-admin")
        raise AssertionError("refus attendu")
    except tool_runtime.ToolDenied as error:
        assert error.code == "main_non_attribuee"

    entries = [item for item in _denials("tool-pdf-read") if item["action"] == "tool.denied"]
    assert entries, "aucun refus journalisé"
    detail = entries[0]["detail"]
    assert "main_non_attribuee" in detail
    assert f"appelant={agent}" in detail
    assert "origine=api" in detail
    assert "x.pdf" not in detail  # aucune donnée d'appel inutile dans le journal

    log = client.get(
        "/api/v1/operations", params={"target_type": "tool", "limit": 100}
    ).json()["items"]
    assert any(
        item["action"] == "tool.denied" and item["target_id"] == "tool-pdf-read" for item in log
    )


# --- 6. Appel interne (tool-schedule) soumis au gate central ----------------

def _scheduled_row(run_at: str, tool_id: str, params: dict) -> str:
    task_id = str(uuid.uuid4())
    with connect() as db:
        db.execute(
            "INSERT INTO scheduled_tasks(id,run_at,tool_id,params_json,status,created_at)"
            " VALUES(?,?,?,?,'pending',?)",
            (task_id, run_at, tool_id, json.dumps(params), now()),
        )
        db.commit()
    return task_id


def _task_status(task_id: str) -> str:
    with connect() as db:
        row = db.execute("SELECT status FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
    return row["status"]


def test_appel_interne_immediat_soumis_au_gate(client):
    """Un agent ne peut pas contourner le gate en planifiant une main non attribuée."""
    agent = _new_agent()
    _grant(agent, "tool-schedule")

    target = Path(os.environ["HORIZON_WORKSPACE_DIR"]) / "gate_contournement.txt"
    if target.exists():
        target.unlink()

    response = client.post(
        "/api/v1/tools/tool-schedule/run",
        json={
            "agent_id": agent,
            "params": {
                "run_at": "2000-01-01T00:00:00+00:00",
                "tool_id": "tool-file-write",
                "params": {"path": "gate_contournement.txt", "content": "x"},
            },
        },
    )
    assert response.status_code == 403, response.text
    assert not target.exists(), "main exécutée malgré le refus (contournement)"
    assert any(item["action"] == "tool.denied" for item in _denials("tool-file-write"))


def test_appel_interne_differe_conserve_le_contexte(client):
    """Une tâche planifiée conserve l'identité qui l'a autorisée."""
    response = client.post(
        "/api/v1/tools/tool-schedule/run",
        json={
            "params": {
                "run_at": "2999-01-01T00:00:00+00:00",
                "tool_id": "tool-code-python",
                "params": {"code": "print('differe')"},
            }
        },
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["result"]["id"]

    with connect() as db:
        stored = json.loads(
            db.execute(
                "SELECT params_json FROM scheduled_tasks WHERE id=?", (task_id,)
            ).fetchone()["params_json"]
        )
        assert stored[tool_runtime.CONTEXT_KEY]["actor"] == "local-admin"
        db.execute(
            "UPDATE scheduled_tasks SET run_at=? WHERE id=?",
            ("2000-01-01T00:00:00+00:00", task_id),
        )
        db.commit()

    assert asyncio.run(scheduler.tick()) >= 1
    assert _task_status(task_id) == "done"


def test_appel_interne_sans_contexte_refuse(client):
    """Situation non couverte (tâche historique sans contexte) : comportement prudent."""
    task_id = _scheduled_row(
        "2000-01-01T00:00:00+00:00", "tool-code-python", {"code": "print('legacy')"}
    )
    asyncio.run(scheduler.tick())
    assert _task_status(task_id) == "failed"
    assert any(item["action"] == "tool.denied" for item in _denials("tool-code-python"))


# --- 7. tool-api-call évalué selon son contexte -----------------------------

def _stub_handler(result: dict):
    async def _handler(_db, _params):
        return dict(result)

    return _handler


def test_tool_api_call_evalue_par_contexte(client, monkeypatch):
    """Aucun refus fondé sur la nature HTTP ou la classification : le contexte seul décide."""
    monkeypatch.setitem(tool_runtime._HANDLERS, "tool-api-call", _stub_handler({"ok": True}))
    tool = _tool("tool-api-call")  # risque « medium » dans le catalogue

    assert _run(tool, {}, actor="local-admin") == {"ok": True}

    agent = _new_agent()
    _grant(agent, "tool-api-call")
    assert _run(tool, {}, agent_id=agent, actor="local-admin") == {"ok": True}

    assert not [item for item in _denials("tool-api-call") if item["action"] == "tool.denied"]


# --- 8. Administrateur non bloqué par la classification de risque -----------

def test_admin_non_bloque_par_classification_de_risque(client):
    """Risque « high » : l'autorité humaine reste autorisée, le garde-fou humain intact."""
    response = client.post(
        "/api/v1/tools/tool-payment/run", json={"params": {"amount": 1000, "currency": "eur"}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["status"] == "requires_human_validation"


def test_agent_ne_peut_pas_engager_seul_une_main_a_risque_eleve():
    """LIMITE identifiée : aucun mécanisme d'approbation délégable n'existe encore."""
    agent = _new_agent()
    _grant(agent, "tool-payment")
    try:
        _run(
            _tool("tool-payment"),
            {"amount": 1000, "currency": "eur"},
            agent_id=agent,
            actor="local-admin",
        )
        raise AssertionError("main à risque élevé exécutée par un agent seul")
    except tool_runtime.ToolDenied as error:
        assert error.code == "autorite_requise"
