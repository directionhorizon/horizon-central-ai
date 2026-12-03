"""Renouvellement du jeton Google : sans cela, tout mourait au bout d'une heure.

Le `refresh_token` était stocké mais **jamais utilisé** : le jeton d'accès expirant
en ≈1 h, Gmail comme Drive/Sheets/Calendar échouaient ensuite en silence (401).
"""
from __future__ import annotations

import asyncio

import pytest

from horizon import oauth_connectors as oc


class _FausseReponse:
    def __init__(self, status: int, payload: object):
        self.status_code = status
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("pas de JSON")
        return self._payload


class _FauxClient:
    """Remplace `httpx.AsyncClient` : capture l'appel, renvoie une réponse choisie."""

    appels: list[dict] = []
    reponse: object = None

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, url, data=None, **_kwargs):
        type(self).appels.append({"url": url, "data": data or {}})
        return type(self).reponse


@pytest.fixture()
def client_google(monkeypatch):
    monkeypatch.setenv("HORIZON_GOOGLE_CLIENT_ID", "client-de-test")
    monkeypatch.setenv("HORIZON_GOOGLE_CLIENT_SECRET", "secret-de-test")
    _FauxClient.appels = []
    _FauxClient.reponse = _FausseReponse(200, {"access_token": "neuf", "expires_in": 3600})
    monkeypatch.setattr(oc.httpx, "AsyncClient", _FauxClient)
    return _FauxClient


def test_jeton_expire_detecte():
    assert oc.is_token_expired({"stored_at": 1000, "expires_in": 3600}) is True
    assert oc.is_token_expired({"stored_at": 4102444800, "expires_in": 3600}) is False
    # Sans information d'expiration : on ne renouvelle pas à l'aveugle.
    assert oc.is_token_expired({"access_token": "x"}) is False


def test_renouvellement_avec_le_refresh_token(client_google):
    oc.store_secret(
        "session-test",
        "google",
        {
            "access_token": "vieux",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
            "stored_at": 1000,
        },
    )
    resultat = asyncio.run(oc.refresh_access_token("session-test"))

    assert resultat is not None
    assert resultat["access_token"] == "neuf"
    assert resultat["refresh_token"] == "refresh-1", "l'ancien refresh_token est conservé"

    appel = client_google.appels[0]
    assert appel["url"] == "https://oauth2.googleapis.com/token"
    assert appel["data"]["grant_type"] == "refresh_token"
    assert appel["data"]["refresh_token"] == "refresh-1"
    assert appel["data"]["client_id"] == "client-de-test"

    # Le jeton neuf est bien **enregistré** : l'appel suivant ne renouvellera plus.
    enregistre = oc.load_secret("session-test")
    assert enregistre["access_token"] == "neuf"
    assert oc.is_token_expired(enregistre) is False


def test_refus_du_fournisseur_ne_corrompt_pas_la_connexion(client_google, monkeypatch):
    _FauxClient.reponse = _FausseReponse(400, {"error": "invalid_grant"})
    oc.store_secret(
        "session-refusee",
        "google",
        {"access_token": "vieux", "refresh_token": "refresh-2", "expires_in": 3600, "stored_at": 1000},
    )
    assert asyncio.run(oc.refresh_access_token("session-refusee")) is None
    assert oc.load_secret("session-refusee")["access_token"] == "vieux"


def test_aucun_renouvellement_sans_refresh_token(client_google):
    oc.store_secret("session-sans-refresh", "google", {"access_token": "vieux", "expires_in": 3600})
    assert asyncio.run(oc.refresh_access_token("session-sans-refresh")) is None
    assert client_google.appels == [], "aucun appel réseau ne doit être tenté"


def test_fournisseur_sans_endpoint_de_renouvellement(client_google):
    oc.store_secret("session-meta", "meta", {"access_token": "vieux", "refresh_token": "r"})
    assert asyncio.run(oc.refresh_access_token("session-meta")) is None
    assert client_google.appels == []


def test_motif_d_echec_rendu_visible(client_google):
    """Un refus n'est plus SILENCIEUX : la raison exacte est renvoyée (sans secret)."""
    _FauxClient.reponse = _FausseReponse(
        400,
        {"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
    )
    oc.store_secret(
        "session-expiree",
        "google",
        {
            "access_token": "vieux",
            "refresh_token": "refresh-secret-3",
            "expires_in": 3600,
            "stored_at": 1000,
        },
    )
    secret, raison = asyncio.run(oc.refresh_access_token_detailed("session-expiree"))
    assert secret is None
    assert "invalid_grant" in raison
    assert "Testing" in raison                  # explique POURQUOI (app non publiée)
    assert "refresh-secret-3" not in raison     # jamais de secret dans le motif


def test_motif_quand_aucun_refresh_token(client_google):
    oc.store_secret("session-x", "google", {"access_token": "vieux", "expires_in": 3600})
    secret, raison = asyncio.run(oc.refresh_access_token_detailed("session-x"))
    assert secret is None
    assert "reconnexion" in raison.lower()
