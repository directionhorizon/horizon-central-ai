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


def test_context_connait_github_et_les_bouches(client):
    """L'assistant sait si GitHub est branché et quelles bouches peuvent le commander."""
    with connect() as db:
        text = self_knowledge.context(db)
    assert "GitHub" in text
    assert "Bouches autorisées" in text
    assert "app" in text and "telegram" in text


def test_system_prompt_commence_par_la_personnalite(client):
    """L'invite système conversationnelle = personnalité unique + connaissance d'HORIZON."""
    with connect() as db:
        prompt = self_knowledge.system_prompt(db)
    assert prompt.startswith(self_knowledge.PERSONA)
    assert "HORIZON CENTRAL AI" in prompt
    # Consignes de naturel présentes (pas de rapport, pas de « mission »).
    assert "naturellement" in prompt
    assert "mission" in prompt.lower()
    assert 0.0 < self_knowledge.CONVERSATIONAL_TEMPERATURE <= 1.0


def test_personnalite_partagee_par_les_deux_canaux():
    """Le chat web ET l'assistant Telegram utilisent le MÊME moteur et la MÊME personnalité."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    app_src = (root / "app.py").read_text(encoding="utf-8")
    engine_src = (root / "horizon" / "native_engine.py").read_text(encoding="utf-8")
    # Moteur unifié : le chat web passe par l'assistant (avec outils), comme Telegram.
    assert "native_engine.run_assistant(" in app_src
    assert "self_knowledge.PERSONA" in engine_src
    assert "HORIZON CENTRAL AI" in self_knowledge.PERSONA


def test_la_personnalite_connait_les_pieces_jointes():
    """L'assistant sait qu'on peut lui joindre des fichiers — et quoi en dire.

    Sans cette connaissance, il répondait « je ne vois aucun fichier » sans jamais
    expliquer comment en joindre un (constaté en production).
    """
    persona = self_knowledge.PERSONA
    assert "PIÈCES JOINTES" in persona
    assert "Ctrl+V" in persona and "trombone" in persona
    assert "### Pièce jointe" in persona, "la forme exacte du bloc reçu doit être connue"
    assert "PDF scanné" in persona, "il doit savoir ce qu'il ne sait PAS lire"
    assert "n'invente rien" in persona