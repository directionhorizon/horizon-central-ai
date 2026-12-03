"""Tests de la connaissance de soi de HORIZON (contexte des agents conversationnels).

Vérifie que le bloc de contexte contient bien l'identité, les espaces, les systèmes
et les compétences réelles — et qu'il est borné.
"""
from __future__ import annotations

from horizon import self_knowledge
from horizon.db import connect


def test_context_contient_identite_espaces_et_systemes(client):
    with connect() as db:
        text = self_knowledge.context(db)
    assert "HORIZON CENTRAL AI" in text
    assert "Main Workbench" in text          # un des 8 espaces
    assert "Security & Permissions" in text
    assert "FIRST AGENTIC SYSTEM" in text    # système seedé
    assert "MARKETING 360" in text           # système seedé
    assert "HORIZON ASSISTANT" in text       # assistant conversationnel
    assert "État actuel" in text
    assert "Compétences" in text or "Mains" in text


def test_context_borne_par_max_chars(client):
    with connect() as db:
        text = self_knowledge.context(db, max_chars=400)
    assert len(text) <= 420
    assert text.endswith("…(tronqué)")


def test_context_liste_les_capacites_reelles(client):
    """Le contexte indique les capacités configurées (dont Telegram), sans valeur secrète."""
    with connect() as db:
        text = self_knowledge.context(db)
    assert "Capacités configurées" in text
    assert "Telegram" in text
    assert "Paiement" in text
    assert "Mains réellement exécutables" in text
    # Aucune valeur de secret ne doit apparaître (on n'indique que la présence).
    assert "HORIZON_TELEGRAM_BOT_TOKEN=" not in text