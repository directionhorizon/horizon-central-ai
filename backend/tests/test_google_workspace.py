"""Couche Google Workspace Interne : découplage, simulation et ingestion.

Toutes les preuves sont **hors réseau** : le mode simulation est vérifié tel quel,
et le chemin réel écrit est observé via un ``cloud_request`` simulé.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from horizon import google_workspace


@pytest.fixture()
def workspace_configuree(monkeypatch):
    """Simule un compte de service présent : le module sort du mode simulation.

    Renvoie la liste des appels capturés, pour vérifier URL, paramètres et charge.
    """
    monkeypatch.setattr(google_workspace, "is_configured", lambda: True)
    appels: list[dict] = []

    async def faux_cloud_request(base, **kwargs):
        appels.append({"base": base, **kwargs})
        if kwargs.get("method") == "GET":
            return {"range": "Feuille 1!A1:B2", "values": [["1", "a"], ["2", "b"]]}
        return {"updates": {"updatedCells": 4}}

    monkeypatch.setattr(google_workspace.google_cloud, "cloud_request", faux_cloud_request)
    return appels


def _compte_de_service(monkeypatch) -> None:
    monkeypatch.setenv(
        "HORIZON_GOOGLE_SA_JSON",
        json.dumps({"client_email": "a@b.iam.gserviceaccount.com", "private_key": "x"}),
    )


def test_mode_simulation_par_defaut(monkeypatch):
    monkeypatch.delenv("HORIZON_GOOGLE_SA_JSON", raising=False)
    monkeypatch.delenv("HORIZON_GOOGLE_SA_FILE", raising=False)
    assert google_workspace.is_configured() is False
    statut = google_workspace.config_status()
    assert statut["active"] is False and statut["mode"] == "simulation"


def test_validate_config_ne_leve_jamais_et_avertit(monkeypatch):
    monkeypatch.delenv("HORIZON_GOOGLE_SA_JSON", raising=False)
    monkeypatch.delenv("HORIZON_GOOGLE_SA_FILE", raising=False)
    rapport = google_workspace.validate_config()
    assert rapport["identifiants_presents"] is False
    assert rapport["avertissements"], "un mode simulation doit être signalé"
    assert "simulation" in rapport["avertissements"][0]


def test_mode_delegation_domain_wide(monkeypatch):
    _compte_de_service(monkeypatch)
    monkeypatch.setenv("HORIZON_GOOGLE_IMPERSONATE_USER", "contact@exemple.com")
    assert google_workspace.config_status()["mode"] == "delegation-domain-wide"


def test_mode_compte_de_service_sans_delegation(monkeypatch):
    _compte_de_service(monkeypatch)
    monkeypatch.delenv("HORIZON_GOOGLE_IMPERSONATE_USER", raising=False)
    rapport = google_workspace.validate_config()
    assert rapport["mode"] == "compte-de-service"
    assert any("délégation" in avertissement for avertissement in rapport["avertissements"])


def test_append_to_sheet_en_simulation_ne_touche_a_rien():
    resultat = asyncio.run(
        google_workspace.append_to_sheet("TAB", "Feuille 1!A:C", [["a", 1, True]], dry_run=True)
    )
    assert resultat["simule"] is True
    assert resultat["lignes"] == 1
    assert resultat["apercu"] == [["a", 1, True]]


def test_append_to_sheet_refuse_les_entrees_invalides():
    with pytest.raises(google_workspace.WorkspaceError):
        asyncio.run(google_workspace.append_to_sheet("", "A:C", [["x"]], dry_run=True))
    with pytest.raises(google_workspace.WorkspaceError):
        asyncio.run(google_workspace.append_to_sheet("T", "", [["x"]], dry_run=True))
    with pytest.raises(google_workspace.WorkspaceError):
        asyncio.run(google_workspace.append_to_sheet("T", "A:C", [], dry_run=True))
    with pytest.raises(google_workspace.WorkspaceError):
        asyncio.run(google_workspace.append_to_sheet("T", "A:C", ["pas-une-liste"], dry_run=True))


def test_les_valeurs_complexes_sont_serialisees_en_json():
    resultat = asyncio.run(
        google_workspace.append_to_sheet("T", "A:B", [["x", {"k": 1}]], dry_run=True)
    )
    assert resultat["apercu"][0][1] == '{"k": 1}'


def test_append_to_sheet_ecrit_vraiment_quand_configure(workspace_configuree):
    resultat = asyncio.run(google_workspace.append_to_sheet("TAB-1", "Feuille 1!A:B", [["a", "b"]]))
    assert resultat["simule"] is False
    assert resultat["cellules_ecrites"] == 4
    appel = workspace_configuree[-1]
    assert appel["method"] == "POST"
    assert "TAB-1" in appel["base"] and appel["base"].endswith(":append")
    assert appel["params"]["valueInputOption"] == "USER_ENTERED"
    assert appel["payload"] == {"values": [["a", "b"]]}


def test_ligne_a1_deduit_la_ligne_cible():
    assert google_workspace._ligne_a1("Feuille 1!A:D", 2) == "Feuille 1!A3:D3"
    assert google_workspace._ligne_a1("A:D", 0) == "A1:D1"


def test_upsert_met_a_jour_une_ligne_existante(workspace_configuree):
    resultat = asyncio.run(
        google_workspace.upsert_record("TAB-1", "Feuille 1!A:B", 0, ["2", "nouveau"])
    )
    assert resultat["decision"] == "mise_a_jour"
    assert resultat["range"] == "Feuille 1!A2:B2"
    assert len([appel for appel in workspace_configuree if appel["method"] == "PUT"]) == 1


def test_upsert_ajoute_une_ligne_absente(workspace_configuree):
    resultat = asyncio.run(
        google_workspace.upsert_record("TAB-1", "Feuille 1!A:B", 0, ["99", "inédit"])
    )
    assert resultat["decision"] == "ajoutee"
    assert any(appel["base"].endswith(":append") for appel in workspace_configuree)


def test_upsert_refuse_une_colonne_hors_ligne():
    with pytest.raises(google_workspace.WorkspaceError):
        asyncio.run(google_workspace.upsert_record("T", "A:B", 5, ["x"], dry_run=True))


def test_upload_to_drive_en_simulation():
    resultat = asyncio.run(google_workspace.upload_to_drive("note.txt", "bonjour", dry_run=True))
    assert resultat["simule"] is True and resultat["octets"] == 7


def test_multipart_porte_metadonnees_et_contenu():
    corps, type_contenu = google_workspace._multipart({"name": "n.txt"}, b"abc", "text/plain")
    assert type_contenu.startswith("multipart/related; boundary=")
    assert b'{"name": "n.txt"}' in corps
    assert b"Content-Type: text/plain" in corps
    assert corps.endswith(b"--\r\n")


def test_upload_to_drive_depose_vraiment_quand_configure(workspace_configuree, monkeypatch):
    monkeypatch.setenv("HORIZON_GOOGLE_DRIVE_FOLDER_ID", "DOSSIER-1")
    resultat = asyncio.run(google_workspace.upload_to_drive("note.txt", "bonjour"))
    assert resultat["simule"] is False
    appel = workspace_configuree[-1]
    assert appel["base"].endswith("/upload/drive/v3/files")
    assert appel["params"]["uploadType"] == "multipart"
    assert b"DOSSIER-1" in appel["content"]


def test_les_variables_attendues_sont_declarees():
    assert "HORIZON_GOOGLE_IMPERSONATE_USER" in google_workspace.ENV_VARS
    assert "HORIZON_GOOGLE_WORKSPACE_DOMAIN" in google_workspace.ENV_VARS
