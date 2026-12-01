"""Repli intelligent : la connexion Google n'a pas besoin d'être nommée s'il n'y en a qu'une.

Règle : une seule connexion utilisable → prise d'office ; plusieurs → refus explicite
avec la liste (jamais de choix arbitraire) ; aucune → message qui dit quoi faire.
"""
from __future__ import annotations

import pytest

from horizon import oauth_connectors, tool_runtime
from horizon.db import connect
from horizon.repositories import integrations as integrations_repo


def _connexion(db, name: str, token: str = "jeton-google") -> str:
    row = integrations_repo.create_integration(
        db,
        {"name": name, "category": "communication", "method": "oauth2", "status": "connected"},
    )
    oauth_connectors.store_secret(
        row["id"], "google", {"access_token": token, "refresh_token": "r1"}
    )
    return str(row["id"])


def test_la_requete_reelle_reconnait_une_connexion_google(client):
    with connect() as db:
        identifiant = _connexion(db, "Google de test (repli)")
        candidats = tool_runtime._connexions_google(db)
    assert identifiant in {item["id"] for item in candidats}


def test_une_seule_connexion_est_prise_d_office(monkeypatch):
    monkeypatch.setattr(
        tool_runtime,
        "_connexions_google",
        lambda db: [{"id": "conn-unique", "name": "Google"}],
    )
    assert tool_runtime._compte_google(None) == "conn-unique"


def test_plusieurs_connexions_exigent_le_parametre(monkeypatch):
    monkeypatch.setattr(
        tool_runtime,
        "_connexions_google",
        lambda db: [
            {"id": "conn-a", "name": "Google A"},
            {"id": "conn-b", "name": "Google B"},
        ],
    )
    with pytest.raises(tool_runtime.ToolError) as erreur:
        tool_runtime._compte_google(None)
    message = str(erreur.value)
    assert "Plusieurs connexions Google" in message
    assert "Google A" in message and "Google B" in message
    assert "conn-a" in message, "les identifiants doivent être donnés pour trancher"


def test_aucune_connexion_dit_quoi_faire(monkeypatch):
    monkeypatch.setattr(tool_runtime, "_connexions_google", lambda db: [])
    with pytest.raises(tool_runtime.ToolError) as erreur:
        tool_runtime._compte_google(None)
    assert "Aucune connexion Google" in str(erreur.value)
    assert "Connexions" in str(erreur.value)
