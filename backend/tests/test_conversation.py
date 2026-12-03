"""Continuité conversationnelle : le fil n'est JAMAIS coupé (chat web + Telegram).

Vérifie le magasin d'historique partagé, le bornage (latence maîtrisée) et la
continuité de bout en bout côté Telegram (deux messages → le second voit le premier).
Aucun appel réseau réel : le modèle et le client Telegram sont simulés.
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from horizon import conversation, llm, native_engine, telegram
from horizon.db import connect


@pytest.fixture()
def sid() -> str:
    """Session d'historique neuve à chaque test (base partagée par le module)."""
    return f"test:{uuid.uuid4()}"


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
        return _FakeResponse({"ok": True, "result": {"message_id": 1}})

    async def get(self, url, **kwargs):
        _FakeClient.last = {"method": "GET", "url": url, **kwargs}
        return _FakeResponse({"ok": True, "result": {}})


def _fake_model(seen: list[list[dict]]):
    """Faux modèle qui mémorise les messages reçus (pour inspecter le prompt)."""

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append(messages)
        return {
            "content": f"réponse {len(seen)}",
            "tool_calls": [],
            "model": "m",
            "provider_id": "p",
            "provider_name": "P",
            "usage": {},
        }

    return _chat


def _provider(monkeypatch) -> None:
    monkeypatch.setattr(
        native_engine,
        "choose_provider",
        lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
    )


# --- Le magasin d'historique -------------------------------------------------


def test_history_ordonne_du_plus_ancien_au_plus_recent(client, sid):
    with connect() as db:
        for index in range(3):
            conversation.append(db, sid, "user", f"question {index}")
            conversation.append(db, sid, "assistant", f"reponse {index}")
        hist = conversation.history(db, sid)
    assert [item["role"] for item in hist] == ["user", "assistant"] * 3
    assert hist[0]["content"] == "question 0"
    assert hist[-1]["content"] == "reponse 2"


def test_history_borne_par_budget_de_caracteres(client, sid):
    with connect() as db:
        conversation.append(db, sid, "user", "a" * 500)
        conversation.append(db, sid, "assistant", "b" * 500)
        conversation.append(db, sid, "user", "courte")
        hist = conversation.history(db, sid, max_chars=600)
    assert hist and hist[0]["role"] == "user"
    assert sum(len(item["content"]) for item in hist) <= 600
    assert hist[-1]["content"] == "courte"


def test_history_ne_commence_jamais_par_une_reponse(client, sid):
    with connect() as db:
        conversation.append(db, sid, "assistant", "orpheline")
        conversation.append(db, sid, "user", "salut")
        hist = conversation.history(db, sid)
    assert hist == [{"role": "user", "content": "salut"}]


# --- Le moteur rejoue le fil -------------------------------------------------


def test_run_assistant_rejoue_l_historique(client, monkeypatch):
    seen: list[list[dict]] = []
    monkeypatch.setattr(llm, "chat", _fake_model(seen))
    _provider(monkeypatch)
    history = [
        {"role": "user", "content": "Je m'appelle Ali"},
        {"role": "assistant", "content": "Enchanté Ali"},
    ]
    with connect() as db:
        asyncio.run(native_engine.run_assistant(db, "Tu te souviens de mon prénom ?", history=history))
    contents = [item["content"] for item in seen[0]]
    assert "Je m'appelle Ali" in contents
    assert "Enchanté Ali" in contents
    assert seen[0][-1]["content"] == "Tu te souviens de mon prénom ?"


# --- Telegram : continuité de bout en bout -----------------------------------


def test_telegram_conserve_le_fil(client, monkeypatch):
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)
    seen: list[list[dict]] = []
    monkeypatch.setattr(llm, "chat", _fake_model(seen))
    _provider(monkeypatch)

    def _send(text: str, update_id: int):
        return client.post(
            "/api/v1/telegram/webhook",
            json={"update_id": update_id, "message": {"chat": {"id": 555}, "text": text}},
        )

    _send("Je m'appelle Ali", 1)
    _send("Quel est mon prénom ?", 2)

    second_prompt = [item["content"] for item in seen[1]]
    assert "Je m'appelle Ali" in second_prompt     # le fil précédent est rejoué
    assert "réponse 1" in second_prompt            # y compris la réponse de l'assistant
    with connect() as db:
        hist = conversation.history(db, "telegram:555")
    assert hist[0]["content"] == "Je m'appelle Ali"
    assert len(hist) >= 4


def test_telegram_annonce_qu_il_ecrit(client, monkeypatch):
    """Latence perçue : une action « typing » est envoyée avant la réponse."""
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    sent: list[str] = []

    class _Recorder(_FakeClient):
        async def post(self, url, **kwargs):
            sent.append(str(url))
            return await super().post(url, **kwargs)

    monkeypatch.setattr(telegram.httpx, "AsyncClient", _Recorder)
    monkeypatch.setattr(llm, "chat", _fake_model([]))
    _provider(monkeypatch)
    client.post(
        "/api/v1/telegram/webhook",
        json={"update_id": 9, "message": {"chat": {"id": 777}, "text": "coucou"}},
    )
    assert any(url.endswith("/sendChatAction") for url in sent)
    assert sent[-1].endswith("/sendMessage")


# --- Le chat web partage le même magasin -------------------------------------


def test_chat_web_utilise_l_historique_partage():
    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert "conversation.history(db, session_id)" in src

