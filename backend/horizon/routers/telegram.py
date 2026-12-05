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


async def _look_at_photo(chat_id: Any, photos: list[dict[str, Any]], caption: str) -> str:
    """HORIZON **regarde** l'image envoyée (mains de vue) et répond.

    C'est la « vue sur écran » côté utilisateur : on montre son écran au bot.
    Si l'assistant est indisponible, la description réelle de l'image est tout de
    même renvoyée — jamais de contenu inventé.
    """
    import base64

    from .. import vision

    largest = photos[-1] if isinstance(photos, list) and photos else {}
    try:
        data = await telegram.download_photo(str(largest.get("file_id") or ""))
    except telegram.TelegramError as error:
        return f"⚠️ Je n'ai pas pu récupérer l'image : {error}"
    with connect() as db:
        try:
            description = await vision.describe(
                db,
                base64.b64encode(data).decode("ascii"),
                caption
                or (
                    "Décris précisément cette capture d'écran : application ou site visible, "
                    "textes lisibles, informations utiles, et toute erreur affichée."
                ),
            )
        except Exception as error:  # noqa: BLE001 — jamais de description inventée
            return f"⚠️ Analyse d'image impossible : {error}"
        if not description:
            return "⚠️ Je n'ai rien pu lire sur cette image."
        question = (f"{caption}\n\n" if caption else "") + (
            "L'utilisateur vient de t'envoyer une capture d'écran. Voici ce qu'elle "
            "montre :\n" + description
        )
        try:
            return await telegram.ai_reply(db, question, chat_id=chat_id)
        except Exception as error:  # noqa: BLE001 — la vue prime sur la réponse assistée
            return f"📷 Voici ce que je vois :\n{description}\n\n(réponse assistée indisponible : {error})"


async def _read_document(chat_id: Any, document: dict[str, Any], question: str) -> str:
    """HORIZON **lit** un fichier envoyé au bot (PDF, DOCX, XLSX, texte).

    Réutilise **exactement la même extraction** que le poste de travail : le bot
    n'est pas un citoyen de seconde classe. Ce qui n'est pas lisible est dit
    franchement — jamais de contenu inventé.
    """
    import base64

    from .. import attachments as attachments_mod, extraction
    from .. import telegram as telegram_client

    file_id = str(document.get("file_id") or "")
    nom = str(document.get("file_name") or "fichier")
    mime = str(document.get("mime_type") or "")
    taille = int(document.get("file_size") or 0)
    try:
        donnees = await telegram_client.download_file(file_id)
    except telegram_client.TelegramError as error:
        return f"⚠️ Je n'ai pas pu récupérer « {nom} » : {error}"

    with connect() as db:
        try:
            resultat = await extraction.extract(
                db,
                name=nom,
                mime=mime,
                data_b64=base64.b64encode(donnees).decode("ascii"),
            )
        except extraction.ExtractionError as error:
            return f"⚠️ « {nom} » ({taille} octets) : {error}"

        contenu = str(resultat.get("text") or "").strip()
        if not contenu:
            return (
                f"📄 « {nom} » ({taille} octets) : {resultat.get('detail') or 'aucun texte extrait'}. "
                "Je ne peux rien en dire de plus — envoie-le en texte, ou une PHOTO de la page "
                "(je la lis alors par OCR)."
            )

        invite = (f"{question}\n\n" if question else "") + (
            f"L'utilisateur vient de t'envoyer le fichier « {nom} ». "
            "Voici son contenu extrait :\n\n" + contenu[:6000]
        )
        try:
            return await telegram_client.ai_reply(db, invite, chat_id=chat_id)
        except Exception as error:  # noqa: BLE001 — le contenu prime sur la réponse assistée
            return (
                f"📄 Contenu de « {nom} » :\n\n{contenu[:3000]}"
                f"\n\n(réponse assistée indisponible : {error})"
            )


async def _process(update: dict[str, Any]) -> None:
    """Traite un message reçu : fichier (lecture), photo (vue), commande, sinon assistant."""
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = str(message.get("text") or "").strip()
    caption = str(message.get("caption") or "").strip()
    photos = message.get("photo") or []
    document = message.get("document") or {}
    if not chat_id:
        return
    # Verrou : seul le(s) chat(s) autorisé(s) (le propriétaire) est servi.
    # Tout autre interlocuteur est ignoré, sans réponse (aucune fuite d'information).
    if not telegram.is_allowed_chat(chat_id):
        return
    if document:
        # Un FICHIER : HORIZON le lit (même extraction que le poste de travail).
        await telegram.send_typing(chat_id)
        reply = await _read_document(chat_id, document, caption or text)
        try:
            await telegram.send_message(chat_id, reply)
        except telegram.TelegramError:
            pass
        return
    if photos:
        # Une IMAGE : HORIZON la regarde d'abord, puis commente.
        await telegram.send_typing(chat_id)
        reply = await _look_at_photo(chat_id, photos, caption)
        try:
            await telegram.send_message(chat_id, reply)
        except telegram.TelegramError:
            pass
        return
    if not text:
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
        # Mémoire durable : APRÈS l'envoi (aucune latence ajoutée), on condense le fil
        # Telegram et on met à jour le profil partagé (faits connus aussi de l'app).
        try:
            with connect() as db:
                sid = conversation.session_id("telegram", chat_id)
                await conversation.maybe_summarize(db, sid)
                await conversation.remember_exchange(db, text, reply)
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
