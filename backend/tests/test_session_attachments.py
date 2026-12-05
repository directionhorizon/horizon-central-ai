"""Pièces jointes du poste de travail — de bout en bout, sans réseau.

Ce que ces tests prouvent (c'était le bug d'origine) :
- le TEXTE du fichier joint atteint réellement le moteur (il apparaît dans le
  prompt envoyé au modèle), au lieu du seul nom du fichier ;
- le texte extrait est versé dans la mémoire documentaire (`documents`) ;
- la pièce jointe apparaît dans l'historique de la conversation ;
- le texte parasite « Please review the attached file. » n'existe plus ;
- un fichier binaire ne fait inventer aucun contenu.
"""
from __future__ import annotations

from horizon import attachments, llm


def _provider(client) -> None:
    """Rend un fournisseur utilisable SANS aucun réseau.

    `app.py` ne lance le moteur que si un fournisseur est « available » (sinon il
    renvoie honnêtement `accepted_no_model`) : on force donc ce statut en base. Le
    modèle lui-même est simulé par `_capture`.
    """
    from horizon.db import connect

    created = client.post(
        "/api/v1/models",
        json={
            "name": "Fournisseur pièces jointes",
            "base_url": "http://127.0.0.1:9/v1",
            "default_model": "modele-test",
        },
    )
    assert created.status_code == 201, created.text
    provider_id = created.json()["id"]
    with connect() as db:
        db.execute("UPDATE llm_providers SET status='available' WHERE id=?", (provider_id,))
        db.commit()


def _capture(seen: list):
    """Simule le modèle : capture les messages reçus, aucun appel réseau."""

    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append(messages)
        return {
            "content": "Lu.",
            "model": model or "modele-test",
            "provider_id": row.get("id"),
            "provider_name": row.get("name"),
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    return _chat


def _session(client) -> str:
    created = client.post("/api/v1/sessions", json={"title": "PJ"})
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _piece(nom: str, contenu: str, mime: str = "text/plain") -> dict:
    return {"name": nom, "mime": mime, "size": len(contenu.encode("utf-8")), "content": contenu}


def test_le_contenu_du_fichier_atteint_le_moteur(client, monkeypatch):
    """LE test du bug : sans lui, HORIZON ne voyait que le NOM du fichier."""
    seen: list = []
    monkeypatch.setattr(llm, "chat", _capture(seen))
    _provider(client)
    sid = _session(client)

    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "Que dit ce fichier ?",
            "attachments": [_piece("notes.txt", "Le code secret est ZX-42-ALPHA.")],
        },
    )
    assert response.status_code == 202, response.text
    assert seen, "le moteur doit avoir été appelé"
    prompt = seen[0][-1]["content"]
    assert "ZX-42-ALPHA" in prompt, "le CONTENU du fichier doit atteindre le modèle"
    assert "notes.txt" in prompt
    assert "Que dit ce fichier ?" in prompt


def test_plus_de_texte_parasite_quand_on_joint_sans_ecrire(client, monkeypatch):
    seen: list = []
    monkeypatch.setattr(llm, "chat", _capture(seen))
    _provider(client)
    sid = _session(client)

    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={"content": "", "attachments": [_piece("a.txt", "salut")]},
    )
    assert response.status_code == 202, response.text
    contenu = client.get(f"/api/v1/sessions/{sid}").json()["messages"][0]["content"]
    assert "Please review the attached file." not in contenu
    assert "salut" in seen[0][-1]["content"]


def test_la_piece_jointe_apparait_dans_l_historique(client, monkeypatch):
    monkeypatch.setattr(llm, "chat", _capture([]))
    _provider(client)
    sid = _session(client)
    client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={"content": "voici", "attachments": [_piece("rapport.md", "# Titre", "text/markdown")]},
    )
    messages = client.get(f"/api/v1/sessions/{sid}").json()["messages"]
    utilisateur = next(item for item in messages if item["role"] == "user")
    assert utilisateur["attachments"][0]["name"] == "rapport.md"
    assert utilisateur["attachments"][0]["document_id"], "le texte extrait doit être indexé"


def test_le_texte_est_verse_dans_la_memoire_documentaire(client, monkeypatch):
    monkeypatch.setattr(llm, "chat", _capture([]))
    _provider(client)
    sid = _session(client)
    client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={"content": "x", "attachments": [_piece("unique-1234.txt", "abc")]},
    )
    items = client.get("/api/v1/documents", params={"q": "unique-1234"}).json()["items"]
    assert items, "le document doit être créé et recherchable"
    assert items[0]["content"] == "abc"


def test_un_binaire_ne_cree_aucun_document_et_ne_devine_rien(client, monkeypatch):
    monkeypatch.setattr(llm, "chat", _capture([]))
    _provider(client)
    sid = _session(client)
    response = client.post(
        f"/api/v1/sessions/{sid}/messages",
        json={
            "content": "regarde",
            "attachments": [
                {"name": "photo-binaire-9876.png", "mime": "image/png", "size": 4096, "content": ""}
            ],
        },
    )
    assert response.status_code == 202, response.text
    messages = client.get(f"/api/v1/sessions/{sid}").json()["messages"]
    utilisateur = next(item for item in messages if item["role"] == "user")
    assert utilisateur["attachments"][0]["document_id"] is None
    assert utilisateur["attachments"][0]["size"] == 4096
    assert client.get("/api/v1/documents", params={"q": "photo-binaire-9876"}).json()["items"] == []


def test_message_vide_sans_piece_jointe_refuse(client):
    sid = _session(client)
    response = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "   "})
    assert response.status_code == 400


def test_normalize_ecarte_les_entrees_invalides_et_borne():
    items = attachments.normalize(
        [
            {"name": "a.txt", "mime": "text/plain", "size": 3, "content": "abc"},
            {"name": "   ", "content": "sans nom"},
            {"mime": "text/plain"},
        ]
    )
    assert [item["name"] for item in items] == ["a.txt"]


def test_parse_ne_casse_jamais():
    assert attachments.parse("pas du json") == []
    assert attachments.parse("") == []
    assert attachments.parse('[{"name":"x"}]')[0]["name"] == "x"


def test_enrich_conserve_le_texte_de_l_utilisateur():
    bloc = attachments.enrich("Ma question", [{"name": "f.txt", "content": "contenu"}])
    assert bloc.startswith("Ma question")
    assert "contenu" in bloc and "f.txt" in bloc
