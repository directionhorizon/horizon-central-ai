"""Tests du connecteur LinkedIn (OAuth + main de gestion de page).

Aucun appel réseau réel : le client httpx est simulé. On vérifie la
configuration du fournisseur, la mise en forme des scopes, l'échange de jeton
et les actions de la main `tool-linkedin`.
"""
from __future__ import annotations

import asyncio

from horizon import oauth_connectors as oauth
from horizon import tool_runtime


class _Resp:
    def __init__(self, code: int, payload: dict, headers: dict | None = None) -> None:
        self.status_code = code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> dict:
        return self._payload


def _install(monkeypatch, module, on_get=None, on_post=None):
    seen: list[tuple] = []

    class _Client:
        def __init__(self, **kw):  # noqa: D401
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kw):
            seen.append(("GET", url, kw))
            return on_get(url, kw) if on_get else _Resp(200, {"elements": []})

        async def post(self, url, **kw):
            seen.append(("POST", url, kw))
            return on_post(url, kw) if on_post else _Resp(200, {"access_token": "AT", "expires_in": 3600})

    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    return seen


def test_linkedin_provider_declare():
    cfg = oauth.PROVIDERS["linkedin"]
    assert cfg["authorize_url"] == "https://www.linkedin.com/oauth/v2/authorization"
    assert "r_organization_social" in cfg["scope"]
    assert "w_organization_social" in cfg["scope"]
    # NON approuve par defaut : un scope non valide casserait toute la connexion.
    assert "r_dma_admin_pages_content" not in cfg["scope"]
    assert oauth.TOKEN_ENDPOINTS["linkedin"] == "https://www.linkedin.com/oauth/v2/accessToken"


def test_linkedin_authorize_url_scopes_en_pourcent_20(monkeypatch):
    monkeypatch.setenv("HORIZON_LINKEDIN_CLIENT_ID", "cid")
    monkeypatch.setenv("HORIZON_LINKEDIN_REDIRECT_URI", "https://h/cb")
    url = oauth.build_authorize_url("linkedin", "state123")
    assert url.startswith("https://www.linkedin.com/oauth/v2/authorization?")
    # Les scopes LinkedIn doivent être séparés par %20 (et non +).
    assert "scope=r_organization_social%20w_organization_social" in url
    assert "state=state123" in url


def test_linkedin_exchange_code(monkeypatch):
    monkeypatch.setenv("HORIZON_LINKEDIN_CLIENT_ID", "cid")
    monkeypatch.setenv("HORIZON_LINKEDIN_CLIENT_SECRET", "sec")
    monkeypatch.setenv("HORIZON_LINKEDIN_REDIRECT_URI", "https://h/cb")
    seen = _install(monkeypatch, oauth)
    token = asyncio.run(oauth.exchange_code("linkedin", "CODE"))
    assert token["access_token"] == "AT"
    url, kw = seen[0][1], seen[0][2]
    assert url == "https://www.linkedin.com/oauth/v2/accessToken"
    assert kw["data"]["grant_type"] == "authorization_code"
    assert kw["data"]["code"] == "CODE"


def test_linkedin_tool_post(monkeypatch):
    monkeypatch.setenv("HORIZON_LINKEDIN_ACCESS_TOKEN", "tok")
    seen = _install(
        monkeypatch, tool_runtime,
        on_post=lambda url, kw: _Resp(201, {}, {"x-restli-id": "urn:li:share:1"}),
    )
    result = asyncio.run(
        tool_runtime._HANDLERS["tool-linkedin"](None, {"action": "post", "organization": "12345", "text": "Bonjour"})
    )
    assert result["published"] is True
    assert result["author"] == "urn:li:organization:12345"
    assert result["post_urn"] == "urn:li:share:1"
    method, url, kw = seen[-1]
    assert method == "POST" and url == "https://api.linkedin.com/rest/posts"
    assert kw["json"]["author"] == "urn:li:organization:12345"
    assert kw["json"]["lifecycleState"] == "PUBLISHED"
    assert kw["headers"]["Linkedin-Version"]


def test_linkedin_tool_organizations(monkeypatch):
    monkeypatch.setenv("HORIZON_LINKEDIN_ACCESS_TOKEN", "tok")
    seen = _install(monkeypatch, tool_runtime)
    asyncio.run(tool_runtime._HANDLERS["tool-linkedin"](None, {"action": "organizations"}))
    method, url, kw = seen[-1]
    assert method == "GET" and url == "https://api.linkedin.com/rest/organizationAcls"
    assert kw["params"]["q"] == "roleAssignee"


def test_linkedin_tool_erreurs(monkeypatch):
    monkeypatch.setenv("HORIZON_LINKEDIN_ACCESS_TOKEN", "tok")
    _install(monkeypatch, tool_runtime)
    for params in ({"action": "post", "organization": "1", "text": ""}, {"action": "inconnu"}):
        try:
            asyncio.run(tool_runtime._HANDLERS["tool-linkedin"](None, params))
            raise AssertionError("un ToolError était attendu")
        except tool_runtime.ToolError:
            pass
