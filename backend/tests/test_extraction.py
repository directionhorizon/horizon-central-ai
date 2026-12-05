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
    # L'historique fait foi : le message renvoyé par l'API est celui de l'assistant.
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    piece = next(item for item in detail["messages"] if item["role"] == "user")["attachments"][0]
    assert piece["extract"] == "pdf:pypdf"
    assert piece["document_id"], "le texte du PDF doit être indexé"
    items = client.get("/api/v1/documents", params={"q": "Bonjour HORIZON OCR"}).json()["items"]
    assert items, "le texte du PDF doit être recherchable dans la mémoire"


# --- DOCX / XLSX : lus avec la bibliothèque standard (ZIP + XML) ---------------


def _docx(paragraphes: list[str], tableaux: list[list[list[str]]] | None = None) -> bytes:
    """Construit un ``.docx`` minimal VALIDE (aucun binaire versionné)."""
    import io
    import zipfile

    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    corps = "".join(f"<w:p><w:r><w:t>{texte}</w:t></w:r></w:p>" for texte in paragraphes)
    for tableau in tableaux or []:
        lignes = "".join(
            "<w:tr>"
            + "".join(f"<w:tc><w:p><w:r><w:t>{cellule}</w:t></w:r></w:p></w:tc>" for cellule in ligne)
            + "</w:tr>"
            for ligne in tableau
        )
        corps += f"<w:tbl>{lignes}</w:tbl>"
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{ns}"><w:body>{corps}</w:body></w:document>'
    )
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as archive:
        archive.writestr("word/document.xml", document)
    return tampon.getvalue()


def _xlsx(feuille: str, lignes: list[list[str]]) -> bytes:
    """Construit un ``.xlsx`` minimal VALIDE (ZIP + sharedStrings + worksheet)."""
    import io
    import zipfile

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    chaines: list[str] = []
    index: dict[str, int] = {}

    def _id(valeur: str) -> int:
        if valeur not in index:
            index[valeur] = len(chaines)
            chaines.append(valeur)
        return index[valeur]

    corps = ""
    for numero, ligne in enumerate(lignes, start=1):
        cellules = "".join(
            f'<c r="{chr(65 + colonne)}{numero}" t="s"><v>{_id(valeur)}</v></c>'
            for colonne, valeur in enumerate(ligne)
        )
        corps += f'<row r="{numero}">{cellules}</row>'

    partagees = (
        '<?xml version="1.0"?>'
        f'<sst xmlns="{ns}" count="{len(chaines)}" uniqueCount="{len(chaines)}">'
        + "".join(f"<si><t>{valeur}</t></si>" for valeur in chaines)
        + "</sst>"
    )
    feuille_xml = (
        '<?xml version="1.0"?>'
        f'<worksheet xmlns="{ns}"><sheetData>{corps}</sheetData></worksheet>'
    )
    classeur = (
        '<?xml version="1.0"?>'
        f'<workbook xmlns="{ns}" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{feuille}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as archive:
        archive.writestr("xl/workbook.xml", classeur)
        archive.writestr("xl/sharedStrings.xml", partagees)
        archive.writestr("xl/worksheets/sheet1.xml", feuille_xml)
    return tampon.getvalue()


def test_kind_reconnait_docx_xlsx_et_les_anciens_formats():
    assert extraction.kind("a.docx", "") == "docx"
    assert extraction.kind("b.xlsx", "") == "xlsx"
    assert extraction.kind("c.docm", "") == "docx"
    assert extraction.kind("d.xlsm", "") == "xlsx"
    assert extraction.kind("vieux.doc", "") == "legacy"
    assert extraction.kind("vieux.xls", "") == "legacy"
    # Le type MIME suffit, même sans extension reconnue.
    assert extraction.kind("sans-extension", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") == "xlsx"


def test_docx_paragraphes_et_tableaux():
    blob = _docx(
        ["Titre du rapport", "Deuxième ligne"],
        [[["Colonne A", "Colonne B"], ["valeur 1", "valeur 2"]]],
    )
    resultat = extraction.extract_docx(blob)
    assert resultat["method"] == "docx:xml"
    assert "Titre du rapport" in resultat["text"]
    assert "Deuxième ligne" in resultat["text"]
    # Les cellules d'un tableau restent sur UNE ligne, séparées par une tabulation.
    assert "Colonne A\tColonne B" in resultat["text"]
    assert "valeur 1\tvaleur 2" in resultat["text"]


def test_docx_illisible_donne_un_motif_clair():
    with pytest.raises(extraction.ExtractionError) as erreur:
        extraction.extract_docx(b"ceci n'est pas un zip")
    assert "corrompu" in str(erreur.value)


def test_xlsx_feuilles_et_cellules():
    blob = _xlsx("Ventes", [["Produit", "Montant"], ["Clavier", "49"], ["Souris", "19"]])
    resultat = extraction.extract_xlsx(blob)
    assert resultat["method"] == "xlsx:xml"
    assert "## Feuille : Ventes" in resultat["text"]
    assert "Produit\tMontant" in resultat["text"]
    assert "Souris\t19" in resultat["text"]
    assert "3 ligne" in resultat["detail"]


def test_xlsx_illisible_donne_un_motif_clair():
    with pytest.raises(extraction.ExtractionError) as erreur:
        extraction.extract_xlsx(b"ceci n'est pas un zip")
    assert "corrompu" in str(erreur.value)


def test_un_ancien_doc_explique_quoi_faire():
    resultat = asyncio.run(
        extraction.extract(None, name="vieux.doc", mime="", data_b64=_b64(b"x"))
    )
    assert resultat["text"] == ""
    assert "enregistrez" in resultat["detail"]


def test_un_format_inconnu_rappelle_ce_qui_est_lu():
    resultat = asyncio.run(
        extraction.extract(None, name="archive.zip", mime="application/zip", data_b64=_b64(b"PK"))
    )
    assert "non pris en charge" in resultat["detail"]
    assert "DOCX" in resultat["detail"] and "XLSX" in resultat["detail"]


def test_bout_en_bout_un_docx_joint_devient_lisible(client):
    blob = _docx(["Politique interne HORIZON"])
    sid = client.post("/api/v1/sessions", json={"title": "DOCX"}).json()["id"]
    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "",
            "attachments": [
                {"name": "note.docx", "mime": "", "size": len(blob), "content": "", "data": _b64(blob)}
            ],
        },
    )
    assert response.status_code == 202, response.text
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    piece = next(item for item in detail["messages"] if item["role"] == "user")["attachments"][0]
    assert piece["extract"] == "docx:xml"
    assert piece["document_id"], "le texte du DOCX doit être indexé"
    items = client.get("/api/v1/documents", params={"q": "Politique interne HORIZON"}).json()["items"]
    assert items, "le texte du DOCX doit être recherchable"


def test_bout_en_bout_un_xlsx_joint_devient_lisible(client):
    blob = _xlsx("Stock", [["Article", "Quantité"], ["Clavier", "12"]])
    sid = client.post("/api/v1/sessions", json={"title": "XLSX"}).json()["id"]
    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "",
            "attachments": [
                {"name": "stock.xlsx", "mime": "", "size": len(blob), "content": "", "data": _b64(blob)}
            ],
        },
    )
    assert response.status_code == 202, response.text
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    piece = next(item for item in detail["messages"] if item["role"] == "user")["attachments"][0]
    assert piece["extract"] == "xlsx:xml"
    items = client.get("/api/v1/documents", params={"q": "Article"}).json()["items"]
    assert items, "le contenu du XLSX doit être recherchable"


# --- Garde-fous : aucun texte résiduel, jamais de faux message ----------------


def test_aucun_texte_residuel_dans_les_reponses(client):
    """Le libellé anglais historique ne doit plus apparaître nulle part."""
    sid = client.post("/api/v1/sessions", json={"title": "résiduel"}).json()["id"]
    for corps in ("Bonjour", "", "   "):
        reponse = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": corps})
        assert "Please review" not in reponse.text
        assert "attached file" not in reponse.text


def test_sans_texte_ni_piece_jointe_le_message_est_refuse(client):
    """Cas limite : on refuse (400) plutôt que d'envoyer un faux texte tout seul."""
    sid = client.post("/api/v1/sessions", json={"title": "vide"}).json()["id"]
    assert client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "   "}).status_code == 400
    assert client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "", "attachments": []}).status_code == 400
