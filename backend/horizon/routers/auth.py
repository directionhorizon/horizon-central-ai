"""Routes d'authentification (accès du propriétaire à l'application).

Contrat :

- ``GET  /api/v1/auth/config``   → configuration publique (client Google, mode)
- ``POST /api/v1/auth/session``  → **déverrouille cet appareil** : échange le jeton
  statique (une seule fois) contre une session, posée en cookie HttpOnly ; une
  session déjà valide est simplement rafraîchie (aucun secret à ressaisir)
- ``POST /api/v1/auth/session/clear`` → ferme la session de cet appareil
- ``POST /api/v1/auth/google``   → vérifie un jeton Google, émet une session
- ``POST /api/v1/auth/local``    → session locale, **réservée à la machine elle-même**
- ``GET  /api/v1/auth/me``       → identité de l'appareil courant
- ``POST /api/v1/auth/logout``   → révoque la session courante
- ``GET  /api/v1/auth/devices``  → appareils connectés
- ``POST /api/v1/auth/devices/{id}/revoke`` → révocation à distance

Aucun secret n'est jamais renvoyé : ni mot de passe, ni clé, ni jeton Google.
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import auth as auth_module
from ..auth import _extract, is_local_host, require_admin, session_cookie_params, session_ttl_s
from ..auth_google import (
    AuthError,
    auth_status,
    google_configured,
    issue_session_token,
    list_devices,
    local_login_enabled,
    revoke_device,
    revoke_session,
    verify_google_credential,
    verify_session_token,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class GoogleLogin(BaseModel):
    credential: str = Field(min_length=20, max_length=8192)
    device: str = Field(default="", max_length=120)


class LocalLogin(BaseModel):
    device: str = Field(default="", max_length=120)


class SessionRequest(BaseModel):
    """Déverrouillage d'un appareil : le jeton n'est fourni qu'une seule fois."""

    token: str = Field(default="", max_length=4096)
    device: str = Field(default="", max_length=120)


def _token(authorization: str | None, x_horizon_token: str | None) -> str | None:
    return _extract(authorization) or _extract(x_horizon_token)


def _hostname(request: Request) -> str | None:
    return request.url.hostname or request.headers.get("host")


def _put_session_cookie(response: Response, request: Request, token: str) -> str:
    """Pose le cookie de session (HttpOnly) et renvoie son nom."""
    params = dict(session_cookie_params(_hostname(request)))
    key = str(params.pop("key"))
    response.set_cookie(key=key, value=token, **params)  # type: ignore[arg-type]
    return key


def _clear_session_cookie(response: Response, request: Request) -> str:
    """Efface le cookie de session et renvoie son nom."""
    params = dict(session_cookie_params(_hostname(request)))
    key = str(params.pop("key"))
    response.delete_cookie(
        key=key,
        path="/",
        secure=bool(params.get("secure")),
        httponly=True,
        samesite="lax",
    )
    return key


def _require_session(
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
) -> dict[str, Any]:
    payload = verify_session_token(_token(authorization, x_horizon_token))
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session requise ou expirée.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


@router.get("/config")
def auth_config() -> dict[str, Any]:
    """Configuration publique : permet au frontend d'afficher le bon écran."""
    return auth_status()


@router.post("/google")
def auth_google(payload: GoogleLogin) -> dict[str, Any]:
    """Échange un jeton d'identité Google contre une session HORIZON."""
    try:
        identity = verify_google_credential(payload.credential)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    session = issue_session_token(
        identity["email"], subject=identity.get("sub", ""), device=payload.device
    )
    return {
        "token": session["token"],
        "expires_at": session["expires_at"],
        "user": {
            "email": identity["email"],
            "name": identity.get("name", ""),
            "picture": identity.get("picture", ""),
        },
    }


@router.post("/local")
def auth_local(payload: LocalLogin, request: Request, response: Response) -> dict[str, Any]:
    """Session locale sans Google — **réservée à la machine elle-même** par défaut.

    Dès qu'un jeton administrateur ou un client Google est configuré, une demande
    venue d'ailleurs est refusée : sans ce garde-fou, cette route délivrerait une
    session valide à quiconque connaît l'adresse de l'instance.

    Ce comportement reste un **choix explicite** : `HORIZON_ALLOW_REMOTE_LOCAL_LOGIN=1`
    l'autorise (instance volontairement ouverte, à vos risques). Désactivation
    complète de la route avec ``HORIZON_ALLOW_LOCAL_LOGIN=0``.
    """
    if not local_login_enabled():
        raise HTTPException(
            status_code=403, detail="Connexion locale désactivée sur cette instance."
        )
    remote_allowed = os.getenv("HORIZON_ALLOW_REMOTE_LOCAL_LOGIN", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if (
        not remote_allowed
        and (auth_module.auth_enabled() or google_configured())
        and not is_local_host(_hostname(request))
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Connexion locale refusée depuis ce réseau : "
                "déverrouillez cet appareil avec votre jeton, ou activez "
                "HORIZON_ALLOW_REMOTE_LOCAL_LOGIN=1 pour ouvrir l'instance."
            ),
        )
    session = issue_session_token("local-owner", subject="local", device=payload.device)
    _put_session_cookie(response, request, session["token"])
    return {
        "token": session["token"],
        "expires_at": session["expires_at"],
        "user": {"email": "local-owner", "name": "Propriétaire local", "picture": ""},
    }


@router.get("/me")
def auth_me(
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
) -> dict[str, Any]:
    payload = _require_session(authorization, x_horizon_token)
    return {
        "email": payload.get("email", ""),
        "subject": payload.get("sub", ""),
        "session_id": payload.get("jti", ""),
        "expires_at": payload.get("exp", 0),
    }


@router.post("/logout")
def auth_logout(
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
) -> dict[str, Any]:
    revoked = revoke_session(_token(authorization, x_horizon_token))
    return {"revoked": revoked}


@router.get("/devices")
def auth_devices(actor: str = Depends(require_admin)) -> dict[str, Any]:
    """Liste des appareils connectés.

    La liste contient des identifiants de session : elle exige donc le rôle
    administrateur, comme toute autre opération sensible.
    """
    return {"items": list_devices()}


@router.post("/devices/{session_id}/revoke")
def auth_revoke_device(
    session_id: str, actor: str = Depends(require_admin)
) -> dict[str, Any]:
    if not revoke_device(session_id):
        raise HTTPException(404, "Session introuvable ou déjà révoquée.")
    return {"revoked": True, "session_id": session_id}


@router.post("/session")
def auth_session(
    payload: SessionRequest,
    request: Request,
    response: Response,
    horizon_session: str | None = Cookie(default=None),
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Déverrouille **cet appareil** et pose une session durable (cookie HttpOnly).

    Trois cas :

    - une session valide est déjà présentée (cookie) → elle est rafraîchie :
      l'appareil ne redemande jamais rien tant qu'il est utilisé ;
    - le jeton statique est fourni (une seule fois) → il est échangé contre une
      session ; il n'est ni renvoyé, ni conservé par le navigateur ;
    - aucun jeton n'est configuré (instance mono-poste) → session locale directe.

    Le jeton n'apparaît dans **aucune** réponse : seul le cookie le porte.
    """
    host = _hostname(request)
    existing = verify_session_token(horizon_session)
    email: str | None = None
    mode = "unlock"
    if existing is not None:
        email = str(existing.get("email") or "owner")
        mode = "refresh"
    else:
        provided = payload.token.strip() or _token(authorization, x_horizon_token)
        if provided:
            email = auth_module.authenticate(provided)
            if email is None:
                raise HTTPException(
                    status_code=401, detail="Jeton refusé : cet appareil reste verrouillé."
                )
        elif not auth_module.auth_enabled():
            email = "local-owner"
            mode = "local"
        else:
            raise HTTPException(
                status_code=401,
                detail="Déverrouillage requis : fournissez votre jeton une seule fois.",
            )
    if email == "local-admin":
        email = "local-owner"
    session = issue_session_token(email, subject=mode, device=payload.device)
    key = _put_session_cookie(response, request, session["token"])
    return {
        "unlocked": True,
        "email": email,
        "cookie": key,
        "expires_at": session["expires_at"],
        "session_id": session["session_id"],
        "ttl_s": session_ttl_s(),
        "mode": mode,
        "host": host or "",
    }


@router.post("/session/clear")
def auth_session_clear(
    request: Request,
    response: Response,
    horizon_session: str | None = Cookie(default=None),
    authorization: str | None = Header(default=None),
    x_horizon_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Ferme la session de **cet appareil** (cookie effacé) et la révoque."""
    current = horizon_session or _token(authorization, x_horizon_token)
    revoked = revoke_session(current) if current else False
    key = _clear_session_cookie(response, request)
    return {"revoked": revoked, "cookie": key}
