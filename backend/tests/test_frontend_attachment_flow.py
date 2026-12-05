"""Garde-fou : un message de l'utilisateur ne doit JAMAIS disparaître de l'interface.

Défaut constaté en PRODUCTION : la pièce jointe était bien lue par le serveur
(mesuré ~11 s : extraction du PDF puis appel du modèle), mais le client
abandonnait à 8 s (`VITE_HORIZON_API_TIMEOUT_MS`) et le bloc `catch` SUPPRIMAIT
la bulle. D'où deux symptômes pour une seule cause : « le message a disparu » et
« je ne vois aucun fichier joint » au tour suivant.

Ces tests lisent la source du frontend (aucun runner JS dans ce dépôt) et
verrouillent les deux propriétés qui empêchent le défaut de revenir.
"""
from __future__ import annotations

import re
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
CONTEXTE = (RACINE / "src" / "shared" / "ChatSessionContext.tsx").read_text(encoding="utf-8")
SESSIONS = (RACINE / "src" / "api" / "sessions.ts").read_text(encoding="utf-8")
ENV = (RACINE / "src" / "config" / "env.ts").read_text(encoding="utf-8")


def test_la_bulle_utilisateur_n_est_jamais_supprimee_en_cas_d_erreur():
    """En cas d'échec, on RELIT la session — on ne retire plus le message."""
    assert "item.id !== optimistic.id" not in CONTEXTE, (
        "le bloc catch ne doit plus filtrer/retirer la bulle de l'utilisateur"
    )
    # Le serveur est la source de vérité : on le réinterroge avant de conclure.
    assert "sessionsApi.get(targetId)" in CONTEXTE
    # Et si le serveur est injoignable, la bulle locale est conservée.
    assert "[...serveur, optimistic]" in CONTEXTE


def test_l_envoi_de_message_a_un_delai_long_et_dedie():
    """L'envoi déclenche extraction + modèle (~11 s) : 8 s ne suffisent pas."""
    assert "apiConfig.messageTimeoutMs" in SESSIONS, (
        "sendMessage doit utiliser le délai long dédié, pas le délai court des lectures"
    )
    assert "timeoutMs: apiConfig.messageTimeoutMs" in SESSIONS


def test_le_delai_d_envoi_par_defaut_laisse_le_temps_au_serveur():
    """La valeur par défaut doit dépasser largement les 8 s des lectures rapides."""
    correspondance = re.search(
        r"const readMessageTimeout[\s\S]*?return (\d+);", ENV
    )
    assert correspondance, "readMessageTimeout doit avoir une valeur par défaut explicite"
    assert int(correspondance.group(1)) >= 60000, (
        "un délai d'envoi inférieur à 60 s ferait abandonner un envoi que le serveur mène à bien"
    )
