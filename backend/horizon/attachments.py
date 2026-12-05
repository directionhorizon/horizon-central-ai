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


def _champ(item: Any, cle: str) -> Any:
    """Lit un champ aussi bien sur un objet Pydantic que sur un dictionnaire."""
    valeur = getattr(item, cle, None)
    if valeur is None and isinstance(item, dict):
        valeur = item.get(cle)
    return valeur


def normalize(source: Any) -> list[dict[str, Any]]:
    """Pièces jointes reçues de l'API → forme interne sûre (bornée, sans secret).

    Un élément sans nom est écarté ; le texte est tronqué à
    ``MAX_ATTACHMENT_CHARS`` et la liste à ``MAX_ATTACHMENTS``. Le contenu
    binaire (``data``, en base64) est conservé tel quel : c'est le **serveur** qui
    en extraira le texte (PDF, image) — voir :func:`extract_all`.
    """
    resultat: list[dict[str, Any]] = []
    for item in list(source or [])[:MAX_ATTACHMENTS]:
        nom = str(_champ(item, "name") or "").strip()
        if not nom:
            continue
        try:
            taille = int(_champ(item, "size") or 0)
        except (TypeError, ValueError):
            taille = 0
        resultat.append(
            {
                "name": nom[:300],
                "mime": str(_champ(item, "mime") or "").strip()[:160],
                "size": max(0, taille),
                "content": str(_champ(item, "content") or "")[:MAX_ATTACHMENT_CHARS],
                "data": str(_champ(item, "data") or ""),
            }
        )
    return resultat


async def extract_all(
    db: sqlite3.Connection, attachments: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Remplit le TEXTE de chaque pièce jointe (navigateur, PDF, OCR d'image).

    Un échec d'extraction **n'interrompt jamais** le message : il devient un motif
    lisible et la pièce jointe reste attachée. Aucun contenu n'est inventé.
    """
    from . import extraction, web_links

    enrichis: list[dict[str, Any]] = []
    for item in attachments:
        courant = dict(item)
        liens: list[str] = []
        try:
            resultat = await extraction.extract(
                db,
                name=str(courant.get("name") or ""),
                mime=str(courant.get("mime") or ""),
                content=str(courant.get("content") or ""),
                data_b64=str(courant.get("data") or ""),
            )
            courant["content"] = str(resultat.get("text") or "")[:MAX_ATTACHMENT_CHARS]
            courant["extract_method"] = str(resultat.get("method") or "aucune")
            courant["extract_detail"] = str(resultat.get("detail") or "")
            liens = list(resultat.get("links") or [])
        except extraction.ExtractionError as error:
            courant["extract_method"] = "echec"
            courant["extract_detail"] = str(error)

        # Un document renvoie souvent vers le contenu au lieu de le contenir : on va
        # donc LIRE les liens (annotations PDF + URL écrites dans le texte extrait).
        # Les garde-fous (adresses internes refusées, plafonds) vivent dans web_links.
        liens = _liens_uniques(liens + web_links.urls_dans_texte(courant["content"]))
        if liens:
            pages = await web_links.lire_liens(liens)
            courant["links"] = [_resume_lien(page) for page in pages]
            bloc = web_links.bloc_prompt(pages)
            if bloc:
                courant["content"] = (
                    f"{courant['content']}\n\n{bloc}".strip()[:MAX_ATTACHMENT_CHARS]
                )
        enrichis.append(courant)
    return enrichis


def _liens_uniques(liens: list[str]) -> list[str]:
    """Dédoublonne les liens en conservant l'ordre d'apparition."""
    vus: list[str] = []
    for lien in liens:
        propre = str(lien or "").strip()
        if propre and propre not in vus:
            vus.append(propre)
    return vus


def _resume_lien(page: dict[str, Any]) -> dict[str, Any]:
    """Résumé d'un lien lu (sans son texte, qui vit dans le contenu du document)."""
    return {
        "url": str(page.get("url") or ""),
        "statut": page.get("statut"),
        "titre": str(page.get("titre") or ""),
        "detail": str(page.get("detail") or ""),
    }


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
            methode = str(item.get("extract_method") or "")
            provenance = f" — extrait via {methode}" if methode and methode != "client" else ""
            blocs.append(f"{entete}{provenance}\n\n{texte}")
        else:
            motif = str(item.get("extract_detail") or "aucun texte extrait")
            blocs.append(f"{entete}\n\n(Contenu non exploitable : {motif})")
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
                "extract": str(item.get("extract_method") or "aucune"),
                "detail": str(item.get("extract_detail") or ""),
                "links": list(item.get("links") or []),
            }
        )
    return references
