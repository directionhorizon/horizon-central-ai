"""Bot Telegram HORIZON CENTRAL AI : réception (webhook) + réponse par l'assistant.

- La **réception** passe par un **webhook** que Telegram appelle (endpoint public,
  protégé par un secret partagé `X-Telegram-Bot-Api-Secret-Token`).
- La **réponse** est produite par le **modèle déjà branché dans HORIZON** : aucun
  contenu n'est fabriqué ; si aucun modèle n'est disponible, le bot le dit.

Le jeton du bot n'est jamais journalisé ni renvoyé par une API.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

TIMEOUT_S = 20.0
AI_TIMEOUT_S = 120.0

#: Rôle de l'assistant Telegram : français, honnête, aucune action prétendue.
SYSTEM_PROMPT = (
    "Tu es l'assistant Telegram de HORIZON CENTRAL AI. Réponds en français, de "
    "façon claire, brève et utile. Ne prétends jamais avoir exécuté une action ni "
    "consulté une donnée en temps réel : tu réponds à partir de tes connaissances. "
    "Si une information manque, dis-le simplement."
)

HELP_TEXT = (
    "🤖 HORIZON CENTRAL AI\n"
    "Posez votre question en langage simple : je réponds à partir du modèle "
    "configuré dans HORIZON.\n"
    "📷 Envoyez une PHOTO ou une capture d'écran : je la regarde et je la commente.\n"
    "📄 Envoyez un FICHIER (PDF, DOCX, XLSX, texte) : je le lis et je réponds.\n"
    "Commande : /help — afficher cette aide."
)


class TelegramError(RuntimeError):
    """Erreur Telegram, message lisible et sans secret."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def allowed_chat_ids() -> set[str]:
    """Chats autorisés à parler au bot, lus dans le **registre des bouches** (base).

    Les bouches ne sont **pas figées dans le code** : on peut changer l'accès sans
    redéployer. L'environnement ne sert que d'amorçage et de repli si la base est
    indisponible.
    """
    try:
        from . import channels as channels_repo
        from .db import connect

        with connect() as db:
            return channels_repo.allowed_chat_ids(db, "telegram")
    except Exception:  # noqa: BLE001 — repli honnête sur la configuration d'environnement
        raw = _env("HORIZON_TELEGRAM_ALLOWED_CHAT_IDS") or _env("HORIZON_TELEGRAM_CHAT_ID")
        return {part.strip() for part in raw.replace(";", ",").split(",") if part.strip()}


def is_allowed_chat(chat_id: Any) -> bool:
    """Vrai si ce chat est autorisé. Liste vide = aucun filtrage (déconseillé)."""
    allowed = allowed_chat_ids()
    return not allowed or str(chat_id) in allowed


def token() -> str:
    value = _env("HORIZON_TELEGRAM_BOT_TOKEN")
    if not value:
        raise TelegramError("Aucun bot Telegram configuré (HORIZON_TELEGRAM_BOT_TOKEN).")
    return value


def _base() -> str:
    return f"https://api.telegram.org/bot{token()}"


async def _post(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
        response = await client.post(f"{_base()}/{method}", json=payload)
    if response.status_code >= 400:
        raise TelegramError(f"Telegram a refusé {method} (HTTP {response.status_code}).")
    data = response.json()
    if data.get("ok") is False:
        raise TelegramError(f"Telegram a refusé {method} : {data.get('description') or 'erreur'}")
    return data


async def send_message(chat_id: Any, text: str) -> dict[str, Any]:
    """Envoie un message texte (la réponse ne contient aucun secret)."""
    data = await _post("sendMessage", {"chat_id": chat_id, "text": text})
    result = data.get("result") or {}
    return {"sent": True, "chat_id": str(chat_id), "message_id": result.get("message_id")}


async def set_webhook(url: str, secret: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {"url": url, "allowed_updates": ["message"]}
    if secret:
        payload["secret_token"] = secret
    data = await _post("setWebhook", payload)
    return {"ok": True, "url": url, "secret_actif": bool(secret), "description": data.get("description")}


async def delete_webhook() -> dict[str, Any]:
    data = await _post("deleteWebhook", {})
    return {"ok": True, "description": data.get("description")}


async def webhook_info() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
        response = await client.get(f"{_base()}/getWebhookInfo")
    if response.status_code >= 400:
        raise TelegramError(f"Telegram a refusé getWebhookInfo (HTTP {response.status_code}).")
    return (response.json() or {}).get("result") or {}


async def send_typing(chat_id: Any) -> None:
    """Indique « en train d'écrire » : réduit la latence PERÇUE. Jamais bloquant."""
    try:
        await _post("sendChatAction", {"chat_id": chat_id, "action": "typing"})
    except TelegramError:
        pass


async def download_file(file_id: str) -> bytes:
    """Télécharge un fichier envoyé au bot (photo, PDF, document…).

    Échoue explicitement si Telegram refuse : on ne prétend jamais avoir « lu »
    un fichier qu'on n'a pas réellement récupéré.
    """
    if not file_id:
        raise TelegramError("Identifiant de fichier manquant.")
    data = await _post("getFile", {"file_id": file_id})
    path = str(((data.get("result") or {}).get("file_path")) or "").strip()
    if not path:
        raise TelegramError("Telegram n'a pas renvoyé le chemin du fichier.")
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
        response = await client.get(f"https://api.telegram.org/file/bot{token()}/{path}")
    if response.status_code >= 400:
        raise TelegramError(f"Téléchargement refusé par Telegram (HTTP {response.status_code}).")
    if not response.content:
        raise TelegramError("Fichier téléchargé vide.")
    return response.content


async def download_photo(file_id: str) -> bytes:
    """Télécharge une photo envoyée au bot (alias explicite de `download_file`)."""
    return await download_file(file_id)


async def ai_reply(db: Any, text: str, *, chat_id: Any = None) -> str:
    """Réponse de l'assistant HORIZON, avec accès aux **données réelles** (outils).

    L'assistant peut consulter HORIZON (projets, missions, mémoire, connecteurs,
    fichiers, web) avant de répondre, via la boucle d'outils du moteur natif.

    **Continuité** : si `chat_id` est fourni, la conversation est enregistrée dans
    la session `telegram:<chat_id>` et les échanges précédents sont rejoués — le
    fil n'est donc jamais coupé (même historique que l'app web).
    """
    from . import conversation, native_engine

    if not text.strip():
        return HELP_TEXT
    sid = conversation.session_id("telegram", chat_id) if chat_id is not None else None
    # FIL SÉPARÉ : Telegram garde SA propre discussion. La mémoire durable (profil
    # partagé + résumé de ce fil) est ajoutée à part → aucun mélange des dialogues.
    history = conversation.history(db, sid) if sid else []
    memory = conversation.memory_for(db, sid) if sid else ""
    question = text[: conversation.MAX_MESSAGE_CHARS]
    if sid:
        conversation.ensure_session(db, sid, f"Telegram {chat_id}")
        conversation.record(db, sid, "user", question)
    try:
        result = await native_engine.run_assistant(
            db, question, history=history, memory=memory
        )
    except native_engine.NativeEngineError as error:
        return f"⚠️ Assistant indisponible : {error}"
    output = str(result.get("output") or "").strip()
    if not output:
        return "⚠️ Je n'ai pas pu produire de réponse."
    tools = (result.get("runtime") or {}).get("tools") or []
    used = [str(item.get("tool_id")) for item in tools if item.get("ok")]
    if used:
        output += "\n\n🔎 Données consultées : " + ", ".join(used)
    if sid:
        if len(output) > conversation.MAX_MESSAGE_CHARS:
            output = output[: conversation.MAX_MESSAGE_CHARS]
        conversation.record(db, sid, "assistant", output)
    return output
