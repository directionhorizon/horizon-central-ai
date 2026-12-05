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
import zipfile
from typing import Any
from xml.etree import ElementTree

#: Plafond du binaire accepté (avant base64). Au-delà : refus explicite.
MAX_BINARY_BYTES = 8 * 1024 * 1024
#: Plafond de lignes lues dans un tableur : un classeur géant ne doit pas bloquer.
MAX_SPREADSHEET_ROWS = 2000
#: Rappel des formats réellement lus — repris dans les messages d'erreur.
SUPPORTED_HINT = "formats lus : texte, PDF, DOCX, XLSX et images (OCR)"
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
#: Documents Word modernes (ZIP + XML — lus SANS dépendance supplémentaire).
_DOCX_EXTENSIONS = (".docx", ".docm")
#: Classeurs Excel modernes (ZIP + XML — lus SANS dépendance supplémentaire).
_XLSX_EXTENSIONS = (".xlsx", ".xlsm")
#: Anciens formats binaires : NON lisibles par cette couche — on le dit clairement.
_LEGACY_EXTENSIONS = (".doc", ".xls", ".ppt", ".dbf")


class ExtractionError(RuntimeError):
    """Extraction impossible — message lisible, jamais porteur de contenu sensible."""


def kind(name: str, mime: str) -> str:
    """Famille de traitement d'une pièce jointe.

    Renvoie ``text``, ``pdf``, ``image``, ``docx``, ``xlsx``, ``legacy`` (anciens
    formats binaires ``.doc``/``.xls``) ou ``other``.
    """
    type_mime = (mime or "").lower().strip()
    nom = (name or "").lower().strip()
    if type_mime == "application/pdf" or nom.endswith(".pdf"):
        return "pdf"
    if nom.endswith(_DOCX_EXTENSIONS) or type_mime.endswith("wordprocessingml.document"):
        return "docx"
    if nom.endswith(_XLSX_EXTENSIONS) or type_mime.endswith("spreadsheetml.sheet"):
        return "xlsx"
    if type_mime.startswith("image/") or nom.endswith(_IMAGE_EXTENSIONS):
        return "image"
    if nom.endswith(_LEGACY_EXTENSIONS):
        return "legacy"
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


def _pdf_liens(pages: list[Any]) -> list[str]:
    """URL des annotations ``/Link`` d'un PDF.

    L'adresse n'est **pas** dans le texte de la page : elle vit dans une
    annotation. C'est précisément pourquoi un PDF « contenant un lien » n'est pas
    lisible sans ce passage — et ce que ce module ajoute.
    """
    liens: list[str] = []
    for page in pages:
        try:
            annotations = page.get("/Annots") or []
        except Exception:  # noqa: BLE001 — annotation illisible : on continue
            continue
        for annotation in annotations:
            try:
                objet = annotation.get_object()
                if str(objet.get("/Subtype") or "") != "/Link":
                    continue
                action = objet.get("/A") or {}
                uri = action.get("/URI")
            except Exception:  # noqa: BLE001 — entrée abîmée : on passe
                continue
            propre = str(uri).strip() if uri else ""
            if propre and propre not in liens:
                liens.append(propre)
    return liens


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
    liens = _pdf_liens(pages)
    detail = f"{len(pages)} page(s)"
    if len(pages) > MAX_PDF_PAGES:
        detail += f", {MAX_PDF_PAGES} premières lues"
    if liens:
        detail += f", {len(liens)} lien(s) web détecté(s)"
    if not texte:
        detail += ", aucun texte sélectionnable — PDF scanné ou vide (un scan doit passer par l'OCR image)"
    return {"text": texte, "method": "pdf:pypdf", "detail": detail, "links": liens}


def _docx_lignes(element: ElementTree.Element, ns: str) -> list[str]:
    """Paragraphes et lignes de tableaux d'un document Word, dans l'ordre du fichier."""
    lignes: list[str] = []
    for enfant in element:
        if enfant.tag == f"{ns}tbl":
            for ligne in enfant.findall(f"{ns}tr"):
                cellules = [
                    " ".join(t.text or "" for t in cellule.iter(f"{ns}t")).strip()
                    for cellule in ligne.findall(f"{ns}tc")
                ]
                lignes.append("\t".join(cellules))
        elif enfant.tag == f"{ns}p":
            lignes.append("".join(t.text or "" for t in enfant.iter(f"{ns}t")).strip())
        else:
            lignes.extend(_docx_lignes(enfant, ns))
    return lignes


def extract_docx(blob: bytes) -> dict[str, Any]:
    """Texte d'un ``.docx`` : paragraphes + lignes de tableaux (cellules séparées par tabulation).

    Un ``.docx`` est une archive ZIP contenant ``word/document.xml`` : la lecture se
    fait donc avec la **bibliothèque standard** — aucune dépendance à ajouter.
    """
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            try:
                brut = archive.read("word/document.xml")
            except KeyError as error:
                raise ExtractionError(
                    "DOCX illisible : word/document.xml absent (fichier .doc ancien ?)"
                ) from error
    except zipfile.BadZipFile as error:
        raise ExtractionError("DOCX illisible ou corrompu.") from error
    try:
        racine = ElementTree.fromstring(brut)
    except ElementTree.ParseError as error:
        raise ExtractionError("DOCX illisible : XML interne invalide.") from error

    lignes = [ligne for ligne in _docx_lignes(racine, ns) if ligne]
    texte = "\n".join(lignes)
    detail = f"{len(lignes)} paragraphe(s)/ligne(s)"
    if not texte:
        detail += " — document vide"
    return {"text": texte, "method": "docx:xml", "detail": detail}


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


def _xlsx_partagees(archive: zipfile.ZipFile, ns: str) -> list[str]:
    """Table des chaînes partagées : toutes les cellules texte d'un classeur y renvoient."""
    try:
        brut = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    racine = ElementTree.fromstring(brut)
    return [
        "".join(texte.text or "" for texte in item.iter(f"{ns}t"))
        for item in racine.findall(f"{ns}si")
    ]


def _xlsx_titres(archive: zipfile.ZipFile, ns: str) -> list[str]:
    """Noms des feuilles, dans l'ordre déclaré par le classeur."""
    try:
        brut = archive.read("xl/workbook.xml")
    except KeyError:
        return []
    racine = ElementTree.fromstring(brut)
    return [feuille.get("name") or "" for feuille in racine.iter(f"{ns}sheet")]


def _xlsx_valeur(cellule: ElementTree.Element, ns: str, partagees: list[str]) -> str:
    """Valeur affichable d'une cellule (chaîne partagée, inline, booléen, nombre)."""
    type_cellule = cellule.get("t") or ""
    if type_cellule == "inlineStr":
        return "".join(t.text or "" for t in cellule.iter(f"{ns}t")).strip()
    noeud = cellule.find(f"{ns}v")
    brut = (noeud.text or "") if noeud is not None else ""
    if type_cellule == "s":
        try:
            return partagees[int(brut)]
        except (ValueError, IndexError):
            return brut
    if type_cellule == "b":
        return "vrai" if brut == "1" else "faux"
    return brut


def _xlsx_lignes(brut: bytes, ns: str, partagees: list[str]) -> list[str]:
    """Lignes d'une feuille ; cellules séparées par des tabulations."""
    racine = ElementTree.fromstring(brut)
    lignes: list[str] = []
    for ligne in racine.iter(f"{ns}row"):
        cellules = [
            _xlsx_valeur(cellule, ns, partagees) for cellule in ligne.findall(f"{ns}c")
        ]
        while cellules and cellules[-1] == "":  # on ne garde pas les colonnes vides de fin
            cellules.pop()
        if not cellules:
            continue
        lignes.append("\t".join(cellules))
        if len(lignes) >= MAX_SPREADSHEET_ROWS:
            lignes.append(f"… (tronqué à {MAX_SPREADSHEET_ROWS} lignes)")
            break
    return lignes


def extract_xlsx(blob: bytes) -> dict[str, Any]:
    """Tableaux d'un ``.xlsx`` : une section par feuille, cellules séparées par tabulation.

    Un ``.xlsx`` est une archive ZIP contenant ``xl/worksheets/sheetN.xml`` : la
    lecture se fait avec la **bibliothèque standard** — aucune dépendance à ajouter.
    """
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            feuilles = sorted(
                nom
                for nom in archive.namelist()
                if nom.startswith("xl/worksheets/sheet") and nom.endswith(".xml")
            )
            if not feuilles:
                raise ExtractionError("XLSX illisible : aucune feuille trouvée.")
            partagees = _xlsx_partagees(archive, ns)
            titres = _xlsx_titres(archive, ns)
            blocs: list[str] = []
            total = 0
            for index, chemin in enumerate(feuilles):
                titre = titres[index] if index < len(titres) else chemin.rsplit("/", 1)[-1]
                try:
                    lignes = _xlsx_lignes(archive.read(chemin), ns, partagees)
                except ElementTree.ParseError:
                    # Une feuille abîmée ne doit pas invalider tout le classeur.
                    blocs.append(f"## Feuille : {titre}\n(feuille illisible, ignorée)")
                    continue
                total += len(lignes)
                blocs.append(f"## Feuille : {titre}\n" + "\n".join(lignes))
    except zipfile.BadZipFile as error:
        raise ExtractionError("XLSX illisible ou corrompu.") from error

    texte = "\n\n".join(blocs).strip()
    detail = f"{len(feuilles)} feuille(s), {total} ligne(s)"
    if not total:
        detail += " — classeur vide"
    return {"text": texte, "method": "xlsx:xml", "detail": detail}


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
        return {
            "text": "",
            "method": "aucune",
            "detail": f"format non pris en charge — {SUPPORTED_HINT}",
        }
    if famille == "legacy":
        return {
            "text": "",
            "method": "aucune",
            "detail": (
                "ancien format binaire (.doc/.xls) non lisible : "
                "enregistrez le fichier en .docx / .xlsx"
            ),
        }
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
    if famille == "docx":
        return extract_docx(blob)
    if famille == "xlsx":
        return extract_xlsx(blob)
    if famille == "image":
        return await extract_image(db, blob, mime)
    # Texte transmis en binaire : simple décodage UTF-8 côté serveur.
    return {
        "text": blob.decode("utf-8", errors="replace"),
        "method": "serveur:utf-8",
        "detail": "décodé côté serveur",
    }
