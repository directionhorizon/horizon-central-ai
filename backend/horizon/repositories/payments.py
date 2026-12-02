"""Dépôt des paiements (PaymentIntents Stripe)."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..db import now

FIELDS = (
    "id,provider,amount,currency,status,detail,mode,checkout_url,"
    "idempotency_key,created_at"
)


def list_payments(
    db: sqlite3.Connection,
    limit: int = 100,
    *,
    provider: str | None = None,
    mode: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Liste les paiements, avec filtres facultatifs (fournisseur, mode, statut).

    Permet de suivre les transactions **par fournisseur** sans exposer de secret.
    """
    query = f"SELECT {FIELDS} FROM payments"
    clauses: list[str] = []
    params: list[Any] = []
    if provider:
        clauses.append("provider=?")
        params.append(provider)
    if mode:
        clauses.append("mode=?")
        params.append(mode)
    if status:
        clauses.append("status=?")
        params.append(status)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    rows = db.execute(query, tuple(params)).fetchall()
    return [dict(row) for row in rows]


def stats(db: sqlite3.Connection) -> dict[str, Any]:
    """Synthèse par fournisseur : nombre, modes, statuts et montants par devise.

    Les montants de devises différentes ne sont **jamais** additionnés : chaque
    fournisseur expose un total par devise. Aucune donnée sensible n'est incluse.
    """
    rows = db.execute(
        "SELECT provider, currency, status, mode, COUNT(*) AS n, "
        "COALESCE(SUM(amount), 0) AS total FROM payments "
        "GROUP BY provider, currency, status, mode"
    ).fetchall()
    providers: dict[str, dict[str, Any]] = {}
    total = 0
    for row in rows:
        name = str(row["provider"] or "inconnu")
        entry = providers.setdefault(
            name,
            {"provider": name, "count": 0, "by_status": {}, "by_mode": {}, "amounts": {}},
        )
        count = int(row["n"])
        entry["count"] += count
        total += count
        state = str(row["status"] or "")
        entry["by_status"][state] = entry["by_status"].get(state, 0) + count
        kind = str(row["mode"] or "")
        entry["by_mode"][kind] = entry["by_mode"].get(kind, 0) + count
        currency = str(row["currency"] or "")
        entry["amounts"][currency] = entry["amounts"].get(currency, 0) + int(row["total"])
    return {
        "providers": sorted(providers.values(), key=lambda item: item["provider"]),
        "total": total,
    }


def get_payment(db: sqlite3.Connection, payment_id: str) -> dict[str, Any] | None:
    row = db.execute(f"SELECT {FIELDS} FROM payments WHERE id=?", (payment_id,)).fetchone()
    return dict(row) if row else None


def record_payment(
    db: sqlite3.Connection,
    payment_id: str,
    amount: int,
    currency: str,
    status: str,
    detail: str = "",
    provider: str = "stripe",
    mode: str = "intent",
    checkout_url: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Enregistre ou met à jour un paiement déjà créé. Idempotent sur l'identifiant.

    La première écriture peut venir du moteur (sans référence) ; la mise à jour
    ultérieure complète les champs vides sans jamais écraser une valeur existante.
    """
    stamp = now()
    db.execute(
        "INSERT INTO payments(id,provider,amount,currency,status,detail,mode,"
        "checkout_url,idempotency_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "status=excluded.status, "
        "detail=CASE WHEN excluded.detail<>'' THEN excluded.detail ELSE payments.detail END, "
        "provider=CASE WHEN excluded.provider<>'' THEN excluded.provider ELSE payments.provider END, "
        "mode=CASE WHEN excluded.mode<>'' THEN excluded.mode ELSE payments.mode END, "
        "checkout_url=CASE WHEN excluded.checkout_url<>'' THEN excluded.checkout_url "
        "ELSE payments.checkout_url END, "
        "idempotency_key=CASE WHEN excluded.idempotency_key<>'' "
        "THEN excluded.idempotency_key ELSE payments.idempotency_key END",
        (
            payment_id,
            str(provider or "stripe"),
            int(amount),
            str(currency or "eur").lower(),
            str(status or "created"),
            str(detail or ""),
            str(mode or "intent"),
            str(checkout_url or ""),
            str(idempotency_key or ""),
            stamp,
        ),
    )
    db.commit()
    return get_payment(db, payment_id) or {
        "id": payment_id,
        "provider": provider,
        "amount": int(amount),
        "currency": str(currency or "eur").lower(),
        "status": status,
        "detail": detail,
        "mode": mode,
        "checkout_url": checkout_url,
        "idempotency_key": idempotency_key,
        "created_at": stamp,
    }


def get_by_idempotency_key(
    db: sqlite3.Connection, idempotency_key: str
) -> dict[str, Any] | None:
    """Retrouve un paiement déjà créé avec la même clé d'idempotence."""
    key = str(idempotency_key or "").strip()
    if not key:
        return None
    row = db.execute(
        f"SELECT {FIELDS} FROM payments WHERE idempotency_key=?", (key,)
    ).fetchone()
    return dict(row) if row else None


#: Statuts terminaux : un paiement qui y est arrivé ne « régresse » plus.
TERMINAL_STATUSES = frozenset(
    {"succeeded", "failed", "canceled", "refunded", "partially_refunded"}
)

#: Sorties autorisées depuis un statut terminal (ex. un succès peut être remboursé).
_TERMINAL_EXITS: dict[str, set[str]] = {
    "succeeded": {"refunded", "partially_refunded"},
}


def is_transition_allowed(current: str, new: str) -> bool:
    """Vrai si le passage de `current` à `new` ne constitue pas une régression.

    - identique → vrai (idempotent) ;
    - depuis un statut non terminal → tout est permis ;
    - depuis un statut terminal → seulement une sortie contrôlée (remboursement).

    Empêche qu'un webhook rejoué ou hors ordre ne fasse régresser un paiement abouti.
    """
    current = str(current or "").strip().lower()
    new = str(new or "").strip().lower()
    if not new or current == new:
        return True
    if current in TERMINAL_STATUSES:
        return new in _TERMINAL_EXITS.get(current, set())
    return True


def update_status(
    db: sqlite3.Connection, payment_id: str, status: str, *, enforce: bool = True
) -> dict[str, Any] | None:
    """Met à jour le statut local d'un paiement, en respectant la machine à états.

    Rend la fiche à jour. Si la transition est refusée (départ d'un statut
    terminal), la fiche est rendue **inchangée** : on ne fait jamais régresser un
    paiement abouti. `enforce=False` force l'écriture (usage interne contrôlé).
    """
    current = get_payment(db, payment_id)
    if current is None:
        return None
    new_status = str(status or "")
    if enforce and not is_transition_allowed(str(current.get("status") or ""), new_status):
        return current
    db.execute("UPDATE payments SET status=? WHERE id=?", (new_status, payment_id))
    db.commit()
    return get_payment(db, payment_id)


def list_pending(db: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    """Paiements à réconcilier : tout statut **non terminal**, du plus ancien au plus récent."""
    terminal = ", ".join(f"'{state}'" for state in sorted(TERMINAL_STATUSES))
    rows = db.execute(
        f"SELECT {FIELDS} FROM payments WHERE status NOT IN ({terminal}) "
        "ORDER BY created_at ASC LIMIT ?",
        (max(1, min(int(limit), 500)),),
    ).fetchall()
    return [dict(row) for row in rows]


def record_event(
    db: sqlite3.Connection,
    event_id: str,
    provider: str,
    event_type: str,
    payment_id: str = "",
    payload: str = "",
) -> bool:
    """Enregistre un événement fournisseur. Rend False s'il était déjà connu."""
    identifier = str(event_id or "").strip()
    if not identifier:
        return False
    cursor = db.execute(
        "INSERT OR IGNORE INTO payment_events"
        "(id,provider,event_type,payment_id,payload,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (
            identifier,
            str(provider or ""),
            str(event_type or ""),
            str(payment_id or ""),
            str(payload or "")[:20000],
            now(),
        ),
    )
    db.commit()
    return cursor.rowcount > 0


def list_events(
    db: sqlite3.Connection, payment_id: str = "", limit: int = 100
) -> list[dict[str, Any]]:
    """Journal des événements reçus (le plus récent d'abord)."""
    if payment_id:
        rows = db.execute(
            "SELECT id,provider,event_type,payment_id,created_at FROM payment_events "
            "WHERE payment_id=? ORDER BY created_at DESC LIMIT ?",
            (payment_id, limit),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT id,provider,event_type,payment_id,created_at FROM payment_events "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]
