"""Accès Google hors consentement : compte de service et clé d'API.

Cinq preuves, sans aucun réseau :
- le JWT est un vrai RS256, **vérifié** avec la clé publique correspondante ;
- les erreurs sont explicites quand rien n'est configuré (aucun secret exposé) ;
- le jeton est mis en cache : deux appels rapprochés ne font qu'un échange ;
- la **délégation domain-wide** pose ``sub`` (l'utilisateur incarné) — et chaque
  incarnation obtient son **propre** jeton ;
- une limite de débit (**429**) déclenche une reprise bornée, puis une erreur claire.
"""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from horizon import google_cloud


def _cle_de_test() -> tuple[str, object]:
    cle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = cle.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return pem, cle.public_key()


def _decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def test_le_jeton_est_un_vrai_rs256_verifiable():
    pem, publique = _cle_de_test()
    claims = {"iss": "horizon@projet.iam.gserviceaccount.com", "scope": "s", "aud": "a"}
    jeton = google_cloud.sign_jwt(claims, pem)

    entete_b64, corps_b64, signature_b64 = jeton.split(".")
    assert json.loads(_decode(entete_b64)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(_decode(corps_b64)) == claims
    # La signature doit être vérifiable par la clé publique : sinon ce n'est pas du RS256.
    publique.verify(
        _decode(signature_b64),
        f"{entete_b64}.{corps_b64}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_cle_illisible_donne_une_erreur_claire():
    with pytest.raises(google_cloud.GoogleCloudError) as erreur:
        google_cloud.sign_jwt({"iss": "x"}, "ceci-n-est-pas-une-cle")
    assert "illisible" in str(erreur.value)


def test_compte_de_service_non_configure_dit_quoi_faire(monkeypatch):
    monkeypatch.delenv("HORIZON_GOOGLE_SA_JSON", raising=False)
    monkeypatch.delenv("HORIZON_GOOGLE_SA_FILE", raising=False)
    with pytest.raises(google_cloud.GoogleCloudError) as erreur:
        google_cloud.service_account_info()
    message = str(erreur.value)
    assert "HORIZON_GOOGLE_SA_FILE" in message and "HORIZON_GOOGLE_SA_JSON" in message


def test_compte_de_service_lu_depuis_l_environnement(monkeypatch):
    infos = {
        "client_email": "horizon@projet.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n",
        "project_id": "horizon-projet",
    }
    monkeypatch.setenv("HORIZON_GOOGLE_SA_JSON", json.dumps(infos))
    monkeypatch.setenv("HORIZON_GOOGLE_API_KEY", "cle-publique-de-test")
    assert google_cloud.service_account_info()["client_email"] == infos["client_email"]
    statut = google_cloud.cloud_status()
    assert statut["compte_de_service"] is True
    assert statut["adresse_compte_de_service"] == infos["client_email"]
    assert statut["cle_api"] is True
    assert statut["projet"] == "horizon-projet"

class _FauxReponse:
    def __init__(self, charge: dict, status: int = 200):
        self.status_code = status
        self._charge = charge
        self.headers = {"content-type": "application/json"}
        self.content = b"{}"
        self.text = "{}"

    def json(self):
        return self._charge


class _FauxClient:
    """Client HTTP simulé : aucun appel réseau, les requêtes sont capturées."""

    appels: list[dict] = []
    reponse = _FauxReponse({"access_token": "jeton-sa", "expires_in": 3600})
    # Réponses servies dans l'ordre (pour simuler une limite de débit puis un succès).
    file_reponses: list = []

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, url, data=None, **_kwargs):
        _FauxClient.appels.append({"methode": "POST", "url": url, "data": data or {}})
        return _FauxClient.reponse

    async def request(self, method, url, params=None, headers=None, content=None):
        _FauxClient.appels.append(
            {
                "methode": method,
                "url": url,
                "params": params or {},
                "headers": headers or {},
                "content": content,
            }
        )
        if _FauxClient.file_reponses:
            return _FauxClient.file_reponses.pop(0)
        return _FauxClient.reponse


@pytest.fixture()
def compte_de_service(monkeypatch):
    pem, _ = _cle_de_test()
    infos = {
        "client_email": "horizon@projet.iam.gserviceaccount.com",
        "private_key": pem,
        "project_id": "horizon-projet",
    }
    monkeypatch.setenv("HORIZON_GOOGLE_SA_JSON", json.dumps(infos))
    monkeypatch.delenv("HORIZON_GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(google_cloud.httpx, "AsyncClient", _FauxClient)
    google_cloud._TOKEN_CACHE.clear()
    _FauxClient.appels = []
    _FauxClient.file_reponses = []
    _FauxClient.reponse = _FauxReponse({"access_token": "jeton-sa", "expires_in": 3600})
    return infos


def test_le_jeton_de_compte_de_service_est_mis_en_cache(compte_de_service):
    premier = asyncio.run(google_cloud.service_account_token(["scope-a"]))
    second = asyncio.run(google_cloud.service_account_token(["scope-a"]))
    assert premier == second == "jeton-sa"
    echanges = [appel for appel in _FauxClient.appels if appel["methode"] == "POST"]
    assert len(echanges) == 1, "le second appel doit venir du cache"
    assert echanges[0]["url"] == google_cloud.TOKEN_URL
    assert echanges[0]["data"]["grant_type"].endswith("jwt-bearer")


def test_cloud_request_signe_l_appel_pour_le_compte_de_service(compte_de_service):
    charge = asyncio.run(
        google_cloud.cloud_request(
            "https://vision.googleapis.com",
            method="POST",
            path="v1/images:annotate",
            payload={"requests": []},
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
    )
    assert charge == {"access_token": "jeton-sa", "expires_in": 3600}
    appel = _FauxClient.appels[-1]
    assert appel["methode"] == "POST"
    assert appel["url"] == "https://vision.googleapis.com/v1/images:annotate"
    assert appel["headers"]["Authorization"] == "Bearer jeton-sa"
    assert '"requests"' in appel["content"].decode("utf-8")


def test_cloud_request_par_cle_d_api_et_erreur_si_absente(monkeypatch):
    monkeypatch.delenv("HORIZON_GOOGLE_API_KEY", raising=False)
    with pytest.raises(google_cloud.GoogleCloudError) as erreur:
        asyncio.run(
            google_cloud.cloud_request(
                "https://www.googleapis.com/youtube/v3", path="videos", use_api_key=True
            )
        )
    assert "HORIZON_GOOGLE_API_KEY" in str(erreur.value)

    monkeypatch.setenv("HORIZON_GOOGLE_API_KEY", "cle-publique")
    monkeypatch.setattr(google_cloud.httpx, "AsyncClient", _FauxClient)
    _FauxClient.appels = []
    asyncio.run(
        google_cloud.cloud_request(
            "https://www.googleapis.com/youtube/v3",
            path="videos",
            params={"part": "statistics"},
            use_api_key=True,
        )
    )
    appel = _FauxClient.appels[-1]
    assert appel["params"]["key"] == "cle-publique"
    assert "Authorization" not in appel["headers"]


def test_impersonate_user_et_statut(monkeypatch):
    """L'utilisateur incarné est lu depuis l'environnement et exposé sans secret."""
    monkeypatch.delenv("HORIZON_GOOGLE_IMPERSONATE_USER", raising=False)
    assert google_cloud.impersonate_user() == ""
    monkeypatch.setenv("HORIZON_GOOGLE_IMPERSONATE_USER", "contact@exemple.com")
    assert google_cloud.impersonate_user() == "contact@exemple.com"
    assert google_cloud.cloud_status()["utilisateur_incarne"] == "contact@exemple.com"


def _claims_du_dernier_echange() -> dict:
    echange = [appel for appel in _FauxClient.appels if appel["methode"] == "POST"][-1]
    return json.loads(_decode(echange["data"]["assertion"].split(".")[1]))


def test_le_jeton_incarne_l_utilisateur_du_domaine(compte_de_service, monkeypatch):
    """Délégation domain-wide : le JWT porte ``sub`` = utilisateur incarné."""
    monkeypatch.setenv("HORIZON_GOOGLE_IMPERSONATE_USER", "contact@exemple.com")
    google_cloud._TOKEN_CACHE.clear()
    asyncio.run(google_cloud.service_account_token(["scope-a"]))
    claims = _claims_du_dernier_echange()
    assert claims["sub"] == "contact@exemple.com"
    assert claims["iss"] == compte_de_service["client_email"]


def test_sans_delegation_le_jeton_ne_porte_pas_de_sub(compte_de_service, monkeypatch):
    monkeypatch.delenv("HORIZON_GOOGLE_IMPERSONATE_USER", raising=False)
    google_cloud._TOKEN_CACHE.clear()
    asyncio.run(google_cloud.service_account_token(["scope-a"]))
    assert "sub" not in _claims_du_dernier_echange()


def test_deux_incarnations_ne_partagent_pas_le_jeton(compte_de_service, monkeypatch):
    monkeypatch.setattr(google_cloud, "BACKOFF_BASE_S", 0.0)
    google_cloud._TOKEN_CACHE.clear()
    monkeypatch.setenv("HORIZON_GOOGLE_IMPERSONATE_USER", "a@exemple.com")
    asyncio.run(google_cloud.service_account_token(["scope-a"]))
    monkeypatch.setenv("HORIZON_GOOGLE_IMPERSONATE_USER", "b@exemple.com")
    asyncio.run(google_cloud.service_account_token(["scope-a"]))
    echanges = [appel for appel in _FauxClient.appels if appel["methode"] == "POST"]
    assert len(echanges) == 2, "chaque incarnation doit obtenir son propre jeton"


def test_delai_de_reprise_respecte_retry_after():
    avec_entete = _FauxReponse({}, status=429)
    avec_entete.headers = {"retry-after": "3"}
    assert google_cloud._retry_apres_429(avec_entete, 0) == 3.0
    borne = _FauxReponse({}, status=429)
    borne.headers = {"retry-after": "600"}
    assert google_cloud._retry_apres_429(borne, 0) == 30.0
    sans_entete = _FauxReponse({}, status=429)
    assert google_cloud._retry_apres_429(sans_entete, 0) == google_cloud.BACKOFF_BASE_S
    assert google_cloud._retry_apres_429(sans_entete, 9) == google_cloud.BACKOFF_MAX_S


def test_cloud_request_reessaie_apres_une_limite_de_debit(compte_de_service, monkeypatch):
    """Deux 429 puis un succès : l'appel aboutit sans intervention."""
    monkeypatch.setattr(google_cloud, "BACKOFF_BASE_S", 0.0)
    _FauxClient.file_reponses = [
        _FauxReponse({}, status=429),
        _FauxReponse({}, status=429),
        _FauxReponse({"ok": True}),
    ]
    charge = asyncio.run(
        google_cloud.cloud_request("https://exemple.test", path="x", scopes=["s"])
    )
    assert charge == {"ok": True}
    appels_api = [appel for appel in _FauxClient.appels if appel["methode"] == "GET"]
    assert len(appels_api) == 3, "deux 429 puis un succès : trois appels à l'API"


def test_limite_de_debit_persistante_donne_une_erreur_claire(compte_de_service, monkeypatch):
    monkeypatch.setattr(google_cloud, "BACKOFF_BASE_S", 0.0)
    _FauxClient.file_reponses = [
        _FauxReponse({}, status=429) for _ in range(google_cloud.MAX_TENTATIVES)
    ]
    with pytest.raises(google_cloud.GoogleCloudError) as erreur:
        asyncio.run(
            google_cloud.cloud_request("https://exemple.test", path="x", scopes=["s"])
        )
    assert "429" in str(erreur.value)
    appels_api = [appel for appel in _FauxClient.appels if appel["methode"] == "GET"]
    assert len(appels_api) == google_cloud.MAX_TENTATIVES
