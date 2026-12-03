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
        async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0):
            return {"content": "Réponse de test IA", "model": "m", "provider_id": "p",
                    "provider_name": "P", "usage": {}}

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
