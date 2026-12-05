"""Pièces jointes des messages du poste de travail.

Un fichier joint suit trois étapes, dans cet ordre :

1. **Extraction** (côté navigateur) : le texte du fichier est lu avec ``File.text()``
   et plafonné ; un fichier binaire est transmis avec ses seules métadonnées.
2. **Mémoire** : le texte extrait est enregistré dans la mémoire documentaire
   (table ``documents``), rattaché à la session — donc durable et recherchable.
3. **Lecture par le modèle** : un bloc lisible (:func:`prompt_block`) est ajouté au
   message transmis à HORIZON CORE. Sans lui, le modèle ne verrait que le NOM du
   fichier — d'où l'ancien comportement trompeur « Please review the attached file. ».

Aucun secret n'y transite : uniquement ce que l'utilisateur a lui-même joint.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

#: Plafond du texte conservé par pièce jointe (le reste est tronqué, jamais ignoré).
MAX_ATTACHMENT_CHARS = 200_000
#: Plafond du nombre de pièces jointes traitées par message.
MAX_ATTACHMENTS = 10
#: Texte de repli quand l'utilisateur joint un fichier sans écrire de message.
FALLBACK_TEXT = "Analyse la ou les pièces jointes ci-dessous."


def parse(raw: Any) -> list[dict[str, Any]]:
    """Liste de pièces jointes lue depuis la colonne JSON — **jamais d'exception**.

    Une valeur illisible (colonne vide, JSON corrompu, type inattendu) donne une
    liste vide : l'historique ne doit jamais casser à cause d'une ligne abîmée.
    """
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        try:
            items = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def dump(attachments: list[dict[str, Any]] | None) -> str:
    """Sérialise des pièces jointes pour la colonne ``messages.attachments``."""
    return json.dumps(list(attachments or []), ensure_ascii=False)


def normalize(source: Any) -> list[dict[str, Any]]:
    """Pièces jointes reçues de l'API → forme interne sûre (bornée, sans secret).

    Un élément sans nom est écarté ; le texte est tronqué à
    ``MAX_ATTACHMENT_CHARS`` et la liste à ``MAX_ATTACHMENTS``.
    """
    resultat: list[dict[str, Any]] = []
    for item in list(source or [])[:MAX_ATTACHMENTS]:
        nom = str(getattr(item, "name", "") or (item.get("name") if isinstance(item, dict) else "") or "").strip()
        if not nom:
            continue
        mime = str(getattr(item, "mime", "") or (item.get("mime") if isinstance(item, dict) else "") or "").strip()
        try:
            taille = int(getattr(item, "size", 0) or (item.get("size") if isinstance(item, dict) else 0) or 0)
        except (TypeError, ValueError):
            taille = 0
        texte = str(getattr(item, "content", "") or (item.get("content") if isinstance(item, dict) else "") or "")
        resultat.append(
            {
                "name": nom[:300],
                "mime": mime[:160],
                "size": max(0, taille),
                "content": texte[:MAX_ATTACHMENT_CHARS],
            }
        )
    return resultat


def prompt_block(attachments: list[dict[str, Any]]) -> str:
    """Bloc lisible ajouté au message : **c'est lui qui rend le fichier lisible**.

    Sans ce bloc, HORIZON ne reçoit que le nom du fichier et ne peut rien en dire.
    """
    blocs: list[str] = []
    for item in attachments:
        nom = str(item.get("name") or "fichier")
        mime = str(item.get("mime") or "type inconnu")
        taille = int(item.get("size") or 0)
        texte = str(item.get("content") or "").strip()
        entete = f"### Pièce jointe : {nom} ({mime}, {taille} octets)"
        if texte:
            blocs.append(f"{entete}\n\n{texte}")
        else:
            blocs.append(f"{entete}\n\n(Contenu binaire : aucun texte extrait.)")
    return "\n\n---\n\n".join(blocs)


def enrich(message: str, attachments: list[dict[str, Any]]) -> str:
    """Message réellement transmis au moteur : texte de l'utilisateur **+** fichiers."""
    texte = (message or "").strip()
    if not attachments:
        return texte
    bloc = prompt_block(attachments)
    return f"{texte}\n\n---\n\n{bloc}" if texte else f"{FALLBACK_TEXT}\n\n{bloc}"


def store_documents(
    db: sqlite3.Connection, session_id: str, attachments: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Enregistre le texte extrait dans la mémoire documentaire ; renvoie les références.

    Seuls les fichiers **porteurs de texte** créent un document. Les autres sont
    conservés en métadonnées : l'interface dit la vérité (« binaire, non extrait »)
    plutôt que d'inventer un contenu.
    """
    from .repositories import documents as documents_repo

    references: list[dict[str, Any]] = []
    for item in attachments:
        nom = str(item.get("name") or "fichier")
        texte = str(item.get("content") or "")
        document_id: str | None = None
        if texte.strip():
            created = documents_repo.create_document(
                db,
                {
                    "title": nom[:160],
                    "content": texte[:MAX_ATTACHMENT_CHARS],
                    "tags": f"session:{session_id} piece-jointe",
                    "source": f"session:{session_id}",
                },
            )
            document_id = created.get("id")
        references.append(
            {
                "name": nom,
                "mime": str(item.get("mime") or ""),
                "size": int(item.get("size") or 0),
                "document_id": document_id,
            }
        )
    return references
