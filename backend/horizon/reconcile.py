"""Réconciliation : le fournisseur est la source de vérité.

Principe (fintech) : un webhook est une notification **best-effort**, jamais une
preuve. On interroge donc l'état **réel** d'un paiement chez son fournisseur et on
aligne le statut local :

- un fournisseur injoignable ou non vérifiable laisse le statut **inchangé**
  (aucun statut inventé, aucun succès fabriqué) ;
- une régression est impossible : la machine à états du dépôt (`update_status`)
  refuse de faire reculer un paiement déjà abouti.

Aucun secret n'est lu ici en clair : les identifiants passent par le registre.
"""
from __future__ import annotations

from typing import Any

import httpx

from . import payment_providers
from .db import connect
from .repositories import operations
from .repositories import payments as payments_repo


async def sync_payment(
    db: Any, payment: dict[str, Any], *, actor: str = "reconcile"
) -> dict[str, Any]:
    """Aligne un paiement sur l'état réel de son fournisseur. Rend un compte-rendu.

    Ne lève jamais : un échec est rapporté dans le champ ``status`` du compte-rendu
    (``unsupported``, ``error``) et le statut local reste intact.
    """
    payment_id = str(payment.get("id") or "")
    provider_kind = str(payment.get("provider") or "").strip().lower()
    previous = str(payment.get("status") or "")

    def _report(state: str, current: str, detail: str, **extra: Any) -> dict[str, Any]:
        return {
            "payment_id": payment_id,
            "status": state,
            "previous": previous,
            "current": current,
            "changed": current != previous,
            "detail": detail,
            **extra,
        }

    if not provider_kind:
        return _report("skipped", previous, "Aucun fournisseur enregistré pour ce paiement.")
    try:
        provider = payment_providers.get_provider(provider_kind)
        credentials = payment_providers.resolve_credentials(provider)
    except payment_providers.ProviderError as error:
        return _report("error", previous, str(error))

    try:
        result = await provider.verify(payment, credentials)
    except (payment_providers.ProviderError, httpx.HTTPError) as error:
        # Fournisseur non vérifiable ou injoignable : on ne touche à rien.
        return _report("unsupported", previous, str(error))

    updated = payments_repo.update_status(db, payment_id, result.status)
    current = str((updated or {}).get("status") or previous)
    changed = current != previous
    operations.log(
        db,
        actor=actor,
        action="payment.reconcile",
        target_type="payment",
        target_id=payment_id,
        result="success" if changed else "unchanged",
        detail=f"{provider_kind} : {previous or '∅'} -> {current or '∅'}",
    )
    return _report("completed", current, f"État fournisseur : {result.status}.", provider=provider_kind, provider_status=result.status)


async def reconcile_pending(*, limit: int = 50, actor: str = "reconcile") -> dict[str, Any]:
    """Réconcilie par lots les paiements non terminaux (du plus ancien au plus récent)."""
    with connect() as db:
        pending = payments_repo.list_pending(db, limit=limit)
        results = [await sync_payment(db, item, actor=actor) for item in pending]
    changed = sum(1 for item in results if item.get("changed"))
    return {
        "status": "completed",
        "checked": len(results),
        "changed": changed,
        "results": results,
    }
