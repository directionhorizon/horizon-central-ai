"""Tests de la détection de version (empreinte de l'interface réellement publiée).

Enjeu : un onglet ouvert exécute son JavaScript jusqu'au bout, même après un
déploiement. Sans ce signal, l'utilisateur travaille sur du code périmé sans le
savoir et doit **deviner** qu'il faut recharger (« Ctrl+F5 »). Ces tests
verrouillent le point d'appui qui rend cette devinette inutile.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from horizon import build_info


def _interface(tmp_path: Path, nom: str, contenu: str) -> Path:
    dossier = tmp_path / nom
    dossier.mkdir()
    (dossier / "index.html").write_text(contenu, encoding="utf-8")
    return dossier


def test_build_id_est_l_empreinte_de_index_html(tmp_path, monkeypatch):
    dossier = _interface(tmp_path, "dist", '<script src="/assets/index-AAA.js"></script>')
    monkeypatch.setenv("HORIZON_DIST_DIR", str(dossier))
    attendu = hashlib.sha256((dossier / "index.html").read_bytes()).hexdigest()[:12]
    assert build_info.build_id() == attendu
    assert len(build_info.build_id()) == 12


def test_build_id_change_quand_un_nouveau_bundle_est_publie(tmp_path, monkeypatch):
    """C'est TOUT l'intérêt : un nouveau build doit produire une empreinte différente."""
    monkeypatch.setenv(
        "HORIZON_DIST_DIR",
        str(_interface(tmp_path, "dist-avant", '<script src="/assets/index-AAA.js"></script>')),
    )
    premier = build_info.build_id()

    monkeypatch.setenv(
        "HORIZON_DIST_DIR",
        str(_interface(tmp_path, "dist-apres", '<script src="/assets/index-BBB.js"></script>')),
    )
    second = build_info.build_id()

    assert premier and second
    assert premier != second


def test_build_id_absent_n_invente_rien(tmp_path, monkeypatch):
    """Interface introuvable : chaîne vide et aucune erreur — jamais d'empreinte inventée."""
    monkeypatch.setenv("HORIZON_DIST_DIR", str(tmp_path / "inexistant"))
    monkeypatch.setattr(build_info, "dossier_interface", lambda: None)
    assert build_info.build_id() == ""
    assert build_info.info() == {"build_id": "", "build_disponible": False}


def test_health_expose_le_build_id(client):
    """L'API expose l'empreinte : c'est le point d'appui du client pour se mettre à jour."""
    corps = client.get("/api/v1/health").json()
    assert "build_id" in corps
    assert isinstance(corps["build_id"], str)
