"""Authentification de l'accès à l'application (propriétaire unique).

Trois mécanismes coexistent, dans cet ordre de priorité :

1. **Session** (`auth_google.py`) : jeton de session signé, émis après vérification
   d'un jeton d'identité Google **ou** d'un déverrouillage par le jeton statique.
   Il est transmis par en-tête **ou** par le cookie `horizon_session` (HttpOnly),
   ce qui évite de ressaisir un secret sur un appareil déjà déverrouillé.
2. **Jeton statique** `HORIZON_ADMIN_TOKEN` : utilisé pour déverrouiller un nouvel
   appareil (échange contre une session) et comme repli mono-poste.

Comportement :

- si aucun des deux n'est configuré, l'API reste ouverte sur l'hôte local
  (usage mono-poste, comportement historique préservé) ;
- sinon, toute opération d'écriture exige une session valide ;
- aucune valeur de jeton n'est jamais renvoyée par une réponse ou un journal.
"""
from __future__ import annotations

import os
import secrets

from fastapi import Cookie, Header, HTTPException, status

from .auth_google import verify_session_token

TOKEN_ENV = "HORIZON_ADMIN_TOKEN"
SESSION_COOKIE = "horizon_session"
DEFAULT_TTL_S = 365 * 24 * 3600  # 1 an : l'appareil reste déverrouillé

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}


def _configured_token() -> str | None:
    token = os.getenv(TOKEN_ENV, "").strip()
    return token or None


def auth_enabled() -> bool:
    """Indique si une authentification est réellement active."""
    return _configured_token() is not None


def is_local_host(hostname: str | None) -> bool:
    """Vrai si la requête arrive de la machine elle-même (mode bureau local)."""
    host = (hostname or "").strip().split(":")[0].strip("[]").lower()
    return host in LOCAL_HOSTS


def cookie_secure(hostname: str | None) -> bool:
    """Cookie `Secure` partout sauf en local (http://127.0.0.1) sinon il serait perdu."""
    return not is_local_host(hostname)


def session_ttl_s() -> int:
    raw = os.getenv("HORIZON_SESSION_TTL_S", "").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TTL_S
    return value if value > 0 else DEFAULT_TTL_S


def session_cookie_params(hostname: str | None) -> dict[str, object]:
    """Paramètres du cookie de session (aucun secret en clair, lecture serveur seule)."""
    return {
        "key": SESSION_COOKIE,
        "httponly": True,
        "secure": cookie_secure(hostname),
        "samesite": "lax",
        "path": "/",
        "max_age": session_ttl_s(),
    }


def _extract(header_value: str | None) -> str | None:
    if not header_value:
        return None
    value = header_value.strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip() or None
    return value or None


def _authenticate(provided: str | None) -> str | None:
    """Renvoie l'identité de l'acteur pour un jeton fourni, ou None."""
    if not provided:
        return None
    payload = verify_session_token(provided)
    if payload is not None:
        return str(payload.get("email") or "owner")
    expected = _configured_token()
    if expected and secrets.compare_digest(provided, expected):
        return "local-admin"
    return None


def authenticate(provided: str | None) -> str | None:
    """Identité de l'acteur pour un jeton fourni (session **ou** jeton statique).

    Point d'entrée public utilisé par les routes de session ; ne renvoie jamais
    de secret, seulement l'identité (`email` de session, ou `local-admin`).
    """
    return _authenticate(provided)


def require_admin(
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
    horizon_session: str | None = Cookie(default=None),
) -> str:
    """Dépendance FastAPI : renvoie l'identité de l'acteur ou lève 401.

    Accepte la session par en-tête **ou** par cookie, et sans aucun jeton
    configuré renvoie `local-admin` (mode mono-poste).
    """
    provided = (
        _extract(authorization)
        or _extract(x_horizon_token)
        or _extract(horizon_session)
    )
    if _configured_token() is None and provided is None:
        return "local-admin"
    actor = _authenticate(provided)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session requise : déverrouillez cet appareil.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return actor


def token_status() -> dict[str, object]:
    """État non sensible de l'authentification, pour /capabilities."""
    return {
        "auth_enabled": auth_enabled(),
        "token_env": TOKEN_ENV,
        "mode": "single_admin" if auth_enabled() else "local_open",
        "session_cookie": SESSION_COOKIE,
        "session_ttl_s": session_ttl_s(),
    }
