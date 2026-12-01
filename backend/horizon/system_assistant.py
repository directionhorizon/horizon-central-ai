"""Assistant d'enregistrement d'un système d'orchestration (proposition seule).

À partir d'un domaine décrit (et, si disponibles, du `spec` et du `soul` du système),
l'assistant **propose** : une fiche système + des fiches agents au même format que
MARKETING 360, les compétences/outils réellement existants à y rattacher, les
lacunes constatées, et un projet de `spec.md` / `soul.md`.

Règles :
- **aucune écriture en base** : ce module ne crée rien (la création se fait après
  validation humaine, dans un incrément distinct) ;
- **aucune invention** : tout identifiant de compétence ou d'outil doit exister
  dans les catalogues réels, sinon il est retiré et signalé comme lacune ;
- **bilingue** : description courte en français (lue par le planificateur) +
  description anglaise + mandat (`spec`) en français puis en anglais ;
- un seul appel au modèle, consommation remontée.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from typing import Any

from . import llm
from .repositories import agents as agents_repo
from .repositories import documents as documents_repo
from .repositories import orchestrators as orchestrators_repo
from .repositories import skills as skills_repo
from .repositories import tools as tools_repo

MAX_AGENTS = 6
MAX_STEPS_DEFAULT = 4
MAX_TOOL_CALLS_DEFAULT = 2
MAX_TOKENS_DEFAULT = 60000


class AssistantError(RuntimeError):
    """Erreur de l'assistant, message lisible et sans secret."""


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(
            line for line in cleaned.splitlines() if not line.strip().startswith("```")
        ).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise AssistantError("Le modèle n'a pas renvoyé de proposition JSON exploitable.")
    try:
        payload = json.loads(cleaned[start : end + 1])
    except ValueError as error:
        raise AssistantError("Proposition JSON invalide renvoyée par le modèle.") from error
    if not isinstance(payload, dict):
        raise AssistantError("La proposition n'est pas un objet JSON.")
    return payload


def _catalog(db: sqlite3.Connection) -> tuple[dict[str, dict], dict[str, dict]]:
    skills = {
        row["id"]: dict(row)
        for row in db.execute(
            "SELECT id,name,category,description FROM skills ORDER BY name"
        ).fetchall()
    }
    tools = {
        row["id"]: dict(row)
        for row in db.execute(
            "SELECT id,name,risk,channel,status,description FROM tools ORDER BY name"
        ).fetchall()
    }
    return skills, tools


def _systems(db: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            "SELECT id,name,description FROM orchestrators ORDER BY created_at"
        ).fetchall()
    ]


def _catalog_text(skills: dict[str, dict], tools: dict[str, dict]) -> str:
    skill_lines = [
        f"- {item['id']} | {item.get('category') or '-'} | {str(item.get('name') or '')[:60]}"
        for item in list(skills.values())[:200]
    ]
    tool_lines = [
        f"- {item['id']} | risque {item.get('risk') or '?'} | {str(item.get('name') or '')[:50]}"
        for item in tools.values()
    ]
    return (
        "COMPÉTENCES EXISTANTES (identifiant | catégorie | intitulé) :\n"
        + "\n".join(skill_lines)
        + "\n\nOUTILS EXISTANTS (identifiant | risque | intitulé) :\n"
        + "\n".join(tool_lines)
    )


PROMPT = """Tu prépares l'enregistrement d'un nouveau système d'orchestration dans HORIZON CENTRAL AI.

DOMAINE DEMANDÉ PAR LE DIRIGEANT :
{domain}

{spec_block}{soul_block}{catalog}

Réponds UNIQUEMENT par un objet JSON, sans texte autour, au format EXACT :
{{
  "systeme": {{
    "name": "NOM EN CAPITALES",
    "description_fr": "une phrase décrivant le métier et ses sous-domaines",
    "max_steps": {max_steps},
    "max_tool_calls": {max_tool_calls}
  }},
  "agents": [
    {{
      "name": "Rôle métier (Title Case)",
      "role": "orchestrator",
      "description_fr": "une phrase courte (max 120 caractères) du rôle",
      "description_en": "the same role, one short English sentence",
      "spec_fr": "mandat : ce que l'agent possède, ses livrables, ce qu'il ne fait JAMAIS",
      "spec_en": "the same mandate in English",
      "competences": ["identifiants réels"],
      "outils": ["identifiants réels"]
    }}
  ],
  "lacunes": ["ce qui manque dans les catalogues pour ce métier"]
}}

Règles absolues :
- exactement un agent avec "role": "orchestrator" (le coordinateur), puis 2 à {max_agents_total} spécialistes ;
- "competences" et "outils" ne contiennent QUE des identifiants présents dans les catalogues ci-dessus ; s'il n'existe rien d'adapté, laisse vide et décris le manque dans "lacunes" ;
- n'attribue JAMAIS un outil de risque "high" à un spécialiste ;
- chaque agent doit avoir un périmètre distinct et non chevauchant ;
- aucun agent ne doit pouvoir parler au client, payer, ou s'auto-approuver : écris-le dans son mandat ;
- ne prétends pas qu'une action a été réalisée : tu prépares une fiche, rien de plus.
"""


def build_prompt(
    domain: str, spec_md: str = "", soul_md: str = "", catalog: str = ""
) -> str:
    spec_block = ""
    if spec_md.strip():
        spec_block = (
            "\nSPÉCIFICATION DU SYSTÈME (document existant, à respecter) :\n"
            + spec_md.strip()[:6000]
            + "\n"
        )
    soul_block = ""
    if soul_md.strip():
        soul_block = (
            "\nSOUL DU SYSTÈME (valeurs et interdits, à respecter) :\n"
            + soul_md.strip()[:4000]
            + "\n"
        )
    return PROMPT.format(
        domain=domain.strip()[:3000],
        spec_block=spec_block,
        soul_block=soul_block,
        catalog=catalog,
        max_steps=MAX_STEPS_DEFAULT,
        max_tool_calls=MAX_TOOL_CALLS_DEFAULT,
        max_agents_total=MAX_AGENTS - 1,
    )


def _words(text: str) -> list[str]:
    cleaned = "".join(char if char.isalnum() else " " for char in str(text or "").lower())
    return [word for word in cleaned.split() if len(word) > 4]


def _duplicates(db: sqlite3.Connection, domain: str, name: str) -> list[dict[str, Any]]:
    """Signale les systèmes existants qui couvrent déjà (en partie) ce domaine."""
    wanted = set(_words(f"{domain} {name}"))
    found: list[dict[str, Any]] = []
    for system in _systems(db):
        haystack = f"{system.get('name') or ''} {system.get('description') or ''}".lower()
        hits = sorted(word for word in wanted if word in haystack)
        if len(hits) >= 2:
            found.append(
                {"system_id": system["id"], "name": system["name"], "mots_communs": hits}
            )
    return found


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def _normalize(
    payload: dict[str, Any], skills: dict[str, dict], tools: dict[str, dict]
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Ramène la proposition au format exact d'un système réel, sans rien inventer."""
    lacunes: list[str] = []
    raw_system = payload.get("systeme") if isinstance(payload.get("systeme"), dict) else {}
    name = str(raw_system.get("name") or "").strip().upper()[:60]
    system = {
        "name": name or "NOUVEAU SYSTEME",
        "kind": "horizon",
        "version": "1.0.0",
        "status": "inactive",
        "description_fr": str(raw_system.get("description_fr") or "").strip()[:400],
        "config": {
            "orchestration": "multi-agent",
            "max_steps": _int(raw_system.get("max_steps"), MAX_STEPS_DEFAULT, 2, 12),
            "max_tool_calls": _int(
                raw_system.get("max_tool_calls"), MAX_TOOL_CALLS_DEFAULT, 0, 5
            ),
            "max_tokens": MAX_TOKENS_DEFAULT,
        },
    }

    raw_agents = payload.get("agents") if isinstance(payload.get("agents"), list) else []
    agents: list[dict[str, Any]] = []
    for raw in raw_agents[:MAX_AGENTS]:
        if not isinstance(raw, dict):
            continue
        agent_name = str(raw.get("name") or "").strip()[:80]
        if not agent_name:
            continue
        role = str(raw.get("role") or "specialist").strip().lower()
        if role not in ("orchestrator", "specialist"):
            role = "specialist"
        spec_fr = str(raw.get("spec_fr") or "").strip()[:3000]
        spec_en = str(raw.get("spec_en") or "").strip()[:3000]
        spec = spec_fr
        if spec_en:
            spec = f"{spec_fr}\n\n---\n\n{spec_en}" if spec_fr else spec_en

        granted_skills: list[str] = []
        for raw_skill in raw.get("competences") or []:
            key = str(raw_skill).strip()
            if key in skills:
                granted_skills.append(key)
            else:
                lacunes.append(f"compétence inexistante « {key} » (agent {agent_name})")

        granted_tools: list[str] = []
        for raw_tool in raw.get("outils") or []:
            key = str(raw_tool).strip()
            tool = tools.get(key)
            if tool is None:
                lacunes.append(f"outil inexistant « {key} » (agent {agent_name})")
                continue
            if str(tool.get("risk") or "").lower() == "high" and role == "specialist":
                lacunes.append(f"outil à risque élevé non attribué à un spécialiste : {key}")
                continue
            granted_tools.append(key)

        agents.append(
            {
                "name": agent_name,
                "role": role,
                "description_fr": str(raw.get("description_fr") or "").strip()[:180],
                "description_en": str(raw.get("description_en") or "").strip()[:180],
                "spec": spec,
                "competences": granted_skills,
                "outils": granted_tools,
            }
        )

    orchestrators = [agent for agent in agents if agent["role"] == "orchestrator"]
    if not orchestrators:
        agents.insert(
            0,
            {
                "name": f"{system['name'].title()} Orchestrator",
                "role": "orchestrator",
                "description_fr": "Coordonne la mission du domaine et consolide le résultat final.",
                "description_en": "Coordinates the domain mission and consolidates the final result.",
                "spec": (
                    "Coordonne la mission : interprète la demande, choisit les spécialistes, "
                    "séquence les étapes, consolide et livre le résultat en distinguant fait, "
                    "estimation et hypothèse. Ne promets rien et n'exécute aucune action sensible."
                    "\n\n---\n\n"
                    "Coordinates the mission: interpret the request, select specialists, sequence "
                    "the steps, consolidate and deliver, distinguishing fact, estimate and "
                    "assumption. Never promise anything and never perform a sensitive action."
                ),
                "competences": [],
                "outils": [],
            },
        )
        lacunes.append("aucun coordinateur proposé : un coordinateur par défaut a été ajouté.")
    elif len(orchestrators) > 1:
        kept = False
        for agent in agents:
            if agent["role"] == "orchestrator":
                if kept:
                    agent["role"] = "specialist"
                kept = True
        lacunes.append("plusieurs coordinateurs proposés : seul le premier a été conservé.")

    for declared in payload.get("lacunes") or []:
        text = str(declared).strip()
        if text:
            lacunes.append(text[:300])

    return system, agents, lacunes


def _spec_skeleton(system: dict[str, Any], agents: list[dict[str, Any]]) -> str:
    """Projet de `spec.md` conforme à la forme des systèmes existants."""
    lines = [
        f"# {system['name']} — SPÉCIFICATION v{system['version']}",
        "",
        "## 1. Mission",
        system["description_fr"] or "(à compléter : mission du système)",
        "",
        "## 2. Périmètre",
        "- Inclus : (à compléter)",
        "- Exclus : (à compléter — ce que ce système ne fait jamais)",
        "",
        "## 3. Agents et périmètres",
        "| Agent | Rôle | Périmètre | Interdits |",
        "|---|---|---|---|",
    ]
    for agent in agents:
        lines.append(
            f"| {agent['name']} | {agent['role']} | {agent['description_fr']} | (à compléter) |"
        )
    lines += [
        "",
        "## 4. Entrées / sorties attendues",
        "- Entrées : (à compléter)",
        "- Livrables : (à compléter)",
        "",
        "## 5. Actions sensibles et approbations",
        "- Toute dépense, prise de parole publique ou action irréversible exige une approbation humaine.",
        "",
        "## 6. Critères d'acceptation",
        "- (à compléter : comment on saura qu'une mission est réussie)",
        "",
    ]
    return "\n".join(lines)


def _soul_skeleton(system: dict[str, Any]) -> str:
    """Projet de `soul.md` (valeurs et interdits non négociables)."""
    return "\n".join(
        [
            f"# SOUL — {system['name']}",
            "",
            "## Valeurs",
            "- Dire ce qui est vérifié, ce qui est estimé, ce qui est inconnu.",
            "- Ne jamais inventer une source, un chiffre ou une action réalisée.",
            "- Préférer un refus explicite à une réponse flatteuse.",
            "",
            "## Interdits non négociables",
            "- Aucune dépense sans approbation humaine.",
            "- Aucune parole publique au nom de l'entreprise sans validation.",
            "- Aucun accès à des données personnelles hors du périmètre déclaré.",
            "- Aucune auto-approbation.",
            "",
        ]
    )


async def propose(
    db: sqlite3.Connection,
    *,
    domain: str,
    provider: dict[str, Any],
    spec_md: str = "",
    soul_md: str = "",
) -> dict[str, Any]:
    """Propose un système complet (fiche + agents + attachements). N'écrit RIEN."""
    text = str(domain or "").strip()
    if len(text) < 10:
        raise AssistantError("Décrivez le domaine du système (au moins une phrase).")
    skills, tools = _catalog(db)
    prompt = build_prompt(text, spec_md, soul_md, _catalog_text(skills, tools))
    try:
        result = await llm.chat(
            provider,
            [
                {
                    "role": "system",
                    "content": (
                        "Tu prépares des fiches de système d'orchestration pour HORIZON "
                        "CENTRAL AI. Tu réponds uniquement en JSON, sans texte autour."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
    except llm.LLMError as error:
        raise AssistantError(str(error)) from error

    payload = _extract_json(result.get("content") or "")
    system, agents, lacunes = _normalize(payload, skills, tools)
    return {
        "systeme": system,
        "agents": agents,
        "lacunes": lacunes,
        "doublons_possible": _duplicates(db, text, system["name"]),
        "documents_proposes": {
            "spec_md": _spec_skeleton(system, agents),
            "soul_md": _soul_skeleton(system),
        },
        "fournis": {
            "spec_md": bool(str(spec_md or "").strip()),
            "soul_md": bool(str(soul_md or "").strip()),
        },
        "usage": result.get("usage") or {},
        "model": result.get("model"),
        "provider": result.get("provider_name"),
        "ecriture": "aucune — la création est soumise à validation humaine",
    }


class CreationError(AssistantError):
    """Création refusée : le motif est lisible et exploitable."""


def validate_for_creation(
    db: sqlite3.Connection, proposition: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Vérifie une proposition validée AVANT toute écriture. Refuse au moindre doute."""
    skills, tools = _catalog(db)
    raw_system = proposition.get("systeme")
    if not isinstance(raw_system, dict):
        raise CreationError("Proposition incomplète : fiche système absente.")
    name = str(raw_system.get("name") or "").strip()
    if not name:
        raise CreationError("Le nom du système est requis.")
    if len(name) > 100:
        raise CreationError("Le nom du système est trop long (100 caractères maximum).")
    existing = {str(item.get("name") or "").strip().lower() for item in _systems(db)}
    if name.lower() in existing:
        raise CreationError(f"Un système nommé « {name} » existe déjà.")

    config = raw_system.get("config") if isinstance(raw_system.get("config"), dict) else {}
    system = {
        "name": name[:100],
        "kind": "horizon",
        "version": str(raw_system.get("version") or "1.0.0")[:20],
        "status": str(raw_system.get("status") or "inactive").strip(),
        "description": str(
            raw_system.get("description") or raw_system.get("description_fr") or ""
        ).strip()[:4000],
        "config": {
            "orchestration": "multi-agent",
            "max_steps": _int(config.get("max_steps"), MAX_STEPS_DEFAULT, 2, 12),
            "max_tool_calls": _int(
                config.get("max_tool_calls"), MAX_TOOL_CALLS_DEFAULT, 0, 5
            ),
            "max_tokens": _int(config.get("max_tokens"), MAX_TOKENS_DEFAULT, 1000, 500000),
        },
    }
    if system["status"] not in ("active", "inactive", "disabled"):
        raise CreationError("Statut de système invalide.")

    raw_agents = proposition.get("agents")
    if not isinstance(raw_agents, list) or not raw_agents:
        raise CreationError("La proposition ne contient aucun agent.")
    agents: list[dict[str, Any]] = []
    invalid: list[str] = []
    for raw in raw_agents:
        if not isinstance(raw, dict):
            raise CreationError("Fiche agent illisible dans la proposition.")
        agent_name = str(raw.get("name") or "").strip()
        if not agent_name:
            raise CreationError("Chaque agent doit avoir un nom.")
        role = str(raw.get("role") or "specialist").strip().lower()
        if role not in ("orchestrator", "specialist"):
            raise CreationError(f"Rôle invalide pour « {agent_name} ».")
        granted_skills: list[str] = []
        for skill_id in raw.get("competences") or []:
            key = str(skill_id).strip()
            if key not in skills:
                invalid.append(f"compétence {key} (agent {agent_name})")
            else:
                granted_skills.append(key)
        granted_tools: list[str] = []
        for tool_id in raw.get("outils") or []:
            key = str(tool_id).strip()
            tool = tools.get(key)
            if tool is None:
                invalid.append(f"outil {key} (agent {agent_name})")
                continue
            if str(tool.get("risk") or "").lower() == "high" and role == "specialist":
                invalid.append(f"outil à risque élevé interdit à un spécialiste : {key}")
                continue
            granted_tools.append(key)
        agents.append(
            {
                "name": agent_name[:160],
                "role": role,
                "description": str(
                    raw.get("description_fr") or raw.get("description") or ""
                ).strip()[:4000],
                "spec": str(raw.get("spec") or "").strip()[:8000],
                "competences": granted_skills,
                "outils": granted_tools,
            }
        )
    if invalid:
        raise CreationError(
            "Création refusée — identifiants non valides : " + "; ".join(invalid[:10])
        )
    if sum(1 for agent in agents if agent["role"] == "orchestrator") != 1:
        raise CreationError("Un système doit avoir exactement un agent coordinateur.")
    return system, agents


def create_from_proposition(
    db: sqlite3.Connection,
    *,
    proposition: dict[str, Any],
    project_id: str | None = None,
) -> dict[str, Any]:
    """Crée le système validé : système + agents + attributions + documents spec/soul."""
    system, agents = validate_for_creation(db, proposition)
    created = orchestrators_repo.create_orchestrator(
        db,
        {
            "name": system["name"],
            "kind": system["kind"],
            "description": system["description"],
            "endpoint": "",
            "version": system["version"],
            "status": system["status"],
            "config": system["config"],
        },
    )
    system_id = created["id"]

    created_agents: list[dict[str, Any]] = []
    for agent in agents:
        row = agents_repo.create_agent(
            db,
            {
                "orchestrator_id": system_id,
                "name": agent["name"],
                "role": agent["role"],
                "description": agent["description"],
                "spec": agent["spec"],
            },
        )
        for skill_id in agent["competences"]:
            skills_repo.attach_agent_skill(db, row["id"], skill_id)
        for tool_id in agent["outils"]:
            tools_repo.attach(db, row["id"], tool_id)
        created_agents.append(
            {
                "id": row["id"],
                "name": row["name"],
                "role": row["role"],
                "competences": agent["competences"],
                "outils": agent["outils"],
            }
        )

    documents: list[dict[str, Any]] = []
    docs = proposition.get("documents_proposes")
    docs = docs if isinstance(docs, dict) else {}
    for key, label, tag in (("spec_md", "SPÉCIFICATION", "spec"), ("soul_md", "SOUL", "soul")):
        content = str(docs.get(key) or "").strip()
        if not content:
            continue
        documents.append(
            documents_repo.create_document(
                db,
                {
                    "project_id": project_id,
                    "title": f"{system['name']} — {label} v{system['version']}",
                    "content": content,
                    "tags": f"{tag},system:{system_id}",
                    "source": "assistant",
                },
            )
        )

    return {"systeme": created, "agents": created_agents, "documents": documents}


# --------------------------------------------------------------------------- #
# Agrandir ou corriger un système EXISTANT (mêmes règles, même journal)
# --------------------------------------------------------------------------- #

MAX_AGENTS_TOTAL = 12


class AgentError(AssistantError):
    """Ajout d'agent refusé : motif lisible, aucune écriture partielle."""


class UpdateError(AssistantError):
    """Modification de système refusée : motif lisible, aucune écriture."""


def system_row(db: sqlite3.Connection, system_id: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT id,name,kind,description,version,status,config_json AS config "
        "FROM orchestrators WHERE id=?",
        (system_id,),
    ).fetchone()
    if row is None:
        raise AgentError(f"Système inconnu : {system_id}.")
    return dict(row)


def _system_config(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("config")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, json.JSONDecodeError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def list_system_agents(db: sqlite3.Connection, system_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            "SELECT id,name,role,status,description FROM agents "
            "WHERE orchestrator_id=? ORDER BY created_at",
            (system_id,),
        ).fetchall()
    ]


def _keywords(text: str) -> list[str]:
    """Mots significatifs d'une intention (accents retirés, bruit ignoré)."""
    cleaned = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    stop = {
        "agent", "pour", "avec", "dans", "une", "des", "les", "qui", "que", "sur",
        "the", "and", "for", "with", "ajoute", "ajouter", "nouveau", "nouvelle",
        "systeme", "system", "specialiste", "role", "mission",
    }
    words = [word for word in re.findall(r"[a-z0-9]+", cleaned.lower()) if len(word) > 3]
    return [word for word in words if word not in stop]


def propose_agent(
    db: sqlite3.Connection, *, system_id: str, intention: str
) -> dict[str, Any]:
    """Proposition d'agent, **sans appel de modèle** : suggestion depuis le catalogue réel.

    Le rôle, le nom et les compétences sont déduits de l'intention par recoupement
    avec le catalogue existant. Aucune main (outil) n'est proposée d'office : donner
    un outil est une décision, pas une déduction.
    """
    system = system_row(db, system_id)
    skills, _tools = _catalog(db)
    existing = list_system_agents(db, system_id)
    has_coordinator = any(
        str(agent.get("role")) == "orchestrator" for agent in existing
    )
    words = _keywords(intention)
    intent_text = " ".join(words)

    wants_coordinator = any(
        marker in intent_text for marker in ("coordin", "orchestr", "pilote", "direction")
    )
    role = "specialist"
    if wants_coordinator and not has_coordinator:
        role = "orchestrator"

    name_words = [word for word in words if word not in ("coordin", "orchestr", "pilote")][:3]
    name = " ".join(name_words).strip().title() or "Nouvel agent"

    scored: list[tuple[int, str]] = []
    for skill_id, skill in skills.items():
        haystack = " ".join(
            [
                str(skill.get("name") or ""),
                str(skill.get("category") or ""),
                str(skill.get("description") or ""),
            ]
        ).lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            scored.append((score, skill_id))
    scored.sort(key=lambda item: (-item[0], item[1]))
    suggested = [skill_id for _score, skill_id in scored[:5]]

    avertissements: list[str] = []
    lacunes: list[str] = []
    if has_coordinator and wants_coordinator:
        avertissements.append(
            f"« {system['name']} » a déjà un agent coordinateur : "
            "le nouvel agent sera un spécialiste."
        )
    if not has_coordinator:
        avertissements.append(
            "Ce système n'a aucun coordinateur actif : il ne pourra pas exécuter de "
            "mission tant qu'il n'en a pas un."
        )
    if not suggested:
        lacunes.append(
            "Aucune compétence du catalogue ne correspond à cette intention : "
            "attachez-les explicitement, sinon l'agent n'aura aucune compétence."
        )
    if len(existing) >= MAX_AGENTS_TOTAL:
        avertissements.append(
            f"Ce système atteint la limite de {MAX_AGENTS_TOTAL} agents : "
            "l'ajout sera refusé."
        )

    return {
        "agent": {
            "name": name[:160],
            "role": role,
            "description_fr": str(intention or "").strip()[:4000],
            "spec": "",
            "competences": suggested,
            "outils": [],
        },
        "systeme": {"id": system["id"], "name": system["name"], "status": system["status"]},
        "agents_existants": len(existing),
        "lacunes": lacunes,
        "avertissements": avertissements,
        "ecriture": "aucune",
    }


def _agent_draft(
    raw: dict[str, Any], skills: dict[str, dict], tools: dict[str, dict]
) -> dict[str, Any]:
    """Ramène une fiche agent au format exact attendu, **sans rien inventer**."""
    if not isinstance(raw, dict):
        raise AgentError("Fiche agent illisible.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise AgentError("L'agent doit avoir un nom.")
    role = str(raw.get("role") or "specialist").strip().lower()
    if role not in ("orchestrator", "specialist"):
        raise AgentError(f"Rôle invalide : {role}.")
    description = str(raw.get("description_fr") or raw.get("description") or "").strip()[:4000]
    spec = str(raw.get("spec") or "").strip()[:8000]
    spec_en = str(raw.get("spec_en") or "").strip()[:8000]
    if spec_en:
        spec = f"{spec}\n\n---\n\n{spec_en}" if spec else spec_en

    invalid: list[str] = []
    granted_skills: list[str] = []
    for skill_id in raw.get("competences") or []:
        key = str(skill_id).strip()
        if key in skills:
            granted_skills.append(key)
        else:
            invalid.append(f"compétence {key}")
    granted_tools: list[str] = []
    for tool_id in raw.get("outils") or []:
        key = str(tool_id).strip()
        tool = tools.get(key)
        if tool is None:
            invalid.append(f"outil {key}")
            continue
        if str(tool.get("risk") or "").lower() == "high" and role == "specialist":
            invalid.append(f"outil à risque élevé interdit à un spécialiste : {key}")
            continue
        granted_tools.append(key)
    if invalid:
        raise AgentError(
            "Ajout refusé — identifiants non valides : " + "; ".join(invalid[:10])
        )
    return {
        "name": name[:160],
        "role": role,
        "description": description,
        "spec": spec[:8000],
        "competences": granted_skills,
        "outils": granted_tools,
    }


def add_agent(
    db: sqlite3.Connection,
    *,
    system_id: str,
    agent: dict[str, Any],
    confirm: bool = False,
) -> dict[str, Any]:
    """Ajoute **un** agent à un système existant, avec les règles de la création.

    - **classe A** (système inactif, aucune main à risque élevé) → appliqué, journalisé ;
    - **classe B** (système actif, ou main à risque élevé) → **confirmation explicite**
      obligatoire : sans elle, rien n'est écrit et la proposition est renvoyée.

    Refuse au moindre doute : identifiant inconnu, nom déjà pris dans ce système,
    second coordinateur, outil à risque élevé pour un spécialiste, limite atteinte.
    """
    system = system_row(db, system_id)
    skills, tools = _catalog(db)
    existing = list_system_agents(db, system_id)
    if len(existing) >= MAX_AGENTS_TOTAL:
        raise AgentError(f"Ce système atteint la limite de {MAX_AGENTS_TOTAL} agents.")
    draft = _agent_draft(agent, skills, tools)
    names = {str(item.get("name") or "").strip().lower() for item in existing}
    if draft["name"].strip().lower() in names:
        raise AgentError(f"Un agent nommé « {draft['name']} » existe déjà dans ce système.")
    if draft["role"] == "orchestrator" and any(
        str(item.get("role")) == "orchestrator" for item in existing
    ):
        raise AgentError(
            "Ce système a déjà un coordinateur : un système garde un seul coordinateur."
        )

    active = str(system.get("status") or "") == "active"
    high_risk = [
        key for key in draft["outils"] if str(tools[key].get("risk") or "").lower() == "high"
    ]
    reasons: list[str] = []
    if active:
        reasons.append("le système est actif")
    if high_risk:
        reasons.append("une main à risque élevé est accordée")

    context = {
        "systeme": {
            "id": system["id"],
            "name": system["name"],
            "status": system.get("status") or "",
        },
        "agents_existants": len(existing),
        "classe": "B" if reasons else "A",
        "motif": " et ".join(reasons),
    }
    if reasons and not confirm:
        return {
            "applied": False,
            "requires_confirmation": True,
            "agent": draft,
            "ecriture": "aucune",
            **context,
        }

    row = agents_repo.create_agent(
        db,
        {
            "orchestrator_id": system_id,
            "name": draft["name"],
            "role": draft["role"],
            "description": draft["description"],
            "spec": draft["spec"],
        },
    )
    for skill_id in draft["competences"]:
        skills_repo.attach_agent_skill(db, row["id"], skill_id)
    for tool_id in draft["outils"]:
        tools_repo.attach(db, row["id"], tool_id)
    return {
        "applied": True,
        "requires_confirmation": False,
        "agent": {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "competences": draft["competences"],
            "outils": draft["outils"],
        },
        "ecriture": "agent créé + attributions",
        **context,
    }


#: Bornes acceptées pour les plafonds d'un système (aucune valeur hors cadre).
PLAFOND_BOUNDS = {"max_steps": (2, 12), "max_tool_calls": (0, 5), "max_tokens": (1000, 500000)}


def _prepare_update(
    db: sqlite3.Connection, system: dict[str, Any], modification: dict[str, Any]
) -> dict[str, Any]:
    """Calcule l'état « après » et la classe de risque. **Aucune écriture.**

    Refuse (UpdateError) : nom vide ou déjà pris, statut invalide, activation sans
    coordinateur actif, modification vide.
    """
    if not isinstance(modification, dict) or not modification:
        raise UpdateError("Aucune modification fournie.")
    before = {
        "name": system.get("name") or "",
        "description": system.get("description") or "",
        "version": system.get("version") or "",
        "status": system.get("status") or "",
        "config": _system_config(system),
    }
    after = {**before, "config": dict(before["config"])}
    champs: list[str] = []
    avertissements: list[str] = []

    if modification.get("name") is not None:
        name = str(modification.get("name")).strip()
        if not name:
            raise UpdateError("Le nom ne peut pas être vide.")
        if len(name) > 100:
            raise UpdateError("Le nom du système est trop long (100 caractères maximum).")
        taken = {
            str(row["name"]).strip().lower()
            for row in db.execute(
                "SELECT name FROM orchestrators WHERE id<>?", (system["id"],)
            ).fetchall()
        }
        if name.lower() in taken:
            raise UpdateError(f"Un autre système s'appelle déjà « {name} ».")
        if name != before["name"]:
            champs.append("name")
        after["name"] = name
    if modification.get("description") is not None:
        after["description"] = str(modification.get("description")).strip()[:4000]
        if after["description"] != before["description"]:
            champs.append("description")
    if modification.get("version") is not None:
        after["version"] = str(modification.get("version")).strip()[:20]
        if after["version"] != before["version"]:
            champs.append("version")

    new_status: str | None = None
    if modification.get("status") is not None:
        new_status = str(modification.get("status")).strip().lower()
        if new_status not in ("active", "inactive", "disabled"):
            raise UpdateError("Statut invalide : utilisez active, inactive ou disabled.")
        if new_status != before["status"]:
            champs.append("status")
        after["status"] = new_status

    raw_config = modification.get("config")
    if isinstance(raw_config, dict):
        for key, (low, high) in PLAFOND_BOUNDS.items():
            if raw_config.get(key) is None:
                continue
            value = _int(raw_config.get(key), int(before["config"].get(key) or low), low, high)
            after["config"][key] = value
            if value != before["config"].get(key):
                champs.append(f"config.{key}")

    if not champs:
        raise UpdateError("Aucune modification utile : rien à changer.")

    if new_status == "active" and before["status"] != "active":
        agents = list_system_agents(db, system["id"])
        coordinators = [
            agent
            for agent in agents
            if str(agent.get("role")) == "orchestrator"
            and str(agent.get("status") or "active") == "active"
        ]
        if not coordinators:
            raise UpdateError(
                "Activation refusée : ce système n'a aucun agent coordinateur actif."
            )
        avertissements.append(
            "Activer ce système le rend éligible aux missions que HORIZON CORE route."
        )
    if before["status"] == "active" and new_status in ("inactive", "disabled"):
        avertissements.append(
            "Désactiver un système actif l'exclut immédiatement du routage de HORIZON CORE."
        )

    reasons: list[str] = []
    if new_status == "active" and before["status"] != "active":
        reasons.append("le système devient actif")
    if before["status"] == "active" and any(item.startswith("config.") for item in champs):
        reasons.append("les plafonds d'un système actif changent")
    return {
        "before": before,
        "after": after,
        "champs": champs,
        "avertissements": avertissements,
        "classe": "B" if reasons else "A",
        "motif": " et ".join(reasons),
    }


def propose_update(
    db: sqlite3.Connection, *, system_id: str, modification: dict[str, Any]
) -> dict[str, Any]:
    """Simulation d'une modification : état avant/après et classe de risque. Rien n'est écrit."""
    system = system_row(db, system_id)
    plan = _prepare_update(db, system, modification)
    avertissements = list(plan["avertissements"])
    if plan["classe"] == "B":
        avertissements.append(
            "Action de classe B : une confirmation explicite est exigée pour appliquer."
        )
    return {
        "systeme": {
            "id": system["id"],
            "name": system["name"],
            "status": system.get("status") or "",
        },
        "avant": plan["before"],
        "apres": plan["after"],
        "champs": plan["champs"],
        "classe": plan["classe"],
        "motif": plan["motif"],
        "requires_confirmation": plan["classe"] == "B",
        "avertissements": avertissements,
        "ecriture": "aucune",
    }


def update_system(
    db: sqlite3.Connection,
    *,
    system_id: str,
    modification: dict[str, Any],
    confirm: bool = False,
) -> dict[str, Any]:
    """Applique une modification de système (**journalisée par l'appelant**).

    Classe A → appliquée directement. Classe B (activation, plafonds d'un système
    actif) → refusée sans `confirm=True` : rien n'est écrit, la proposition revient.
    """
    system = system_row(db, system_id)
    plan = _prepare_update(db, system, modification)
    if plan["classe"] == "B" and not confirm:
        return {
            "applied": False,
            "requires_confirmation": True,
            "classe": "B",
            "motif": plan["motif"],
            "avant": plan["before"],
            "apres": plan["after"],
            "champs": plan["champs"],
            "avertissements": plan["avertissements"],
            "ecriture": "aucune",
        }
    updated = orchestrators_repo.update_orchestrator(
        db,
        system_id,
        {
            "name": plan["after"]["name"],
            "description": plan["after"]["description"],
            "version": plan["after"]["version"],
            "status": plan["after"]["status"],
            "config": plan["after"]["config"],
        },
    )
    return {
        "applied": True,
        "requires_confirmation": False,
        "classe": plan["classe"],
        "motif": plan["motif"],
        "avant": plan["before"],
        "apres": plan["after"],
        "champs": plan["champs"],
        "avertissements": plan["avertissements"],
        "systeme": {
            "id": system_id,
            "name": plan["after"]["name"],
            "status": plan["after"]["status"],
            "version": plan["after"]["version"],
        },
        "resultat": {
            "name": (updated or {}).get("name"),
            "status": (updated or {}).get("status"),
        },
        "ecriture": "système modifié",
    }

