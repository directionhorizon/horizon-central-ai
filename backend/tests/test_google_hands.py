"""Les 7 mains Google (Drive, Sheets, Calendar).

Deux preuves : les fiches sont promues « ready » **parce que** le gestionnaire
existe (aucun faux état), et chaque main construit la requête Google correcte.
"""
from __future__ import annotations

import asyncio

import pytest

from horizon import tool_runtime

GOOGLE_HANDS = (
    "tool-drive-list",
    "tool-drive-read",
    "tool-drive-upload",
    "tool-sheets-read",
    "tool-sheets-append",
    "tool-calendar-list",
    "tool-calendar-create",
    "tool-youtube-list",
    "tool-youtube-stats",
)


def _appelle(tool_id: str, params: dict, monkeypatch, reponse: dict):
    """Exécute la main enregistrée, en capturant l'appel Google construit."""
    appels: list[dict] = []
    async def _faux_jeton(db, params):
        return 'jeton-de-test'

    monkeypatch.setattr(tool_runtime, '_google_token', _faux_jeton)

    async def faux_appel(token, method, url, **kwargs):
        appels.append({"token": token, "method": method, "url": url, **kwargs})
        return reponse

    monkeypatch.setattr(tool_runtime, "_google_request", faux_appel)
    resultat = asyncio.run(tool_runtime._HANDLERS[tool_id](None, dict(params)))
    assert appels, f"aucun appel Google construit par {tool_id}"
    return resultat, appels[0]


def test_les_sept_mains_google_sont_branchees():
    for tool_id in GOOGLE_HANDS:
        assert tool_runtime.is_executable(tool_id), tool_id
    assert len(tool_runtime.executable_tools()) >= 39


def test_les_fiches_sont_promues_ready_parce_que_le_gestionnaire_existe(client):
    items = {item["id"]: item for item in client.get("/api/v1/tools").json()["items"]}
    for tool_id in GOOGLE_HANDS:
        fiche = items[tool_id]
        assert fiche["channel"] == "connector", tool_id
        assert fiche["status"] == "ready", f"{tool_id} devrait être promue ready"
        assert fiche["risk"] in {"low", "medium"}


def test_drive_list_construit_la_bonne_requete(monkeypatch):
    resultat, appel = _appelle(
        "tool-drive-list",
        {"query": "mimeType='application/pdf'", "limit": 5},
        monkeypatch,
        {"files": [{"id": "f1", "name": "a.pdf"}]},
    )
    assert appel["url"] == "https://www.googleapis.com/drive/v3/files"
    assert appel["params"]["pageSize"] == 5
    assert appel["params"]["q"] == "mimeType='application/pdf'"
    assert "modifiedTime" in appel["params"]["orderBy"]
    assert appel["token"] == "jeton-de-test"
    assert resultat["count"] == 1


def test_drive_read_demande_le_contenu_brut(monkeypatch):
    resultat, appel = _appelle(
        "tool-drive-read", {"file_id": "abc123"}, monkeypatch, {"text": "bonjour"}
    )
    assert appel["url"].endswith("/drive/v3/files/abc123")
    assert appel["params"] == {"alt": "media"}
    assert resultat["content"] == "bonjour"


def test_drive_upload_est_un_multipart(monkeypatch):
    resultat, appel = _appelle(
        "tool-drive-upload",
        {"name": "rapport.txt", "content": "contenu"},
        monkeypatch,
        {"id": "new1", "name": "rapport.txt"},
    )
    assert appel["url"] == "https://www.googleapis.com/upload/drive/v3/files"
    assert appel["params"]["uploadType"] == "multipart"
    assert "multipart/related" in appel["content_type"]
    assert b"rapport.txt" in appel["content"] and b"contenu" in appel["content"]
    assert resultat["uploaded"] is True


def test_sheets_read_et_append(monkeypatch):
    resultat, appel = _appelle(
        "tool-sheets-read", {"spreadsheet_id": "S1", "range": "B2:C9"}, monkeypatch, {"values": [["a"]]}
    )
    assert appel["url"].endswith("/spreadsheets/S1/values/B2:C9")
    assert resultat["count"] == 1

    resultat2, appel2 = _appelle(
        "tool-sheets-append",
        {"spreadsheet_id": "S1", "range": "A1", "rows": ["x", "y"]},
        monkeypatch,
        {"updates": {"updatedRows": 1, "updatedRange": "A1:B1"}},
    )
    assert appel2["url"].endswith("/spreadsheets/S1/values/A1:append")
    assert appel2["params"]["valueInputOption"] == "USER_ENTERED"
    assert appel2["payload"] == {"values": [["x", "y"]]}
    assert resultat2["appended"] is True


def test_calendar_list_et_create(monkeypatch):
    resultat, appel = _appelle(
        "tool-calendar-list",
        {"limit": 3},
        monkeypatch,
        {"items": [{"id": "e1", "summary": "Point", "start": {"dateTime": "2026-01-20T09:00:00Z"}}]},
    )
    assert appel["url"].endswith("/calendars/primary/events")
    assert appel["params"]["maxResults"] == 3 and appel["params"]["singleEvents"] == "true"
    assert resultat["events"][0]["summary"] == "Point"

    resultat2, appel2 = _appelle(
        "tool-calendar-create",
        {"title": "Lancement", "start": "2026-01-20T09:00:00Z", "end": "2026-01-20T10:00:00Z"},
        monkeypatch,
        {"id": "e2"},
    )
    assert appel2["method"] == "POST"
    assert appel2["payload"]["summary"] == "Lancement"
    assert appel2["payload"]["start"] == {"dateTime": "2026-01-20T09:00:00Z"}
    assert resultat2["created"] is True


def test_refus_lisibles_sans_connexion():
    '''Sans connexion designee : refus explicite, jamais de jeton invente.'''
    with pytest.raises(tool_runtime.ToolError) as erreur:
        asyncio.run(tool_runtime._google_token(None, {}))
    assert 'Connexion Google requise' in str(erreur.value)


def test_refus_sans_parametre_obligatoire(monkeypatch):
    async def _faux_jeton(db, params):
        return 'jeton-de-test'

    monkeypatch.setattr(tool_runtime, '_google_token', _faux_jeton)
    with pytest.raises(tool_runtime.ToolError) as sans_fichier:
        asyncio.run(tool_runtime._HANDLERS['tool-drive-read'](None, {}))
    assert 'file_id' in str(sans_fichier.value)

    with pytest.raises(tool_runtime.ToolError) as sans_dates:
        asyncio.run(tool_runtime._HANDLERS['tool-calendar-create'](None, {'title': 'x'}))
    assert 'start' in str(sans_dates.value)


def test_youtube_list_et_stats(monkeypatch):
    resultat, appel = _appelle(
        'tool-youtube-list',
        {'limit': 4},
        monkeypatch,
        {'items': [{'id': {'videoId': 'v1'}, 'snippet': {'title': 'Titre'}}]},
    )
    assert appel['url'] == 'https://www.googleapis.com/youtube/v3/search'
    assert appel['params']['forMine'] == 'true' and appel['params']['maxResults'] == 4
    assert resultat['videos'][0]['title'] == 'Titre'

    resultat2, appel2 = _appelle(
        'tool-youtube-stats',
        {'video_ids': ['v1', 'v2']},
        monkeypatch,
        {'items': [{'id': 'v1', 'snippet': {'title': 'A'}, 'statistics': {'viewCount': '10'}}]},
    )
    assert appel2['url'] == 'https://www.googleapis.com/youtube/v3/videos'
    assert appel2['params']['id'] == 'v1,v2'
    assert resultat2['videos'][0]['views'] == '10'


