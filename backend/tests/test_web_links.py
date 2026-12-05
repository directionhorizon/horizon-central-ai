"""Lecture du contenu EN LIGNE référencé par une pièce jointe.

Aucun accès réseau et aucun DNS réels : le client HTTP **et** la résolution de
noms sont simulés. On prouve deux choses indissociables :

- HORIZON **lit** bien la page derrière un lien (son titre, son texte) ;
- les garde-fous **refusent** les adresses internes (protection SSRF), y compris
  après une redirection.
"""
from __future__ import annotations

import asyncio
import base64
import io

import pytest

from horizon import extraction, web_links


# --- Doubles de test ---------------------------------------------------------


class _Reponse:
    def __init__(
        self,
        texte: str = "<html><head><title>Page de test</title></head>"
        "<body><h1>Bonjour</h1><p>Contenu réel de la page.</p></body></html>",
        statut: int = 200,
        url: str | None = None,
    ) -> None:
        self.text = texte
        self.status_code = statut
        self.headers = {"content-type": "text/html; charset=utf-8"}
        # ``None`` = le client simulé mettra l'URL réellement demandée (comme httpx).
        self.url = url


class _Client:
    """Client HTTP simulé : file de réponses, aucun paquet émis."""

    reponses: list = []
    urls: list = []

    def __init__(self, **_kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url):
        _Client.urls.append(str(url))
        reponse = _Client.reponses.pop(0) if _Client.reponses else _Reponse()
        if reponse.url is None:
            reponse.url = str(url)
        return reponse


@pytest.fixture()
def http_simule(monkeypatch):
    """Remplace, **dans web_links uniquement**, le client HTTP et la résolution DNS.

    On ne patche JAMAIS ``httpx`` globalement : l'appel au modèle qui suit dans le
    même test utilise aussi ``httpx.AsyncClient`` — c'est exactement ce qui a fait
    échouer la CI (`AttributeError: '_Client' object has no attribute 'post'`).
    """
    monkeypatch.setattr(web_links, "_client", lambda: _Client())
    monkeypatch.setattr(web_links, "_resoudre", lambda _nom: ["93.184.216.34"])  # IP publique
    _Client.reponses = []
    _Client.urls = []
    return _Client


@pytest.fixture()
def dns_prive(monkeypatch):
    """Résout tout nom d'hôte vers le réseau privé : simule un document piégé."""
    monkeypatch.setattr(web_links, "_resoudre", lambda _nom: ["10.0.0.5"])


@pytest.fixture()
def modele_simule(monkeypatch):
    """Le modèle est simulé : ces tests ne dépendent d'aucun fournisseur configuré."""
    from horizon import llm

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        return {
            "content": "ok",
            "tool_calls": [],
            "model": model or "m",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {},
        }

    monkeypatch.setattr(llm, "chat", _chat)


# --- Reconnaissance des URL --------------------------------------------------


def test_urls_dans_texte_nettoie_et_dedoublonne():
    texte = (
        "Voir https://exemple.test/rapport, puis https://exemple.test/rapport "
        "et aussi http://autre.test/page?x=1. Fin."
    )
    assert web_links.urls_dans_texte(texte) == [
        "https://exemple.test/rapport",
        "http://autre.test/page?x=1",
    ]


def test_urls_dans_texte_sans_url():
    assert web_links.urls_dans_texte("aucun lien ici") == []


def test_urls_sans_schema_sont_reconnues_et_completees():
    """Défaut réel : un catalogue écrit `www.exemple.com/…`, sans `https://`.

    Ces liens étaient **purement invisibles** — le modèle ne voyait que les
    intitulés des formations, jamais les adresses. Le schéma manquant est ajouté
    pour que la lecture en ligne fonctionne.
    """
    assert web_links.urls_dans_texte("Voir www.exemple.com/formation") == [
        "https://www.exemple.com/formation",
    ]
    assert web_links.urls_dans_texte("Inscription sur exemple.com/formation") == [
        "https://exemple.com/formation",
    ]
    assert web_links.urls_dans_texte("Contact : www.exemple.co.uk/contact") == [
        "https://www.exemple.co.uk/contact",
    ]
    # `www.` sans chemin reste un site : on l'accepte.
    assert web_links.urls_dans_texte("www.exemple.com") == ["https://www.exemple.com"]


def test_url_coupee_par_la_mise_en_page_est_recollée():
    """Un PDF coupe souvent une URL : « …/formation- » puis un saut de ligne."""
    texte = "Programme : https://exemple.test/formation-\ngratuite-et-certifiante"
    assert web_links.urls_dans_texte(texte) == [
        "https://exemple.test/formation-gratuite-et-certifiante",
    ]


def test_aucun_faux_positif_sur_du_texte_ordinaire():
    """Ouvrir la détection aux URL sans schéma ne doit PAS transformer tout en lien.

    Sans liste blanche d'extensions, « rapport.pdf », « version.fr » ou
    « M. Dupont/France » deviendraient des sites à télécharger — du bruit, et des
    requêtes inutiles vers l'extérieur.
    """
    for texte in (
        "Le rapport.pdf est prêt",
        "La version.fr du logiciel",
        "M. Dupont/France",
        "Le dossier 2024/2025",
        "Fichier script.php en erreur",
    ):
        assert web_links.urls_dans_texte(texte) == [], texte


def test_le_plafond_de_liens_laisse_passer_un_catalogue():
    """Un catalogue de formations dépasse 3 liens : le plafond ne doit pas l'amputer."""
    assert web_links.MAX_LIENS >= 8


# --- Garde-fous SSRF ---------------------------------------------------------


def test_verifier_refuse_les_schemas_non_http():
    for url in ("ftp://exemple.test/x", "file:///etc/passwd", "javascript:alert(1)", "pas-une-url"):
        with pytest.raises(web_links.WebLinkError):
            web_links.verifier(url)


def test_verifier_refuse_les_adresses_internes():
    """Le cœur de la protection : un document ne doit pas viser l'intérieur."""
    for url in (
        "http://127.0.0.1:8000/api/v1/projects",
        "https://127.0.0.1/secret",
        "http://localhost/admin",
        "http://10.0.0.5/x",
        "http://192.168.1.10/x",
        "http://172.16.4.4/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:9000/x",
        "http://0.0.0.0/x",
    ):
        with pytest.raises(web_links.WebLinkError) as erreur:
            web_links.verifier(url)
        assert "interne" in str(erreur.value)


def test_verifier_refuse_un_nom_qui_resout_vers_le_prive(dns_prive):
    """Même avec un joli nom de domaine, la destination compte."""
    with pytest.raises(web_links.WebLinkError):
        web_links.verifier("https://intranet.exemple.test/page")


def test_verifier_accepte_une_adresse_publique(http_simule):
    assert (
        web_links.verifier("https://exemple.test/page?q=1")
        == "https://exemple.test/page?q=1"
    )


# --- Lecture d'une page ------------------------------------------------------


def test_lire_page_extrait_le_texte(http_simule):
    page = asyncio.run(web_links.lire_page("https://exemple.test/page"))
    assert page["statut"] == 200
    assert page["titre"] == "Page de test"
    assert "Contenu réel de la page." in page["texte"]
    assert "<h1>" not in page["texte"], "le HTML ne doit pas rester dans le texte"


def test_lire_page_refuse_une_redirection_vers_l_interne(http_simule):
    """La destination FINALE est re-vérifiée : une redirection piégée est bloquée."""
    http_simule.reponses = [_Reponse(url="http://127.0.0.1:8000/api/v1/health")]
    with pytest.raises(web_links.WebLinkError) as erreur:
        asyncio.run(web_links.lire_page("https://exemple.test/redirection"))
    assert "Redirection refusée" in str(erreur.value)


def test_lire_page_refuse_une_erreur_http(http_simule):
    http_simule.reponses = [_Reponse(statut=404)]
    with pytest.raises(web_links.WebLinkError) as erreur:
        asyncio.run(web_links.lire_page("https://exemple.test/absent"))
    assert "404" in str(erreur.value)


def test_lire_liens_continue_malgre_un_echec(http_simule):
    http_simule.reponses = [_Reponse(statut=500), _Reponse()]
    pages = asyncio.run(
        web_links.lire_liens(["https://exemple.test/casse", "https://exemple.test/ok"])
    )
    assert len(pages) == 2
    assert pages[0]["texte"] == "" and "500" in pages[0]["detail"]
    assert "Contenu réel" in pages[1]["texte"]


def test_lire_liens_ne_part_jamais_vers_l_interne(http_simule):
    pages = asyncio.run(web_links.lire_liens(["http://127.0.0.1:8000/api/v1/projects"]))
    assert pages[0]["texte"] == ""
    assert "interne" in pages[0]["detail"]
    assert http_simule.urls == [], "aucune requête ne doit partir vers l'interne"


def test_lire_liens_desactive_par_variable(http_simule, monkeypatch):
    monkeypatch.setenv(web_links.ENV_SWITCH, "0")
    pages = asyncio.run(web_links.lire_liens(["https://exemple.test/page"]))
    assert pages[0]["detail"].startswith("lecture en ligne désactivée")
    assert http_simule.urls == []


def test_lire_liens_borne_le_nombre(http_simule):
    urls = [f"https://exemple.test/p{index}" for index in range(10)]
    assert len(asyncio.run(web_links.lire_liens(urls))) == web_links.MAX_LIENS


def test_bloc_prompt_etiquete_comme_donnee():
    bloc = web_links.bloc_prompt(
        [{"url": "https://exemple.test/x", "titre": "T", "texte": "contenu", "statut": 200}]
    )
    assert "DONNÉE externe" in bloc
    assert "https://exemple.test/x" in bloc and "contenu" in bloc


def test_bloc_prompt_vide_si_rien_de_lu():
    assert web_links.bloc_prompt([{"url": "u", "texte": "", "statut": None}]) == ""


# --- Les liens d'un PDF sont remontés puis lus -------------------------------


def _pdf_avec_lien(url: str, texte: str = "Voir le rapport") -> bytes:
    """Construit un PDF VALIDE contenant un texte ET une annotation ``/Link``."""
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    font = DictionaryObject()
    font[NameObject("/Type")] = NameObject("/Font")
    font[NameObject("/Subtype")] = NameObject("/Type1")
    font[NameObject("/BaseFont")] = NameObject("/Helvetica")
    fonts = DictionaryObject()
    fonts[NameObject("/F1")] = writer._add_object(font)
    ressources = DictionaryObject()
    ressources[NameObject("/Font")] = fonts
    page[NameObject("/Resources")] = ressources
    flux = DecodedStreamObject()
    flux.set_data(f"BT /F1 14 Tf 20 150 Td ({texte}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(flux)

    annotation = DictionaryObject()
    annotation[NameObject("/Type")] = NameObject("/Annot")
    annotation[NameObject("/Subtype")] = NameObject("/Link")
    annotation[NameObject("/Rect")] = ArrayObject(
        [NumberObject(20), NumberObject(145), NumberObject(200), NumberObject(160)]
    )
    action = DictionaryObject()
    action[NameObject("/S")] = NameObject("/URI")
    action[NameObject("/URI")] = TextStringObject(url)
    annotation[NameObject("/A")] = action
    page[NameObject("/Annots")] = ArrayObject([writer._add_object(annotation)])

    tampon = io.BytesIO()
    writer.write(tampon)
    return tampon.getvalue()


def test_extract_pdf_remonte_les_liens_des_annotations():
    resultat = extraction.extract_pdf(_pdf_avec_lien("https://exemple.test/rapport-annuel"))
    assert "Voir le rapport" in resultat["text"]
    assert resultat["links"] == ["https://exemple.test/rapport-annuel"]
    assert "1 lien(s) web détecté(s)" in resultat["detail"]


def test_bout_en_bout_un_pdf_avec_lien_est_lu(client, http_simule, modele_simule):
    """Le cas demandé : le PDF ne contient qu'un LIEN, et HORIZON lit la page."""
    pdf = _pdf_avec_lien("https://exemple.test/rapport-annuel")
    sid = client.post("/api/v1/sessions", json={"title": "PDF lien"}).json()["id"]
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
                    "data": base64.b64encode(pdf).decode("ascii"),
                }
            ],
        },
    )
    assert response.status_code == 202, response.text
    # La source de vérité est l'HISTORIQUE (comme l'interface, qui le relit après envoi).
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    utilisateur = next(item for item in detail["messages"] if item["role"] == "user")
    piece = utilisateur["attachments"][0]
    assert piece["links"], "le lien du PDF doit être remonté"
    assert piece["links"][0]["url"] == "https://exemple.test/rapport-annuel"
    assert piece["links"][0]["statut"] == 200
    # Le contenu de la page est indexé : donc réellement lu, et cherchable.
    items = client.get(
        "/api/v1/documents", params={"q": "Contenu réel de la page"}
    ).json()["items"]
    assert items, "le texte lu en ligne doit être versé dans la mémoire"


def test_bout_en_bout_un_pdf_piege_est_bloque(client, http_simule, modele_simule):
    """Un PDF qui pointe vers l'intérieur du serveur ne déclenche AUCUN appel."""
    pdf = _pdf_avec_lien("http://127.0.0.1:8000/api/v1/projects")
    sid = client.post("/api/v1/sessions", json={"title": "PDF piégé"}).json()["id"]
    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "",
            "attachments": [
                {
                    "name": "piege.pdf",
                    "mime": "application/pdf",
                    "size": len(pdf),
                    "content": "",
                    "data": base64.b64encode(pdf).decode("ascii"),
                }
            ],
        },
    )
    assert response.status_code == 202, response.text
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    utilisateur = next(item for item in detail["messages"] if item["role"] == "user")
    piece = utilisateur["attachments"][0]
    assert piece["links"][0]["statut"] is None
    assert "interne" in piece["links"][0]["detail"]
    assert http_simule.urls == [], "aucune requête ne doit partir vers l'interne"
