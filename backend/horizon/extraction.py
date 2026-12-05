"""Extraction du texte des pièces jointes — côté **SERVEUR**.

Le navigateur extrait déjà ce qu'il sait lire (`File.text()`). Ici on traite ce
qu'il ne peut pas :

- **PDF** → `pypdf`, exactement comme la main `tool-pdf-read` ;
- **Image** → OCR par le **modèle multimodal déjà branché** (`vision.describe`),
  exactement comme la main `tool-ocr` ;
- **Tout le reste** → aucun texte n'est inventé : la raison est annoncée.

Règle de conduite : un échec d'extraction **ne fait jamais échouer le message**.
La pièce jointe est alors marquée « non extrait » avec son motif — l'utilisateur
sait pourquoi, et rien ne disparaît en silence.
"""
from __future__ import annotations

import base64
import binascii
import io
import sqlite3
from typing import Any

#: Plafond du binaire accepté (avant base64). Au-delà : refus explicite.
MAX_BINARY_BYTES = 8 * 1024 * 1024
#: Plafond de pages lues dans un PDF : un document énorme ne doit pas bloquer.
MAX_PDF_PAGES = 50
#: Consigne d'OCR — même esprit que la main `tool-ocr`.
OCR_QUESTION = (
    "Retranscris UNIQUEMENT le texte visible sur cette image, ligne par ligne, "
    "sans commentaire ni mise en forme. Si aucun texte n'est lisible, réponds "
    "exactement « aucun texte lisible »."
)

_TEXT_EXTENSIONS = (
    ".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html",
    ".htm", ".css", ".js", ".jsx", ".ts", ".tsx", ".py", ".java", ".cs", ".go",
    ".rs", ".rb", ".php", ".sql", ".sh", ".ini", ".toml", ".cfg", ".conf",
    ".log", ".env",
)
_IMAGE_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif",
)


class ExtractionError(RuntimeError):
    """Extraction impossible — message lisible, jamais porteur de contenu sensible."""


def kind(name: str, mime: str) -> str:
    """Famille de traitement : ``text``, ``pdf``, ``image`` ou ``other``."""
    type_mime = (mime or "").lower().strip()
    nom = (name or "").lower().strip()
    if type_mime == "application/pdf" or nom.endswith(".pdf"):
        return "pdf"
    if type_mime.startswith("image/") or nom.endswith(_IMAGE_EXTENSIONS):
        return "image"
    if type_mime.startswith("text/") or nom.endswith(_TEXT_EXTENSIONS):
        return "text"
    if type_mime in ("application/json", "application/xml", "application/x-yaml"):
        return "text"
    return "other"


def decode(data_b64: str) -> bytes:
    """Décode le base64 transmis (data-URL acceptée), avec garde-fous clairs."""
    brut = (data_b64 or "").strip()
    if not brut:
        return b""
    # Une data-URL complète (« data:image/png;base64,… ») est acceptée telle quelle.
    if brut.startswith("data:") and "," in brut:
        brut = brut.split(",", 1)[1]
    try:
        blob = base64.b64decode(brut, validate=False)
    except (binascii.Error, ValueError) as error:
        raise ExtractionError(f"Contenu binaire illisible ({type(error).__name__}).") from error
    if len(blob) > MAX_BINARY_BYTES:
        raise ExtractionError(
            f"Fichier trop volumineux ({len(blob) // 1024} Ko) : maximum "
            f"{MAX_BINARY_BYTES // (1024 * 1024)} Mo."
        )
    return blob


def extract_pdf(blob: bytes) -> dict[str, Any]:
    """Texte d'un PDF, page par page — une page illisible ne casse pas le document."""
    try:
        from pypdf import PdfReader
    except ImportError as error:
        raise ExtractionError("Lecture PDF indisponible : bibliothèque pypdf absente.") from error
    try:
        reader = PdfReader(io.BytesIO(blob))
        pages = list(reader.pages)
    except Exception as error:  # pypdf lève des erreurs variées selon le fichier
        raise ExtractionError("PDF illisible ou corrompu.") from error

    morceaux: list[str] = []
    for page in pages[:MAX_PDF_PAGES]:
        try:
            morceaux.append((page.extract_text() or "").strip())
        except Exception:  # noqa: BLE001 — une page abîmée n'invalide pas le PDF
            morceaux.append("")
    texte = "\n".join(morceaux).strip()
    detail = f"{len(pages)} page(s)"
    if len(pages) > MAX_PDF_PAGES:
        detail += f", {MAX_PDF_PAGES} premières lues"
    if not texte:
        detail += " — aucun texte sélectionnable (document scanné ? une image passe par l'OCR)"
    return {"text": texte, "method": "pdf:pypdf", "detail": detail}


async def extract_image(db: sqlite3.Connection, blob: bytes, media_type: str) -> dict[str, Any]:
    """Texte d'une image par OCR (modèle multimodal déjà branché dans HORIZON)."""
    from . import vision

    encode = base64.b64encode(blob).decode("ascii")
    try:
        texte = await vision.describe(
            db, encode, OCR_QUESTION, media_type=media_type or "image/png"
        )
    except Exception as error:  # noqa: BLE001 — modèle absent, réseau, refus…
        raise ExtractionError(f"OCR impossible : {error}") from error

    propre = texte.strip()
    if not propre or propre.lower().startswith("aucun texte lisible"):
        return {"text": "", "method": "image:ocr", "detail": "aucun texte lisible"}
    return {"text": propre, "method": "image:ocr", "detail": "texte lu par le modèle"}


async def extract(
    db: sqlite3.Connection,
    *,
    name: str,
    mime: str,
    content: str = "",
    data_b64: str = "",
) -> dict[str, Any]:
    """Texte d'une pièce jointe, quelle que soit sa nature.

    Le texte déjà fourni par le navigateur est **prioritaire** : inutile de
    rappeler un modèle pour ce qui est déjà lisible.
    """
    if (content or "").strip():
        return {
            "text": content,
            "method": "client",
            "detail": "texte extrait par le navigateur",
        }

    famille = kind(name, mime)
    if famille == "other":
        return {"text": "", "method": "aucune", "detail": "format non pris en charge"}
    if not (data_b64 or "").strip():
        return {
            "text": "",
            "method": "aucune",
            "detail": f"{famille} reçu sans contenu binaire",
        }

    blob = decode(data_b64)
    if not blob:
        return {"text": "", "method": "aucune", "detail": "contenu vide"}

    if famille == "pdf":
        return extract_pdf(blob)
    if famille == "image":
        return await extract_image(db, blob, mime)
    # Texte transmis en binaire : simple décodage UTF-8 côté serveur.
    return {
        "text": blob.decode("utf-8", errors="replace"),
        "method": "serveur:utf-8",
        "detail": "décodé côté serveur",
    }
