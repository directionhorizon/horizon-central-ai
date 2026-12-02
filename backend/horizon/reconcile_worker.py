"""Réconciliation automatique des paiements (filet anti-webhook perdu).

Désactivée par défaut : HORIZON reste maître du rythme. Elle s'active uniquement
si `HORIZON_RECONCILE_AUTO=1`. Chaque cycle interroge les paiements **non
terminaux** et les aligne sur l'état réel de leur fournisseur (voir `reconcile`).

Garanties : aucun faux succès (un fournisseur injoignable laisse le statut
inchangé) ; la machine à états empêche toute régression ; un échec réseau
n'arrête jamais l'application.
"""
from __future__ import annotations

import asyncio
import logging
import os

from .reconcile import reconcile_pending

logger = logging.getLogger("horizon.reconcile")
DEFAULT_INTERVAL_S = 300.0
DEFAULT_BATCH = 50


def _enabled() -> bool:
    return os.getenv("HORIZON_RECONCILE_AUTO", "").strip().lower() in {"1", "true", "yes", "on"}


def _interval() -> float:
    raw = os.getenv("HORIZON_RECONCILE_INTERVAL_S", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_INTERVAL_S
    return max(60.0, min(value, 3600.0))


def _batch() -> int:
    raw = os.getenv("HORIZON_RECONCILE_BATCH", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BATCH
    return max(1, min(value, 200))


async def run_loop() -> None:
    """Boucle de fond. Ne bloque jamais le démarrage et n'arrête jamais l'application."""
    if not _enabled():
        return
    interval = _interval()
    logger.info("réconciliation automatique active (intervalle %.0f s)", interval)
    while True:
        try:
            report = await reconcile_pending(limit=_batch(), actor="reconcile_worker")
            logger.info(
                "réconciliation automatique : %s vérifié(s), %s mis à jour",
                report.get("checked"),
                report.get("changed"),
            )
        except Exception:  # noqa: BLE001 - un échec réseau ne doit jamais arrêter l'app
            logger.exception("échec du cycle de réconciliation automatique")
        await asyncio.sleep(interval)


def status() -> dict:
    """État non sensible du worker, exposé par l'API."""
    return {
        "auto_enabled": _enabled(),
        "interval_s": _interval(),
        "batch": _batch(),
        "env_flag": "HORIZON_RECONCILE_AUTO",
    }
