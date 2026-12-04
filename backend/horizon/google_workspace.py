"""Couche d'intégration **Google Workspace Interne**.

Rôle : déposer des données **normalisées** dans l'espace Google **interne au
domaine** (Sheets, Drive) par le mécanisme **sans consentement** — compte de
service, éventuellement en **délégation domain-wide**
(``HORIZON_GOOGLE_IMPERSONATE_USER``).

Découplage voulu (voir ``docs/google-workspace-integration.md``) :

- **Amont (externe)** — ``oauth_connectors.py``, ``mayela_feed.py``, webhooks, n8n,
  transferts depuis une boîte ``@gmail.com`` externe : ces briques *apportent* des
  données. Elles ne connaissent PAS Workspace.
- **Ici (interne)** — ce module *dépose* ces données dans Workspace. Il ne sait PAS
  d'où elles viennent.

Rien n'est inventé : sans identifiants, tout fonctionne en **mode simulation
(``dryRun``)** et renvoie exactement ce qui serait fait. Aucun jeton, clé ou secret
n'est journalisé.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any, Iterable, Sequence
from urllib.parse import quote

from . import google_cloud

log = logging.getLogger(__name__)

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"

# Variables attendues par cette brique. Aucune n'est obligatoire : sans elles, le
# module reste en simulation et le serveur démarre normalement.
ENV_VARS: tuple[str, ...] = (
    "HORIZON_GOOGLE_SA_FILE",
    "HORIZON_GOOGLE_SA_JSON",
    "HORIZON_GOOGLE_CLOUD_PROJECT",
    "HORIZON_GOOGLE_IMPERSONATE_USER",
    "HORIZON_GOOGLE_WORKSPACE_DOMAIN",
    "HORIZON_GOOGLE_SHEETS_ID",
    "HORIZON_GOOGLE_DRIVE_FOLDER_ID",
)


class WorkspaceError(RuntimeError):
    """Erreur lisible, jamais porteuse de secret."""


class WorkspaceNotConfigured(WorkspaceError):
    """La brique Workspace n'est pas encore activée (cas normal, non bloquant)."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def domain() -> str:
    """Domaine Workspace visé (ex. ``exemple.com``). Vide = non restreint."""
    return _env("HORIZON_GOOGLE_WORKSPACE_DOMAIN")


def default_spreadsheet_id() -> str:
    return _env("HORIZON_GOOGLE_SHEETS_ID")


def default_drive_folder_id() -> str:
    return _env("HORIZON_GOOGLE_DRIVE_FOLDER_ID")


def is_configured() -> bool:
    """Vrai si un compte de service utilisable est présent."""
    try:
        google_cloud.service_account_info()
        return True
    except google_cloud.GoogleCloudError:
        return False


def config_status() -> dict[str, Any]:
    """Ce qui est réellement configuré — pour que l'interface dise la vérité."""
    service = google_cloud.cloud_status()
    incarne = str(service.get("utilisateur_incarne") or "")
    if incarne:
        mode = "delegation-domain-wide"
    elif service.get("compte_de_service"):
        mode = "compte-de-service"
    else:
        mode = "simulation"
    return {
        "active": bool(service.get("compte_de_service")),
        "domaine": domain(),
        "adresse_compte_de_service": service.get("adresse_compte_de_service") or "",
        "utilisateur_incarne": incarne,
        "mode": mode,
        "feuille_par_defaut": default_spreadsheet_id(),
        "dossier_drive_par_defaut": default_drive_folder_id(),
    }


def validate_config() -> dict[str, Any]:
    """Contrôle **NON bloquant** au démarrage.

    Ne lève jamais : renvoie un rapport lisible. Le serveur démarre même si la
    brique Google Workspace n'est pas encore activée.
    """
    rapport = config_status()
    rapport["identifiants_presents"] = is_configured()
    avertissements: list[str] = []
    if not rapport["identifiants_presents"]:
        avertissements.append(
            "Compte de service absent : mode simulation. Renseignez "
            "HORIZON_GOOGLE_SA_FILE (ou HORIZON_GOOGLE_SA_JSON) pour activer "
            "l'écriture réelle vers Workspace."
        )
    elif not rapport["utilisateur_incarne"]:
        avertissements.append(
            "Compte de service sans délégation : seules les ressources partagées "
            "avec son adresse sont accessibles. Renseignez "
            "HORIZON_GOOGLE_IMPERSONATE_USER pour agir au nom d'un utilisateur du "
            "domaine (la délégation domain-wide doit être autorisée dans la console "
            "Admin Workspace)."
        )
    rapport["avertissements"] = avertissements
    return rapport


def _simulation(dry_run: bool | None) -> bool:
    """Simulation si demandée explicitement, ou forcée tant que rien n'est configuré."""
    if dry_run is not None:
        return dry_run
    return not is_configured()


def _normaliser(rows: Iterable[Sequence[Any]]) -> list[list[Any]]:
    """Convertit toute valeur en cellule sûre (texte, nombre, booléen ou JSON)."""
    propre: list[list[Any]] = []
    for index, ligne in enumerate(rows, start=1):
        if not isinstance(ligne, (list, tuple)):
            raise WorkspaceError(
                f"Ligne {index} invalide : une liste de cellules est attendue."
            )
        propre.append([_cellule(valeur) for valeur in ligne])
    return propre


def _cellule(valeur: Any) -> Any:
    if valeur is None or isinstance(valeur, (str, int, float, bool)):
        return valeur
    return json.dumps(valeur, ensure_ascii=False)


def _feuille_url(spreadsheet_id: str, suffixe: str) -> str:
    return f"{SHEETS_API}/{quote(spreadsheet_id, safe='')}{suffixe}"


async def append_to_sheet(
    spreadsheet_id: str,
    range_a1: str,
    rows: Iterable[Sequence[Any]],
    *,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    """Ajoute des lignes à une feuille (Sheets v4, ``values:append``).

    ``rows`` : itérable de lignes, chacune étant une liste de cellules. Les valeurs
    non scalaires sont sérialisées en JSON. En simulation, renvoie un aperçu.
    """
    if not spreadsheet_id:
        raise WorkspaceError("Identifiant de tableur requis (spreadsheet_id).")
    if not range_a1:
        raise WorkspaceError("Plage A1 requise (ex. « Feuille 1!A:D »).")
    lignes = _normaliser(rows)
    if not lignes:
        raise WorkspaceError("Aucune ligne à ajouter.")

    if _simulation(dry_run):
        log.info("workspace.simulation action=append_to_sheet lignes=%d", len(lignes))
        return {
            "simule": True,
            "action": "append_to_sheet",
            "spreadsheet_id": spreadsheet_id,
            "range": range_a1,
            "lignes": len(lignes),
            "apercu": lignes[:3],
        }

    url = _feuille_url(spreadsheet_id, f"/values/{quote(range_a1, safe='')}:append")
    resultat = await google_cloud.cloud_request(
        url,
        method="POST",
        params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
        payload={"values": lignes},
        scopes=[SHEETS_SCOPE],
    )
    log.info("workspace.append_to_sheet lignes=%d", len(lignes))
    mises_a_jour = (resultat or {}).get("updates") or {}
    return {
        "simule": False,
        "action": "append_to_sheet",
        "spreadsheet_id": spreadsheet_id,
        "range": range_a1,
        "lignes": len(lignes),
        "cellules_ecrites": mises_a_jour.get("updatedCells"),
    }


async def read_range(
    spreadsheet_id: str,
    range_a1: str,
    *,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    """Lit une plage (Sheets v4, ``values``) et renvoie ses lignes brutes."""
    if not spreadsheet_id:
        raise WorkspaceError("Identifiant de tableur requis (spreadsheet_id).")
    if not range_a1:
        raise WorkspaceError("Plage A1 requise.")
    if _simulation(dry_run):
        log.info("workspace.simulation action=read_range")
        return {
            "simule": True,
            "action": "read_range",
            "spreadsheet_id": spreadsheet_id,
            "range": range_a1,
            "valeurs": [],
        }
    url = _feuille_url(spreadsheet_id, f"/values/{quote(range_a1, safe='')}")
    resultat = await google_cloud.cloud_request(url, method="GET", scopes=[SHEETS_SCOPE])
    valeurs = list((resultat or {}).get("values") or [])
    return {
        "simule": False,
        "action": "read_range",
        "spreadsheet_id": spreadsheet_id,
        "range": (resultat or {}).get("range") or range_a1,
        "valeurs": valeurs,
    }


def _trouver_ligne(valeurs: Sequence[Sequence[Any]], colonne: int, cle: str) -> int | None:
    """Index (0-based) de la première ligne dont la colonne vaut ``cle``."""
    for index, ligne in enumerate(valeurs):
        cellule = ligne[colonne] if colonne < len(ligne) else ""
        if str(cellule) == cle:
            return index
    return None


def _ligne_a1(range_a1: str, index: int) -> str:
    """Plage d'UNE ligne, déduite d'une plage de référence.

    « Feuille 1!A:D » + index 2 → « Feuille 1!A3:D3 ». Gère l'absence de feuille.
    """
    if "!" in range_a1:
        feuille, plage = range_a1.split("!", 1)
        prefixe = f"{feuille}!"
    else:
        plage, prefixe = range_a1, ""
    debut, _, fin = plage.partition(":")
    fin = fin or debut
    colonne_debut = "".join(car for car in debut if car.isalpha())
    colonne_fin = "".join(car for car in fin if car.isalpha())
    numero = index + 1
    return f"{prefixe}{colonne_debut}{numero}:{colonne_fin}{numero}"


async def upsert_record(
    spreadsheet_id: str,
    range_a1: str,
    key_column: int,
    record: Sequence[Any],
    *,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    """Insère **ou** met à jour une ligne selon une clé.

    ``key_column`` : index **0-based** de la colonne porteuse de la clé. Si une
    ligne de la plage a la même valeur, elle est remplacée ; sinon la ligne est
    ajoutée. Rend les flux **idempotents** (webhook rejoué, n8n relancé, transfert
    rejoué depuis une boîte externe).
    """
    if key_column < 0:
        raise WorkspaceError("key_column doit être un index de colonne positif ou nul.")
    ligne = _normaliser([record])[0]
    if key_column >= len(ligne):
        raise WorkspaceError(
            f"key_column {key_column} hors de la ligne ({len(ligne)} cellules)."
        )
    cle = str(ligne[key_column])

    if _simulation(dry_run):
        log.info("workspace.simulation action=upsert_record")
        return {
            "simule": True,
            "action": "upsert_record",
            "spreadsheet_id": spreadsheet_id,
            "range": range_a1,
            "cle": cle,
            "decision": "simulee",
        }

    lecture = await read_range(spreadsheet_id, range_a1)
    index = _trouver_ligne(lecture["valeurs"], key_column, cle)
    if index is None:
        resultat = await append_to_sheet(spreadsheet_id, range_a1, [ligne])
        return {**resultat, "action": "upsert_record", "decision": "ajoutee", "cle": cle}

    cible = _ligne_a1(range_a1, index)
    url = _feuille_url(spreadsheet_id, f"/values/{quote(cible, safe='')}")
    await google_cloud.cloud_request(
        url,
        method="PUT",
        params={"valueInputOption": "USER_ENTERED"},
        payload={"values": [ligne]},
        scopes=[SHEETS_SCOPE],
    )
    log.info("workspace.upsert_record decision=mise_a_jour")
    return {
        "simule": False,
        "action": "upsert_record",
        "spreadsheet_id": spreadsheet_id,
        "range": cible,
        "cle": cle,
        "decision": "mise_a_jour",
    }


def _multipart(metadata: dict[str, Any], contenu: bytes, mime_type: str) -> tuple[bytes, str]:
    """Corps ``multipart/related`` pour l'API Drive (métadonnées + contenu)."""
    frontiere = f"horizon-{uuid.uuid4().hex}"
    corps = b"".join(
        [
            f"--{frontiere}\r\n".encode("ascii"),
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
            json.dumps(metadata, ensure_ascii=False).encode("utf-8"),
            b"\r\n",
            f"--{frontiere}\r\n".encode("ascii"),
            f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"),
            contenu,
            b"\r\n",
            f"--{frontiere}--\r\n".encode("ascii"),
        ]
    )
    return corps, f"multipart/related; boundary={frontiere}"


async def upload_to_drive(
    name: str,
    content: bytes | str,
    *,
    folder_id: str | None = None,
    mime_type: str = "text/plain",
    dry_run: bool | None = None,
) -> dict[str, Any]:
    """Dépose un fichier dans Drive (``files``, ``uploadType=multipart``).

    ``folder_id`` par défaut : ``HORIZON_GOOGLE_DRIVE_FOLDER_ID``. En simulation,
    renvoie la taille et la cible **sans rien créer**.
    """
    if not name:
        raise WorkspaceError("Nom de fichier requis.")
    donnees = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    dossier = (folder_id or default_drive_folder_id()).strip()

    if _simulation(dry_run):
        log.info("workspace.simulation action=upload_to_drive octets=%d", len(donnees))
        return {
            "simule": True,
            "action": "upload_to_drive",
            "nom": name,
            "octets": len(donnees),
            "dossier": dossier,
        }

    metadonnees: dict[str, Any] = {"name": name}
    if dossier:
        metadonnees["parents"] = [dossier]
    corps, type_contenu = _multipart(metadonnees, donnees, mime_type)
    resultat = await google_cloud.cloud_request(
        f"{DRIVE_UPLOAD_API}/files",
        method="POST",
        params={"uploadType": "multipart", "fields": "id,name,webViewLink"},
        content=corps,
        content_type=type_contenu,
        scopes=[DRIVE_SCOPE],
    )
    log.info("workspace.upload_to_drive octets=%d", len(donnees))
    return {
        "simule": False,
        "action": "upload_to_drive",
        "nom": name,
        "octets": len(donnees),
        "fichier_id": (resultat or {}).get("id"),
        "lien": (resultat or {}).get("webViewLink"),
    }
