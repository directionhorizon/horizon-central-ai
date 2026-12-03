"""Bouches autorisées (dynamiques, en base) et mains GitHub de l'assistant.

Vérifie que les voies de commande de HORIZON ne sont **pas figées dans le code** :
on peut en régler l'état et l'accès à chaud, et que GitHub est réellement branché.
"""
from __future__ import annotations

from horizon import channels, telegram, tool_runtime
from horizon.db import connect


# --- Bouches autorisées : décrites en base, pas figées dans le code ----------


def test_bouches_amorcees(client):
    """Les 2 bouches (app web + bot Telegram) existent en base après le démarrage."""
    response = client.get("/api/v1/channels")
    assert response.status_code == 200, response.text
    ids = {item["id"] for item in response.json()["items"]}
    assert {"app", "telegram"} <= ids


def test_bouche_reglable_a_chaud_sans_redemarrage(client):
    """On change l'état d'une bouche par l'API : la base fait foi (rien de figé)."""
    response = client.patch("/api/v1/channels/telegram", json={"status": "paused"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "paused"
    assert client.get("/api/v1/channels/telegram").json()["status"] == "paused"
    # Rétablissement (les autres tests supposent la bouche active).
    client.patch("/api/v1/channels/telegram", json={"status": "active"})


def test_etat_de_bouche_invalide_refuse(client):
    response = client.patch("/api/v1/channels/app", json={"status": "peut_etre"})
    assert response.status_code == 400


def test_bouche_inconnue_renvoie_404(client):
    assert client.get("/api/v1/channels/inexistante").status_code == 404


def test_acces_telegram_lu_en_base(client):
    """L'accès Telegram vient de la bouche en base ; l'environnement n'est qu'un amorçage."""
    original = client.get("/api/v1/channels/telegram").json()["config"].get("allowed_chat_ids") or []
    client.patch("/api/v1/channels/telegram", json={"allowed_chat_ids": ["111", "222"]})
    with connect() as db:
        assert channels.allowed_chat_ids(db, "telegram") == {"111", "222"}
    assert telegram.allowed_chat_ids() == {"111", "222"}
    # Rétablissement : les autres tests ne doivent pas hériter de cet accès restreint.
    client.patch("/api/v1/channels/telegram", json={"allowed_chat_ids": original})


def test_bouches_gerables_par_l_assistant(client):
    """La main `tool-channels` est attribuée et permet de lister/régler les bouches."""
    ids = [
        tool["id"]
        for tool in client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ]
    assert "tool-channels" in ids

    liste = client.post("/api/v1/tools/tool-channels/run", json={"params": {"action": "list"}})
    assert liste.status_code == 200, liste.text
    assert {"app", "telegram"} <= {item["id"] for item in liste.json()["result"]["items"]}


# --- GitHub : mains réellement branchées ------------------------------------


def test_assistant_a_les_mains_github(client):
    ids = [
        tool["id"]
        for tool in client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ]
    assert "tool-github" in ids
    assert "tool-github-write" in ids
    assert "tool-github" in tool_runtime.executable_tools()
    assert "tool-github-write" in tool_runtime.executable_tools()


def test_github_sans_jeton_dit_quoi_faire(client, monkeypatch):
    """Sans jeton, l'échec est explicite et actionnable (jamais un faux résultat)."""
    monkeypatch.delenv("HORIZON_GITHUB_TOKEN", raising=False)
    response = client.post(
        "/api/v1/tools/tool-github/run",
        json={"params": {"action": "repo", "owner": "x", "repo": "y"}},
    )
    assert response.status_code >= 400
    assert "HORIZON_GITHUB_TOKEN" in response.text


def test_github_recherche_ajoute_le_marqueur_exige(monkeypatch):
    """GitHub exige `is:issue`/`is:pull-request` : la main l'ajoute d'elle-même (sinon 422)."""
    import asyncio

    from horizon import tool_runtime

    captured: dict = {}

    async def _fake_request(method, path, *, params=None, payload=None):
        captured.update({"method": method, "path": path, "params": params or {}})
        return {"items": []}

    monkeypatch.setattr(tool_runtime, "_github_request", _fake_request)

    asyncio.run(tool_runtime._github_read("search", {"query": "pharmacie NGOYO"}))
    assert captured["path"] == "/search/issues"
    assert "is:issue" in captured["params"]["q"]

    asyncio.run(tool_runtime._github_read("search", {"query": "bug", "type": "pulls"}))
    assert "is:pull-request" in captured["params"]["q"]

    # Une requête déjà marquée n'est pas doublée.
    asyncio.run(tool_runtime._github_read("search", {"query": "is:pr urgent"}))
    assert captured["params"]["q"].count("is:") == 1


def test_github_recherche_code_et_depots(monkeypatch):
    """La recherche couvre aussi le CODE et les DÉPÔTS (pas seulement les tickets)."""
    import asyncio

    from horizon import tool_runtime

    seen: list[str] = []

    async def _fake_request(method, path, *, params=None, payload=None):
        seen.append(path)
        return {"items": []}

    monkeypatch.setattr(tool_runtime, "_github_request", _fake_request)

    asyncio.run(
        tool_runtime._github_read(
            "search_code", {"query": "def add_message", "owner": "o", "repo": "r"}
        )
    )
    asyncio.run(tool_runtime._github_read("search_repos", {"query": "horizon"}))
    assert seen == ["/search/code", "/search/repositories"]
