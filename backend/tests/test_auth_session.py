"""Session durable du propriétaire : un jeton une fois, puis plus jamais.

Vérifie la mécanique réelle : échange jeton → cookie HttpOnly, session glissante,
révocation, refus sans session, et **fermeture du trou** de la connexion locale
depuis un hôte non-local.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

TOKEN = "jeton-de-test"


@pytest.fixture()
def verrouille(monkeypatch):
    """Instance protégée par un jeton, comme en production."""
    monkeypatch.setenv("HORIZON_ADMIN_TOKEN", TOKEN)
    monkeypatch.delenv("HORIZON_GOOGLE_CLIENT_ID", raising=False)
    return TOKEN


def _deverrouille(client: TestClient, token: str = TOKEN) -> dict:
    response = client.post("/api/v1/auth/session", json={"token": token, "device": "test"})
    assert response.status_code == 200, response.text
    return response.json()


def test_jeton_echange_contre_session_sans_fuite(client, verrouille):
    response = client.post(
        "/api/v1/auth/session", json={"token": verrouille, "device": "poste-test"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["unlocked"] is True
    assert data["mode"] == "unlock"
    assert data["session_id"]

    # Le jeton ne doit apparaître nulle part : ni dans le corps, ni en clair.
    assert verrouille not in response.text
    assert "token" not in data

    # Le cookie est posé, HttpOnly (invisible au JavaScript de la page).
    set_cookie = response.headers.get("set-cookie", "")
    assert "horizon_session" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("samesite", "SameSite")
    assert "Max-Age=" in set_cookie


def test_session_seule_autorise_une_operation_reservee(client, verrouille):
    _deverrouille(client)
    # Plus aucun en-tête : le cookie suffit.
    devices = client.get("/api/v1/auth/devices")
    assert devices.status_code == 200, devices.text
    assert "items" in devices.json()


def test_sans_session_et_sans_jeton_refus(client, verrouille):
    assert client.get("/api/v1/auth/devices").status_code == 401


def test_jeton_incorrect_refuse(client, verrouille):
    refused = client.post("/api/v1/auth/session", json={"token": "mauvais-jeton"})
    assert refused.status_code == 401
    assert client.get("/api/v1/auth/devices").status_code == 401


def test_session_glissante_rafraichie_par_le_cookie(client, verrouille):
    first = _deverrouille(client)
    second = client.post("/api/v1/auth/session", json={})
    assert second.status_code == 200, second.text
    payload = second.json()
    assert payload["mode"] == "refresh"
    assert payload["session_id"] != first["session_id"]
    # L'identité est conservée : c'est le même propriétaire.
    assert payload["email"] == "local-owner"


def test_revocation_ferme_l_appareil(client, verrouille):
    _deverrouille(client)
    assert client.get("/api/v1/auth/devices").status_code == 200
    cleared = client.post("/api/v1/auth/session/clear")
    assert cleared.status_code == 200
    assert cleared.json()["revoked"] is True
    assert client.get("/api/v1/auth/devices").status_code == 401


def test_cookie_secure_hors_hote_local(verrouille):
    """Sur une instance publique, le cookie est `Secure` (jamais en clair)."""
    with TestClient(
        _app(), base_url="https://horizon.exemple.test"
    ) as public:
        response = public.post("/api/v1/auth/session", json={"token": verrouille})
        assert response.status_code == 200, response.text
        set_cookie = response.headers.get("set-cookie", "")
        assert "Secure" in set_cookie
        assert "HttpOnly" in set_cookie


def test_connexion_locale_fermee_pour_un_hote_distant(client, verrouille):
    """Le trou est fermé : plus de session anonyme depuis Internet."""
    with TestClient(_app(), base_url="https://horizon.exemple.test") as public:
        refused = public.post("/api/v1/auth/local", json={"device": "inconnu"})
        assert refused.status_code == 403
    # Mais la machine elle-même garde son accès direct (mode bureau local).
    local = client.post("/api/v1/auth/local", json={"device": "poste"})
    assert local.status_code == 200, local.text


def test_instance_ouverte_uniquement_sur_votre_choix_explicite(client, verrouille, monkeypatch):
    """Le garde-fou est pilotable : `HORIZON_ALLOW_REMOTE_LOCAL_LOGIN=1` l'ouvre.

    Instance volontairement ouverte (aucun jeton, aucun Google à saisir) : c'est
    un choix explicite, jamais un comportement par défaut.
    """
    with TestClient(_app(), base_url="https://horizon.exemple.test") as public:
        assert public.post("/api/v1/auth/local", json={"device": "ferme"}).status_code == 403

    monkeypatch.setenv("HORIZON_ALLOW_REMOTE_LOCAL_LOGIN", "1")
    with TestClient(_app(), base_url="https://horizon.exemple.test") as ouvert:
        reponse = ouvert.post("/api/v1/auth/local", json={"device": "ouvert"})
        assert reponse.status_code == 200, reponse.text
        assert reponse.json()["user"]["email"] == "local-owner"
        # La session obtenue ouvre bien les opérations réservées.
        assert ouvert.get("/api/v1/auth/devices").status_code == 200


def _app():
    import app as app_module

    return app_module.app
