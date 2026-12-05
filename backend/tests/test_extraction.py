"""Extraction serveur des pièces jointes : PDF (pypdf) et images (OCR).

Aucun réseau : le modèle multimodal est simulé. Ce qui compte ici, c'est que
HORIZON lise VRAIMENT le contenu — et qu'il dise la vérité quand il ne peut pas.
"""
from __future__ import annotations

import asyncio
import base64

import pytest

from horizon import attachments, extraction, vision

def _pdf_avec_texte(texte: str = "Bonjour HORIZON OCR") -> bytes:
    """Génère un VRAI PDF contenant ``texte`` (aucun binaire versionné dans le dépôt).

    On fabrique le fichier avec pypdf lui-même : ainsi le test reste valable quelle
    que soit la version de la bibliothèque, sans dépendre d'un PDF externe.
    """
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    font = DictionaryObject()
    font[NameObject("/Type")] = NameObject("/Font")
    font[NameObject("/Subtype")] = NameObject("/Type1")
    font[NameObject("/BaseFont")] = NameObject("/Helvetica")
    fonts = DictionaryObject()
    fonts[NameObject("/F1")] = writer._add_object(font)  # API interne assumée de pypdf
    ressources = DictionaryObject()
    ressources[NameObject("/Font")] = fonts
    page[NameObject("/Resources")] = ressources
    flux = DecodedStreamObject()
    flux.set_data(f"BT /F1 18 Tf 20 120 Td ({texte}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(flux)
    tampon = io.BytesIO()
    writer.write(tampon)
    return tampon.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_kind_classe_les_familles():
    assert extraction.kind("rapport.pdf", "") == "pdf"
    assert extraction.kind("photo.PNG", "") == "image"
    assert extraction.kind("notes.md", "") == "text"
    assert extraction.kind("archive.zip", "application/zip") == "other"
    assert extraction.kind("sans-extension", "image/jpeg") == "image"


def test_decode_accepte_une_data_url_et_refuse_le_trop_gros():
    assert extraction.decode("data:text/plain;base64," + _b64(b"abc")) == b"abc"
    assert extraction.decode("") == b""
    with pytest.raises(extraction.ExtractionError):
        extraction.decode(_b64(b"x" * (extraction.MAX_BINARY_BYTES + 1)))


def test_le_pdf_est_vraiment_lu():
    resultat = extraction.extract_pdf(_pdf_avec_texte())
    assert "Bonjour HORIZON OCR" in resultat["text"]
    assert resultat["method"] == "pdf:pypdf"
    assert "1 page" in resultat["detail"]


def test_un_pdf_illisible_donne_un_motif_clair():
    with pytest.raises(extraction.ExtractionError) as erreur:
        extraction.extract_pdf(b"ceci n'est pas un PDF")
    assert "illisible" in str(erreur.value)


def test_extract_priorise_le_texte_du_navigateur():
    """Ce que le navigateur a déjà lu n'est pas rejoué au modèle."""
    resultat = asyncio.run(
        extraction.extract(None, name="a.txt", mime="text/plain", content="déjà lu")
    )
    assert resultat["text"] == "déjà lu"
    assert resultat["method"] == "client"


def test_une_image_est_lue_par_le_modele(monkeypatch):
    async def faux_describe(_db, _image, _question="", *, media_type="image/png"):
        return "Ligne 1\nLigne 2"

    monkeypatch.setattr(vision, "describe", faux_describe)
    resultat = asyncio.run(extraction.extract_image(None, b"\x89PNG", "image/png"))
    assert resultat["text"] == "Ligne 1\nLigne 2"
    assert resultat["method"] == "image:ocr"


def test_une_image_sans_texte_le_dit(monkeypatch):
    async def faux_describe(*_args, **_kwargs):
        return "aucun texte lisible"

    monkeypatch.setattr(vision, "describe", faux_describe)
    assert asyncio.run(extraction.extract_image(None, b"\x89PNG", "image/png"))["text"] == ""


def test_ocr_indisponible_ne_casse_pas_le_message(monkeypatch):
    """Modèle absent : la pièce jointe est marquée « échec », le message passe quand même."""
    async def echoue(*_args, **_kwargs):
        raise RuntimeError("aucun modèle configuré")

    monkeypatch.setattr(vision, "describe", echoue)
    items = [
        {"name": "scan.png", "mime": "image/png", "size": 10, "content": "", "data": _b64(b"x")}
    ]
    resultat = asyncio.run(attachments.extract_all(None, items))
    assert resultat[0]["extract_method"] == "echec"
    assert "OCR impossible" in resultat[0]["extract_detail"]


def test_le_texte_envoye_en_binaire_est_decode_par_le_serveur():
    items = [
        {"name": "note.txt", "mime": "text/plain", "size": 5, "content": "", "data": _b64(b"salut")}
    ]
    resultat = asyncio.run(attachments.extract_all(None, items))
    assert resultat[0]["content"] == "salut"
    assert resultat[0]["extract_method"] == "serveur:utf-8"


def test_bout_en_bout_un_pdf_joint_devient_lisible_et_recherchable(client):
    """Le cas réel : un PDF collé dans le poste de travail devient du texte exploitable."""
    pdf = _pdf_avec_texte()
    sid = client.post("/api/v1/sessions", json={"title": "PDF"}).json()["id"]
    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "",
            "attachments": [
                {
                    "name": "rapport.pdf",
                    "mime": "application/pdf",
                    "size": len(pdf),
                    "content": "",
                    "data": _b64(pdf),
                }
            ],
        },
    )
    assert response.status_code == 202, response.text
    piece = response.json()["message"]["attachments"][0]
    assert piece["extract"] == "pdf:pypdf"
    assert piece["document_id"], "le texte du PDF doit être indexé"
    items = client.get("/api/v1/documents", params={"q": "Bonjour HORIZON OCR"}).json()["items"]
    assert items, "le texte du PDF doit être recherchable dans la mémoire"
