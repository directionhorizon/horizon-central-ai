"""Tests des connecteurs externes (recherche, e-mail, Telegram, image, Stripe).

Principe : sans identifiants, la main refuse honnêtement ; avec des identifiants
simulés, elle appelle le bon service (transport réseau remplacé par un faux).
Aucun appel réseau réel n'est effectué.
"""
from __future__ import annotations

import pytest

from horizon import tool_runtime

UNCONFIG = [
    ("tool-email-send", {"to": "a@b.c", "subject": "s", "body": "b"}),
    ("tool-telegram-bot", {"chat_id": "1", "text": "salut"}),
    ("tool-image-generate", {"prompt": "un chat"}),
    ("tool-payment", {"amount": 100, "confirm": True}),
    ("tool-facebook", {"message": "bonjour"}),
    ("tool-instagram", {"image_url": "http://example.com/a.png"}),
    ("tool-tiktok", {}),
]

ENV_VARS = (
    "HORIZON_SEARCH_URL",
    "HORIZON_BRAVE_SEARCH_KEY",
    "HORIZON_SMTP_HOST",
    "HORIZON_SMTP_FROM",
    "HORIZON_SMTP_USER",
    "HORIZON_TELEGRAM_BOT_TOKEN",
    "HORIZON_IMAGE_BASE_URL",
    "HORIZON_STRIPE_SECRET_KEY",
    "HORIZON_META_ACCESS_TOKEN",
    "HORIZON_TIKTOK_ACCESS_TOKEN",
)


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class _FakeAsyncClient:
    response = {}
    last = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        _FakeAsyncClient.last = {"method": "GET", "url": url, **kwargs}
        return _FakeResponse(_FakeAsyncClient.response)

    async def post(self, url, **kwargs):
        _FakeAsyncClient.last = {"method": "POST", "url": url, **kwargs}
        return _FakeResponse(_FakeAsyncClient.response)


@pytest.mark.parametrize("tool_id,params", UNCONFIG)
def test_connecteur_refuse_sans_configuration(client, monkeypatch, tool_id, params):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    response = client.post(f"/api/v1/tools/{tool_id}/run", json={"params": params})
    assert response.status_code == 400, response.text
    assert "configur" in response.json()["detail"]


def test_recherche_searxng(client, monkeypatch):
    monkeypatch.setenv("HORIZON_SEARCH_URL", "http://127.0.0.1:8888")
    monkeypatch.delenv("HORIZON_BRAVE_SEARCH_KEY", raising=False)
    _FakeAsyncClient.response = {
        "results": [{"title": "Titre", "url": "http://x", "content": "extrait"}]
    }
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-web-search/run", json={"params": {"query": "horizon"}}
    )
    assert response.status_code == 200, response.text
    body = response.json()["result"]
    assert body["provider"] == "searxng"
    assert body["items"][0]["title"] == "Titre"


def test_recherche_repli_duckduckgo_sans_cle(client, monkeypatch):
    monkeypatch.delenv("HORIZON_SEARCH_URL", raising=False)
    monkeypatch.delenv("HORIZON_BRAVE_SEARCH_KEY", raising=False)
    monkeypatch.setattr(
        tool_runtime,
        "_duckduckgo_search",
        lambda query, limit: {
            "provider": "duckduckgo",
            "query": query,
            "count": 1,
            "items": [{"title": "T", "url": "http://x", "snippet": "s"}],
        },
    )
    response = client.post(
        "/api/v1/tools/tool-web-search/run", json={"params": {"query": "horizon"}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["provider"] == "duckduckgo"


def test_telegram_envoi(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    _FakeAsyncClient.response = {"ok": True}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-telegram-bot/run",
        json={"params": {"chat_id": "42", "text": "bonjour"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["sent"] is True
    assert "api.telegram.org" in _FakeAsyncClient.last["url"]


def test_telegram_me(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    _FakeAsyncClient.response = {"ok": True, "result": {"username": "horizoncentralai_bot"}}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post("/api/v1/tools/tool-telegram-bot/run", json={"params": {"action": "me"}})
    assert response.status_code == 200, response.text
    assert response.json()["result"]["result"]["username"] == "horizoncentralai_bot"
    assert _FakeAsyncClient.last["url"].endswith("/getMe")


def test_telegram_photo(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    _FakeAsyncClient.response = {"ok": True}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-telegram-bot/run",
        json={"params": {"action": "photo", "chat_id": "42", "url": "https://example.com/a.png", "caption": "c"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["sent"] is True
    assert _FakeAsyncClient.last["url"].endswith("/sendPhoto")
    assert _FakeAsyncClient.last["json"]["photo"] == "https://example.com/a.png"


def test_telegram_document(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    _FakeAsyncClient.response = {"ok": True}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-telegram-bot/run",
        json={"params": {"action": "document", "chat_id": "42", "url": "https://example.com/f.pdf"}},
    )
    assert response.status_code == 200, response.text
    assert _FakeAsyncClient.last["url"].endswith("/sendDocument")


def test_telegram_poll(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    _FakeAsyncClient.response = {"ok": True}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-telegram-bot/run",
        json={"params": {"action": "poll", "chat_id": "42", "question": "Q ?", "options": ["Oui", "Non"]}},
    )
    assert response.status_code == 200, response.text
    assert _FakeAsyncClient.last["url"].endswith("/sendPoll")
    assert _FakeAsyncClient.last["json"]["options"] == ["Oui", "Non"]


def test_telegram_poll_options_insuffisantes(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-telegram-bot/run",
        json={"params": {"action": "poll", "chat_id": "42", "question": "Q ?", "options": ["Seul"]}},
    )
    assert response.status_code == 400


def test_telegram_action_inconnue(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post("/api/v1/tools/tool-telegram-bot/run", json={"params": {"action": "xyz"}})
    assert response.status_code == 400


def test_image_generation(client, monkeypatch):
    monkeypatch.setenv("HORIZON_IMAGE_BASE_URL", "http://127.0.0.1:9000/v1")
    _FakeAsyncClient.response = {"data": [{"url": "http://img/1.png"}]}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-image-generate/run", json={"params": {"prompt": "un chat"}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["images"] == ["http://img/1.png"]


def test_image_generation_pollinations_sans_cle(client, monkeypatch):
    """Pollinations : gratuit, sans clé. La main renvoie une URL d'image."""
    monkeypatch.setenv("HORIZON_IMAGE_BASE_URL", "https://image.pollinations.ai")
    monkeypatch.delenv("HORIZON_IMAGE_API_KEY", raising=False)
    response = client.post(
        "/api/v1/tools/tool-image-generate/run",
        json={"params": {"prompt": "un phare", "size": "512x384", "seed": 7}},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["provider"] == "pollinations"
    url = result["images"][0]
    assert url.startswith("https://image.pollinations.ai/prompt/un%20phare")
    assert "width=512" in url and "height=384" in url and "seed=7" in url


def test_image_generation_together_utilise_width_height(client, monkeypatch):
    """Together AI attend width/height : le format « 1024x1024 » y est converti."""
    monkeypatch.setenv("HORIZON_IMAGE_BASE_URL", "https://api.together.xyz/v1")
    monkeypatch.setenv("HORIZON_IMAGE_MODEL", "black-forest-labs/FLUX.1-schnell")
    _FakeAsyncClient.response = {"data": [{"url": "http://img/2.png"}]}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-image-generate/run",
        json={"params": {"prompt": "un phare", "size": "768x512"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["images"] == ["http://img/2.png"]
    sent = _FakeAsyncClient.last["json"]
    assert sent["width"] == 768 and sent["height"] == 512
    assert "size" not in sent
    assert _FakeAsyncClient.last["url"].endswith("/images/generations")


def test_paiement_exige_validation_humaine(client, monkeypatch):
    monkeypatch.setenv("HORIZON_STRIPE_SECRET_KEY", "sk_test_x")
    response = client.post(
        "/api/v1/tools/tool-payment/run",
        json={"params": {"amount": 1000, "currency": "eur"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["status"] == "requires_human_validation"


def test_email_envoi(client, monkeypatch):
    import smtplib

    monkeypatch.setenv("HORIZON_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("HORIZON_SMTP_FROM", "bot@example.com")
    monkeypatch.setenv("HORIZON_SMTP_USER", "bot@example.com")
    monkeypatch.delenv("HORIZON_SMTP_SECURITY", raising=False)
    sent: dict = {}

    class _FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent["host"] = host
            sent["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            sent["tls"] = True

        def login(self, user, password):
            sent["login"] = user

        def send_message(self, message):
            sent["to"] = message["To"]

    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    response = client.post(
        "/api/v1/tools/tool-email-send/run",
        json={"params": {"to": "x@y.z", "subject": "s", "body": "b"}},
    )
    assert response.status_code == 200, response.text
    assert sent.get("to") == "x@y.z"
    assert sent.get("tls") is True


def _create_integration(client, name, env_var):
    response = client.post(
        "/api/v1/integrations",
        json={
            "name": name,
            "category": "communication",
            "method": "bearer",
            "api_key_env": env_var,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_facebook_publication(client, monkeypatch):
    monkeypatch.setenv("HORIZON_META_ACCESS_TOKEN", "EAAG-token")
    _FakeAsyncClient.response = {"id": "123_456"}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-facebook/run",
        json={"params": {"page_id": "P1", "message": "bonjour"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["id"] == "123_456"
    assert "graph.facebook.com" in _FakeAsyncClient.last["url"]


def test_instagram_publication(client, monkeypatch):
    monkeypatch.setenv("HORIZON_META_ACCESS_TOKEN", "t")
    monkeypatch.setenv("HORIZON_META_IG_USER_ID", "IG1")
    _FakeAsyncClient.response = {"id": "IG-1"}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-instagram/run",
        json={"params": {"image_url": "http://example.com/i.png", "caption": "c"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["id"] == "IG-1"


def test_tiktok_creator_info(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TIKTOK_ACCESS_TOKEN", "tt")
    _FakeAsyncClient.response = {"data": {"creator_username": "me"}}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-tiktok/run", json={"params": {"action": "creator_info"}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["action"] == "creator_info"


def test_multi_comptes_via_registre(client, monkeypatch):
    """Plusieurs clés : une fiche par compte ; le paramètre `account` choisit la bonne."""
    _create_integration(client, "Page A", "HORIZON_META_TOKEN_A")
    _create_integration(client, "Page B", "HORIZON_META_TOKEN_B")
    monkeypatch.setenv("HORIZON_META_TOKEN_A", "TOKEN-A")
    monkeypatch.setenv("HORIZON_META_TOKEN_B", "TOKEN-B")
    _FakeAsyncClient.response = {"id": "x"}
    monkeypatch.setattr(tool_runtime.httpx, "AsyncClient", _FakeAsyncClient)
    response = client.post(
        "/api/v1/tools/tool-facebook/run",
        json={"params": {"account": "Page B", "page_id": "P2", "message": "hi"}},
    )
    assert response.status_code == 200, response.text
    assert _FakeAsyncClient.last["data"]["access_token"] == "TOKEN-B"
