"""Identité de la version RÉELLEMENT servie — détection de mise à jour côté client.

Pourquoi ce module existe : un onglet resté ouvert continue d'exécuter son ancien
JavaScript **indéfiniment**. L'utilisateur n'a aucun moyen de le savoir, et ce code
périmé peut contenir un défaut déjà corrigé (cas réel : un délai d'attente trop
court qui faisait « disparaître » un message pourtant bien traité par le serveur).

On expose donc l'empreinte de l'interface **réellement publiée** : le client la
compare régulièrement et propose un rechargement. Plus aucune dépendance à
« Ctrl+F5 », ni au vidage du cache — que l'utilisateur ne peut de toute façon pas
deviner.

Aucun secret ici : uniquement l'empreinte d'un fichier public (`index.html`).
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any


def dossier_interface() -> Path | None:
    """Dossier de l'interface publiée (contenant `index.html`), ou None si introuvable."""
    candidats: list[Path] = []
    configure = (os.getenv("HORIZON_DIST_DIR") or "").strip()
    if configure:
        candidats.append(Path(configure))
    # Emplacement nominal sur le serveur, puis repli sur un dépôt local.
    candidats.append(Path("/opt/horizon/dist"))
    candidats.append(Path(__file__).resolve().parents[2] / "dist")
    for dossier in candidats:
        try:
            if (dossier / "index.html").is_file():
                return dossier
        except OSError:  # chemin invalide ou permission refusée : on essaie le suivant
            continue
    return None


def build_id() -> str:
    """Empreinte courte et stable de `index.html`. Chaîne vide si introuvable.

    `index.html` porte le nom haché du bundle qu'il référence : son empreinte change
    donc à chaque build. C'est exactement le signal attendu par le client.
    """
    dossier = dossier_interface()
    if dossier is None:
        return ""
    try:
        contenu = (dossier / "index.html").read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(contenu).hexdigest()[:12]


def info() -> dict[str, Any]:
    """Bloc exposable par l'API (aucun secret)."""
    identifiant = build_id()
    return {"build_id": identifiant, "build_disponible": bool(identifiant)}
