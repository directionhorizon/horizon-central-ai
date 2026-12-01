"""Pages légales publiques : accessibles sans session, même quand un jeton est configuré.

Google exige une URL de politique de confidentialité consultable par un relecteur :
elle ne doit dépendre d'aucune authentification.
"""
from __future__ import annotations


def test_privacy_est_publique_et_complete(client, monkeypatch):
    # Un jeton est configuré : la page doit rester accessible SANS session.
    monkeypatch.setenv("HORIZON_ADMIN_TOKEN", "jeton-de-test")
    reponse = client.get("/privacy")
    assert reponse.status_code == 200
    assert "text/html" in reponse.headers["content-type"]
    page = reponse.text

    assert "Politique de confidentialité" in page
    assert "HORIZON CENTRAL AI" in page
    # Exigence Google explicite (Limited Use).
    assert "Google API Services User Data Policy" in page
    assert "Limited Use requirements" in page
    # Chaque portée réellement utilisée est déclarée.
    for scope in ("gmail.send", "drive.file", "spreadsheets", "calendar.events", "youtube.readonly"):
        assert scope in page, scope
    # Aucune ressource distante (règle offline-first du projet).
    assert "<script" not in page
    assert "http://" not in page.replace("http://www.w3.org", "")


def test_terms_est_publique_et_renvoie_vers_la_confidentialite(client):
    reponse = client.get("/terms")
    assert reponse.status_code == 200
    assert "Conditions d'utilisation" in reponse.text
    assert 'href="/privacy"' in reponse.text


def test_les_pages_ne_sont_pas_dans_le_schema_api(client):
    """Elles ne polluent pas le contrat d'API : ce sont des pages, pas des routes d'API."""
    chemins = client.get("/openapi.json").json()["paths"]
    assert "/privacy" not in chemins
    assert "/terms" not in chemins
