"""Tests du bot Telegram conversationnel (webhook + réponse par l'assistant).

Aucun appel réseau réel : le client httpx de Telegram est simulé et le modèle IA
est remplacé par un faux. On vérifie le contrôle du secret et la réponse envoyée.
"""
from __future__ import annotations

from horizon import llm, native_engine, telegram


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.status_code = 200

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    last: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        _FakeClient.last = {"method": "POST", "url": url, **kwargs}
        return _FakeResponse({"ok": True, "result": {"message_id": 7}})

    async def get(self, url, **kwargs):
        _FakeClient.last = {"method": "GET", "url": url, **kwargs}
        return _FakeResponse({"ok": True, "result": {}})


def _install(monkeypatch, *, with_ai: bool) -> None:
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)
    if with_ai:
        async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
            return {"content": "Réponse de test IA", "tool_calls": [], "model": "m",
                    "provider_id": "p", "provider_name": "P", "usage": {}}

        monkeypatch.setattr(llm, "chat", _chat)
        monkeypatch.setattr(
            native_engine, "choose_provider",
            lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
        )


def test_webhook_repond_par_ia(client, monkeypatch):
    _install(monkeypatch, with_ai=True)
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    update = {
        "update_id": 1,
        "message": {"message_id": 1, "chat": {"id": 42, "type": "private"}, "text": "Bonjour"},
    }
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200, response.text
    assert _FakeClient.last["url"].endswith("/sendMessage")
    assert _FakeClient.last["json"]["chat_id"] == 42
    assert "test IA" in _FakeClient.last["json"]["text"]


def test_webhook_help(client, monkeypatch):
    _install(monkeypatch, with_ai=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    update = {"update_id": 2, "message": {"chat": {"id": 7}, "text": "/help"}}
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200, response.text
    assert "HORIZON CENTRAL AI" in _FakeClient.last["json"]["text"]


def test_webhook_secret_invalide(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", "s3cret")
    response = client.post(
        "/api/v1/telegram/webhook",
        json={"update_id": 3},
        headers={"X-Telegram-Bot-Api-Secret-Token": "mauvais"},
    )
    assert response.status_code == 403


def test_webhook_secret_valide(client, monkeypatch):
    _install(monkeypatch, with_ai=False)
    monkeypatch.setenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", "s3cret")
    response = client.post(
        "/api/v1/telegram/webhook",
        json={"update_id": 4},
        headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret"},
    )
    assert response.status_code == 200, response.text


def test_webhook_chat_non_autorise_est_ignore(client, monkeypatch):
    """Un chat non autorisé ne reçoit AUCUNE réponse (verrou propriétaire)."""
    _install(monkeypatch, with_ai=True)
    monkeypatch.setenv("HORIZON_TELEGRAM_CHAT_ID", "111")
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    _FakeClient.last = {}
    update = {"update_id": 5, "message": {"chat": {"id": 999}, "text": "intrus"}}
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200
    assert _FakeClient.last == {}


def test_webhook_chat_autorise_repond(client, monkeypatch):
    """Le chat propriétaire (autorisé) reçoit bien une réponse."""
    _install(monkeypatch, with_ai=True)
    monkeypatch.setenv("HORIZON_TELEGRAM_CHAT_ID", "111")
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    _FakeClient.last = {}
    update = {"update_id": 6, "message": {"chat": {"id": 111}, "text": "bonjour"}}
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200
    assert str(_FakeClient.last.get("url", "")).endswith("/sendMessage")


def test_assistant_horizon_est_seed(client):
    """Le système HORIZON ASSISTANT et son agent existent, avec des mains attribuées."""
    agents = client.get(
        "/api/v1/agents", params={"orchestrator_id": "system-horizon-assistant"}
    ).json()["items"]
    assert agents and agents[0]["id"] == "agent-horizon-assistant"
    tools = client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ids = [tool["id"] for tool in tools]
    assert "tool-horizon" in ids
    assert "tool-delegate" in ids
    assert "tool-web-search" in ids
    assert "tool-file-read" in ids


def test_assistant_peut_AGIR_sur_les_apps_connectees(client):
    """L'assistant n'est pas bridé en lecture : il peut produire, publier, planifier."""
    ids = [
        tool["id"]
        for tool in client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ]
    # Apps déjà connectées (Google OAuth) : Drive, Sheets, Calendar, Gmail, YouTube.
    for tool_id in (
        "tool-drive-list",
        "tool-drive-read",
        "tool-drive-upload",
        "tool-sheets-read",
        "tool-sheets-append",
        "tool-calendar-list",
        "tool-calendar-create",
        "tool-email-send",
        "tool-youtube-list",
        "tool-youtube-stats",
    ):
        assert tool_id in ids, tool_id
    # Réseaux sociaux, messagerie, création, fichiers, planification.
    for tool_id in (
        "tool-linkedin",
        "tool-facebook",
        "tool-instagram",
        "tool-tiktok",
        "tool-telegram-bot",
        "tool-image-generate",
        "tool-file-write",
        "tool-schedule",
        "tool-notifications",
    ):
        assert tool_id in ids, tool_id
    # Moindre privilège : les mains à RISQUE ÉLEVÉ restent hors de portée de l'assistant.
    for tool_id in ("tool-terminal", "tool-payment", "tool-screen-control", "tool-robot"):
        assert tool_id not in ids, tool_id


def test_assistant_a_un_mandat_d_action(client):
    """Le mandat dit explicitement d'AGIR (et non « tu ne remplaces aucun agent »)."""
    from horizon.db import connect

    with connect() as db:
        row = db.execute(
            "SELECT spec FROM agents WHERE id='agent-horizon-assistant'"
        ).fetchone()
        config = db.execute(
            "SELECT config_json FROM orchestrators WHERE id='system-horizon-assistant'"
        ).fetchone()
    assert row is not None
    spec = str(row["spec"])
    assert "AGIS" in spec or "AGIR" in spec
    assert "tu ne remplaces" not in spec.lower()
    assert config is not None
    assert '"max_tool_calls": 8' in str(config["config_json"])


def test_tool_horizon_overview(client):
    """La main tool-horizon renvoie l'état RÉEL de HORIZON (compteurs), sans invention."""
    response = client.post(
        "/api/v1/tools/tool-horizon/run", json={"params": {"action": "overview"}}
    )
    assert response.status_code == 200, response.text
    counts = response.json()["result"]["counts"]
    assert "projects" in counts and isinstance(counts["projects"], int)
    assert "documents" in counts


def test_tool_horizon_projects(client):
    response = client.post(
        "/api/v1/tools/tool-horizon/run", json={"params": {"action": "projects", "limit": 5}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["action"] == "projects"


def test_normalize_action_tolere_le_vocabulaire_des_modeles():
    """Les modèles écrivent `get_projects`, `projets`, `list_missions` : on comprend."""
    from horizon import tool_runtime

    known = ("overview", "projects", "missions", "connectors")
    assert tool_runtime.normalize_action("get_projects", known) == "projects"
    assert tool_runtime.normalize_action("LIST_MISSIONS", known) == "missions"
    assert tool_runtime.normalize_action("projet", known) == "projects"
    assert tool_runtime.normalize_action("projets", known) == "projects"
    assert tool_runtime.normalize_action("integrations", known) == "connectors"
    assert tool_runtime.normalize_action("resume", known) == "overview"
    assert tool_runtime.normalize_action("overview", known) == "overview"
    # Un mot vraiment inconnu reste tel quel (l'appelant décide alors de refuser).
    assert tool_runtime.normalize_action("xyz", known) == "xyz"


def test_tool_horizon_accepte_les_synonymes(client):
    """`action=get_projects` (ce que propose le modèle) doit répondre, pas échouer."""
    for action in ("get_projects", "projects", "projets", "list_missions", "get_projects"):
        response = client.post(
            "/api/v1/tools/tool-horizon/run", json={"params": {"action": action}}
        )
        assert response.status_code == 200, (action, response.text)


def test_assistant_peut_creer_projet_et_mission(client):
    """Depuis la conversation, on peut DÉCLENCHER : créer un projet puis une mission."""
    projet = client.post(
        "/api/v1/tools/tool-project-create/run",
        json={"params": {"name": "Test déclenchement", "description": "créé par la conversation"}},
    )
    assert projet.status_code == 200, projet.text
    pid = projet.json()["result"]["project"]["id"]
    assert pid

    mission = client.post(
        "/api/v1/tools/tool-mission-create/run",
        json={"params": {"title": "Mission test", "project_id": pid, "description": "depuis le chat"}},
    )
    assert mission.status_code == 200, mission.text
    assert mission.json()["result"]["mission"]["project_id"] == pid
    mid = mission.json()["result"]["mission"]["id"]

    listing = client.post("/api/v1/tools/tool-mission-list/run", json={"params": {}})
    assert listing.status_code == 200
    assert any(item["id"] == mid for item in listing.json()["result"]["items"])


def test_assistant_peut_lancer_une_mission(client, monkeypatch):
    """`tool-mission-run` exécute RÉELLEMENT la mission (moteur natif) et la trace."""
    from horizon import llm, native_engine

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        return {"content": "Travail exécuté.", "tool_calls": [], "model": "m",
                "provider_id": "p", "provider_name": "P", "usage": {}}

    monkeypatch.setattr(llm, "chat", _chat)
    monkeypatch.setattr(
        native_engine, "choose_provider",
        lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
    )
    created = client.post(
        "/api/v1/tools/tool-mission-create/run", json={"params": {"title": "À lancer"}}
    ).json()["result"]["mission"]

    run = client.post(
        "/api/v1/tools/tool-mission-run/run", json={"params": {"mission_id": created["id"]}}
    )
    assert run.status_code == 200, run.text
    result = run.json()["result"]
    assert result["output"] == "Travail exécuté."
    assert result["run_id"]

    # Traçabilité : la mission ET son étape passent à « completed ».
    detail = client.get(f"/api/v1/missions/{created['id']}").json()
    assert detail["status"] == "completed"
    assert detail["steps"] and detail["steps"][0]["status"] == "completed"


def test_bot_regarde_une_photo(client, monkeypatch):
    """Envoyer une capture au bot : HORIZON la REGARDE (vision) puis répond."""
    from horizon import llm, native_engine, telegram

    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)

    seen: list = []

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append(messages)
        return {
            "content": "Une capture d'écran montrant un formulaire et un message d'erreur.",
            "tool_calls": [], "model": "m", "provider_id": "p", "provider_name": "P", "usage": {},
        }

    monkeypatch.setattr(llm, "chat", _chat)
    monkeypatch.setattr(
        native_engine, "choose_provider",
        lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
    )

    async def _fake_download(file_id: str) -> bytes:
        assert file_id == "fichier-1", "on prend le plus grand format fourni"
        return b"\x89PNG\r\n\x1a\n" + b"0" * 32

    monkeypatch.setattr(telegram, "download_photo", _fake_download)

    _FakeClient.last = {}
    update = {
        "update_id": 77,
        "message": {
            "message_id": 5,
            "chat": {"id": 12},
            "caption": "Qu'est-ce que tu vois ?",
            "photo": [{"file_id": "petit"}, {"file_id": "fichier-1"}],
        },
    }
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200, response.text
    assert _FakeClient.last["json"]["chat_id"] == 12
    assert _FakeClient.last["json"]["text"]

    # Preuve : l'image est bien PARVENUE au modèle de vision (message multimodal).
    images = [
        part
        for messages in seen
        for message in messages
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]
    assert images, "l'image doit être transmise au modèle de vision"
    assert images[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_bot_lit_un_fichier_envoye(client, monkeypatch):
    """Envoyer un FICHIER au bot (et non une photo) : HORIZON le LIT vraiment.

    Défaut corrigé : un `document` Telegram était **purement ignoré** (seul `photo`
    était géré) → l'utilisateur n'obtenait AUCUNE réponse à son PDF.
    """
    from horizon import llm, native_engine, telegram

    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)

    seen: list = []

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append(messages)
        return {"content": "Le fichier dit bonjour.", "tool_calls": [], "model": "m",
                "provider_id": "p", "provider_name": "P", "usage": {}}

    monkeypatch.setattr(llm, "chat", _chat)
    monkeypatch.setattr(
        native_engine, "choose_provider",
        lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
    )

    contenu = "Contenu réel du fichier : projet HORIZON, échéance vendredi."

    async def _fake_download(file_id: str) -> bytes:
        assert file_id == "doc-1", "l'identifiant du document doit être utilisé"
        return contenu.encode("utf-8")

    monkeypatch.setattr(telegram, "download_file", _fake_download)

    _FakeClient.last = {}
    update = {
        "update_id": 88,
        "message": {
            "message_id": 6,
            "chat": {"id": 12},
            "caption": "Résume ce fichier",
            "document": {
                "file_id": "doc-1", "file_name": "notes.txt",
                "mime_type": "text/plain", "file_size": len(contenu),
            },
        },
    }
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200, response.text
    # Avant le correctif, aucun message n'était envoyé (le `document` était ignoré).
    assert str(_FakeClient.last.get("url", "")).endswith("/sendMessage")
    assert _FakeClient.last["json"]["text"]

    # Preuve : le CONTENU du fichier est bien parvenu au modèle (pas seulement son nom).
    plat = "\n".join(
        str(message.get("content"))
        for messages in seen
        for message in messages
        if isinstance(message.get("content"), str)
    )
    assert "échéance vendredi" in plat, "le contenu extrait doit atteindre le modèle"


def test_bot_dit_franchement_quand_un_fichier_est_illisible(client, monkeypatch):
    """Un ancien `.doc` n'est pas lisible : le bot le DIT, il n'invente aucun contenu."""
    from horizon import telegram

    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)

    async def _fake_download(file_id: str) -> bytes:
        return b"\xd0\xcf\x11\xe0" + b"0" * 64  # en-tête OLE2 (ancien .doc)

    monkeypatch.setattr(telegram, "download_file", _fake_download)

    _FakeClient.last = {}
    update = {
        "update_id": 89,
        "message": {
            "message_id": 7,
            "chat": {"id": 12},
            "document": {
                "file_id": "doc-2", "file_name": "ancien.doc",
                "mime_type": "application/msword", "file_size": 68,
            },
        },
    }
    response = client.post("/api/v1/telegram/webhook", json=update)
    assert response.status_code == 200, response.text
    texte = _FakeClient.last["json"]["text"]
    # On répond, et la réponse explique honnêtement la limite.
    assert "ancien.doc" in texte
    assert ".docx" in texte or "illisible" in texte.lower() or "pas" in texte.lower()


def test_schemas_declarent_les_parametres_attendus():
    """Les mains clés déclarent leurs paramètres réels (sinon le modèle les devine)."""
    from horizon import native_engine

    tools = [{"id": "tool-project-create"}, {"id": "tool-mission-run"}]
    schema = {
        item["function"]["name"]: item["function"]["parameters"]
        for item in native_engine._native_tools(tools)
    }
    assert "name" in schema["tool-project-create"]["properties"]
    assert schema["tool-project-create"]["required"] == ["name"]
    assert "mission_id" in schema["tool-mission-run"]["properties"]
    assert schema["tool-mission-run"]["required"] == ["mission_id"]


def test_mains_tolerant_le_vocabulaire_du_modele(client):
    """`nom` / `titre` / `projet_id` sont acceptés comme `name` / `title` / `project_id`."""
    projet = client.post(
        "/api/v1/tools/tool-project-create/run", json={"params": {"nom": "Projet variante"}}
    )
    assert projet.status_code == 200, projet.text
    pid = projet.json()["result"]["project"]["id"]

    mission = client.post(
        "/api/v1/tools/tool-mission-create/run",
        json={"params": {"titre": "Mission variante", "projet_id": pid}},
    )
    assert mission.status_code == 200, mission.text
    assert mission.json()["result"]["mission"]["title"] == "Mission variante"


def test_assistant_a_les_mains_de_declenchement(client):
    """Les mains de déclenchement (projets, missions) sont attribuées à l'assistant."""
    ids = [
        tool["id"]
        for tool in client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ]
    for tool_id in (
        "tool-project-create",
        "tool-project-list",
        "tool-mission-create",
        "tool-mission-list",
        "tool-mission-run",
    ):
        assert tool_id in ids, tool_id


# --- Intégrité du registre : pas de doublons de connecteurs ------------------


def test_oauth_reutilise_la_fiche_existante(client):
    """Reconnecter un fournisseur NE crée PAS de doublon : la fiche est réutilisée."""
    from horizon.db import connect
    from horizon.repositories import integrations as integrations_repo

    payload = {
        "name": "Google (test) (OAuth)",
        "category": "communication",
        "method": "oauth2",
        "status": "connected",
        "config": {"provider": "google-test"},
    }
    with connect() as db:
        first = integrations_repo.create_integration(db, payload)
        found = integrations_repo.find_by_provider(db, "google-test")
        assert found and found["id"] == first["id"]
        # Une seconde « connexion » met à jour la même fiche.
        again = integrations_repo.find_by_provider(db, "google-test")
        integrations_repo.update_integration(db, again["id"], payload)
        rows = [
            item
            for item in integrations_repo.list_integrations(db, include_archived=True)
            if item.get("config", {}).get("provider") == "google-test"
        ]
    assert len(rows) == 1


def test_dedupe_oauth_archive_les_doublons(client):
    """`dedupe_oauth` archive les fiches en double (la plus ancienne est conservée)."""
    from horizon.db import connect
    from horizon.repositories import integrations as integrations_repo

    payload = {
        "name": "Fournisseur (test) (OAuth)",
        "category": "communication",
        "method": "oauth2",
        "status": "connected",
        "config": {"provider": "doublon-test"},
    }
    with connect() as db:
        first = integrations_repo.create_integration(db, payload)
        integrations_repo.create_integration(db, payload)   # doublon
        integrations_repo.create_integration(db, payload)   # doublon
        archived = integrations_repo.dedupe_oauth(db)
        actives = [
            item
            for item in integrations_repo.list_integrations(db)
            if item.get("config", {}).get("provider") == "doublon-test"
        ]
    assert len(archived) == 2
    assert len(actives) == 1
    assert actives[0]["id"] == first["id"]   # la plus ancienne est conservée
