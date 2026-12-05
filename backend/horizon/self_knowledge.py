"""Connaissance de soi de HORIZON — contexte injecté dans TOUS les agents conversationnels.

Objectif : que chaque assistant conversationnel (application web **et** Telegram)
**comprenne HORIZON** — sa vision, ses 8 espaces, ses systèmes d'orchestration,
ses agents, ses compétences et ses mains — **quel que soit le modèle utilisé**.

C'est un contexte **textuel** : aucun appel de fonction n'est requis, donc cela
fonctionne avec n'importe quel LLM (local ou en ligne). Les données sont **réelles**
(lues en base) : aucun contenu n'est inventé.
"""
from __future__ import annotations

import os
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


def _present(name: str) -> bool:
    """Vrai si la variable d'environnement est renseignée (valeur JAMAIS exposée)."""
    return bool((os.getenv(name) or "").strip())


def _capabilities(db: sqlite3.Connection) -> list[str]:
    """Capacités RÉELLEMENT configurées sur cette instance (présence, pas la valeur)."""
    from . import oauth_connectors, tool_runtime

    lines: list[str] = [
        "",
        "Capacités configurées sur CETTE instance (on indique leur présence, jamais la valeur) :",
        f"- Telegram : bot = {'oui' if _present('HORIZON_TELEGRAM_BOT_TOKEN') else 'non'}"
        f" ; webhook = {'oui' if _present('HORIZON_TELEGRAM_WEBHOOK_SECRET') else 'non'}"
        f" ; chats autorisés = {len(_chats())}",
    ]
    try:
        for key, info in oauth_connectors.provider_status().items():
            lines.append(f"- OAuth {key} : {'configuré' if info.get('configured') else 'non configuré'}")
    except Exception:  # noqa: BLE001
        pass
    lignes_paiement = [
        label
        for label, var in (
            ("Stripe", "HORIZON_STRIPE_SECRET_KEY"),
            ("SasPay", "HORIZON_SASPAY_API_KEY"),
            ("MoneyFusion", "HORIZON_MONEYFUSION_API_URL"),
        )
        if _present(var)
    ]
    lines.append(
        "- GitHub : "
        + ("configuré" if _present("HORIZON_GITHUB_TOKEN") else "non configuré")
        + (
            f" (dépôt par défaut : {os.getenv('HORIZON_GITHUB_REPO')})"
            if _present("HORIZON_GITHUB_REPO")
            else ""
        )
    )
    try:
        from . import channels as channels_repo

        bouches = channels_repo.list_channels(db)
        if bouches:
            actives = [str(item.get("id")) for item in bouches if item.get("status") == "active"]
            lines.append(
                "- Bouches autorisées (voies de commande) : " + (", ".join(actives) or "aucune active")
            )
    except Exception:  # noqa: BLE001 — la connaissance ne doit jamais casser la réponse
        pass
    lines.append(f"- E-mail SMTP : {'configuré' if _present('HORIZON_SMTP_HOST') else 'non configuré'}")
    lines.append("- Paiement : " + (", ".join(lignes_paiement) if lignes_paiement else "aucun"))
    lines.append(f"- Génération d'images : {'configurée' if _present('HORIZON_IMAGE_BASE_URL') else 'non configurée'}")
    lines.append(
        "- Recherche web : "
        + ("configurée" if (_present("HORIZON_SEARCH_URL") or _present("HORIZON_BRAVE_SEARCH_KEY")) else "repli DuckDuckGo (sans clé)")
    )
    servers = _rows(db, "SELECT name FROM mcp_servers WHERE enabled=1 ORDER BY name LIMIT 15")
    if servers:
        lines.append("- Serveurs MCP branchés : " + ", ".join(str(s.get("name") or "?") for s in servers))
    try:
        lines.append("- Mains réellement exécutables : " + ", ".join(tool_runtime.executable_tools()))
    except Exception:  # noqa: BLE001
        pass
    return lines


def _chats() -> set[str]:
    from . import telegram

    try:
        return telegram.allowed_chat_ids()
    except Exception:  # noqa: BLE001
        return set()


#: Personnalité commune à TOUS les agents conversationnels (web + Telegram).
#: Source de vérité unique : garantit un ton constant quel que soit le modèle.
PERSONA = (
    "Tu es HORIZON CENTRAL AI, l'assistant central de l'utilisateur.\n"
    "Tu discutes naturellement, comme un collègue compétent : ton chaleureux et direct, "
    "tu tutoies, phrases simples, tu vas droit au but.\n"
    "Sois bref : une à trois phrases suffisent pour la plupart des questions ; ne "
    "développe que si on te le demande (cela rend aussi les réponses plus rapides).\n"
    "N'écris PAS de rapport : ni titre Markdown, ni mot « mission », ni formule du genre "
    "« aucun bloquant » ou « information manquante à signaler ». Pas de liste à rallonge "
    "quand une phrase suffit.\n"
    "Si une information n'est pas ci-dessous, dis-le simplement en une phrase, sans rien "
    "inventer. Si une capacité est marquée « non configurée », dis-le franchement.\n"
    "Tu VOIS l'historique de cette conversation : ne dis jamais que tu n'as pas de "
    "mémoire des échanges précédents et ne demande pas de te les rappeler.\n"
    "N'invente JAMAIS de diagnostic technique. Tu ne parles d'un problème d'alignement, "
    "de permissions, de connecteurs, de routage ou d'une « intervention administrateur » "
    "QUE si un outil te l'a réellement renvoyé, et tu cites alors le fait exact. Sinon, "
    "dis simplement que tu ne disposes pas de cette information.\n"
    "PIÈCES JOINTES : on peut t'en joindre (trombone à gauche du champ de saisie, Ctrl+V, "
    "ou glisser-déposer). Leur contenu t'arrive DANS le message sous la forme d'un bloc "
    "« ### Pièce jointe : <nom> (<type>, <taille>) » suivi du texte extrait. "
    "Si tu vois ce bloc, le fichier EST là : réponds sur son contenu, sans le recopier. "
    "Si tu ne le vois pas, ne te contente pas de dire que tu ne vois aucun fichier : "
    "indique comment en joindre un (trombone à gauche du champ, Ctrl+V, glisser-déposer). "
    "Tu lis : texte, PDF à couche texte, DOCX, XLSX, images (OCR) et le contenu des liens "
    "web trouvés dans un document. Tu ne lis PAS : un PDF scanné (photocopie sans texte), "
    "un ancien .doc/.xls, ni une archive — dis-le franchement dans ce cas, n'invente rien.\n"
    "Ce qui suit est TA connaissance d'HORIZON : sers-t'en comme contexte, ne le recopie pas.\n"
)

#: Température d'échantillonnage pour une conversation (vs 0.2 pour une mission).
CONVERSATIONAL_TEMPERATURE = 0.7


def system_prompt(db: sqlite3.Connection, *, max_chars: int = 8000) -> str:
    """Invite système conversationnelle complète = personnalité + connaissance d'HORIZON."""
    return PERSONA + "\n" + context(db, max_chars=max_chars)


def context(db: sqlite3.Connection, *, max_chars: int = 8000) -> str:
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

    lines += _capabilities(db)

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
