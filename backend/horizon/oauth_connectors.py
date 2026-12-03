"""Connexion AUTOMATIQUE des réseaux sociaux par OAuth (Meta, TikTok).

Aucun jeton n'est saisi à la main : l'utilisateur autorise une fois dans son
navigateur, le jeton est récupéré, stocké dans un fichier local (jamais en base,
jamais exposé par l'API, jamais journalisé) puis réutilisé par les mains.

Important : Facebook/Instagram utilisent **OAuth Meta** et TikTok **OAuth TikTok**
(Login Kit). Google ne sert pas à ces plateformes.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from .db import DB_PATH

TIMEOUT_S = 20.0
GRAPH = "https://graph.facebook.com/v21.0"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"

def provider_scope(cfg: dict[str, Any]) -> str:
    """Scopes d'un fournisseur, **élargissables par variable d'environnement**.

    Permet d'ajouter des capacités à un fournisseur déjà branché (exemple Google :
    Gmail + Drive + Sheets + Calendar + YouTube) **sans** créer un nouveau client
    OAuth ni une nouvelle URL de redirection : une seule autorisation, une seule
    connexion, plusieurs capacités.

    La valeur du code reste le défaut : aucun élargissement silencieux.
    """
    env_name = str(cfg.get("scope_env") or "").strip()
    override = _env(env_name) if env_name else ""
    return override or str(cfg.get("scope") or "")


PROVIDERS: dict[str, dict[str, Any]] = {
    "meta": {
        "label": "Facebook / Instagram (Meta)",
        "authorize_url": "https://www.facebook.com/v21.0/dialog/oauth",
        "client_id_env": "HORIZON_META_APP_ID",
        "client_secret_env": "HORIZON_META_APP_SECRET",
        "redirect_env": "HORIZON_META_REDIRECT_URI",
        "scope": (
            "pages_show_list,pages_manage_posts,pages_read_engagement,"
            "instagram_basic,instagram_content_publish"
        ),
        "scope_env": "HORIZON_META_SCOPES",
    },
    "tiktok": {
        "label": "TikTok",
        "authorize_url": "https://www.tiktok.com/v2/auth/authorize/",
        "client_id_env": "HORIZON_TIKTOK_CLIENT_KEY",
        "client_secret_env": "HORIZON_TIKTOK_CLIENT_SECRET",
        "redirect_env": "HORIZON_TIKTOK_REDIRECT_URI",
        "scope": "user.info.basic,video.publish",
        "scope_env": "HORIZON_TIKTOK_SCOPES",
    },
    "linkedin": {
        "label": "LinkedIn (pages organisation)",
        "authorize_url": "https://www.linkedin.com/oauth/v2/authorization",
        "client_id_env": "HORIZON_LINKEDIN_CLIENT_ID",
        "client_secret_env": "HORIZON_LINKEDIN_CLIENT_SECRET",
        "redirect_env": "HORIZON_LINKEDIN_REDIRECT_URI",
        # API n°1 — Gestion de communauté : lire (**r**) et publier (**w**) pour la
        # page organisation (publications, commentaires, statistiques).
        # API n°2 — Portabilité des pages (**r_dma_admin_pages_content**) : à AJOUTER
        # via HORIZON_LINKEDIN_SCOPES **quand LinkedIn l'aura approuvée**. Tant qu'un
        # scope n'est pas approuvé, LinkedIn refuse TOUTE l'autorisation
        # (invalid_scope_error) : on ne demande donc que le produit validé.
        # Les scopes LinkedIn sont séparés par des ESPACES.
        "scope": "r_organization_social w_organization_social",
        "scope_env": "HORIZON_LINKEDIN_SCOPES",
    },
    "google": {
        "label": "Google (Gmail, Drive, Sheets, Calendar, YouTube)",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "client_id_env": "HORIZON_GOOGLE_CLIENT_ID",
        "client_secret_env": "HORIZON_GOOGLE_CLIENT_SECRET",
        "redirect_env": "HORIZON_GOOGLE_REDIRECT_URI",
        # Défaut : le pack Google complet (Gmail + Drive + Sheets + Calendar +
        # YouTube + Business Profile). Comme un élargissement REMPLACE le défaut
        # (il ne le cumule pas), gmail.send est répété ci-dessous — sans quoi
        # l'envoi d'e-mail cesserait de fonctionner (vérifié par test).
        # HORIZON_GOOGLE_SCOPES reste prioritaire pour restreindre ou étendre,
        # sans créer de nouveau client ni de nouvelle URL de redirection.
        "scope": (
            "https://www.googleapis.com/auth/gmail.send "
            "https://www.googleapis.com/auth/drive.file "
            "https://www.googleapis.com/auth/spreadsheets "
            "https://www.googleapis.com/auth/calendar.events "
            "https://www.googleapis.com/auth/youtube.readonly "
            "https://www.googleapis.com/auth/business.manage"
        ),
        "scope_env": "HORIZON_GOOGLE_SCOPES",
        "extra": {"access_type": "offline", "prompt": "consent"},
    },
}


class OAuthError(RuntimeError):
    """Erreur de connexion OAuth, message lisible et sans secret."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def new_state() -> str:
    return secrets.token_urlsafe(24)


def secret_store_path() -> Path:
    return DB_PATH.parent / "connector_secrets.json"


def _load_store() -> dict[str, Any]:
    path = secret_store_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_store(store: dict[str, Any]) -> None:
    path = secret_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def store_secret(integration_id: str, provider: str, payload: dict[str, Any]) -> None:
    store = _load_store()
    store[integration_id] = {
        "provider": provider,
        "stored_at": int(time.time()),
        **payload,
    }
    _save_store(store)


def load_secret(integration_id: str) -> dict[str, Any] | None:
    return _load_store().get(integration_id)


def provider_status() -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, cfg in PROVIDERS.items():
        result[key] = {
            "label": cfg["label"],
            "configured": bool(_env(cfg["client_id_env"]) and _env(cfg["client_secret_env"])),
            "redirect_uri": _env(cfg["redirect_env"]),
            "scope": provider_scope(cfg),
        }
    return result


def build_authorize_url(provider: str, state: str) -> str:
    cfg = PROVIDERS.get(provider)
    if cfg is None:
        raise OAuthError("Fournisseur OAuth inconnu.")
    client_id = _env(cfg["client_id_env"])
    redirect = _env(cfg["redirect_env"])
    if not client_id or not redirect:
        raise OAuthError(f"{cfg['label']} n'est pas configuré (app et URL de redirection).")
    params = {
        "client_id": client_id,
        "redirect_uri": redirect,
        "state": state,
        "scope": provider_scope(cfg),
        "response_type": "code",
    }
    params.update(cfg.get("extra") or {})
    # `quote_via=quote` : les espaces deviennent %20 (et non +). LinkedIn exige
    # cette forme pour les scopes séparés par des espaces ; Google/Meta/TikTok
    # l'acceptent également.
    return f"{cfg['authorize_url']}?{urlencode(params, quote_via=quote)}"


async def exchange_code(provider: str, code: str) -> dict[str, Any]:
    """Échange le code d'autorisation contre un jeton (appel réseau réel)."""
    cfg = PROVIDERS.get(provider)
    if cfg is None:
        raise OAuthError("Fournisseur OAuth inconnu.")
    client_id = _env(cfg["client_id_env"])
    client_secret = _env(cfg["client_secret_env"])
    redirect = _env(cfg["redirect_env"])
    if not client_id or not client_secret or not redirect:
        raise OAuthError(f"{cfg['label']} n'est pas configuré.")
    if not code:
        raise OAuthError("Code d'autorisation manquant.")
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
        if provider == "meta":
            response = await client.get(
                f"{GRAPH}/oauth/access_token",
                params={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect,
                    "code": code,
                },
            )
        elif provider == "google":
            response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect,
                    "grant_type": "authorization_code",
                },
            )
        elif provider == "linkedin":
            response = await client.post(
                "https://www.linkedin.com/oauth/v2/accessToken",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        else:
            response = await client.post(
                TIKTOK_TOKEN_URL,
                data={
                    "client_key": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect,
                },
            )
    if response.status_code >= 400:
        raise OAuthError(f"{cfg['label']} a refusé l'échange (HTTP {response.status_code}).")
    data = response.json()
    token = data.get("access_token")
    if not token:
        raise OAuthError(f"{cfg['label']} n'a pas renvoyé de jeton.")
    return {
        "access_token": token,
        "refresh_token": data.get("refresh_token"),
        "expires_in": data.get("expires_in"),
        "open_id": data.get("open_id"),
    }


#: Endpoints de renouvellement (le jeton d'accès expire en ~1 h chez Google,
#: ~60 jours chez LinkedIn ; le refresh_token permet un renouvellement silencieux).
TOKEN_ENDPOINTS = {
    "google": "https://oauth2.googleapis.com/token",
    "linkedin": "https://www.linkedin.com/oauth/v2/accessToken",
}


def is_token_expired(secret: dict[str, Any] | None, *, margin_s: int = 120) -> bool:
    """Vrai si le jeton d'accès est expiré (ou sur le point de l'être).

    Sans information d'expiration, on renvoie **faux** : on ne renouvelle pas à
    l'aveugle, on tente l'appel et l'erreur réelle remonte s'il est refusé.
    """
    if not isinstance(secret, dict):
        return False
    try:
        stored_at = int(secret.get("stored_at") or 0)
        expires_in = int(secret.get("expires_in") or 0)
    except (TypeError, ValueError):
        return False
    if not stored_at or not expires_in:
        return False
    return time.time() >= (stored_at + expires_in - margin_s)


async def refresh_access_token_detailed(
    integration_id: str,
) -> tuple[dict[str, Any] | None, str]:
    """Renouvelle le jeton ET renvoie le **motif d'échec** (jamais silencieux).

    Renvoie `(connexion_mise_a_jour, "")` en cas de succès, ou `(None, raison)`
    avec une raison lisible (sans aucun secret). C'est ce qui permet à l'appelant
    de marquer la fiche « expirée » et d'expliquer QUOI FAIRE, au lieu d'échouer
    en silence.
    """
    secret = load_secret(integration_id)
    if not isinstance(secret, dict):
        return None, "connexion inconnue (aucun secret enregistré)."
    provider = str(secret.get("provider") or "")
    cfg = PROVIDERS.get(provider)
    endpoint = TOKEN_ENDPOINTS.get(provider)
    refresh = str(secret.get("refresh_token") or "").strip()
    if cfg is None or not endpoint:
        return None, f"fournisseur « {provider or '?'} » non pris en charge pour le renouvellement."
    if not refresh:
        return None, "aucun refresh_token enregistré : une reconnexion est nécessaire."
    client_id = _env(cfg["client_id_env"])
    client_secret = _env(cfg["client_secret_env"])
    if not client_id or not client_secret:
        return None, (
            f"identifiants OAuth absents côté serveur ({cfg['client_id_env']} / "
            f"{cfg['client_secret_env']})."
        )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                endpoint,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh,
                },
            )
    except httpx.HTTPError as error:
        return None, f"réseau injoignable ({type(error).__name__})."
    if response.status_code >= 400:
        detail = ""
        try:
            data = response.json()
            if isinstance(data, dict):
                code = str(data.get("error") or "").strip()
                desc = str(data.get("error_description") or "").strip()
                detail = " : ".join(part for part in (code, desc) if part)
        except ValueError:
            detail = ""
        detail = detail or f"HTTP {response.status_code}"
        if "invalid_grant" in detail:
            detail += (
                " (autorisation expirée ou révoquée — c'est le cas des applications "
                "Google Cloud laissées en statut « Testing » : le refresh_token y "
                "expire au bout de 7 jours)"
            )
        return None, detail
    try:
        data = response.json()
    except ValueError:
        return None, "réponse du fournisseur illisible."
    token = str(data.get("access_token") or "").strip()
    if not token:
        return None, "le fournisseur n'a pas renvoyé de jeton d'accès."
    # Google ne renvoie pas toujours un nouveau refresh_token : on conserve l'ancien.
    store_secret(
        integration_id,
        provider,
        {
            "access_token": token,
            "refresh_token": refresh,
            "expires_in": data.get("expires_in"),
        },
    )
    return load_secret(integration_id), ""


async def refresh_access_token(integration_id: str) -> dict[str, Any] | None:
    """Renouvelle le jeton d'accès d'une connexion OAuth avec son `refresh_token`.

    Renvoie la connexion **mise à jour** (et l'enregistre), ou `None` si le
    renouvellement n'est pas possible (pas de `refresh_token`, client absent,
    refus du fournisseur) : l'appelant décide alors du message à afficher.

    Pour connaître la **raison** d'un `None`, utiliser `refresh_access_token_detailed`.

    Le `refresh_token` n'est jamais renvoyé par une API ni journalisé.
    """
    secret, _reason = await refresh_access_token_detailed(integration_id)
    return secret
