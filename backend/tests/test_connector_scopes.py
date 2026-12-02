"""Scopes OAuth élargissables **sans nouveau client** ni nouvelle URL de redirection.

Vérifie aussi la règle de prudence : un élargissement **remplace** le défaut, il ne
le cumule pas silencieusement. Si vous élargissez Google, répétez `gmail.send` dans
la variable si vous voulez conserver l'envoi d'e-mail.
"""
from __future__ import annotations

from horizon import oauth_connectors


def test_scope_par_defaut_est_le_pack_complet(monkeypatch):
    """Le défaut du code ouvre le pack Google complet — et répète `gmail.send`.

    Un élargissement remplace le défaut ; le défaut lui-même ouvre Gmail, Drive,
    Sheets, Calendar, YouTube et Business Profile sans nouveau client.
    """
    monkeypatch.delenv("HORIZON_GOOGLE_SCOPES", raising=False)
    scope = oauth_connectors.provider_scope(oauth_connectors.PROVIDERS["google"])
    assert "gmail.send" in scope
    assert "drive.file" in scope
    assert "spreadsheets" in scope
    assert "calendar.events" in scope
    assert "youtube.readonly" in scope
    assert "business.manage" in scope


def test_scope_elargi_par_variable_remplace_le_defaut(monkeypatch):
    monkeypatch.setenv(
        "HORIZON_GOOGLE_SCOPES",
        "https://www.googleapis.com/auth/gmail.send "
        "https://www.googleapis.com/auth/drive.file "
        "https://www.googleapis.com/auth/spreadsheets",
    )
    scope = oauth_connectors.provider_scope(oauth_connectors.PROVIDERS["google"])
    assert "drive.file" in scope
    assert "spreadsheets" in scope
    assert "gmail.send" in scope


def test_url_d_autorisation_porte_les_scopes_elargis(monkeypatch):
    monkeypatch.setenv("HORIZON_GOOGLE_CLIENT_ID", "client-de-test")
    monkeypatch.setenv("HORIZON_GOOGLE_REDIRECT_URI", "https://exemple.test/callback")
    monkeypatch.setenv("HORIZON_GOOGLE_SCOPES", "scope-alpha scope-beta")
    url = oauth_connectors.build_authorize_url("google", "etat-123")
    assert "scope-alpha+scope-beta" in url or "scope-alpha%20scope-beta" in url
    assert "prompt=consent" in url, "les paramètres extra du fournisseur sont conservés"
    assert "access_type=offline" in url


def test_meta_garde_son_defaut_et_est_elargissable(monkeypatch):
    monkeypatch.delenv("HORIZON_META_SCOPES", raising=False)
    meta = oauth_connectors.PROVIDERS["meta"]
    assert "instagram_content_publish" in oauth_connectors.provider_scope(meta)

    monkeypatch.setenv("HORIZON_META_SCOPES", "pages_show_list,ads_read")
    assert oauth_connectors.provider_scope(meta) == "pages_show_list,ads_read"


def test_fiche_fournisseur_expose_le_scope_effectif(monkeypatch):
    monkeypatch.setenv("HORIZON_GOOGLE_SCOPES", "scope-unique")
    fiches = oauth_connectors.provider_status()
    assert fiches["google"]["scope"] == "scope-unique"
    assert "Drive" in fiches["google"]["label"]
