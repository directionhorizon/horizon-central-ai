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
    "Commande : /help — afficher cette aide."
)


class TelegramError(RuntimeError):
    """Erreur Telegram, message lisible et sans secret."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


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


async def ai_reply(db: Any, text: str) -> str:
    """Réponse de l'assistant HORIZON (ou message d'erreur honnête)."""
    from . import llm, native_engine

    if not text.strip():
        return HELP_TEXT
    try:
        provider = native_engine.choose_provider(db)
    except native_engine.NativeEngineError:
        return "⚠️ Aucun modèle IA n'est configuré : je ne peux pas répondre pour l'instant."
    try:
        result = await llm.chat(
            provider,
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text[:4000]},
            ],
            temperature=0.3,
            timeout_s=AI_TIMEOUT_S,
        )
    except llm.LLMError as error:
        return f"⚠️ Le modèle a échoué : {error}"
    return str(result.get("content") or "").strip() or "⚠️ Réponse vide du modèle."
