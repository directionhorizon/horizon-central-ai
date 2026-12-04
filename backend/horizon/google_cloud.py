"""Accès Google **hors consentement** : compte de service et clé d'API.

Ce module ouvre les API Google qui ne passent pas par le consentement d'un
utilisateur — donc **sans écran d'avertissement, sans vérification d'application,
sans évaluation de sécurité (CASA)** :

- API Google Cloud : Vision, Document AI, Speech-to-Text, Text-to-Speech, Docs,
  Analytics, Search Console, Cloud Storage, FCM…
- ressources Workspace **partagées** : un dossier Drive, un tableur Sheets, un
  agenda Calendar partagés avec l'adresse du compte de service.

Configuration (variables d'environnement du serveur, jamais dans le dépôt) :

- ``HORIZON_GOOGLE_SA_FILE``    chemin du fichier JSON du compte de service
- ``HORIZON_GOOGLE_SA_JSON``    le même JSON en une ligne (alternative au fichier)
- ``HORIZON_GOOGLE_API_KEY``    clé d'API (API publiques : YouTube, Maps…)
- ``HORIZON_GOOGLE_CLOUD_PROJECT``  projet Google Cloud (Document AI, FCM)
- ``HORIZON_GOOGLE_IMPERSONATE_USER``  adresse Workspace à incarner (délégation
  domain-wide). Sans elle, le compte de service agit pour son propre compte et
  n'atteint que les ressources **partagées avec son adresse**.

Aucun secret n'est journalisé. Les jetons sont mis en cache jusqu'à leur
expiration (1 h côté Google), avec une marge de renouvellement de 60 secondes.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

DEFAULT_TIMEOUT = 30.0
TOKEN_URL = "https://oauth2.googleapis.com/token"

# Limite de débit (HTTP 429) : on réessaie quelques fois avec une attente bornée.
MAX_TENTATIVES = 3
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 8.0

# Jetons de compte de service en cache : {portées triées: {"token", "expires_at"}}
_TOKEN_CACHE: dict[str, dict[str, Any]] = {}


class GoogleCloudError(RuntimeError):
    """Erreur lisible, jamais porteuse de secret."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def service_account_info() -> dict[str, Any]:
    """Fiche du compte de service, depuis le fichier ou la variable d'environnement."""
    brut = _env("HORIZON_GOOGLE_SA_JSON")
    if not brut:
        chemin = _env("HORIZON_GOOGLE_SA_FILE")
        if chemin:
            fichier = Path(chemin).expanduser()
            if not fichier.is_file():
                raise GoogleCloudError(
                    f"Fichier de compte de service introuvable : {fichier}."
                )
            brut = fichier.read_text(encoding="utf-8")
    if not brut:
        raise GoogleCloudError(
            "Compte de service non configuré : définissez HORIZON_GOOGLE_SA_FILE "
            "(chemin du JSON) ou HORIZON_GOOGLE_SA_JSON, puis partagez avec son "
            "adresse le dossier Drive, le tableur ou l'agenda à ouvrir."
        )
    try:
        info = json.loads(brut)
    except json.JSONDecodeError as error:
        raise GoogleCloudError("Compte de service illisible : JSON invalide.") from error
    if not info.get("client_email") or not info.get("private_key"):
        raise GoogleCloudError(
            "Compte de service incomplet : client_email et private_key sont requis."
        )
    return info


def project_id() -> str:
    """Identifiant du projet : variable dédiée, sinon celui du compte de service."""
    explicite = _env("HORIZON_GOOGLE_CLOUD_PROJECT")
    if explicite:
        return explicite
    try:
        return str(service_account_info().get("project_id") or "")
    except GoogleCloudError:
        return ""


def api_key() -> str:
    return _env("HORIZON_GOOGLE_API_KEY")


def impersonate_user() -> str:
    """Adresse Workspace incarnée par le compte de service (délégation domain-wide).

    Renseigner ``HORIZON_GOOGLE_IMPERSONATE_USER`` (ex. ``contact@exemple.com``)
    fait agir le compte de service **au nom de cet utilisateur du domaine** — c'est
    la délégation domain-wide, autorisée **une fois** dans la console Admin Google
    Workspace. Sans cette variable, le compte de service ne voit que les ressources
    qui lui ont été explicitement partagées.
    """
    return _env("HORIZON_GOOGLE_IMPERSONATE_USER")


def cloud_status() -> dict[str, Any]:
    """Ce qui est réellement configuré — pour que l'interface dise la vérité."""
    adresse = ""
    configure = False
    try:
        info = service_account_info()
        configure = True
        adresse = str(info.get("client_email") or "")
    except GoogleCloudError:
        pass
    return {
        "compte_de_service": configure,
        "adresse_compte_de_service": adresse,
        "cle_api": bool(api_key()),
        "projet": project_id(),
        "utilisateur_incarne": impersonate_user(),
    }


def _b64(donnees: bytes) -> str:
    return base64.urlsafe_b64encode(donnees).decode("ascii").rstrip("=")


def _retry_apres_429(response: httpx.Response, tentative: int) -> float:
    """Attente avant nouvelle tentative après une limite de débit (HTTP 429).

    L'en-tête ``Retry-After`` de Google est respecté s'il est présent (borné à
    30 s) ; sinon on applique un backoff exponentiel borné (1 s, 2 s, 4 s… plafonné
    à ``BACKOFF_MAX_S``). Aucun secret n'entre ici.
    """
    brut = (response.headers.get("retry-after") or "").strip()
    if brut:
        try:
            return max(0.0, min(float(brut), 30.0))
        except ValueError:
            pass
    return min(BACKOFF_BASE_S * (2**tentative), BACKOFF_MAX_S)


def sign_jwt(claims: dict[str, Any], private_key_pem: str) -> str:
    """Jeton JWT RS256 signé avec la clé privée du compte de service."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    entete = {"alg": "RS256", "typ": "JWT"}
    entete_b64 = _b64(json.dumps(entete, separators=(",", ":")).encode("utf-8"))
    corps_b64 = _b64(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    a_signer = f"{entete_b64}.{corps_b64}"
    try:
        cle = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"), password=None
        )
    except Exception as error:  # clé illisible : message utile, aucun secret exposé
        raise GoogleCloudError(
            "Clé privée du compte de service illisible (PEM attendu)."
        ) from error
    signature = cle.sign(a_signer.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{a_signer}.{_b64(signature)}"


async def service_account_token(scopes: list[str], *, now: float | None = None) -> str:
    """Jeton d'accès du compte de service pour ces portées (mis en cache)."""
    if not scopes:
        raise GoogleCloudError(
            "Au moins une portée est requise pour un compte de service."
        )
    info = service_account_info()
    instant = time.time() if now is None else now
    portee = " ".join(sorted(scopes))
    incarnation = impersonate_user()
    # L'incarnation fait partie de la clé de cache : deux utilisateurs incarnés
    # portant les mêmes portées ne doivent JAMAIS partager le même jeton.
    cle_cache = f"{incarnation}|{portee}" if incarnation else portee
    en_cache = _TOKEN_CACHE.get(cle_cache)
    if en_cache and float(en_cache["expires_at"]) - 60 > instant:
        return str(en_cache["token"])

    claims = {
        "iss": info["client_email"],
        "scope": portee,
        "aud": TOKEN_URL,
        "iat": int(instant),
        "exp": int(instant) + 3600,
    }
    if incarnation:
        # Délégation domain-wide : Google échange le jeton AU NOM de cet utilisateur.
        claims["sub"] = incarnation
    assertion = sign_jwt(claims, str(info["private_key"]))
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            response = await client.post(
                TOKEN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
    except httpx.HTTPError as error:
        raise GoogleCloudError(f"Google injoignable ({type(error).__name__}).") from error
    if response.status_code >= 400:
        raise GoogleCloudError(
            "Google a refusé le jeton de compte de service (HTTP "
            f"{response.status_code}) : vérifiez que la clé est valide, non révoquée, "
            "et que l'API visée est activée dans le projet."
        )
    charge = response.json()
    token = str(charge.get("access_token") or "").strip()
    if not token:
        raise GoogleCloudError("Réponse Google sans jeton d'accès.")
    _TOKEN_CACHE[cle_cache] = {
        "token": token,
        "expires_at": instant + float(charge.get("expires_in") or 3600),
    }
    return token


async def cloud_request(
    base: str,
    *,
    method: str = "GET",
    path: str = "",
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    content: bytes | None = None,
    content_type: str = "application/json",
    scopes: list[str] | None = None,
    use_api_key: bool = False,
) -> Any:
    """Appel authentifié à une API Google, par compte de service ou clé d'API."""
    url = f"{base.rstrip('/')}/{path.lstrip('/')}" if path else base
    requete = dict(params or {})
    entetes = {"Accept": "application/json"}
    if use_api_key:
        cle = api_key()
        if not cle:
            raise GoogleCloudError(
                "Clé d'API absente : définissez HORIZON_GOOGLE_API_KEY."
            )
        requete["key"] = cle
    else:
        entetes["Authorization"] = (
            f"Bearer {await service_account_token(list(scopes or []))}"
        )

    corps: bytes | None = None
    if content is not None:
        entetes["Content-Type"] = content_type
        corps = content
    elif payload is not None:
        entetes["Content-Type"] = "application/json"
        corps = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            for tentative in range(MAX_TENTATIVES):
                response = await client.request(
                    method.upper(),
                    url,
                    params=requete or None,
                    headers=entetes,
                    content=corps,
                )
                # Limite de débit : nouvelle tentative (le client est réutilisé,
                # donc la connexion TLS n'est pas rétablie à chaque essai).
                if response.status_code == 429 and tentative < MAX_TENTATIVES - 1:
                    await asyncio.sleep(_retry_apres_429(response, tentative))
                    continue
                break
    except httpx.HTTPError as error:
        raise GoogleCloudError(f"Google injoignable ({type(error).__name__}).") from error
    if response.status_code == 429:
        raise GoogleCloudError(
            "Google limite le débit (HTTP 429) malgré les nouvelles tentatives : "
            "réessayez dans quelques instants ou réduisez la cadence."
        )
    if response.status_code in (401, 403):
        adresse = cloud_status()["adresse_compte_de_service"] or "non configurée"
        raise GoogleCloudError(
            f"Google a refusé ({response.status_code}) : l'API est probablement "
            "désactivée dans le projet, ou la ressource n'est pas partagée avec "
            f"l'adresse du compte de service ({adresse})."
        )
    if response.status_code >= 400:
        raise GoogleCloudError(
            f"Google a refusé la requête (HTTP {response.status_code})."
        )
    if response.content and "application/json" in response.headers.get("content-type", ""):
        return response.json()
    return {"text": response.text[:20000]}
