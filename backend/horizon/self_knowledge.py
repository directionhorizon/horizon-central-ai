"""Connaissance de soi de HORIZON — contexte injecté dans TOUS les agents conversationnels.

Objectif : que chaque assistant conversationnel (application web **et** Telegram)
**comprenne HORIZON** — sa vision, ses 8 espaces, ses systèmes d'orchestration,
ses agents, ses compétences et ses mains — **quel que soit le modèle utilisé**.

C'est un contexte **textuel** : aucun appel de fonction n'est requis, donc cela
fonctionne avec n'importe quel LLM (local ou en ligne). Les données sont **réelles**
(lues en base) : aucun contenu n'est inventé.
"""
from __future__ import annotations

import sqlite3
from typing import Any

ACK = (
    "HORIZON CENTRAL AI est un centre de commande intelligent et centralisé : il "
    "comprend une mission, planifie, mobilise des modèles, agents, orchestrateurs, "
    "applications, services et bases de données, exécute, vérifie et mémorise. Il est "
    "modulaire, interopérable et indépendant des fournisseurs (aucun modèle ni "
    "orchestrateur n'est imposé)."
)

ESPACES = (
    "1. Main Workbench — écran de travail principal.",
    "2. AI Control Center — pilotage des agents et des systèmes.",
    "3. Model Manager — modèles multi-fournisseurs, routage, secours.",
    "4. Environment Manager — environnements (Hermes optionnel, jamais fondamental).",
    "5. Knowledge & Memory — documents.",
    "6. System Memory Store — mémoire système (distincte des documents).",
    "7. Task Manager — tâches (aucun multi-agents imposé).",
    "8. Security & Permissions — secrets, rôles, journaux, validation des opérations sensibles.",
)


def _rows(db: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    try:
        return [dict(row) for row in db.execute(sql, args).fetchall()]
    except Exception:  # base ancienne / table absente : on n'invente rien
        return []


def _count(db: sqlite3.Connection, table: str) -> int | None:
    rows = _rows(db, f"SELECT COUNT(*) AS n FROM {table}")
    return int(rows[0]["n"]) if rows else None


def context(db: sqlite3.Connection, *, max_chars: int = 6000) -> str:
    """Bloc « qui nous sommes » + état réel de HORIZON (borné, sans secret)."""
    lines: list[str] = [
        "=== HORIZON CENTRAL AI — QUI NOUS SOMMES (à connaître par cœur) ===",
        ACK,
        "",
        "Les 8 espaces d'HORIZON :",
        *ESPACES,
    ]

    systems = _rows(
        db,
        "SELECT id,name,kind,status FROM orchestrators WHERE status<>'disabled' ORDER BY name LIMIT 20",
    )
    if systems:
        lines += ["", "Systèmes d'orchestration enregistrés (tu ne les remplaces pas, tu peux leur déléguer) :"]
        for system in systems:
            lines.append(f"- {system['name']} (id: {system['id']}, type: {system.get('kind') or '?'})")
            agents = _rows(
                db,
                "SELECT name,role FROM agents WHERE orchestrator_id=? ORDER BY role DESC, name LIMIT 12",
                (system["id"],),
            )
            if agents:
                lines.append(
                    "    agents : "
                    + " | ".join(f"{a['name']} ({a.get('role') or '?'})" for a in agents)
                )

    skills = _rows(db, "SELECT category, COUNT(*) AS n FROM skills GROUP BY category ORDER BY n DESC LIMIT 20")
    if skills:
        lines += ["", "Compétences (skills) par catégorie :"]
        lines.append("  " + " · ".join(f"{s.get('category') or 'divers'} ({s['n']})" for s in skills))

    families = _rows(db, "SELECT family, COUNT(*) AS n FROM tools GROUP BY family ORDER BY family LIMIT 20")
    if families:
        lines += ["", "Mains (outils) par famille :"]
        lines.append("  " + " · ".join(f"{f.get('family') or '?'} ({f['n']})" for f in families))

    connectors = _rows(
        db,
        "SELECT name,category,method,status FROM integrations WHERE archived=0 ORDER BY name LIMIT 25",
    )
    if connectors:
        lines += ["", "Connecteurs / intégrations enregistrés :"]
        for item in connectors:
            lines.append(
                f"- {item.get('name')} [{item.get('category') or '?'} / {item.get('method') or '?'}] — {item.get('status') or '?'}"
            )

    counts = {
        table: _count(db, table)
        for table in ("projects", "missions", "documents", "orchestrators", "agents", "tools", "skills", "mcp_servers")
    }
    lines += [
        "",
        "État actuel (compteurs réels) : "
        + ", ".join(f"{k}={v}" for k, v in counts.items() if v is not None),
        "",
        "Règles : ne prétends jamais avoir exécuté une action ; n'invente aucune donnée ; "
        "si une information manque, dis-le simplement.",
    ]

    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[:max_chars] + "\n…(tronqué)"
