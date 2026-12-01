"""Politique contextuelle d'autorisation des mains — gate central d'exécution.

Ce module ne dit pas « cet outil est dangereux, donc interdit ». Il évalue le
**contexte réel de l'appel** : identité de l'appelant, autorité, attributions de
l'agent, disponibilité de la main, nature de l'action et origine de l'appel.

Règles déjà en vigueur dans HORIZON, réutilisées telles quelles :

- une main doit être **branchée** et **non désactivée** (`tools.status`) ;
- un **agent** ne peut exécuter qu'une main qui lui est **attribuée** (`agent_tools`)
  et doit être **actif** ;
- un appel **sans identité** n'est jamais autorisé (aucun contournement) ;
- la seule opération exigeant une **validation humaine explicite** est le paiement
  (décision v1.1 déjà appliquée dans le handler) : elle exige une autorité humaine,
  jamais un agent seul.

Le **niveau de risque** (`tools.risk`) est un *élément d'évaluation*, jamais une
décision automatique de refus : aucune liste noire n'est appliquée, et un
administrateur n'est jamais bloqué pour cette seule raison.

LIMITE IDENTIFIÉE, volontairement non comblée dans cet incrément : il n'existe pas
encore de mécanisme d'approbation délégable permettant à un agent d'obtenir une
décision humaine **tracée** (incrément d'approbation à venir). En attendant, une
main à risque élevé demandée par un **agent** est refusée avec un motif explicite.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from . import approvals
from .repositories import operations
from .repositories import tools as tools_repo

#: Code de risque fourni par le catalogue (élément d'évaluation).
RISK_HIGH = "high"


@dataclass(frozen=True)
class Decision:
    """Résultat d'une évaluation d'autorisation, avec son motif exploitable."""

    allowed: bool
    code: str = ""
    reason: str = ""
    basis: str = ""


def _clean(value: Any) -> str:
    return str(value or "").strip()


def authorize(
    db: sqlite3.Connection,
    tool: dict[str, Any],
    *,
    executable: bool,
    agent_id: str | None = None,
    actor: str = "",
    origin: str = "api",
    params: dict[str, Any] | None = None,
    approval_id: str | None = None,
) -> Decision:
    """Décide si une exécution est autorisée, à partir du contexte réel de l'appel."""
    tool_id = _clean(tool.get("id"))
    caller = _clean(actor)
    agent = _clean(agent_id)

    if _clean(tool.get("status")) == "disabled":
        return Decision(False, "outil_desactive", "Cette main est désactivée dans le registre.")
    if not executable:
        return Decision(
            False, "outil_non_branche", "Cette main n'est pas branchée sur une exécution réelle."
        )

    if agent:
        row = db.execute("SELECT id,status FROM agents WHERE id=?", (agent,)).fetchone()
        if row is None:
            return Decision(False, "agent_inconnu", "L'agent appelant est inconnu.")
        if _clean(row["status"]) != "active":
            return Decision(False, "agent_inactif", "L'agent appelant n'est pas actif.")
        granted = {item["id"] for item in tools_repo.list_for_agent(db, agent)}
        if tool_id not in granted:
            return Decision(
                False, "main_non_attribuee", "Cette main n'est pas attribuée à cet agent."
            )
        if _clean(tool.get("risk")).lower() == RISK_HIGH:
            if not _clean(approval_id):
                return Decision(
                    False,
                    "autorite_requise",
                    "Main à risque élevé : une autorité humaine est requise (approbation "
                    "délégable non fournie).",
                )
            verdict, reason, _state = approvals.inspect(
                db, approval_id, tool_id=tool_id, params=params or {}, agent_id=agent
            )
            if verdict == "ok":
                return Decision(True, basis=f"approbation:{_clean(approval_id)}")
            return Decision(False, verdict, reason or "Approbation non valable pour cette action.")
        return Decision(True, basis=f"agent_attribue:{agent}")

    if not caller:
        return Decision(
            False, "identite_absente", "Aucune identité d'appelant : exécution refusée."
        )
    return Decision(True, basis=f"autorite:{caller}")


def log_denial(
    db: sqlite3.Connection,
    tool: dict[str, Any],
    decision: Decision,
    *,
    agent_id: str | None = None,
    actor: str = "",
    origin: str = "api",
) -> None:
    """Journalise un refus dans `operation_log` : motif exploitable, aucun secret.

    La journalisation est faite ici (et non dans les routers HTTP) pour que les
    appels internes soient tracés de la même façon. Elle ne remonte jamais d'erreur :
    un refus doit rester un refus même si le journal est indisponible.
    """
    tool_id = _clean(tool.get("id"))
    appelant = _clean(agent_id) or _clean(actor) or "inconnu"
    detail = (
        f"Refus d'exécution de {tool_id or 'main inconnue'} : {decision.code} — "
        f"{decision.reason} | appelant={appelant} | origine={origin}"
    )
    try:
        operations.log(
            db,
            actor=_clean(actor) or appelant,
            action="tool.denied",
            target_type="tool",
            target_id=tool_id or None,
            result="denied",
            detail=detail,
        )
    except Exception:  # pragma: no cover - le refus prime sur la journalisation
        pass
