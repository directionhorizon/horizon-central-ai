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
    assert "conversation.shared_history(db)" in src
    assert "native_engine.run_assistant(" in src


# --- Mémoire longue : résumé cumulatif ---------------------------------------


def test_memoire_longue_resume_les_echanges_hors_fenetre(client, monkeypatch):
    """Au-delà de la fenêtre, les échanges sont condensés — rien n'est oublié."""
    monkeypatch.setattr(conversation, "MAX_MESSAGES", 4)
    monkeypatch.setattr(conversation, "SUMMARY_TRIGGER_MESSAGES", 2)
    sid = f"test:{uuid.uuid4()}"
    with connect() as db:
        for index in range(6):
            conversation.append(db, sid, "user", f"question {index}")
            conversation.append(db, sid, "assistant", f"reponse {index}")
        assert conversation.summary(db, sid) == ""
        assert len(conversation.foldable(db, sid)) == 8   # 12 messages - fenêtre de 4

        async def _fake_summarize(db_arg, *, previous, messages):
            return "L'utilisateur s'appelle Ali et travaille sur la pharmacie NGOYO."

        monkeypatch.setattr(native_engine, "summarize", _fake_summarize)
        produced = asyncio.run(conversation.maybe_summarize(db, sid))

        assert produced and "Ali" in produced
        assert "NGOYO" in conversation.summary(db, sid)
        # La fenêtre reste bornée (réponses rapides) et le résumé couvre l'ancien.
        assert len(conversation.history(db, sid)) <= 4
        # Plus rien à condenser : tout l'ancien est dans le résumé.
        assert conversation.foldable(db, sid) == []
        assert conversation.unsummarized(db, sid) == []


def test_pas_de_resume_quand_la_conversation_est_courte(client):
    sid = f"test:{uuid.uuid4()}"
    with connect() as db:
        conversation.append(db, sid, "user", "bonjour")
        conversation.append(db, sid, "assistant", "salut")
        assert conversation.foldable(db, sid) == []
        assert asyncio.run(conversation.maybe_summarize(db, sid)) is None


def test_run_assistant_inclut_la_memoire_longue(client, monkeypatch):
    """Le résumé durable est bien transmis au modèle (jamais « je ne me souviens pas »)."""
    seen: list[list[dict]] = []
    monkeypatch.setattr(llm, "chat", _fake_model(seen))
    _provider(monkeypatch)
    with connect() as db:
        asyncio.run(
            native_engine.run_assistant(
                db,
                "Quel est mon projet ?",
                history=[],
                memory="L'utilisateur travaille sur la pharmacie NGOYO.",
            )
        )
    prompt = seen[0][0]["content"]
    assert "Mémoire longue" in prompt
    assert "pharmacie NGOYO" in prompt


def test_app_web_transmet_la_memoire_longue():
    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert "conversation.shared_memory(db)" in src


# --- Mémoire PARTAGÉE entre les canaux --------------------------------------


def test_memoire_partagee_entre_app_et_telegram(client, monkeypatch):
    """Ce qui est dit dans l'app web est connu de Telegram — et inversement."""
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("HORIZON_TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.delenv("HORIZON_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.delenv("HORIZON_SHARED_SESSION_ID", raising=False)
    seen: list[list[dict]] = []
    monkeypatch.setattr(llm, "chat", _fake_model(seen))
    _provider(monkeypatch)

    # 1) Un échange « côté app web » (session du canal web).
    web_sid = f"test:{uuid.uuid4()}"
    with connect() as db:
        conversation.record(db, web_sid, "user", "Je m'appelle Ali, projet NGOYO")
        conversation.record(db, web_sid, "assistant", "C'est noté")

    # 2) On interroge Telegram : il doit VOIR l'échange web.
    client.post(
        "/api/v1/telegram/webhook",
        json={"update_id": 42, "message": {"chat": {"id": 999}, "text": "Quel est mon projet ?"}},
    )
    prompt = [item["content"] for item in seen[0]]
    assert "Je m'appelle Ali, projet NGOYO" in prompt
    assert "C'est noté" in prompt


def test_conversation_partagee_unique(client):
    """Les deux canaux écrivent dans LA MÊME conversation partagée."""
    assert conversation.shared_session_id() == conversation.DEFAULT_SHARED_SESSION
    sid = f"test:{uuid.uuid4()}"
    with connect() as db:
        conversation.record(db, sid, "user", "message canal web")
        shared = conversation.history(
            db, conversation.shared_session_id(), max_chars=100000
        )
    assert any(item["content"] == "message canal web" for item in shared)


def test_partage_desactivable(client, monkeypatch):
    """`HORIZON_SHARED_SESSION_ID` vide : chaque canal reste isolé."""
    monkeypatch.setenv("HORIZON_SHARED_SESSION_ID", "")
    sid = f"test:{uuid.uuid4()}"
    with connect() as db:
        conversation.record(db, sid, "user", "isolé")
        assert conversation.shared_history(db) == []
        assert conversation.shared_memory(db) == ""


# --- Rattrapage : import d'un export Telegram --------------------------------


def test_export_telegram_classe_les_roles(client):
    """Un export Telegram est converti : messages du bot = réponses, le reste = utilisateur."""
    payload = {
        "name": "Ali",
        "type": "personal_chat",
        "messages": [
            {"id": 1, "type": "message", "from": "Ali", "text": "Bonjour"},
            {
                "id": 2,
                "type": "message",
                "from": "HORIZON",
                "text": [{"type": "plain", "text": "Salut Ali !"}],
            },
            {"id": 3, "type": "service", "from": "Ali", "text": "à ignorer"},
            {"id": 4, "type": "message", "from": "Ali", "text": "   "},
        ],
    }
    items = conversation.from_telegram_export(payload, bot_names=("HORIZON",))
    assert items == [
        {"role": "user", "content": "Bonjour"},
        {"role": "assistant", "content": "Salut Ali !"},
    ]


def test_import_restaure_la_memoire(client):
    """Après import, l'agent retrouve les échanges passés (fil non coupé)."""
    sid = f"test:{uuid.uuid4()}"
    items = [
        {"role": "user", "content": "Je m'appelle Ali"},
        {"role": "assistant", "content": "Enchanté Ali"},
    ]
    with connect() as db:
        assert conversation.import_transcript(db, sid, items, title="import") == 2
        assert conversation.history(db, sid) == items


def test_endpoint_import_telegram_alimente_la_memoire(client):
    """L'endpoint d'import accepte un export Telegram et alimente la mémoire."""
    payload = {
        "messages": [
            {"type": "message", "from": "Ali", "text": "Je bosse sur la pharmacie NGOYO"},
            {"type": "message", "from": "HORIZON", "text": "C'est noté !"},
        ]
    }
    response = client.post("/api/v1/telegram/history/import", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["imported"] == 2
    assert body["session"].startswith("telegram:")


def test_endpoint_import_refuse_un_format_invalide(client):
    response = client.post("/api/v1/telegram/history/import", json={"inconnu": 1})
    assert response.status_code == 400

