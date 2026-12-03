"""Routes Telegram : réception du webhook + gestion (réservée à l'admin).

- `POST /api/v1/telegram/webhook`            → appelé par Telegram (protégé par
  le secret `X-Telegram-Bot-Api-Secret-Token`) ;
- `POST /api/v1/telegram/webhook/register`   → enregistre le webhook (admin) ;
- `POST /api/v1/telegram/webhook/unregister` → retire le webhook (admin) ;
- `GET  /api/v1/telegram/webhook/info`       → état du webhook (admin).

Aucun jeton n'est jamais renvoyé par ces routes.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from .. import conversation, telegram
from ..auth import require_admin
from ..db import connect
from ..repositories import operations

router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])

DEFAULT_WEBHOOK_URL = "https://horizon.mayela-crm.com/api/v1/telegram/webhook"


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def public_url() -> str:
    return _env("HORIZON_TELEGRAM_WEBHOOK_URL") or DEFAULT_WEBHOOK_URL


async def _process(update: dict[str, Any]) -> None:
    """Traite un message reçu : commande d'aide, sinon réponse de l'assistant."""
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = str(message.get("text") or "").strip()
    if not chat_id or not text:
        return
    # Verrou : seul le(s) chat(s) autorisé(s) (le propriétaire) est servi.
    # Tout autre interlocuteur est ignoré, sans réponse (aucune fuite d'information).
    if not telegram.is_allowed_chat(chat_id):
        return
    command = text.split()[0].split("@")[0].lower()
    is_command = command in ("/start", "/help")
    if is_command:
        reply = telegram.HELP_TEXT
    else:
        # Latence perçue : on prévient immédiatement que l'assistant réfléchit.
        await telegram.send_typing(chat_id)
        with connect() as db:
            reply = await telegram.ai_reply(db, text, chat_id=chat_id)
    try:
        await telegram.send_message(chat_id, reply)
    except telegram.TelegramError:
        # Envoi « best effort » : un échec ne doit pas déclencher de renvoi en boucle.
        pass
    if not is_command:
        # Mémoire longue : APRÈS l'envoi (aucune latence ajoutée), on condense les
        # échanges sortis de la fenêtre — conversation du canal ET mémoire partagée.
        try:
            with connect() as db:
                await conversation.maybe_summarize(
                    db, conversation.session_id("telegram", chat_id)
                )
                shared = conversation.shared_session_id()
                if shared:
                    await conversation.maybe_summarize(db, shared)
        except Exception:  # noqa: BLE001 — jamais bloquant pour la réponse
            pass


@router.post("/webhook")
async def telegram_webhook(request: Request, background: BackgroundTasks) -> dict[str, Any]:
    """Reçoit un message Telegram. Réponse immédiate ; le traitement continue après."""
    secret = _env("HORIZON_TELEGRAM_WEBHOOK_SECRET")
    if secret and request.headers.get("x-telegram-bot-api-secret-token") != secret:
        raise HTTPException(403, "Secret de webhook invalide.")
    try:
        update = await request.json()
    except ValueError as error:
        raise HTTPException(400, "Charge utile invalide.") from error
    background.add_task(_process, update)
    return {"ok": True}


@router.post("/webhook/register")
def telegram_webhook_register(actor: str = Depends(require_admin)) -> dict[str, Any]:
    """Enregistre le webhook auprès de Telegram (le secret est lu côté serveur)."""
    url = public_url()
    secret = _env("HORIZON_TELEGRAM_WEBHOOK_SECRET")
    try:
        result = asyncio.run(telegram.set_webhook(url, secret))
    except telegram.TelegramError as error:
        raise HTTPException(400, str(error)) from error
    with connect() as db:
        operations.log(
            db, actor=actor, action="telegram.webhook", target_type="telegram",
            target_id=None, detail=f"Webhook enregistré sur {url}.",
        )
    return result


@router.post("/webhook/unregister")
def telegram_webhook_unregister(actor: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        result = asyncio.run(telegram.delete_webhook())
    except telegram.TelegramError as error:
        raise HTTPException(400, str(error)) from error
    with connect() as db:
        operations.log(
            db, actor=actor, action="telegram.webhook", target_type="telegram",
            target_id=None, detail="Webhook retiré.",
        )
    return result


@router.get("/webhook/info")
def telegram_webhook_info(actor: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        info = asyncio.run(telegram.webhook_info())
    except telegram.TelegramError as error:
        raise HTTPException(400, str(error)) from error
    return {"info": info}


#: Noms du bot tels qu'ils apparaissent dans un export Telegram.
DEFAULT_BOT_NAMES = ("HORIZON", "HORIZON CENTRAL AI", "horizoncentralai_bot")


def _bot_names() -> tuple[str, ...]:
    raw = _env("HORIZON_TELEGRAM_BOT_NAMES")
    if not raw:
        return DEFAULT_BOT_NAMES
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@router.post("/history/import")
async def telegram_history_import(
    request: Request, actor: str = Depends(require_admin)
) -> dict[str, Any]:
    """Importe un export de conversation Telegram dans la **mémoire** de l'assistant.

    Pourquoi : le Bot API ne permet PAS de relire les messages passés — HORIZON ne
    peut donc mémoriser que ce qu'il reçoit. Pour rattraper une conversation
    antérieure, exportez-la depuis Telegram Desktop
    (Paramètres → Avancé → Exporter les données Telegram → format **JSON**), puis
    envoyez ici le contenu de `result.json`.

    Formats acceptés : export Telegram (`{"messages": [...]}`) ou liste
    `[{"role": "user"|"assistant", "content": "..."}]`.
    """
    try:
        payload = await request.json()
    except ValueError as error:
        raise HTTPException(400, "JSON invalide.") from error
    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        items = conversation.from_telegram_export(payload, bot_names=_bot_names())
    elif isinstance(payload, list):
        items = payload
    else:
        raise HTTPException(
            400, "Format attendu : export Telegram (« messages ») ou liste de {role, content}."
        )
    if not items:
        raise HTTPException(400, "Aucun échange exploitable dans ce contenu.")
    chat_id = _env("HORIZON_TELEGRAM_CHAT_ID") or "import"
    sid = conversation.session_id("telegram", chat_id)
    with connect() as db:
        added = conversation.import_transcript(db, sid, items, title=f"Telegram {chat_id}")
        operations.log(
            db, actor=actor, action="telegram.import", target_type="session",
            target_id=sid, detail=f"{added} échange(s) importé(s) dans {sid}.",
        )
    return {"ok": True, "session": sid, "imported": added, "received": len(items)}
