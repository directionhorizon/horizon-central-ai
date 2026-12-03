"""Moteur d'exécution natif de HORIZON.

Exécute une mission directement dans HORIZON, sans dépendre d'un logiciel
externe : l'agent orchestrateur du système choisi prend la mission en charge,
raisonne via le fournisseur LLM configuré et produit un résultat vérifiable.

Aucune réponse n'est fabriquée : sans fournisseur LLM configuré, une erreur
explicite est levée (`NativeEngineError`), jamais un résultat inventé.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from . import llm
from . import tool_runtime
from .repositories import agents as agents_repo
from .repositories import documents as documents_repo
from .repositories import llm as llm_repo
from .repositories import skills as skills_repo
from .repositories import tools as tools_repo

#: Bornes du cadre système injecté dans les prompts (coût maîtrisé).
SPEC_LIMIT = 2000
SOUL_LIMIT = 1200


def system_frame(
    db: sqlite3.Connection,
    orchestrator_id: str,
    *,
    spec_limit: int = SPEC_LIMIT,
    soul_limit: int = SOUL_LIMIT,
) -> str:
    """Cadre du système, lu dans la mémoire documentaire (spécification + soul).

    Sans document rattaché, renvoie une chaîne vide : aucune règle n'est inventée.
    """
    documents = documents_repo.list_for_system(db, orchestrator_id)
    spec = next(
        (item for item in documents if "spec" in str(item.get("tags") or "").lower()), None
    )
    soul = next(
        (item for item in documents if "soul" in str(item.get("tags") or "").lower()), None
    )
    blocks: list[str] = []
    if spec and str(spec.get("content") or "").strip():
        blocks.append(
            "SPÉCIFICATION DU SYSTÈME (périmètre et livrables attendus) :\n"
            + str(spec["content"]).strip()[:spec_limit]
        )
    if soul and str(soul.get("content") or "").strip():
        blocks.append(
            "SOUL DU SYSTÈME — RÈGLES NON NÉGOCIABLES :\n"
            + str(soul["content"]).strip()[:soul_limit]
        )
    return "\n\n".join(blocks)


class NativeEngineError(RuntimeError):
    """Erreur du moteur natif, message lisible et sans secret."""


def _build_prompt(
    agent: dict[str, Any], mission: dict[str, Any], step: dict[str, Any] | None
) -> str:
    lines = [
        f"Mission : {mission.get('title', '')}",
        f"Description : {mission.get('description', '')}",
        f"Priorité : {mission.get('priority', 'normal')}",
    ]
    if step:
        lines.append(f"Étape à traiter : {step.get('title', '')}")
    lines.append("")
    lines.append(
        "Traite la mission et livre un résultat clair, structuré et vérifiable. "
        "Signale explicitement tout bloquant ou toute information manquante."
    )
    return "\n".join(lines)


def _build_system_prompt(
    agent: dict[str, Any],
    skills: list[dict[str, Any]],
    tool_block: str = "",
    frame: str = "",
) -> str:
    """Assemble le prompt système de l'agent : mandat, cadre du système, compétences, mains.

    Le **cadre du système** (sa spécification et son soul, lus dans la mémoire
    documentaire) est placé avant les compétences : il prime sur le confort.
    Aucune compétence n'est inventée : seules les fiches réellement présentes sont
    injectées.
    """
    base = agent.get("spec") or (
        "Tu es un agent de HORIZON CENTRAL AI. Livre un résultat clair et vérifiable."
    )
    sections: list[str] = [base]
    if frame:
        sections += ["", frame]
    if skills:
        sections += ["", "Compétences disponibles pour cette mission :"]
        for skill in skills:
            name = str(skill.get("name") or "").strip()
            if not name:
                continue
            category = str(skill.get("category") or "").strip()
            description = str(skill.get("description") or "").strip()
            label = f"- {name}" + (f" ({category})" if category else "")
            if description:
                label += f" : {description}"
            sections.append(label)
        sections += [
            "",
            "Mobilise ces compétences quand elles servent la mission ; ne les invente pas "
            "et ne prétends pas en utiliser une qui n'est pas listée.",
        ]
    if tool_block:
        sections += ["", tool_block]
    return "\n".join(sections).strip()


def _system_config(system: dict[str, Any]) -> dict[str, Any]:
    """Lit la configuration d'un système (dict ou JSON), sans jamais lever."""
    config = system.get("config")
    if isinstance(config, dict):
        return config
    if isinstance(config, str) and config.strip():
        try:
            parsed = json.loads(config)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _max_tool_calls(system: dict[str, Any]) -> int:
    """Plafond d'appels d'outils par étape (0 = boucle désactivée)."""
    try:
        value = int(_system_config(system).get("max_tool_calls") or 0)
    except (TypeError, ValueError):
        value = 0
    return max(0, min(value, 10))


def _tool_block(tools: list[dict[str, Any]], max_calls: int) -> str:
    """Consigne d'usage des mains réelles de l'agent (aucune invention possible)."""
    if not max_calls or not tools:
        return ""
    lines = [
        f"Outils réellement disponibles pour toi ({len(tools)}), au plus {max_calls} appel(s) :",
    ]
    for tool in tools:
        lines.append(
            f"- {tool['id']} | {tool.get('name')} | risque {tool.get('risk') or '?'} : "
            f"{str(tool.get('description') or '')[:120]}"
        )
    lines.extend(
        [
            "",
            "Pour utiliser un outil, réponds UNIQUEMENT par ce JSON :",
            '{"tool_call": {"tool_id": "...", "params": {...}, "reason": "..."}}',
            "Quand tu as terminé (ou si aucun outil n'est utile), réponds normalement en texte.",
            "N'invente jamais un résultat d'outil ; si un outil est refusé, dis-le clairement.",
        ]
    )
    return "\n".join(lines)


def _parse_tool_call(text: str) -> dict[str, Any] | None:
    """Extrait une demande d'outil d'une réponse JSON stricte (sinon None)."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(
            line for line in cleaned.splitlines() if not line.strip().startswith("```")
        ).strip()
    if not cleaned.startswith("{"):
        return None
    try:
        payload = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    call = payload.get("tool_call")
    if not isinstance(call, dict) or not str(call.get("tool_id") or "").strip():
        return None
    return call


def _sum_usage(items: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for item in items:
        for key, value in (item or {}).items():
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                merged[key] = merged.get(key, 0) + value
    return merged


def _clip_tool_result(value: Any, limit: int = 1200) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "…(tronqué)"


def choose_provider(db: sqlite3.Connection) -> dict[str, Any]:
    """Renvoie le premier fournisseur LLM réellement configuré (URL + modèle)."""
    for row in llm_repo.list_providers(db):
        if (row.get("base_url") or "").strip() and (row.get("default_model") or "").strip():
            return row
    raise NativeEngineError(
        "Aucun fournisseur LLM configuré : enregistrez un modèle (local ou en ligne) "
        "avant de lancer une mission native."
    )


def pick_agent(db: sqlite3.Connection, orchestrator_id: str) -> dict[str, Any]:
    """Renvoie l'agent coordinateur du système, ou à défaut le premier agent actif."""
    coordinators = agents_repo.list_agents(
        db, orchestrator_id=orchestrator_id, role="orchestrator", status="active"
    )
    if coordinators:
        return coordinators[0]
    actives = agents_repo.list_agents(db, orchestrator_id=orchestrator_id, status="active")
    if actives:
        return actives[0]
    raise NativeEngineError("Ce système d'orchestration n'a aucun agent actif pour exécuter la mission.")


async def _execute_tool(
    db: sqlite3.Connection,
    agent: dict[str, Any],
    tool_id: str,
    params: dict[str, Any],
    reason: str = "",
) -> dict[str, Any]:
    """Exécute une main pour le compte de l'agent : **toujours** via le gate central."""
    tool = tools_repo.get_tool(db, tool_id)
    if tool is None:
        return {"tool_id": tool_id, "ok": False, "error": "Outil inconnu du registre."}
    try:
        result = await tool_runtime.run_tool(
            db,
            tool,
            params or {},
            agent_id=agent["id"],
            actor=f"agent:{agent['id']}",
            origin="mission",
        )
    except tool_runtime.ToolDenied as error:
        return {
            "tool_id": tool_id,
            "ok": False,
            "refused": True,
            "code": getattr(error, "code", ""),
            "error": str(error),
            "reason": reason[:200],
        }
    except tool_runtime.ToolError as error:
        return {"tool_id": tool_id, "ok": False, "error": str(error), "reason": reason[:200]}
    return {
        "tool_id": tool_id,
        "ok": True,
        "result": _clip_tool_result(result),
        "reason": reason[:200],
    }


#: Schéma générique des paramètres d'une main (repli quand aucune fiche précise n'existe).
_TOOL_PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string"},
        "limit": {"type": "integer"},
        "text": {"type": "string"},
        "message": {"type": "string"},
        "query": {"type": "string"},
        "url": {"type": "string"},
        "path": {"type": "string"},
        "name": {"type": "string"},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "content": {"type": "string"},
        "project_id": {"type": "string"},
        "mission_id": {"type": "string"},
        "task": {"type": "string"},
        "system_id": {"type": "string"},
        "agent_id": {"type": "string"},
        "request": {"type": "string"},
    },
}


def _obj(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    """Petit constructeur de schéma JSON (propriétés + champs obligatoires)."""
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return schema


_S = {"type": "string"}
_I = {"type": "integer"}

#: Schémas PRÉCIS des mains les plus utilisées. Sans cela, le modèle devine les noms
#: de paramètres (`nom` au lieu de `name`, `get_projects` au lieu de `projects`…) et
#: l'appel échoue. Ce qui n'est pas listé ici retombe sur le schéma générique.
_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    # --- Projets & missions (déclenchement depuis la conversation) ---
    "tool-project-create": _obj({"name": _S, "description": _S, "status": _S}, required=("name",)),
    "tool-project-list": _obj({"status": _S, "limit": _I}),
    "tool-mission-create": _obj(
        {"title": _S, "description": _S, "project_id": _S, "priority": _S, "system_id": _S},
        required=("title",),
    ),
    "tool-mission-list": _obj({"status": _S, "project_id": _S, "limit": _I}),
    "tool-mission-run": _obj(
        {"mission_id": _S, "system_id": _S, "agent_id": _S, "step_title": _S},
        required=("mission_id",),
    ),
    # --- HORIZON & orchestration ---
    "tool-horizon": _obj(
        {
            "action": {
                "type": "string",
                "enum": [
                    "overview", "projects", "missions", "documents",
                    "connectors", "orchestrators", "operations",
                ],
            },
            "limit": _I,
        }
    ),
    "tool-delegate": _obj(
        {"system_id": _S, "task": _S, "title": _S, "agent_id": _S},
        required=("system_id", "task"),
    ),
    "tool-plan": _obj({"task": _S, "text": _S, "request": _S, "title": _S}),
    "tool-memory": _obj({"action": _S, "text": _S, "query": _S, "limit": _I}),
    # --- Fichiers & web ---
    "tool-file-read": _obj({"path": _S}, required=("path",)),
    "tool-file-list": _obj({"path": _S, "limit": _I}),
    "tool-file-write": _obj({"path": _S, "content": _S}, required=("path", "content")),
    "tool-pdf-read": _obj({"path": _S}, required=("path",)),
    "tool-web-search": _obj({"query": _S, "limit": _I}, required=("query",)),
    "tool-web-extract": _obj({"url": _S}, required=("url",)),
    # --- Google (déjà connecté en OAuth) ---
    "tool-drive-list": _obj({"query": _S, "limit": _I}),
    "tool-drive-read": _obj({"file_id": _S}, required=("file_id",)),
    "tool-drive-upload": _obj({"name": _S, "content": _S, "path": _S, "mime_type": _S}),
    "tool-sheets-read": _obj({"spreadsheet_id": _S, "range": _S}),
    "tool-sheets-append": _obj(
        {"spreadsheet_id": _S, "range": _S, "values": {"type": "array"}}
    ),
    "tool-calendar-list": _obj({"limit": _I}),
    "tool-calendar-create": _obj(
        {"title": _S, "start": _S, "end": _S, "description": _S}, required=("title",)
    ),
    "tool-email-send": _obj(
        {"to": _S, "subject": _S, "body": _S, "account": _S}, required=("to",)
    ),
    "tool-youtube-list": _obj({"limit": _I}),
    "tool-youtube-stats": _obj({"video_id": _S}),
    # --- Diffusion & création ---
    "tool-telegram-bot": _obj({"action": _S, "chat_id": _S, "text": _S}),
    "tool-image-generate": _obj({"prompt": _S}, required=("prompt",)),
    "tool-linkedin": _obj({"action": _S, "text": _S, "organization": _S, "post_urn": _S}),
    "tool-facebook": _obj({"action": _S, "text": _S, "page_id": _S}),
    "tool-instagram": _obj({"action": _S, "text": _S, "image_url": _S}),
    "tool-tiktok": _obj({"action": _S, "text": _S}),
    "tool-social-post": _obj({"text": _S, "platform": _S}),
    "tool-schedule": _obj({"task": _S, "when": _S, "request": _S, "text": _S}),
    "tool-notifications": _obj({"action": _S, "message": _S, "limit": _I}),
    # --- GitHub (dépôts, code, tickets) ---
    "tool-github": _obj(
        {
            "action": {
                "type": "string",
                "enum": [
                    "repos", "repo", "issues", "pulls", "commits",
                    "branches", "file", "search", "search_code", "search_repos",
                    "runs", "me",
                ],
            },
            "query": _S, "type": _S, "owner": _S, "repo": _S,
            "path": _S, "branch": _S, "limit": _I,
        }
    ),
    "tool-github-write": _obj(
        {
            "action": {"type": "string", "enum": ["issue", "comment", "pr", "file"]},
            "owner": _S, "repo": _S, "title": _S, "body": _S, "number": _S,
            "path": _S, "content": _S, "branch": _S, "head": _S, "base": _S,
            "message": _S,
        }
    ),
    # --- Bouches autorisées (voies de commande) ---
    "tool-channels": _obj(
        {
            "action": {"type": "string", "enum": ["list", "get", "update"]},
            "channel_id": _S,
            "status": _S,
            "description": _S,
            "allowed_chat_ids": {"type": "array", "items": _S},
        }
    ),
    # --- Vue : écran et images ---
    "tool-vision": _obj(
        {
            "action": {"type": "string", "enum": ["screen", "analyze", "ocr"]},
            "question": _S, "path": _S, "url": _S, "source": _S,
        }
    ),
    "tool-ocr": _obj({"path": _S, "url": _S, "source": _S}),
}


def _native_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Schéma OpenAI des mains, pour l'appel de fonction **NATIF** du modèle.

    Gemini (et d'autres) refusent une consigne d'outil écrite en texte : il faut
    déclarer les fonctions nativement. Le nom de fonction est l'identifiant de la main ;
    les **paramètres attendus** sont déclarés précisément (sinon le modèle les devine
    et l'appel échoue).
    """
    schema: list[dict[str, Any]] = []
    for tool in tools:
        schema.append(
            {
                "type": "function",
                "function": {
                    "name": tool["id"],
                    "description": str(tool.get("description") or tool.get("name") or "")[:200],
                    "parameters": _TOOL_SCHEMAS.get(tool["id"], _TOOL_PARAMS_SCHEMA),
                },
            }
        )
    return schema


def _tool_outcome_message(tool_id: str, outcome: dict[str, Any]) -> str:
    """Retourne à l'agent un compte rendu honnête (résultat, refus ou échec)."""
    if outcome.get("ok"):
        return (
            f"Résultat de l'outil {tool_id} (exécuté réellement) :\n{outcome.get('result')}\n\n"
            "Poursuis : soit une nouvelle demande d'outil (JSON), soit ta réponse finale en texte."
        )
    if outcome.get("refused"):
        return (
            f"L'outil {tool_id} a été REFUSÉ par la politique de sécurité : {outcome.get('error')}. "
            "Ne prétends pas l'avoir utilisé. Adapte ta réponse ou termine."
        )
    return (
        f"L'outil {tool_id} a échoué : {outcome.get('error')}. "
        "Ne prétends pas l'avoir utilisé. Adapte ta réponse ou termine."
    )


async def run_mission(
    db: sqlite3.Connection,
    orchestrator: dict[str, Any],
    mission: dict[str, Any],
    step: dict[str, Any] | None = None,
    agent_id: str | None = None,
    extra_frame: str = "",
    user_prompt: str | None = None,
    temperature: float = 0.2,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Exécute une mission via l'agent coordinateur (ou un agent désigné).

    Si le système autorise des appels d'outils (`max_tool_calls` > 0), l'agent peut
    demander une main réelle au fil de son raisonnement. Chaque appel passe par le
    gate central (permissions, attributions, journal) ; un refus est renvoyé tel
    quel à l'agent, qui ne peut donc pas prétendre avoir agi.
    """
    if agent_id:
        agent = agents_repo.get_agent(db, agent_id)
        if agent is None:
            raise NativeEngineError("Agent introuvable pour cette délégation.")
    else:
        agent = pick_agent(db, orchestrator["id"])
    provider = choose_provider(db)
    skills = skills_repo.effective_skills(db, orchestrator["id"], agent["id"])
    max_calls = _max_tool_calls(orchestrator)
    available = (
        [tool for tool in tools_repo.list_for_agent(db, agent["id"]) if tool_runtime.is_executable(tool["id"])]
        if max_calls
        else []
    )
    frame = system_frame(db, orchestrator["id"])
    if extra_frame.strip():
        # Connaître HORIZON lui-même (vision, systèmes, agents, compétences, état) :
        # injecté dans le prompt → fonctionne avec N'IMPORTE QUEL modèle, sans
        # aucun appel de fonction.
        frame = extra_frame.strip() + ("\n\n" + frame if frame else "")
    system_prompt = _build_system_prompt(
        agent, skills, _tool_block(available, max_calls), frame
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    # Continuité : les échanges PRÉCÉDENTS sont rejoués avant le message courant,
    # donc le fil n'est jamais coupé (chat web comme Telegram).
    for item in history or []:
        role = str(item.get("role") or "")
        content = str(item.get("content") or "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append(
        {
            "role": "user",
            # Mode conversationnel : on transmet le message TEL QUEL (sans le cadre
            # « mission » qui rend la réponse artificielle).
            "content": user_prompt if user_prompt is not None else _build_prompt(agent, mission, step),
        }
    )

    native = _native_tools(available) if max_calls else []
    usages: list[dict[str, Any]] = []
    tools_used: list[dict[str, Any]] = []
    content = ""
    last: dict[str, Any] = {}
    for turn in range(max_calls + 1):
        try:
            # Appel de fonction **NATIF** (Gemini & co) : la consigne d'outil écrite en
            # texte provoque un « MALFORMED_FUNCTION_CALL » chez certains fournisseurs.
            if native:
                last = await llm.chat(provider, messages, temperature=temperature, tools=native)
            else:
                last = await llm.chat(provider, messages, temperature=temperature)
        except llm.LLMError as error:
            raise NativeEngineError(str(error)) from error
        usages.append(last.get("usage") or {})
        content = last.get("content") or ""
        calls = last.get("tool_calls") or []
        if calls and turn < max_calls:
            messages.append({"role": "assistant", "content": content, "tool_calls": calls})
            for call in calls:
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                tool_id = str(function.get("name") or "").strip()
                try:
                    params = json.loads(function.get("arguments") or "{}")
                except ValueError:
                    params = {}
                outcome = await _execute_tool(
                    db, agent, tool_id, params if isinstance(params, dict) else {}
                )
                tools_used.append(
                    {
                        "tool_id": tool_id,
                        "ok": bool(outcome.get("ok")),
                        "refused": bool(outcome.get("refused")),
                        "code": outcome.get("code", ""),
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(call.get("id") or tool_id),
                        "content": _tool_outcome_message(tool_id, outcome),
                    }
                )
            continue
        # Repli texte (modèles sans appel de fonction natif).
        call = _parse_tool_call(content) if turn < max_calls else None
        if not call:
            break
        tool_id = str(call.get("tool_id") or "").strip()
        outcome = await _execute_tool(
            db, agent, tool_id, dict(call.get("params") or {}), str(call.get("reason") or "")
        )
        tools_used.append(
            {
                "tool_id": tool_id,
                "ok": bool(outcome.get("ok")),
                "refused": bool(outcome.get("refused")),
                "code": outcome.get("code", ""),
            }
        )
        messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content": _tool_outcome_message(tool_id, outcome)})

    return {
        "run_id": f"native-{uuid.uuid4()}",
        "agent_id": agent["id"],
        "agent_name": agent["name"],
        "provider_id": last.get("provider_id"),
        "model": last.get("model"),
        "output": content,
        "usage": _sum_usage(usages),
        "runtime": {
            "engine": "horizon-native",
            "agent": agent["name"],
            "provider": last.get("provider_name"),
            "model": last.get("model"),
            "tools_max": max_calls,
            "tools_available": len(available),
            "tools": tools_used,
        },
    }


#: Système dédié à l'assistant conversationnel (Telegram, etc.).
ASSISTANT_SYSTEM_ID = "system-horizon-assistant"

#: La personnalité conversationnelle est définie UNE SEULE FOIS dans
#: `self_knowledge.PERSONA` (partagée avec le chat web) — pas de duplication.

#: En-tête du bloc de mémoire longue (résumé des échanges hors fenêtre).
_MEMORY_HEADER = (
    "Mémoire longue de cette conversation (résumé des échanges ANTÉRIEURS — fie-t'y et "
    "ne dis JAMAIS que tu ne te souviens pas de ce qui précède) :\n"
)


async def run_assistant(
    db: sqlite3.Connection,
    text: str,
    *,
    history: list[dict[str, str]] | None = None,
    memory: str = "",
) -> dict[str, Any]:
    """Répond à un message en s'appuyant sur les données réelles de HORIZON.

    `history` = les échanges précédents (voir `conversation.history`) : ils sont
    rejoués avant le message courant, donc **le fil n'est jamais coupé**.
    `memory` = résumé durable des échanges **hors fenêtre** (mémoire longue) :
    ainsi, même une très longue conversation reste mémorisée.

    Réutilise la boucle d'outils de `run_mission` : l'agent du système
    « HORIZON ASSISTANT » peut **consulter** les données (projets, missions,
    mémoire, connecteurs, fichiers, web) avant de répondre. Chaque appel passe par
    le gate central : l'assistant ne dispose que des mains qui lui sont attribuées.
    """
    from .repositories import orchestrators as orchestrators_repo

    system = orchestrators_repo.get_orchestrator(db, ASSISTANT_SYSTEM_ID)
    if system is None:
        raise NativeEngineError("Assistant HORIZON non enregistré (system-horizon-assistant).")
    mission = {"title": "Message reçu", "description": text, "priority": "normal"}
    from . import self_knowledge

    frame = self_knowledge.PERSONA + "\n" + self_knowledge.context(db)
    if memory.strip():
        frame = _MEMORY_HEADER + memory.strip() + "\n\n" + frame
    return await run_mission(
        db,
        system,
        mission,
        extra_frame=frame,
        user_prompt=text,
        temperature=self_knowledge.CONVERSATIONAL_TEMPERATURE,
        history=history,
    )


#: Consignes de synthèse selon l'usage : fil de discussion, ou profil durable partagé.
_SUMMARY_STYLES = {
    "conversation": (
        "Tu tiens la mémoire longue d'UNE conversation (un seul canal). Voici le résumé "
        "existant, puis de NOUVEAUX échanges. Produis un résumé CUMULATIF en français "
        "(200 mots maximum) : qui est l'utilisateur, ses projets, ses préférences, les "
        "décisions prises et les faits utiles. N'invente rien ; n'ajoute aucune "
        "information absente des échanges."
    ),
    "profile": (
        "Tu tiens le PROFIL DURABLE d'un utilisateur, partagé entre plusieurs plateformes "
        "(app web et Telegram). Voici le profil existant, puis un NOUVEL échange. Renvoie "
        "le profil mis à jour en français (150 mots maximum) en ne conservant que des "
        "FAITS STABLES : identité, projets, préférences, contexte durable. Ignore le "
        "bavardage, les salutations et les questions ponctuelles, et ne recopie jamais le "
        "dialogue. Si l'échange n'apporte aucun fait durable, renvoie le profil existant "
        "tel quel. N'invente rien."
    ),
}


async def summarize(
    db: sqlite3.Connection,
    *,
    previous: str,
    messages: list[dict[str, str]],
    style: str = "conversation",
) -> str:
    """Condense des échanges en mémoire FACTUELLE (fil de discussion ou profil partagé).

    Aucune invention : le modèle ne reçoit que les échanges et doit s'y tenir.
    Renvoie le texte cumulatif (chaîne, éventuellement vide).
    """
    provider = choose_provider(db)
    if provider is None:
        raise NativeEngineError("Aucun modèle disponible pour la synthèse.")
    transcript = "\n".join(
        f"{item.get('role')} : {item.get('content')}"
        for item in messages
        if item.get("content")
    )[-12000:]
    heading = "Résumé existant" if style == "conversation" else "Profil existant"
    body = "Nouveaux échanges" if style == "conversation" else "Nouvel échange"
    instruction = (
        _SUMMARY_STYLES.get(style, _SUMMARY_STYLES["conversation"])
        + f"\n\n{heading} :\n{previous.strip() or '(aucun)'}\n\n{body} :\n{transcript}"
    )
    result = await llm.chat(
        provider,
        [
            {"role": "system", "content": "Tu synthétises une conversation sans rien inventer."},
            {"role": "user", "content": instruction},
        ],
        temperature=0.2,
    )
    return str(result.get("content") or "").strip()
