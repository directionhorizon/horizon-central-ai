"""Vue de HORIZON : **capturer** un écran/une image et la **comprendre**.

- `capture_screen()` : capture l'écran réel de la machine qui exécute HORIZON
  (Windows, ou Linux avec affichage). Sur un hôte **sans écran** (serveur headless),
  l'échec est **explicite** — jamais une image inventée.
- `describe()` : fait décrire l'image par le **modèle multimodal déjà branché**.
  C'est ce qui donne à HORIZON une vraie « vue » exploitable (du texte), sans
  dépendre d'un fournisseur en particulier : on passe par `llm.chat`, comme tout le
  reste du système.

Aucun contenu n'est inventé : la description vient toujours de l'image réellement
capturée ou fournie.
"""
from __future__ import annotations

import base64
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from . import llm

#: Dossier des captures (dans l'espace de travail autorisé).
WORKSPACE = Path(os.getenv("HORIZON_WORKSPACE_DIR", "./workspace")).resolve()
SCREENSHOT_DIR = WORKSPACE / "ecrans"

#: Taille maximale d'image transmise au modèle (au-delà, on refuse poliment).
MAX_IMAGE_BYTES = 6 * 1024 * 1024

#: Question par défaut posée au modèle quand on « regarde » l'écran.
DEFAULT_QUESTION = (
    "Décris précisément ce que tu vois sur cette capture d'écran : application ou "
    "site visible, textes lisibles, informations importantes, et toute anomalie "
    "(erreur, message d'alerte). Réponds en français, de façon factuelle."
)


class VisionError(RuntimeError):
    """Erreur de vue (capture impossible, image illisible…), message lisible."""


def capture_screen() -> Path:
    """Capture l'écran réel et enregistre un PNG. Lève `VisionError` si impossible."""
    try:
        from PIL import ImageGrab  # import tardif : dépendance optionnelle
    except ImportError as error:
        raise VisionError(
            "Capture d'écran indisponible : le paquet « Pillow » n'est pas installé "
            "sur cet hôte."
        ) from error
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    target = SCREENSHOT_DIR / f"ecran-{uuid.uuid4().hex[:12]}.png"
    try:
        image = ImageGrab.grab()
    except Exception as error:  # noqa: BLE001 — toute cause devient un message clair
        raise VisionError(
            f"Capture impossible sur cette machine ({type(error).__name__}) : "
            "cet hôte n'a probablement pas d'affichage (serveur sans écran). "
            "Lance HORIZON sur un poste avec écran pour utiliser cette compétence."
        ) from error
    image.save(target, "PNG")
    return target


def encode_image(path: Path) -> str:
    """Lit une image locale et la renvoie en base64 (bornée)."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise VisionError(f"Image illisible : {path} ({type(error).__name__}).") from error
    if not data:
        raise VisionError(f"Image vide : {path}.")
    if len(data) > MAX_IMAGE_BYTES:
        raise VisionError(
            f"Image trop volumineuse ({len(data) // 1024} Ko) : maximum "
            f"{MAX_IMAGE_BYTES // (1024 * 1024)} Mo."
        )
    return base64.b64encode(data).decode("ascii")


async def fetch_image(url: str) -> str:
    """Récupère une image distante (http/https) et la renvoie en base64."""
    import httpx

    # Un User-Agent explicite est indispensable : beaucoup d'hôtes (Wikimedia,
    # CDN, sites protégés) refusent la requête par défaut d'httpx (HTTP 403).
    headers = {
        "User-Agent": "HORIZON-CENTRAL-AI/1.0 (+https://horizon.mayela-crm.com)",
        "Accept": "image/*,*/*;q=0.8",
    }
    try:
        async with httpx.AsyncClient(
            timeout=20.0, follow_redirects=True, headers=headers
        ) as client:
            response = await client.get(url)
    except httpx.HTTPError as error:
        raise VisionError(f"Image injoignable : {url} ({type(error).__name__}).") from error
    if response.status_code >= 400:
        raise VisionError(f"L'hôte a refusé l'image (HTTP {response.status_code}).")
    data = response.content
    if not data:
        raise VisionError("Réponse vide : aucune image à analyser.")
    if len(data) > MAX_IMAGE_BYTES:
        raise VisionError("Image distante trop volumineuse (maximum 6 Mo).")
    return base64.b64encode(data).decode("ascii")


async def describe(
    db: sqlite3.Connection,
    image_b64: str,
    question: str = "",
    *,
    media_type: str = "image/png",
) -> str:
    """Fait décrire l'image par le modèle multimodal branché dans HORIZON.

    Aucune invention : le modèle ne reçoit que l'image et la question. S'il n'y a
    aucun modèle configuré, l'appel échoue explicitement (comme partout ailleurs).
    """
    from . import native_engine  # import tardif : évite tout cycle

    provider = native_engine.choose_provider(db)
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": (question or DEFAULT_QUESTION).strip()},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{image_b64}"},
                },
            ],
        }
    ]
    result = await llm.chat(provider, messages, temperature=0.2)
    return str(result.get("content") or "").strip()
