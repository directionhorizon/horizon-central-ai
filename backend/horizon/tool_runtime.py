"""Exécution des mains (outils) des agents.

Chaque main possède un chemin d'exécution défini :
- une main « native » est réellement exécutée ici ;
- une main qui dépend d'un service externe (connecteur, MCP, matériel) refuse
  honnêtement tant que ce service n'est pas disponible : jamais de faux résultat.

Garde-fous : tout accès fichier est confiné à un espace de travail autorisé,
chaque commande a un délai maximal, et les sorties sont bornées.
"""
from __future__ import annotations

import asyncio
import base64
import json
from contextvars import ContextVar

import os
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import quote

import httpx

from . import approvals
from . import payment_providers
from . import tool_policy
from .db import now
from .repositories import operations

DEFAULT_TIMEOUT = 20.0
MAX_OUTPUT = 20000

#: Espace de travail autorisé : aucune main ne peut sortir de ce dossier.
WORKSPACE = Path(os.getenv("HORIZON_WORKSPACE_DIR", "./workspace")).resolve()

Handler = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]
_HANDLERS: dict[str, Handler] = {}


class ToolError(RuntimeError):
    """Erreur d'exécution d'une main, message lisible et sans secret."""


class ToolDenied(ToolError):
    """Refus d'autorisation décidé par la politique contextuelle (gate central).

    Sous-classe de `ToolError` : les appelants internes qui attrapent déjà
    `ToolError` continuent de fonctionner, et le refus reste journalisé.
    """

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


#: Clé réservée où le contexte d'autorisation est conservé avec une tâche planifiée.
CONTEXT_KEY = "_horizon_contexte"

#: Contexte d'autorisation de l'appel en cours (identité, autorité, origine).
_CALL_CONTEXT: ContextVar[dict[str, str]] = ContextVar("horizon_tool_context", default={})


def handler(tool_id: str):
    """Déclare le gestionnaire d'une main."""

    def decorate(fn: Handler) -> Handler:
        _HANDLERS[tool_id] = fn
        return fn

    return decorate


def is_executable(tool_id: str) -> bool:
    return tool_id in _HANDLERS


def executable_tools() -> list[str]:
    return sorted(_HANDLERS)


def sync_catalog_status(db: Any) -> list[str]:
    """Aligne l'état affiché du catalogue sur la réalité de l'exécution.

    Une main réellement branchée (un gestionnaire existe) passe de « planned » à
    « ready » : l'interface ne doit jamais annoncer « prévu » ce qui fonctionne.
    Une main désactivée (`disabled`) n'est jamais réactivée automatiquement, et
    une main sans gestionnaire reste « planned » (aucun faux état).
    """
    if not _HANDLERS:
        return []
    tool_ids = sorted(_HANDLERS)
    placeholders = ",".join("?" for _ in tool_ids)
    rows = db.execute(
        f"SELECT id, status FROM tools WHERE id IN ({placeholders})", tool_ids
    ).fetchall()
    updated: list[str] = []
    stamp = now()
    for row in rows:
        if str(row["status"] or "") != "planned":
            continue
        db.execute(
            "UPDATE tools SET status='ready', updated_at=? WHERE id=?",
            (stamp, row["id"]),
        )
        updated.append(str(row["id"]))
    return updated


def _clip(text: str) -> str:
    return text[:MAX_OUTPUT]


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_path(rel: str) -> Path:
    """Résout un chemin relatif en le confinant à l'espace de travail."""
    cleaned = (rel or "").strip().lstrip("/\\")
    target = (WORKSPACE / cleaned).resolve()
    try:
        target.relative_to(WORKSPACE)
    except ValueError:
        raise ToolError("Chemin hors de l'espace de travail autorisé.")
    return target


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(WORKSPACE))
    except ValueError:
        return str(path)


# --- Famille 1 : machine (fichiers, code, terminal) -------------------------

@handler("tool-file-list")
async def _file_list(_db, params: dict[str, Any]) -> dict[str, Any]:
    target = _safe_path(params.get("path", "."))
    if not target.is_dir():
        raise ToolError("Dossier introuvable.")
    items = sorted(entry.name for entry in target.iterdir())
    return {"path": _rel(target), "items": items[:500], "count": len(items)}


@handler("tool-file-read")
async def _file_read(_db, params: dict[str, Any]) -> dict[str, Any]:
    target = _safe_path(params.get("path", ""))
    if not target.is_file():
        raise ToolError("Fichier introuvable.")
    return {
        "path": _rel(target),
        "content": _clip(target.read_text(encoding="utf-8", errors="replace")),
    }


@handler("tool-file-write")
async def _file_write(_db, params: dict[str, Any]) -> dict[str, Any]:
    if not str(params.get("path") or "").strip():
        raise ToolError("Chemin requis.")
    target = _safe_path(params.get("path", ""))
    target.parent.mkdir(parents=True, exist_ok=True)
    content = str(params.get("content", ""))
    target.write_text(content, encoding="utf-8")
    return {"path": _rel(target), "bytes": len(content.encode("utf-8"))}


@handler("tool-file-patch")
async def _file_patch(_db, params: dict[str, Any]) -> dict[str, Any]:
    target = _safe_path(params.get("path", ""))
    if not target.is_file():
        raise ToolError("Fichier introuvable.")
    old, new = str(params.get("old", "")), str(params.get("new", ""))
    if not old:
        raise ToolError("Texte à remplacer manquant.")
    text = target.read_text(encoding="utf-8", errors="replace")
    if old not in text:
        raise ToolError("Texte à remplacer introuvable dans le fichier.")
    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    return {"path": _rel(target), "patched": True}


def _run_process(argv: list[str] | str, shell: bool) -> dict[str, Any]:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            argv, cwd=str(WORKSPACE), shell=shell,
            capture_output=True, text=True, timeout=DEFAULT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        raise ToolError(f"Délai dépassé ({DEFAULT_TIMEOUT:.0f} s).") from error
    return {
        "stdout": _clip(proc.stdout),
        "stderr": _clip(proc.stderr),
        "returncode": proc.returncode,
    }


@handler("tool-code-python")
async def _code_python(_db, params: dict[str, Any]) -> dict[str, Any]:
    code = str(params.get("code", ""))
    if not code.strip():
        raise ToolError("Code manquant.")
    return await asyncio.to_thread(_run_process, [sys.executable, "-c", code], False)


@handler("tool-terminal")
async def _terminal(_db, params: dict[str, Any]) -> dict[str, Any]:
    command = str(params.get("command", "")).strip()
    if not command:
        raise ToolError("Commande manquante.")
    return await asyncio.to_thread(_run_process, command, True)


# --- Famille 2 : monde (web, flux, notifications) ---------------------------

def _require_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ToolError("URL http(s) requise.")
    return url


@handler("tool-web-extract")
async def _web_extract(_db, params: dict[str, Any]) -> dict[str, Any]:
    url = _require_url(params.get("url"))
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": "horizon-agent"})
    if response.status_code >= 400:
        raise ToolError(f"HTTP {response.status_code} sur {url}.")
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", response.text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return {"url": url, "text": _clip(text)}


@handler("tool-api-call")
async def _api_call(_db, params: dict[str, Any]) -> dict[str, Any]:
    url = _require_url(params.get("url"))
    method = str(params.get("method", "GET")).upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise ToolError("Méthode non autorisée.")
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=False) as client:
        response = await client.request(method, url, json=params.get("body"))
    return {"status": response.status_code, "body": _clip(response.text)}


@handler("tool-rss")
async def _rss(_db, params: dict[str, Any]) -> dict[str, Any]:
    url = _require_url(params.get("url"))
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        response = await client.get(url)
    if response.status_code >= 400:
        raise ToolError(f"HTTP {response.status_code} sur {url}.")
    try:
        root = ET.fromstring(response.text)
    except ET.ParseError as error:
        raise ToolError("Flux RSS illisible.") from error
    items: list[dict[str, str]] = []
    for node in root.iter():
        if node.tag.endswith("item") or node.tag.endswith("entry"):
            title = next((c.text for c in node if c.tag.endswith("title")), "")
            link = next((c.get("href") or c.text for c in node if c.tag.endswith("link")), "")
            items.append({"title": (title or "").strip(), "link": (link or "").strip()})
    return {"url": url, "items": items[:50], "count": len(items)}


@handler("tool-notifications")
async def _notifications(_db, params: dict[str, Any]) -> dict[str, Any]:
    message = str(params.get("message", "")).strip()
    if not message:
        raise ToolError("Message requis.")
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    log = WORKSPACE / "notifications.log"
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": _stamp(), "message": message}, ensure_ascii=False) + "\n")
    return {"notified": True, "message": message}


# --- Famille 3 : données (extraction structurée) ----------------------------

EXTRACT_PROMPT = (
    "Tu es l'extracteur de HORIZON CENTRAL AI. À partir du texte fourni, "
    "renvoie UNIQUEMENT un objet JSON valide, sans commentaire ni texte autour. "
    "N'invente aucune valeur : si une information est absente, mets null."
)


@handler("tool-data-extract")
async def _data_extract(db, params: dict[str, Any]) -> dict[str, Any]:
    from . import llm, native_engine

    text = str(params.get("text") or "").strip()
    if not text:
        raise ToolError("Texte à analyser manquant.")
    fields = params.get("fields")
    if isinstance(fields, list):
        fields_hint = ", ".join(str(item).strip() for item in fields if str(item).strip())
    else:
        fields_hint = str(fields or "").strip()
    instruction = str(params.get("instruction") or "").strip()

    directives = [EXTRACT_PROMPT]
    if fields_hint:
        directives.append(f"Champs à extraire : {fields_hint}.")
    if instruction:
        directives.append(instruction)
    try:
        provider = native_engine.choose_provider(db)
    except native_engine.NativeEngineError as error:
        raise ToolError(str(error)) from error
    try:
        result = await llm.chat(
            provider,
            [
                {"role": "system", "content": " ".join(directives)},
                {"role": "user", "content": _clip(text)},
            ],
            temperature=0.0,
        )
    except llm.LLMError as error:
        raise ToolError(str(error)) from error
    return {
        "extracted": result.get("content", ""),
        "fields": fields_hint or None,
        "model": result.get("model"),
    }


# --- Famille 3 : documents (lecture PDF) ------------------------------------

@handler("tool-pdf-read")
async def _pdf_read(_db, params: dict[str, Any]) -> dict[str, Any]:
    target = _safe_path(params.get("path", ""))
    if not target.is_file():
        raise ToolError("Fichier introuvable.")
    try:
        from pypdf import PdfReader
    except ImportError as error:
        raise ToolError("Lecture PDF indisponible : bibliothèque pypdf absente.") from error
    try:
        reader = PdfReader(str(target))
        all_pages = list(reader.pages)
    except Exception as error:  # pypdf lève des erreurs variées selon le fichier
        raise ToolError("PDF illisible ou corrompu.") from error
    texts: list[str] = []
    for page in all_pages[:50]:
        try:
            texts.append((page.extract_text() or "").strip())
        except Exception:  # une page illisible ne doit pas faire échouer tout le document
            texts.append("")
    return {
        "path": _rel(target),
        "pages": len(all_pages),
        "text": _clip("\n".join(texts)),
    }


# --- Famille 5 : méta (mémoire, compétences) --------------------------------

@handler("tool-skills")
async def _skills(db, params: dict[str, Any]) -> dict[str, Any]:
    query = str(params.get("query", "")).strip().lower()
    rows = db.execute("SELECT id,name,category FROM skills ORDER BY name LIMIT 200").fetchall()
    items = [dict(row) for row in rows]
    if query:
        items = [item for item in items if query in (item["name"] or "").lower()]
    return {"count": len(items), "items": items[:50]}


@handler("tool-memory")
async def _memory(db, params: dict[str, Any]) -> dict[str, Any]:
    rows = db.execute(
        "SELECT id,title,project_id,created_at FROM documents ORDER BY created_at DESC LIMIT 50"
    ).fetchall()
    return {"count": len(rows), "items": [dict(row) for row in rows]}


PLAN_PROMPT = (
    "Tu es le planificateur de HORIZON CENTRAL AI. Réponds UNIQUEMENT par un "
    "objet JSON : {\"title\": \"...\", \"steps\": [{\"title\": \"...\"}]} "
    "(2 à 12 étapes, aucune étape ne prétend être exécutée)."
)


@handler("tool-plan")
async def _plan(db, params: dict[str, Any]) -> dict[str, Any]:
    from . import llm, native_engine

    request = str(params.get("request") or params.get("goal") or "").strip()
    if not request:
        raise ToolError("Objectif manquant.")
    try:
        provider = native_engine.choose_provider(db)
    except native_engine.NativeEngineError as error:
        raise ToolError(str(error)) from error
    try:
        result = await llm.chat(
            provider,
            [
                {"role": "system", "content": PLAN_PROMPT},
                {"role": "user", "content": request},
            ],
            temperature=0.1,
        )
    except llm.LLMError as error:
        raise ToolError(str(error)) from error
    return {"plan": result.get("content", ""), "model": result.get("model")}


@handler("tool-delegate")
async def _delegate(db, params: dict[str, Any]) -> dict[str, Any]:
    from . import native_engine
    from .repositories import orchestrators

    system_id = str(params.get("system_id") or "").strip()
    task = str(params.get("task") or "").strip()
    if not system_id:
        raise ToolError("Système cible requis.")
    if not task:
        raise ToolError("Tâche requise.")
    system = orchestrators.get_orchestrator(db, system_id)
    if system is None:
        raise ToolError("Système d'orchestration introuvable.")
    mission = {
        "title": str(params.get("title") or "Tâche déléguée"),
        "description": task,
        "priority": "normal",
    }
    target_agent = str(params.get("agent_id") or "").strip() or None
    try:
        result = await native_engine.run_mission(db, system, mission, agent_id=target_agent)
    except native_engine.NativeEngineError as error:
        raise ToolError(str(error)) from error
    return {"agent": result["agent_name"], "output": result["output"], "run_id": result["run_id"]}


def _limit_of(params: dict[str, Any], default: int = 20) -> int:
    """Borne de lecture, toujours valide (1..100)."""
    try:
        return max(1, min(int(params.get("limit") or default), 100))
    except (TypeError, ValueError):
        return default


#: Projet utilisé quand une mission est créée sans rattachement explicite.
DEFAULT_PROJECT_NAME = "Général"


def _pick(params: dict[str, Any], *names: str, default: str = "") -> str:
    """Première valeur non vide parmi plusieurs noms de paramètre possibles.

    Les modèles proposent volontiers `nom` au lieu de `name`, `titre` au lieu de
    `title`, `projet_id` au lieu de `project_id`… On accepte ces variantes pour que
    la main **réponde** au lieu d'échouer sur une différence de vocabulaire.
    """
    for name in names:
        value = params.get(name)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return default


@handler("tool-project-create")
async def _project_create(db, params: dict[str, Any]) -> dict[str, Any]:
    """Crée un **projet réel** dans HORIZON (déclenché depuis la conversation)."""
    from .repositories import projects as projects_repo

    name = _pick(params, "name", "nom", "title", "titre", "project_name", "projet")
    if not name:
        raise ToolError("Nom du projet requis.")
    description = _pick(params, "description", "desc", "details")
    status = _pick(params, "status", "etat", "state", default="active")[:40] or "active"
    project = projects_repo.create_project(db, name[:160], description[:4000], status)
    return {"created": True, "project": project}


@handler("tool-project-list")
async def _project_list(db, params: dict[str, Any]) -> dict[str, Any]:
    """Liste les projets réels de HORIZON."""
    from .repositories import projects as projects_repo

    status = _pick(params, "status", "etat", "state") or None
    items = projects_repo.list_projects(db, status)
    return {"count": len(items), "items": items[: _limit_of(params)]}


@handler("tool-mission-create")
async def _mission_create(db, params: dict[str, Any]) -> dict[str, Any]:
    """Crée une **mission réelle**, rattachée à un projet.

    Une mission appartient toujours à un projet (contrainte de la base). Si aucun
    `project_id` n'est fourni, on utilise — ou on crée — le projet « Général » :
    c'est explicite et renvoyé dans le résultat, jamais silencieux.
    """
    from .repositories import missions as missions_repo
    from .repositories import projects as projects_repo

    title = _pick(params, "title", "titre", "name", "nom", "mission_title")
    if not title:
        raise ToolError("Titre de mission requis.")
    project_id = _pick(params, "project_id", "projet_id", "project", "projet")
    created_project = None
    if not project_id:
        existing = next(
            (
                item
                for item in projects_repo.list_projects(db)
                if str(item.get("name") or "").strip().lower() == DEFAULT_PROJECT_NAME.lower()
            ),
            None,
        )
        if existing is not None:
            project_id = str(existing["id"])
        else:
            created_project = projects_repo.create_project(
                db,
                DEFAULT_PROJECT_NAME,
                "Projet par défaut des missions créées depuis la conversation.",
                "active",
            )
            project_id = str(created_project["id"])
    elif projects_repo.get_project(db, project_id) is None:
        raise ToolError(f"Projet « {project_id} » introuvable.")

    mission = missions_repo.create_mission(
        db,
        {
            "project_id": project_id,
            "title": title[:200],
            "description": str(params.get("description") or "").strip()[:4000],
            "status": (str(params.get("status") or "draft").strip() or "draft")[:40],
            "priority": (str(params.get("priority") or "normal").strip() or "normal")[:20],
            "orchestrator_id": str(params.get("system_id") or "").strip() or None,
        },
    )
    result: dict[str, Any] = {"created": True, "mission": mission, "project_id": project_id}
    if created_project is not None:
        result["project_created"] = created_project
    return result


@handler("tool-mission-list")
async def _mission_list(db, params: dict[str, Any]) -> dict[str, Any]:
    """Liste les missions réelles et leur avancement."""
    from .repositories import missions as missions_repo

    items = missions_repo.list_missions(
        db,
        project_id=str(params.get("project_id") or "").strip() or None,
        status=str(params.get("status") or "").strip() or None,
    )
    limit = _limit_of(params)
    return {"count": len(items), "items": items[:limit]}


@handler("tool-mission-run")
async def _mission_run(db, params: dict[str, Any]) -> dict[str, Any]:
    """**Exécute réellement** une mission avec le moteur natif HORIZON.

    L'exécution est tracée dans les étapes de la mission (qui, quand, résultat).
    Aucun contenu n'est inventé : la sortie est celle de l'agent qui a travaillé.
    """
    from . import native_engine
    from .repositories import missions as missions_repo
    from .repositories import orchestrators as orchestrators_repo

    mission_id = _pick(params, "mission_id", "mission", "id", "missionId", "tache_id")
    if not mission_id:
        raise ToolError("Identifiant de mission requis (mission_id).")
    mission = missions_repo.get_mission(db, mission_id)
    if mission is None:
        raise ToolError("Mission introuvable.")

    system_id = (
        str(params.get("system_id") or "").strip()
        or str(mission.get("orchestrator_id") or "").strip()
        or "system-horizon-assistant"
    )
    system = orchestrators_repo.get_orchestrator(db, system_id)
    if system is None:
        raise ToolError(f"Système d'orchestration « {system_id} » introuvable.")

    step_title = str(
        params.get("step_title") or "Exécution demandée depuis la conversation"
    ).strip()
    missions_repo.add_step(
        db, mission_id, {"title": step_title[:200], "assigned_orchestrator_id": system_id}
    )
    steps = (missions_repo.get_mission(db, mission_id) or {}).get("steps") or []
    step_id = str(steps[-1]["id"]) if steps else ""
    missions_repo.update_mission(db, mission_id, {"status": "running"})
    if step_id:
        missions_repo.update_step(db, mission_id, step_id, {"status": "running"})

    try:
        result = await native_engine.run_mission(
            db, system, mission, agent_id=str(params.get("agent_id") or "").strip() or None
        )
    except Exception as error:  # noqa: BLE001 — on trace l'échec, jamais de faux succès
        message = str(error)[:800]
        if step_id:
            missions_repo.update_step(
                db, mission_id, step_id, {"status": "failed", "error": message}
            )
        missions_repo.update_mission(db, mission_id, {"status": "failed"})
        raise ToolError(f"Exécution impossible : {message}") from error

    if step_id:
        missions_repo.update_step(db, mission_id, step_id, {"status": "completed"})
    missions_repo.update_mission(db, mission_id, {"status": "completed"})
    operations.log(
        db, actor="agent", action="mission.run", target_type="mission", target_id=mission_id,
        result="success",
        detail=(
            f"Système {system_id} · agent {result.get('agent_name')} · "
            f"run {result.get('run_id')}"
        ),
    )
    return {
        "mission_id": mission_id,
        "system": system_id,
        "agent": result.get("agent_name"),
        "run_id": result.get("run_id"),
        "output": str(result.get("output") or "")[:4000],
    }


GITHUB_API = "https://api.github.com"


def _github_headers() -> dict[str, str]:
    token = _env("HORIZON_GITHUB_TOKEN")
    if not token:
        raise ToolError(
            "Aucun jeton GitHub configuré (HORIZON_GITHUB_TOKEN). "
            "Créez un jeton d'accès personnel et ajoutez-le aux secrets du dépôt."
        )
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "HORIZON-CENTRAL-AI",
    }


async def _github_request(method: str, path: str, *, params: Any = None, payload: Any = None) -> Any:
    """Appel GitHub réel. Les erreurs sont explicites (jamais de faux résultat)."""
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            response = await client.request(
                method, f"{GITHUB_API}{path}",
                headers=_github_headers(), params=params or {}, json=payload,
            )
    except httpx.HTTPError as error:
        raise ToolError(f"GitHub injoignable ({type(error).__name__}).") from error
    if response.status_code == 404:
        raise ToolError("Ressource GitHub introuvable (dépôt, numéro ou chemin).")
    if response.status_code in (401, 403):
        raise ToolError(
            f"GitHub a refusé l'accès (HTTP {response.status_code}) : "
            "vérifiez le jeton (HORIZON_GITHUB_TOKEN) et ses permissions."
        )
    if response.status_code >= 400:
        # On remonte le motif EXACT de GitHub : un 422 sans explication est
        # inutilisable (« recherche refusée » ne dit pas quoi corriger).
        detail = ""
        try:
            data = response.json()
            if isinstance(data, dict):
                detail = str(data.get("message") or "").strip()
                errors = data.get("errors")
                if isinstance(errors, list) and errors:
                    extra = " ; ".join(
                        str((item or {}).get("message") or item) for item in errors[:3] if item
                    )
                    detail = f"{detail} — {extra}" if detail else extra
        except ValueError:
            detail = ""
        raise ToolError(
            f"GitHub a refusé la requête (HTTP {response.status_code})"
            + (f" : {detail[:300]}" if detail else ".")
        )
    if response.status_code == 204:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}


def _github_repo(params: dict[str, Any]) -> tuple[str, str]:
    """Owner + dépôt, avec repli sur `HORIZON_GITHUB_REPO` (« owner/name »)."""
    owner = _pick(params, "owner", "org", "organisation", "proprietaire")
    repo = _pick(params, "repo", "depot", "repository")
    if not owner or not repo:
        d_owner, _, d_repo = _env("HORIZON_GITHUB_REPO").partition("/")
        owner = owner or d_owner.strip()
        repo = repo or d_repo.strip()
    if not owner or not repo:
        raise ToolError(
            "Dépôt requis : précisez « owner » et « repo » "
            "(ou définissez HORIZON_GITHUB_REPO = owner/name)."
        )
    return owner, repo


@handler("tool-github")
async def _github(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lit GitHub : dépôts, issues, pull requests, commits, branches, fichiers, recherche, workflows."""
    action = _pick(params, "action", default="repos").lower().replace("-", "_").replace(" ", "_")
    for prefix in ("get_", "list_", "fetch_", "read_", "show_"):
        if action.startswith(prefix):
            action = action[len(prefix):]
            break
    return await _github_read(action, params)


async def _github_read(action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Actions de LECTURE GitHub (aucune écriture)."""
    limit = _limit_of(params, 20)

    if action in ("me", "user", "whoami"):
        data = await _github_request("GET", "/user")
        return {"action": "me", "login": data.get("login"), "name": data.get("name")}

    if action in ("search", "recherche", "search_issues"):
        query = _pick(params, "query", "q", "recherche")
        if not query:
            raise ToolError("Recherche requise (query).")
        # GitHub EXIGE « is:issue » (ou « is:pull-request ») sur /search/issues :
        # sans ce marqueur, il répond 422 « Query must include 'is:issue'… ».
        kind = _pick(params, "type", "kind", "genre", default="issues").lower()
        if not any(marker in query for marker in ("is:issue", "is:pull-request", "is:pr")):
            marker = (
                "is:pull-request"
                if kind in ("pulls", "pull", "pr", "prs", "pull-request", "pull_request")
                else "is:issue"
            )
            query = f"{query} {marker}"
        data = await _github_request("GET", "/search/issues", params={"q": query, "per_page": limit})
        items = [
            {
                "number": it.get("number"), "title": it.get("title"), "state": it.get("state"),
                "url": it.get("html_url"),
                "repository": str(it.get("repository_url") or "").split("/repos/")[-1],
            }
            for it in ((data or {}).get("items") or [])[:limit]
        ]
        return {"action": "search", "query": query, "count": len(items), "items": items}

    if action in ("search_code", "code", "code_search", "recherche_code"):
        query = _pick(params, "query", "q", "recherche")
        if not query:
            raise ToolError("Recherche de code requise (query).")
        owner = _pick(params, "owner", "org", "organisation")
        repo = _pick(params, "repo", "depot", "repository")
        if owner and repo and "repo:" not in query:
            query = f"repo:{owner}/{repo} {query}"
        data = await _github_request("GET", "/search/code", params={"q": query, "per_page": limit})
        items = [
            {
                "path": it.get("path"),
                "repository": (it.get("repository") or {}).get("full_name"),
                "url": it.get("html_url"),
            }
            for it in ((data or {}).get("items") or [])[:limit]
        ]
        return {"action": "search_code", "query": query, "count": len(items), "items": items}

    if action in ("search_repos", "search_repositories", "recherche_depots"):
        query = _pick(params, "query", "q", "recherche")
        if not query:
            raise ToolError("Recherche de dépôts requise (query).")
        data = await _github_request(
            "GET", "/search/repositories", params={"q": query, "per_page": limit}
        )
        items = [
            {
                "full_name": it.get("full_name"), "description": it.get("description"),
                "url": it.get("html_url"), "stars": it.get("stargazers_count"),
            }
            for it in ((data or {}).get("items") or [])[:limit]
        ]
        return {"action": "search_repos", "query": query, "count": len(items), "items": items}

    owner, repo = _github_repo(params)
    base = f"/repos/{owner}/{repo}"
    where = f"{owner}/{repo}"

    if action in ("repos", "repositories", "depots"):
        data = await _github_request(
            "GET", "/user/repos", params={"per_page": limit, "sort": "updated"}
        )
        items = [
            {
                "full_name": it.get("full_name"), "private": it.get("private"),
                "url": it.get("html_url"), "updated_at": it.get("updated_at"),
            }
            for it in (data or [])[:limit]
        ]
        return {"action": "repos", "count": len(items), "items": items}

    if action in ("repo", "depot", "info"):
        data = await _github_request("GET", base)
        return {
            "action": "repo",
            "repo": {
                "full_name": data.get("full_name"), "description": data.get("description"),
                "default_branch": data.get("default_branch"), "private": data.get("private"),
                "language": data.get("language"), "url": data.get("html_url"),
            },
        }

    if action in ("issues", "tickets"):
        data = await _github_request(
            "GET", f"{base}/issues", params={"state": "open", "per_page": limit}
        )
        items = [
            {
                "number": it.get("number"), "title": it.get("title"), "state": it.get("state"),
                "user": (it.get("user") or {}).get("login"), "url": it.get("html_url"),
            }
            for it in (data or []) if "pull_request" not in it
        ]
        return {"action": "issues", "repo": where, "count": len(items), "items": items}

    if action in ("pulls", "pull_requests", "prs"):
        data = await _github_request(
            "GET", f"{base}/pulls", params={"state": "open", "per_page": limit}
        )
        items = [
            {
                "number": it.get("number"), "title": it.get("title"), "state": it.get("state"),
                "user": (it.get("user") or {}).get("login"), "url": it.get("html_url"),
            }
            for it in (data or [])[:limit]
        ]
        return {"action": "pulls", "repo": where, "count": len(items), "items": items}

    if action in ("commits",):
        data = await _github_request("GET", f"{base}/commits", params={"per_page": limit})
        items = []
        for it in (data or [])[:limit]:
            commit = it.get("commit") or {}
            author = commit.get("author") or {}
            items.append({
                "sha": str(it.get("sha") or "")[:12],
                "message": str(commit.get("message") or "").splitlines()[0][:120],
                "author": author.get("name"), "date": author.get("date"),
            })
        return {"action": "commits", "repo": where, "count": len(items), "items": items}

    if action in ("branches",):
        data = await _github_request("GET", f"{base}/branches", params={"per_page": limit})
        items = [
            {"name": it.get("name"), "sha": str((it.get("commit") or {}).get("sha") or "")[:12]}
            for it in (data or [])[:limit]
        ]
        return {"action": "branches", "repo": where, "count": len(items), "items": items}

    if action in ("file", "fichier", "content"):
        path = _pick(params, "path", "chemin", "fichier")
        if not path:
            raise ToolError("Chemin de fichier requis (path).")
        data = await _github_request(
            "GET", f"{base}/contents/{path.lstrip('/')}",
            params={"ref": _pick(params, "branch", "branche", "ref") or "HEAD"},
        )
        content = ""
        if isinstance(data, dict) and data.get("content"):
            try:
                content = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001 — contenu binaire : on n'invente rien
                content = ""
        return {
            "action": "file", "path": path, "size": (data or {}).get("size"),
            "sha": (data or {}).get("sha"), "content": content[: MAX_OUTPUT // 2],
        }

    if action in ("runs", "workflows", "actions"):
        data = await _github_request("GET", f"{base}/actions/runs", params={"per_page": limit})
        items = [
            {
                "id": it.get("id"), "name": it.get("name"), "status": it.get("status"),
                "conclusion": it.get("conclusion"), "branch": it.get("head_branch"),
                "created_at": it.get("created_at"), "url": it.get("html_url"),
            }
            for it in (((data or {}).get("workflow_runs")) or [])[:limit]
        ]
        return {"action": "runs", "repo": where, "count": len(items), "items": items}

    raise ToolError(
        "Action GitHub inconnue (repos, repo, issues, pulls, commits, branches, file, "
        "search, search_code, search_repos, runs, me)."
    )


@handler("tool-github-write")
async def _github_write(db, params: dict[str, Any]) -> dict[str, Any]:
    """Agit sur GitHub : créer une issue, commenter, ouvrir une pull request, écrire un fichier."""
    action = _pick(params, "action", default="issue").lower().replace("-", "_").replace(" ", "_")
    for prefix in ("create_", "open_", "post_", "write_"):
        if action.startswith(prefix):
            action = action[len(prefix):]
            break
    owner, repo = _github_repo(params)
    base = f"/repos/{owner}/{repo}"

    if action in ("issue", "issues", "ticket"):
        title = _pick(params, "title", "titre", "name")
        if not title:
            raise ToolError("Titre de l'issue requis (title).")
        data = await _github_request(
            "POST", f"{base}/issues",
            payload={"title": title, "body": _pick(params, "body", "description", "texte")},
        )
        return {"created": True, "repo": f"{owner}/{repo}",
                "number": data.get("number"), "url": data.get("html_url")}

    if action in ("comment", "commentaire"):
        number = _pick(params, "number", "issue", "num")
        body = _pick(params, "body", "text", "texte", "comment")
        if not number or not body:
            raise ToolError("Numéro et texte du commentaire requis (number, body).")
        data = await _github_request(
            "POST", f"{base}/issues/{number}/comments", payload={"body": body}
        )
        return {"created": True, "id": data.get("id"), "url": data.get("html_url")}

    if action in ("pr", "pull_request", "pulls"):
        title = _pick(params, "title", "titre")
        head = _pick(params, "head", "source", "branche")
        if not title or not head:
            raise ToolError("Titre et branche source requis (title, head).")
        data = await _github_request(
            "POST", f"{base}/pulls",
            payload={
                "title": title, "head": head,
                "base": _pick(params, "base", "cible", "target") or "main",
                "body": _pick(params, "body", "description"),
            },
        )
        return {"created": True, "number": data.get("number"), "url": data.get("html_url")}

    if action in ("file", "fichier", "content"):
        path = _pick(params, "path", "chemin")
        content = _pick(params, "content", "contenu", "text", "texte")
        if not path or not content:
            raise ToolError("Chemin et contenu requis (path, content).")
        branch = _pick(params, "branch", "branche") or None
        existing: Any = None
        try:
            existing = await _github_request(
                "GET", f"{base}/contents/{path.lstrip('/')}",
                params={"ref": branch} if branch else {},
            )
        except ToolError:
            existing = None
        payload: dict[str, Any] = {
            "message": _pick(
                params, "message", "commit_message",
                default=f"Mise à jour de {path} par HORIZON",
            ),
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        }
        if branch:
            payload["branch"] = branch
        if isinstance(existing, dict) and existing.get("sha"):
            payload["sha"] = existing["sha"]
        data = await _github_request("PUT", f"{base}/contents/{path.lstrip('/')}", payload=payload)
        return {
            "written": True, "repo": f"{owner}/{repo}", "path": path,
            "sha": ((data or {}).get("content") or {}).get("sha"),
            "url": ((data or {}).get("commit") or {}).get("html_url"),
        }

    raise ToolError("Action inconnue (issue, comment, pr, file).")


@handler("tool-channels")
async def _channels(db, params: dict[str, Any]) -> dict[str, Any]:
    """Liste ou règle les BOUCHES autorisées (app web, bot Telegram…).

    Les bouches ne sont **pas figées dans le code** : elles vivent en base, donc on
    peut en changer l'état ou l'accès sans redéployer.
    """
    from . import channels as channels_repo

    action = _pick(params, "action", default="list").lower()
    channel_id = _pick(params, "channel_id", "id", "bouche")

    if action in ("", "list", "lister", "all"):
        items = channels_repo.list_channels(db)
        return {"count": len(items), "items": items}

    if action in ("get", "detail", "voir") and channel_id:
        item = channels_repo.get_channel(db, channel_id)
        if item is None:
            raise ToolError(f"Bouche « {channel_id} » introuvable.")
        return {"channel": item}

    if action in ("update", "set", "regler", "modifier", "patch") and channel_id:
        changes: dict[str, Any] = {}
        status = _pick(params, "status", "etat")
        if status:
            changes["status"] = status
        description = _pick(params, "description")
        if description:
            changes["description"] = description
        if "allowed_chat_ids" in params:
            changes["allowed_chat_ids"] = params.get("allowed_chat_ids")
        if not changes:
            raise ToolError("Rien à modifier (status, description, allowed_chat_ids).")
        try:
            updated = channels_repo.update_channel(db, channel_id, changes)
        except ValueError as error:
            raise ToolError(str(error)) from error
        if updated is None:
            raise ToolError(f"Bouche « {channel_id} » introuvable.")
        return {"updated": True, "channel": updated}

    raise ToolError("Action attendue : list, get ou update (avec channel_id).")


async def _vision_describe(db: Any, image_b64: str, question: str = "", media: str = "image/png") -> str:
    """Décrit une image par le modèle multimodal branché (message explicite si échec)."""
    from . import vision

    try:
        return await vision.describe(db, image_b64, question, media_type=media)
    except Exception as error:  # noqa: BLE001 — jamais d'invention, toujours un motif
        raise ToolError(f"Analyse d'image impossible : {error}") from error


@handler("tool-vision")
async def _vision(db, params: dict[str, Any]) -> dict[str, Any]:
    """VOIR : capturer l'écran (ou analyser une image) et en rendre une description RÉELLE.

    Actions :
    - `screen` : capture l'écran de la machine qui exécute HORIZON puis le décrit ;
    - `analyze` : décrit une image (chemin local ou URL) ;
    - `ocr` : retranscrit uniquement le texte lisible.
    """
    from . import vision

    action = _pick(params, "action", default="screen").lower().replace("-", "_").replace(" ", "_")
    for prefix in ("get_", "take_", "capture_", "do_"):
        if action.startswith(prefix):
            action = action[len(prefix):]
            break
    question = _pick(params, "question", "prompt", "consigne", "texte")

    if action in ("", "screen", "ecran", "screenshot", "screen_capture"):
        try:
            path = vision.capture_screen()
            image_b64 = vision.encode_image(path)
        except vision.VisionError as error:
            raise ToolError(str(error)) from error
        description = await _vision_describe(db, image_b64, question)
        return {
            "action": "screen",
            "file": str(path),
            "octets": path.stat().st_size,
            "description": description,
        }

    if action in ("analyze", "analyser", "image", "decrire", "read_image"):
        source = _pick(params, "path", "url", "image", "fichier", "source")
        if not source:
            raise ToolError("Chemin (path) ou URL d'image requis.")
        try:
            if source.lower().startswith(("http://", "https://")):
                image_b64 = await vision.fetch_image(source)
                media = "image/jpeg"
            else:
                image_b64 = vision.encode_image(Path(source))
                media = "image/png"
        except vision.VisionError as error:
            raise ToolError(str(error)) from error
        description = await _vision_describe(db, image_b64, question, media)
        return {"action": "analyze", "source": source, "description": description}

    if action in ("ocr", "lire", "text", "texte"):
        source = _pick(params, "path", "url", "image", "fichier", "source")
        try:
            if source and source.lower().startswith(("http://", "https://")):
                image_b64 = await vision.fetch_image(source)
            elif source:
                image_b64 = vision.encode_image(Path(source))
            else:
                image_b64 = vision.encode_image(vision.capture_screen())
        except vision.VisionError as error:
            raise ToolError(str(error)) from error
        question = (
            "Retranscris UNIQUEMENT le texte visible sur cette image, ligne par ligne, "
            "sans commentaire. Si aucun texte n'est lisible, réponds « aucun texte lisible »."
        )
        return {"action": "ocr", "texte": await _vision_describe(db, image_b64, question)}

    raise ToolError(
        "Action attendue : screen (capture l'écran), analyze (décrit une image), ocr (texte)."
    )


@handler("tool-ocr")
async def _ocr(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lit le TEXTE d'une image ou de l'écran (alias explicite de `tool-vision action=ocr`)."""
    payload = dict(params or {})
    payload["action"] = "ocr"
    return await _vision(db, payload)


@handler("tool-mcp")
async def _mcp(db, params: dict[str, Any]) -> dict[str, Any]:
    from .mcp_client import MCPError, drop_session, get_session

    server_id = str(params.get("server_id") or "").strip()
    tool_name = str(params.get("tool") or "").strip()
    if not server_id or not tool_name:
        raise ToolError("Serveur MCP et nom d'outil requis.")
    row = db.execute("SELECT * FROM mcp_servers WHERE id=?", (server_id,)).fetchone()
    if row is None:
        raise ToolError("Serveur MCP introuvable.")
    if not row["enabled"]:
        raise ToolError("Ce serveur MCP est désactivé.")
    args = json.loads(row["args_json"] or "[]")

    # `reset=true` : on ferme la session courante (navigateur, etc.) avant de
    # rejouer l'appel — utile pour repartir d'un état neuf de façon déterministe.
    if params.get("reset"):
        drop_session(server_id)

    def _call():
        # Session PERSISTANTE : le même processus MCP — donc le même état (page
        # ouverte, session navigateur) — est réutilisé d'un appel à l'autre.
        client = get_session(server_id, row["command"], args)
        return client.call_tool(tool_name, params.get("arguments") or {})

    try:
        result = await asyncio.to_thread(_call)
    except MCPError as error:
        # Session cassée : on la jette pour qu'un appel suivant reparte propre.
        drop_session(server_id)
        raise ToolError(str(error)) from error
    return {"server_id": server_id, "tool": tool_name, "result": result}


@handler("tool-schedule")
async def _schedule(db, params: dict[str, Any]) -> dict[str, Any]:
    run_at = str(params.get("run_at") or "").strip()
    tool_id = str(params.get("tool_id") or "").strip()
    if not run_at or not tool_id:
        raise ToolError("Date d'exécution et outil requis.")
    if tool_id not in _HANDLERS:
        raise ToolError("La main à planifier n'est pas branchée.")
    task_params = dict(params.get("params") or {})
    # Contexte d'autorisation de l'appel d'origine : transmis à l'exécution réelle
    # (immédiate) et conservé avec la tâche (différée), afin qu'aucune exécution
    # interne ne contourne le gate central.
    context = dict(_CALL_CONTEXT.get() or {})
    if run_at <= _stamp():
        result = await run_tool(
            db,
            {"id": tool_id},
            task_params,
            agent_id=context.get("agent_id") or None,
            actor=context.get("actor") or "",
            origin="planifie",
        )
        return {"executed": True, "run_at": run_at, "result": result}
    tid = str(uuid.uuid4())
    stored = dict(task_params)
    stored[CONTEXT_KEY] = {
        "actor": context.get("actor") or "",
        "agent_id": context.get("agent_id") or "",
    }
    db.execute(
        """INSERT INTO scheduled_tasks(id,run_at,tool_id,params_json,status,created_at)
           VALUES(?,?,?,?,'pending',?)""",
        (tid, run_at, tool_id, json.dumps(stored, ensure_ascii=False), _stamp()),
    )
    db.commit()
    return {"scheduled": True, "id": tid, "run_at": run_at, "tool_id": tool_id}


# --- Famille 7 : sécurité et contrôle ---------------------------------------

@handler("tool-audit-log")
async def _audit_log(db, params: dict[str, Any]) -> dict[str, Any]:
    rows = db.execute("SELECT * FROM operation_log ORDER BY created_at DESC LIMIT 50").fetchall()
    return {"count": len(rows), "items": [dict(row) for row in rows]}


@handler("tool-monitoring")
async def _monitoring(db, params: dict[str, Any]) -> dict[str, Any]:
    counts = {}
    for table in ("projects", "orchestrators", "agents", "missions", "tools"):
        counts[table] = db.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
    return {"counts": counts, "checked_at": _stamp()}


#: Préfixes que les modèles ajoutent souvent aux noms d'action.
_ACTION_PREFIXES = (
    "get_", "list_", "fetch_", "read_", "show_", "retrieve_", "affiche_", "retourne_",
)
#: Synonymes (FR/EN) ramenés aux actions réellement supportées par les mains.
_ACTION_ALIASES = {
    "projet": "projects", "projets": "projects",
    "mission": "missions",
    "document": "documents", "doc": "documents", "docs": "documents",
    "connecteur": "connectors", "connecteurs": "connectors",
    "integration": "connectors", "integrations": "connectors",
    "orchestrateur": "orchestrators", "orchestrateurs": "orchestrators",
    "operation": "operations", "journal": "operations", "logs": "operations",
    "historique": "operations", "operations_log": "operations",
    "resume": "overview", "summary": "overview", "etat": "overview",
    "status": "overview", "vue": "overview",
}


def normalize_action(raw: Any, known: Iterable[str]) -> str:
    """Ramène une action proposée par un modèle à une action réellement supportée.

    Les modèles écrivent volontiers `get_projects`, `projets` ou `list_missions`.
    On retire les préfixes, on traduit les synonymes et on ajuste le pluriel :
    la main répond alors, au lieu d'échouer sur une différence de vocabulaire.
    """
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    for prefix in _ACTION_PREFIXES:
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    value = _ACTION_ALIASES.get(value, value)
    known_set = {str(item) for item in known}
    if value in known_set:
        return value
    if value.endswith("s") and value[:-1] in known_set:
        return value[:-1]
    if f"{value}s" in known_set:
        return f"{value}s"
    return value


@handler("tool-horizon")
async def _horizon(db, params: dict[str, Any]) -> dict[str, Any]:
    """Vue RÉELLE de HORIZON : projets, missions, mémoire, connecteurs, journal.

    Aucune donnée n'est inventée : on lit la base locale et on renvoie exactement
    ce qu'elle contient (borné par `limit`). Cette main donne à un agent l'accès
    aux **données à jour** de HORIZON (projets en cours, missions, mémoire, etc.).
    """
    known_actions = (
        "overview", "projects", "missions", "documents",
        "connectors", "orchestrators", "operations",
    )
    # Tolérance : `get_projects`, `projets`, `list_missions`… sont ramenés à l'action réelle.
    action = normalize_action(params.get("action") or "overview", known_actions)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20

    def rows(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in db.execute(sql, args).fetchall()]

    if action == "overview":
        counts: dict[str, int] = {}
        for table in (
            "projects", "orchestrators", "agents", "missions", "documents",
            "integrations", "tools", "skills", "mcp_servers",
        ):
            try:
                counts[table] = db.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            except Exception:  # table absente d'une base ancienne : on l'ignore
                continue
        return {"action": action, "checked_at": _stamp(), "counts": counts}

    queries = {
        "projects": "SELECT * FROM projects ORDER BY updated_at DESC LIMIT ?",
        "missions": "SELECT * FROM missions ORDER BY created_at DESC LIMIT ?",
        "documents": "SELECT * FROM documents ORDER BY created_at DESC LIMIT ?",
        "connectors": "SELECT * FROM integrations ORDER BY name LIMIT ?",
        "orchestrators": "SELECT * FROM orchestrators ORDER BY name LIMIT ?",
        "operations": "SELECT * FROM operation_log ORDER BY created_at DESC LIMIT ?",
    }
    sql = queries.get(action)
    if sql is None:
        raise ToolError(
            "Action inconnue (overview, projects, missions, documents, connectors, "
            "orchestrators, operations)."
        )
    items = rows(sql, (limit,))
    return {"action": action, "count": len(items), "checked_at": _stamp(), "items": items}


@handler("tool-sandbox")
async def _sandbox(_db, params: dict[str, Any]) -> dict[str, Any]:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    return {"workspace": str(WORKSPACE), "exists": WORKSPACE.is_dir()}


@handler("tool-permissions")
async def _permissions(db, params: dict[str, Any]) -> dict[str, Any]:
    agent_id = str(params.get("agent_id", "")).strip()
    if agent_id:
        rows = db.execute(
            "SELECT agent_id,tool_id FROM agent_tools WHERE agent_id=? ORDER BY tool_id",
            (agent_id,),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT agent_id,tool_id FROM agent_tools ORDER BY agent_id,tool_id"
        ).fetchall()
    return {"count": len(rows), "items": [dict(row) for row in rows]}


# --- Connecteurs et services externes ----------------------------------------
# Les identifiants sont lus UNIQUEMENT dans l'environnement : jamais en base,
# jamais dans l'interface, jamais dans les journaux. Sans configuration, la main
# refuse honnêtement : aucun résultat n'est fabriqué.

def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _credential(db, account: Any, default_env: str, label: str) -> str:
    """Résout un secret SANS jamais le journaliser (plusieurs comptes possibles).

    - si `account` est fourni : la fiche d'intégration correspondante (par `id`
      ou `name`) donne le NOM de la variable (`api_key_env`) ; la valeur est lue
      dans l'environnement ;
    - sinon : variable d'environnement par défaut (`default_env`).
    """
    account = str(account or "").strip()
    if account:
        row = db.execute(
            "SELECT id, api_key_env, method FROM integrations WHERE archived=0 AND (id=? OR name=?) LIMIT 1",
            (account, account),
        ).fetchone()
        if row is None:
            raise ToolError(f"Connexion « {account} » introuvable dans le registre.")
        env_name = (row["api_key_env"] or "").strip()
        if (row["method"] or "") == "oauth2" or env_name.startswith("secret:"):
            from . import oauth_connectors

            secret = oauth_connectors.load_secret(row["id"])
            token = str((secret or {}).get("access_token") or "").strip()
            if not token:
                raise ToolError(f"Connexion « {account} » non autorisée : reconnectez via OAuth.")
            return token
        if not env_name:
            raise ToolError(f"La connexion « {account} » ne référence aucune variable de clé.")
        value = (os.getenv(env_name) or "").strip()
        if not value:
            raise ToolError(f"Variable {env_name} absente pour la connexion « {account} ».")
        return value
    value = (os.getenv(default_env) or "").strip()
    if not value:
        raise ToolError(f"Aucun {label} configuré ({default_env}).")
    return value


def _duckduckgo_search(query: str, limit: int) -> dict[str, Any]:
    """Recherche sans clé ni serveur (DuckDuckGo). Repli par défaut."""
    try:
        from ddgs import DDGS
    except ImportError as error:
        raise ToolError(
            "Recherche indisponible : configurez HORIZON_SEARCH_URL (SearXNG) ou "
            "installez le repli DuckDuckGo (ddgs)."
        ) from error
    try:
        results = DDGS().text(query, max_results=limit)
    except Exception as error:  # ddgs lève des erreurs variées (réseau, format)
        raise ToolError(f"Recherche DuckDuckGo indisponible ({type(error).__name__}).") from error
    items = [
        {"title": r.get("title"), "url": r.get("href"), "snippet": r.get("body")}
        for r in (results or [])
    ]
    return {"provider": "duckduckgo", "query": query, "count": len(items), "items": items}


@handler("tool-web-search")
async def _web_search(_db, params: dict[str, Any]) -> dict[str, Any]:
    query = str(params.get("query") or params.get("q") or "").strip()
    if not query:
        raise ToolError("Requête de recherche manquante.")
    limit = max(1, min(int(params.get("limit") or 8), 20))
    searx = _env("HORIZON_SEARCH_URL")
    brave = _env("HORIZON_BRAVE_SEARCH_KEY")
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        if searx:
            response = await client.get(
                f"{searx.rstrip('/')}/search", params={"q": query, "format": "json"}
            )
            if response.status_code >= 400:
                raise ToolError(f"Recherche indisponible (HTTP {response.status_code}).")
            payload = response.json()
            items = [
                {"title": r.get("title"), "url": r.get("url"), "snippet": r.get("content")}
                for r in (payload.get("results") or [])[:limit]
            ]
            return {"provider": "searxng", "query": query, "count": len(items), "items": items}
        if brave:
            response = await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": limit},
                headers={"X-Subscription-Token": brave, "Accept": "application/json"},
            )
            if response.status_code >= 400:
                raise ToolError(f"Recherche indisponible (HTTP {response.status_code}).")
            payload = response.json()
            results = (payload.get("web") or {}).get("results") or []
            items = [
                {"title": r.get("title"), "url": r.get("url"), "snippet": r.get("description")}
                for r in results[:limit]
            ]
            return {"provider": "brave", "query": query, "count": len(items), "items": items}
    # Aucun moteur configuré : repli sans clé (DuckDuckGo).
    return await asyncio.to_thread(_duckduckgo_search, query, limit)


async def _gmail_send(token: str, to: str, subject: str, body: str) -> dict[str, Any]:
    """Envoi via l'API Gmail (jeton OAuth Google) : aucun mot de passe, aucun SMTP."""
    import base64
    from email.message import EmailMessage

    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        response = await client.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"raw": raw},
        )
    if response.status_code >= 400:
        raise ToolError(f"Gmail a refusé l'envoi (HTTP {response.status_code}).")
    return {"sent": True, "to": to, "provider": "gmail"}


@handler("tool-email-send")
async def _email_send(db, params: dict[str, Any]) -> dict[str, Any]:
    import smtplib
    from email.message import EmailMessage

    to = str(params.get("to") or "").strip()
    if not to:
        raise ToolError("Destinataire requis.")
    subject = str(params.get("subject") or "").strip()
    body = str(params.get("body") or params.get("text") or "")

    # Connexion automatique (OAuth) : ex. Gmail. Aucun mot de passe saisi.
    account = str(params.get("account") or "").strip()
    if account:
        row = db.execute(
            "SELECT id, method FROM integrations WHERE archived=0 AND (id=? OR name=?) LIMIT 1",
            (account, account),
        ).fetchone()
        if row is not None and (row["method"] or "") == "oauth2":
            from . import oauth_connectors

            secret = oauth_connectors.load_secret(row["id"]) or {}
            if secret.get("provider") == "google":
                # Jeton renouvelé si nécessaire : un envoi ne doit pas mourir
                # parce que le jeton d'accès a expiré.
                return await _gmail_send(await _google_token(db, params), to, subject, body)
            raise ToolError("Ce fournisseur OAuth ne gère pas l'envoi d'e-mail.")

    host = _env("HORIZON_SMTP_HOST")
    sender = _env("HORIZON_SMTP_FROM") or _env("HORIZON_SMTP_USER")
    if not host or not sender:
        raise ToolError(
            "Aucun compte d'envoi configuré (HORIZON_SMTP_HOST et HORIZON_SMTP_FROM)."
        )
    port = int(_env("HORIZON_SMTP_PORT") or "587")
    security = (_env("HORIZON_SMTP_SECURITY") or "starttls").lower()
    user = _env("HORIZON_SMTP_USER")
    password = os.getenv("HORIZON_SMTP_PASSWORD") or ""

    message = EmailMessage()
    message["From"] = sender
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    def _send() -> None:
        server = (
            smtplib.SMTP_SSL(host, port, timeout=DEFAULT_TIMEOUT)
            if security == "ssl"
            else smtplib.SMTP(host, port, timeout=DEFAULT_TIMEOUT)
        )
        with server:
            if security == "starttls":
                server.starttls()
            if user:
                server.login(user, password)
            server.send_message(message)

    try:
        await asyncio.to_thread(_send)
    except Exception as error:  # smtplib lève des erreurs variées
        raise ToolError(f"Envoi de l'e-mail échoué ({type(error).__name__}).") from error
    return {"sent": True, "to": to, "subject": subject}


@handler("tool-telegram-bot")
async def _telegram_bot(db, params: dict[str, Any]) -> dict[str, Any]:
    """Bot Telegram (API officielle) : envoyer, sonder, lire. Aucun faux résultat.

    Actions :
    - `send`     : message texte (défaut) — options `markdown`, `silent` ;
    - `photo`    : image par URL (`url`) + `caption` ;
    - `document` : fichier par URL (`url`) + `caption` ;
    - `poll`     : sondage (`question`, `options` : au moins 2) ;
    - `me`       : identité du bot (santé du jeton) ;
    - `updates`  : derniers messages reçus (lecture).

    Le jeton du bot est lu dans l'environnement : jamais saisi à la main, jamais
    journalisé. Un refus de Telegram remonte tel quel.
    """
    token = _credential(db, params.get("account"), "HORIZON_TELEGRAM_BOT_TOKEN", "bot Telegram")
    action = str(params.get("action") or "send").strip().lower()
    base = f"https://api.telegram.org/bot{token}"
    chat_id = str(params.get("chat_id") or _env("HORIZON_TELEGRAM_CHAT_ID") or "").strip()

    def _chat() -> str:
        if not chat_id:
            raise ToolError("Destinataire requis (chat_id ou HORIZON_TELEGRAM_CHAT_ID).")
        return chat_id

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        if action == "me":
            response = await client.get(f"{base}/getMe")
        elif action == "updates":
            try:
                limit = max(1, min(int(params.get("limit") or 20), 100))
            except (TypeError, ValueError):
                limit = 20
            response = await client.get(f"{base}/getUpdates", params={"limit": limit})
        elif action == "send":
            text = str(params.get("text") or params.get("message") or "").strip()
            if not text:
                raise ToolError("Message requis (text).")
            body: dict[str, Any] = {"chat_id": _chat(), "text": text}
            if params.get("markdown"):
                body["parse_mode"] = "Markdown"
            if params.get("silent"):
                body["disable_notification"] = True
            response = await client.post(f"{base}/sendMessage", json=body)
        elif action == "photo":
            body = {"chat_id": _chat(), "photo": _require_url(params.get("url") or params.get("photo"))}
            caption = str(params.get("caption") or "").strip()
            if caption:
                body["caption"] = caption
            response = await client.post(f"{base}/sendPhoto", json=body)
        elif action == "document":
            body = {
                "chat_id": _chat(),
                "document": _require_url(params.get("url") or params.get("document")),
            }
            caption = str(params.get("caption") or "").strip()
            if caption:
                body["caption"] = caption
            response = await client.post(f"{base}/sendDocument", json=body)
        elif action == "poll":
            question = str(params.get("question") or "").strip()
            options = [str(item).strip() for item in (params.get("options") or []) if str(item).strip()]
            if not question:
                raise ToolError("Question du sondage requise (question).")
            if len(options) < 2:
                raise ToolError("Un sondage requiert au moins 2 options.")
            response = await client.post(
                f"{base}/sendPoll",
                json={"chat_id": _chat(), "question": question, "options": options},
            )
        else:
            raise ToolError("Action Telegram inconnue (send, photo, document, poll, me, updates).")

    if response.status_code >= 400:
        raise ToolError(f"Telegram a refusé la demande (HTTP {response.status_code}).")
    try:
        data = response.json()
    except ValueError:
        data = {}
    if data.get("ok") is False:
        raise ToolError(f"Telegram a refusé la demande : {data.get('description') or 'erreur'}")
    if action in ("me", "updates"):
        return {"action": action, "result": data.get("result")}
    return {"sent": True, "action": action, "chat_id": chat_id}


@handler("tool-image-generate")
async def _image_generate(_db, params: dict[str, Any]) -> dict[str, Any]:
    base = _env("HORIZON_IMAGE_BASE_URL")
    if not base:
        raise ToolError(
            "Aucun fournisseur d'images configuré (HORIZON_IMAGE_BASE_URL : "
            "Pollinations gratuit sans clé, Together AI, OpenAI, ou tout service "
            "compatible /images/generations)."
        )
    prompt = str(params.get("prompt") or "").strip()
    if not prompt:
        raise ToolError("Description (prompt) requise.")
    model = _env("HORIZON_IMAGE_MODEL") or "flux"
    api_key = os.getenv("HORIZON_IMAGE_API_KEY")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    size = str(params.get("size") or "1024x1024")

    if "pollinations" in base.lower():
        # Pollinations : service d'images gratuit, sans clé ni compte. La main
        # renvoie une URL d'image réellement servie (aucun faux résultat).
        try:
            width, height = (int(part) for part in size.lower().split("x", 1))
        except (TypeError, ValueError):
            width, height = 1024, 1024
        seed = params.get("seed") or (uuid.uuid4().int % 1_000_000)
        url = (
            f"{base.rstrip('/')}/prompt/{quote(prompt, safe='')}"
            f"?width={width}&height={height}&nologo=true&seed={seed}"
        )
        return {
            "provider": "pollinations",
            "model": model,
            "prompt": prompt,
            "size": f"{width}x{height}",
            "images": [url],
            "detail": "Service gratuit, sans clé API.",
        }

    body: dict[str, Any] = {"model": model, "prompt": prompt}
    if "together" in base.lower():
        # Together AI attend width/height ; le format « 1024x1024 » est conservé
        # côté appelant pour rester compatible avec les autres fournisseurs.
        try:
            width, height = (int(part) for part in size.lower().split("x", 1))
        except (TypeError, ValueError):
            width, height = 1024, 1024
        body["width"] = width
        body["height"] = height
    else:
        body["size"] = size
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        response = await client.post(
            f"{base.rstrip('/')}/images/generations", headers=headers, json=body
        )
    if response.status_code >= 400:
        detail = " ".join(response.text.split())[:300]
        raise ToolError(
            f"Génération d'image refusée (HTTP {response.status_code}) : {detail}"
        )
    payload = response.json()
    images = []
    for item in (payload.get("data") or [])[:4]:
        images.append(item.get("url") or (item.get("b64_json") or "")[:120])
    return {"provider": "image", "model": model, "prompt": prompt, "images": images}


@handler("tool-payment")
async def _payment(db, params: dict[str, Any]) -> dict[str, Any]:
    """Paiement via l'adaptateur du fournisseur choisi (aucun fournisseur codé en dur)."""
    amount = params.get("amount")
    if amount is None:
        raise ToolError("Montant requis (en plus petite unité, ex. centimes).")
    currency = str(params.get("currency") or "eur").lower()
    mode = str(params.get("mode") or "intent").strip().lower()
    kind = str(params.get("provider") or "").strip().lower()
    if params.get("confirm") is not True:
        # Decision validee v1.1 : le paiement est la SEULE opération exigeant une
        # validation humaine explicite avant exécution. Aucune clé n'est lue ici.
        return {
            "status": "requires_human_validation",
            "amount": amount,
            "currency": currency,
            "provider": kind,
            "mode": mode,
            "detail": "Le paiement exige une validation humaine explicite : "
            "renvoyez confirm=true après accord.",
        }
    if not kind:
        # Aucun défaut configuré : le choix du fournisseur est obligatoire pour
        # déplacer de l'argent. On ne devine jamais à la place de l'utilisateur.
        raise ToolError(
            "Aucun fournisseur précisé et aucun fournisseur par défaut configuré. "
            "Renseignez « provider » (ex. « saspay », « stripe »). "
            "Liste : GET /api/v1/payments/providers."
        )
    try:
        provider = payment_providers.get_provider(kind)
        credentials = payment_providers.resolve_credentials(
            provider,
            account=params.get("account"),
            credential_reader=lambda account, name, label: _credential(
                db, account, name, label
            ),
            env_reader=_env,
        )
        if mode == payment_providers.MODE_PAYOUT:
            # Décaissement : envoi de fonds à un bénéficiaire Mobile Money.
            payout_request = payment_providers.PayoutRequest(
                amount=int(amount),
                currency=currency,
                phone=str(params.get("phone") or "").strip(),
                country=str(params.get("country") or "").strip(),
                network=str(params.get("network") or "").strip(),
                name=str(params.get("name") or "").strip(),
                msisdn=str(params.get("msisdn") or "").strip(),
                detail=str(params.get("detail") or "").strip(),
                idempotency_key=str(params.get("idempotency_key") or "").strip(),
            )
            result = await provider.payout(payout_request, credentials)
        else:
            request = payment_providers.PaymentRequest(
                amount=int(amount),
                currency=currency,
                detail=str(params.get("detail") or "").strip(),
                customer_email=str(params.get("customer_email") or "").strip(),
                customer_name=str(params.get("customer_name") or "").strip(),
                success_url=str(params.get("success_url") or "").strip(),
                cancel_url=str(params.get("cancel_url") or "").strip(),
                customer=str(params.get("customer") or "").strip(),
                idempotency_key=str(params.get("idempotency_key") or "").strip(),
            )
            result = await provider.create(request, credentials, mode=mode)
    except payment_providers.ProviderError as error:
        raise ToolError(str(error)) from error
    except httpx.HTTPError as error:
        raise ToolError(
            f"Fournisseur {kind} injoignable ({type(error).__name__})."
        ) from error
    payload = result.as_dict()
    # Trace locale (best-effort : ne casse jamais l'exécution).
    try:
        from .repositories import payments as payments_repo

        payments_repo.record_payment(
            db,
            result.id,
            result.amount,
            result.currency,
            result.status,
            result.detail,
            provider=result.provider,
            mode=result.mode,
            checkout_url=result.checkout_url,
            idempotency_key=str(params.get("idempotency_key") or "").strip(),
        )
    except Exception:
        pass
    return payload

@handler("tool-facebook")
async def _facebook(db, params: dict[str, Any]) -> dict[str, Any]:
    token = _credential(db, params.get("account"), "HORIZON_META_ACCESS_TOKEN", "jeton Meta")
    page_id = str(params.get("page_id") or _env("HORIZON_META_PAGE_ID") or "").strip()
    message = str(params.get("message") or "").strip()
    if not page_id:
        raise ToolError("Page Facebook requise (page_id ou HORIZON_META_PAGE_ID).")
    if not message:
        raise ToolError("Message requis.")
    body = {"message": message, "access_token": token}
    if params.get("link"):
        body["link"] = str(params["link"])
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        response = await client.post(
            f"https://graph.facebook.com/v21.0/{page_id}/feed", data=body
        )
    if response.status_code >= 400:
        raise ToolError(f"Facebook a refusé la publication (HTTP {response.status_code}).")
    return {"published": True, "id": response.json().get("id")}


@handler("tool-instagram")
async def _instagram(db, params: dict[str, Any]) -> dict[str, Any]:
    token = _credential(db, params.get("account"), "HORIZON_META_ACCESS_TOKEN", "jeton Meta")
    ig_user_id = str(params.get("ig_user_id") or _env("HORIZON_META_IG_USER_ID") or "").strip()
    image_url = _require_url(params.get("image_url"))
    caption = str(params.get("caption") or "")
    if not ig_user_id:
        raise ToolError("Compte Instagram Business requis (ig_user_id ou HORIZON_META_IG_USER_ID).")
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        created = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
            data={"image_url": image_url, "caption": caption, "access_token": token},
        )
        if created.status_code >= 400:
            raise ToolError(f"Instagram a refusé le média (HTTP {created.status_code}).")
        container = created.json().get("id")
        published = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
            data={"creation_id": container, "access_token": token},
        )
    if published.status_code >= 400:
        raise ToolError(f"Instagram a refusé la publication (HTTP {published.status_code}).")
    return {"published": True, "id": published.json().get("id")}


@handler("tool-tiktok")
async def _tiktok(db, params: dict[str, Any]) -> dict[str, Any]:
    token = _credential(db, params.get("account"), "HORIZON_TIKTOK_ACCESS_TOKEN", "jeton TikTok")
    action = str(params.get("action") or "creator_info").strip().lower()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        if action == "creator_info":
            response = await client.get(
                "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
                headers=headers,
            )
        elif action == "publish":
            video_url = _require_url(params.get("video_url"))
            response = await client.post(
                "https://open.tiktokapis.com/v2/post/publish/video/init/",
                headers=headers,
                json={
                    "post_info": {"title": str(params.get("title") or "")},
                    "source_info": {"source": "PULL_FROM_URL", "video_url": video_url},
                },
            )
        else:
            raise ToolError("Action TikTok inconnue (creator_info ou publish).")
    if response.status_code >= 400:
        raise ToolError(f"TikTok a refusé la demande (HTTP {response.status_code}).")
    return {"action": action, "result": response.json()}


@handler("tool-linkedin")
async def _linkedin(db, params: dict[str, Any]) -> dict[str, Any]:
    """Page LinkedIn (organisation) via l'API de gestion de communauté.

    Actions :
    - `organizations` : pages que le compte autorisé administre (découverte de l'URN) ;
    - `post`          : publier un texte sur une page (`organization` requis) ;
    - `comments`      : lire les commentaires d'un post (`post_urn` requis) ;
    - `stats`         : statistiques de partage d'une page (`organization` requis).

    Le jeton OAuth du compte connecté est lu dans l'environnement (jamais saisi
    à la main, jamais journalisé). Aucune action n'est inventée : un refus de
    LinkedIn remonte tel quel.
    """
    token = _credential(db, params.get("account"), "HORIZON_LINKEDIN_ACCESS_TOKEN", "jeton LinkedIn")
    action = str(params.get("action") or "organizations").strip().lower()
    version = str(params.get("version") or "202411").strip()
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Restli-Protocol-Version": "2.0.0",
        "Linkedin-Version": version,
        "Content-Type": "application/json",
    }
    rest = "https://api.linkedin.com/rest"

    def _org_urn(value: Any) -> str:
        raw = str(value or "").strip()
        if raw.startswith("urn:li:organization:"):
            return raw
        if not raw:
            raise ToolError("Page organisation requise (organization).")
        return f"urn:li:organization:{raw}"

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        if action == "organizations":
            response = await client.get(
                f"{rest}/organizationAcls",
                params={"q": "roleAssignee", "role": "ADMINISTRATOR"},
                headers=headers,
            )
        elif action == "post":
            text = str(params.get("text") or params.get("commentary") or "").strip()
            if not text:
                raise ToolError("Texte du post requis (text).")
            author = _org_urn(params.get("organization"))
            body = {
                "author": author,
                "commentary": text,
                "visibility": str(params.get("visibility") or "PUBLIC").upper(),
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": [],
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
            }
            response = await client.post(f"{rest}/posts", headers=headers, json=body)
            if response.status_code >= 400:
                raise ToolError(f"LinkedIn a refusé la publication (HTTP {response.status_code}).")
            return {
                "action": action,
                "published": True,
                "author": author,
                "post_urn": response.headers.get("x-restli-id") or response.headers.get("X-RestLi-Id"),
            }
        elif action == "comments":
            post_urn = str(params.get("post_urn") or "").strip()
            if not post_urn:
                raise ToolError("Identifiant du post requis (post_urn).")
            response = await client.get(
                f"{rest}/socialActions/{quote(post_urn, safe='')}/comments",
                headers=headers,
            )
        elif action == "stats":
            org = _org_urn(params.get("organization"))
            response = await client.get(
                f"{rest}/organizationalEntityShareStatistics",
                params={"q": "organizationalEntity", "organizationalEntity": org},
                headers=headers,
            )
        else:
            raise ToolError("Action LinkedIn inconnue (organizations, post, comments, stats).")
    if response.status_code >= 400:
        raise ToolError(f"LinkedIn a refusé la demande (HTTP {response.status_code}).")
    return {"action": action, "result": response.json()}


async def run_tool(
    db,
    tool: dict[str, Any],
    params: dict[str, Any],
    *,
    agent_id: str | None = None,
    actor: str = "",
    origin: str = "api",
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Point de passage unique : autorise, puis exécute une main.

    Tous les chemins (API, appels internes, tâches planifiées) passent par ici :
    la politique contextuelle est évaluée **avant** tout handler, et un refus est
    journalisé dans `operation_log` indépendamment du router appelant. Une
    approbation humaine (`approval_id`) n'autorise que l'action exacte approuvée,
    une seule fois, et ne dispense jamais de cette politique.
    """
    tool_id = str(tool.get("id") or "")
    fn = _HANDLERS.get(tool_id)
    decision = tool_policy.authorize(
        db,
        tool,
        executable=fn is not None,
        agent_id=agent_id,
        actor=actor,
        origin=origin,
        params=params,
        approval_id=approval_id,
    )
    if not decision.allowed:
        tool_policy.log_denial(
            db, tool, decision, agent_id=agent_id, actor=actor, origin=origin
        )
        raise ToolDenied(decision.reason, code=decision.code)
    if approval_id and decision.basis.startswith("approbation:"):
        # Usage unique : l'approbation est consommée avant exécution.
        try:
            approvals.consume(
                db, approval_id, tool_id=tool_id, params=params or {}, agent_id=agent_id
            )
        except approvals.ApprovalError as error:
            denial = tool_policy.Decision(False, "approbation_invalide", str(error))
            tool_policy.log_denial(
                db, tool, denial, agent_id=agent_id, actor=actor, origin=origin
            )
            raise ToolDenied(str(error), code="approbation_invalide") from error
    token = _CALL_CONTEXT.set(
        {"actor": str(actor or ""), "agent_id": str(agent_id or ""), "origin": str(origin or "")}
    )
    try:
        outcome = await fn(db, params or {})
    finally:
        _CALL_CONTEXT.reset(token)
    if origin != "api":
        # Traçabilité : une exécution interne (agent, mission, tâche planifiée) n'a
        # pas de route HTTP pour la journaliser ; on l'écrit ici, sans secret.
        try:
            operations.log(
                db,
                actor=str(actor or f"agent:{agent_id or 'inconnu'}"),
                action="tool.run",
                target_type="tool",
                target_id=tool_id,
                detail=f"Exécution réussie ({origin}).",
            )
        except Exception:  # pragma: no cover - la journalisation ne bloque pas l'exécution
            pass
    return outcome


# --------------------------------------------------------------------------- #
# Mains Google (Drive, Sheets, Calendar) — jeton OAuth de la connexion existante
# --------------------------------------------------------------------------- #

GOOGLE_DRIVE = "https://www.googleapis.com/drive/v3"
GOOGLE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"
GOOGLE_SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
GOOGLE_CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


def _connexions_google(db: Any) -> list[dict[str, Any]]:
    """Connexions OAuth Google réellement utilisables (activées, non archivées)."""
    from . import oauth_connectors

    if db is None:
        return []
    rows = db.execute(
        "SELECT id, name FROM integrations"
        " WHERE archived=0 AND method='oauth2' ORDER BY created_at DESC"
    ).fetchall()
    utilisables: list[dict[str, Any]] = []
    for row in rows:
        secret = oauth_connectors.load_secret(row["id"]) or {}
        if str(secret.get("provider") or "") != "google":
            continue
        if not str(secret.get("access_token") or "").strip():
            continue
        utilisables.append({"id": row["id"], "name": row["name"] or row["id"]})
    return utilisables


def _compte_google(db: Any) -> str:
    """Choisit la connexion Google quand elle n'est pas nommée dans l'appel.

    **Une seule** connexion utilisable → elle est prise d'office (aucune saisie).
    **Plusieurs** → refus explicite avec la liste : jamais de choix arbitraire.
    """
    candidats = _connexions_google(db)
    if len(candidats) == 1:
        return str(candidats[0]["id"])
    if not candidats:
        raise ToolError(
            "Aucune connexion Google autorisée : connectez-la dans Capacités → Connexions."
        )
    noms = ", ".join(f"« {item['name']} » ({item['id']})" for item in candidats[:5])
    raise ToolError(
        f"Plusieurs connexions Google sont disponibles — précisez « account » : {noms}."
    )


async def _google_token(db: Any, params: dict[str, Any]) -> str:
    """Jeton OAuth Google **valide** de la connexion désignée (`account`, id ou nom).

    Aucun secret n'est saisi : le jeton vient de la connexion OAuth déjà
    autorisée (Gmail). Élargir les scopes suffit à ouvrir Drive/Sheets/Calendar.
    Si le jeton d'accès est expiré (≈1 h), il est **renouvelé automatiquement**
    avec le `refresh_token` stocké — sinon la connexion mourrait en silence.
    """
    account = str(params.get("account") or "").strip() or _compte_google(db)
    row = db.execute(
        "SELECT id, method FROM integrations WHERE archived=0 AND (id=? OR name=?) LIMIT 1",
        (account, account),
    ).fetchone()
    if row is None:
        raise ToolError(f"Connexion « {account} » introuvable dans le registre.")
    if (row["method"] or "") != "oauth2":
        raise ToolError(f"La connexion « {account} » n'est pas une connexion OAuth.")
    from . import oauth_connectors

    secret = oauth_connectors.load_secret(row["id"]) or {}
    if str(secret.get("provider") or "") != "google":
        raise ToolError("Cette connexion OAuth n'est pas une connexion Google.")
    if oauth_connectors.is_token_expired(secret):
        rafraichi, raison = await oauth_connectors.refresh_access_token_detailed(row["id"])
        if rafraichi is not None:
            secret = rafraichi
        elif raison:
            # Échec VISIBLE (plus jamais silencieux) : la fiche passe en « expired »
            # avec le motif exact, et l'appelant reçoit quoi faire.
            from .repositories import integrations as integrations_repo

            try:
                integrations_repo.record_check(db, row["id"], "expired", raison[:400])
            except Exception:  # noqa: BLE001 — le refus prime sur le journal
                pass
            raise ToolError(
                f"Autorisation « {row['id']} » inutilisable : {raison} "
                "Reconnectez le compte dans Capacités → Connexions, puis réessayez."
            )
    token = str(secret.get("access_token") or "").strip()
    if not token:
        raise ToolError(f"Connexion « {account} » non autorisée : reconnectez via OAuth.")
    return token


async def _google_request(
    token: str,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    content: bytes | None = None,
    content_type: str = "application/json",
) -> Any:
    """Appel Google authentifié. Un refus Google est rapporté tel quel, sans secret."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    body: bytes | None = None
    if content is not None:
        headers["Content-Type"] = content_type
        body = content
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            response = await client.request(
                method, url, params=params or None, headers=headers, content=body
            )
    except httpx.HTTPError as error:
        raise ToolError(f"Google injoignable ({type(error).__name__}).") from error
    if response.status_code == 403:
        raise ToolError(
            "Google a refusé (403) : le scope correspondant n'est probablement pas "
            "autorisé. Élargissez HORIZON_GOOGLE_SCOPES puis reconnectez la connexion."
        )
    if response.status_code >= 400:
        raise ToolError(f"Google a refusé la requête (HTTP {response.status_code}).")
    if response.content and "application/json" in response.headers.get("content-type", ""):
        return response.json()
    return {"text": response.text[:20000]}


@handler("tool-drive-list")
async def _drive_list(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lister des fichiers Drive (par défaut : les 20 plus récents)."""
    token = await _google_token(db, params)
    limit = max(1, min(int(params.get("limit") or 20), 100))
    query = str(params.get("query") or "").strip()
    data = await _google_request(
        token,
        "GET",
        f"{GOOGLE_DRIVE}/files",
        params={
            "pageSize": limit,
            "orderBy": "modifiedTime desc",
            "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
            **({"q": query} if query else {}),
        },
    )
    return {"files": data.get("files") or [], "count": len(data.get("files") or [])}


@handler("tool-drive-read")
async def _drive_read(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lire le contenu d'un fichier Drive (texte, JSON, CSV…)."""
    token = await _google_token(db, params)
    file_id = str(params.get("file_id") or "").strip()
    if not file_id:
        raise ToolError("Identifiant de fichier Drive requis (file_id).")
    data = await _google_request(
        token, "GET", f"{GOOGLE_DRIVE}/files/{file_id}", params={"alt": "media"}
    )
    return {"file_id": file_id, "content": str(data.get("text") or "")[:20000]}


@handler("tool-drive-upload")
async def _drive_upload(db, params: dict[str, Any]) -> dict[str, Any]:
    """Déposer un fichier texte dans Drive (multipart, une seule requête)."""
    token = await _google_token(db, params)
    name = str(params.get("name") or "").strip()
    if not name:
        raise ToolError("Nom de fichier requis (name).")
    content = str(params.get("content") or "")
    mime = str(params.get("mime_type") or "text/plain").strip() or "text/plain"
    boundary = "horizon-drive-boundary"
    metadata = json.dumps({"name": name, "mimeType": mime}, ensure_ascii=False)
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n"
        f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n{content}\r\n--{boundary}--"
    ).encode("utf-8")
    data = await _google_request(
        token,
        "POST",
        f"{GOOGLE_UPLOAD}/files",
        params={"uploadType": "multipart", "fields": "id,name,webViewLink"},
        content=body,
        content_type=f"multipart/related; boundary={boundary}",
    )
    return {"uploaded": True, "file": data}


@handler("tool-sheets-read")
async def _sheets_read(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lire une plage d'un tableur Google Sheets."""
    token = await _google_token(db, params)
    sheet_id = str(params.get("spreadsheet_id") or "").strip()
    if not sheet_id:
        raise ToolError("Identifiant de tableur requis (spreadsheet_id).")
    rng = str(params.get("range") or "A1:D20").strip() or "A1:D20"
    data = await _google_request(
        token, "GET", f"{GOOGLE_SHEETS}/{sheet_id}/values/{rng}"
    )
    rows = data.get("values") or []
    return {"range": data.get("range") or rng, "rows": rows, "count": len(rows)}


@handler("tool-sheets-append")
async def _sheets_append(db, params: dict[str, Any]) -> dict[str, Any]:
    """Ajouter une ou plusieurs lignes à un tableur Google Sheets."""
    token = await _google_token(db, params)
    sheet_id = str(params.get("spreadsheet_id") or "").strip()
    if not sheet_id:
        raise ToolError("Identifiant de tableur requis (spreadsheet_id).")
    rng = str(params.get("range") or "A1").strip() or "A1"
    raw = params.get("rows")
    if isinstance(raw, list) and raw and isinstance(raw[0], list):
        rows = raw
    elif isinstance(raw, list):
        rows = [raw]
    else:
        rows = [[str(raw or "")]]
    data = await _google_request(
        token,
        "POST",
        f"{GOOGLE_SHEETS}/{sheet_id}/values/{rng}:append",
        params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
        payload={"values": rows},
    )
    return {
        "appended": True,
        "updated_rows": (data.get("updates") or {}).get("updatedRows"),
        "updated_range": (data.get("updates") or {}).get("updatedRange"),
    }


@handler("tool-calendar-list")
async def _calendar_list(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lister les prochains événements du calendrier principal."""
    token = await _google_token(db, params)
    limit = max(1, min(int(params.get("limit") or 10), 50))
    time_min = str(params.get("from") or "").strip()
    data = await _google_request(
        token,
        "GET",
        GOOGLE_CALENDAR,
        params={
            "maxResults": limit,
            "singleEvents": "true",
            "orderBy": "startTime",
            **({"timeMin": time_min} if time_min else {}),
        },
    )
    items = data.get("items") or []
    return {
        "events": [
            {
                "id": item.get("id"),
                "summary": item.get("summary"),
                "start": (item.get("start") or {}).get("dateTime")
                or (item.get("start") or {}).get("date"),
                "end": (item.get("end") or {}).get("dateTime")
                or (item.get("end") or {}).get("date"),
                "link": item.get("htmlLink"),
            }
            for item in items
        ],
        "count": len(items),
    }


@handler("tool-calendar-create")
async def _calendar_create(db, params: dict[str, Any]) -> dict[str, Any]:
    """Créer un événement dans le calendrier principal."""
    token = await _google_token(db, params)
    summary = str(params.get("title") or params.get("summary") or "").strip()
    if not summary:
        raise ToolError("Titre de l'événement requis (title).")
    start = str(params.get("start") or "").strip()
    end = str(params.get("end") or "").strip()
    if not start or not end:
        raise ToolError(
            "Dates requises (start et end, au format ISO 8601, ex. 2026-01-20T09:00:00Z)."
        )
    payload: dict[str, Any] = {
        "summary": summary,
        "start": {"dateTime": start},
        "end": {"dateTime": end},
    }
    description = str(params.get("description") or "").strip()
    if description:
        payload["description"] = description
    data = await _google_request(token, "POST", GOOGLE_CALENDAR, payload=payload)
    return {"created": True, "event": data}


GOOGLE_YOUTUBE = "https://www.googleapis.com/youtube/v3"


@handler("tool-youtube-list")
async def _youtube_list(db, params: dict[str, Any]) -> dict[str, Any]:
    """Lister **mes** vidéos YouTube (chaîne du compte connecté)."""
    token = _google_token(db, params)
    limit = max(1, min(int(params.get("limit") or 10), 50))
    data = await _google_request(
        token,
        "GET",
        f"{GOOGLE_YOUTUBE}/search",
        params={
            "part": "snippet",
            "forMine": "true",
            "type": "video",
            "maxResults": limit,
            "order": "date",
        },
    )
    items = data.get("items") or []
    return {
        "videos": [
            {
                "id": (item.get("id") or {}).get("videoId"),
                "title": (item.get("snippet") or {}).get("title"),
                "published_at": (item.get("snippet") or {}).get("publishedAt"),
                "channel": (item.get("snippet") or {}).get("channelTitle"),
            }
            for item in items
        ],
        "count": len(items),
    }


@handler("tool-youtube-stats")
async def _youtube_stats(db, params: dict[str, Any]) -> dict[str, Any]:
    """Statistiques publiques d'une ou plusieurs vidéos (vues, likes, commentaires)."""
    token = _google_token(db, params)
    raw = params.get("video_ids") or params.get("video_id")
    ids = raw if isinstance(raw, list) else [raw]
    ids = [str(item).strip() for item in ids if str(item or "").strip()]
    if not ids:
        raise ToolError("Identifiant(s) de vidéo requis (video_id ou video_ids).")
    if len(ids) > 50:
        raise ToolError("50 vidéos maximum par appel.")
    data = await _google_request(
        token,
        "GET",
        f"{GOOGLE_YOUTUBE}/videos",
        params={"part": "statistics,snippet", "id": ",".join(ids)},
    )
    items = data.get("items") or []
    return {
        "videos": [
            {
                "id": item.get("id"),
                "title": (item.get("snippet") or {}).get("title"),
                "views": (item.get("statistics") or {}).get("viewCount"),
                "likes": (item.get("statistics") or {}).get("likeCount"),
                "comments": (item.get("statistics") or {}).get("commentCount"),
            }
            for item in items
        ],
        "count": len(items),
    }

