"""Adaptateur SasPay — la **voie Mobile Money** de HORIZON (Afrique centrale).

SasPay expose une API REST unique : HORIZON crée une **session de checkout
hébergée**, renvoie l'URL au client, et SasPay notifie les changements de statut
par **webhook signé** (HMAC-SHA256 sur « horodatage.corps brut »).

Pourquoi cet adaptateur : au Congo-Brazzaville, Stripe, PayPal et les grands PSP
ne couvrent pas le pays. La réalité locale, c'est le **Mobile Money** — MTN MoMo
et Airtel Money (et la carte pour le reste). SasPay est une couche d'intégration
technique posée sur des PSP agréés, qui donne accès à ces réseaux avec une seule
API. HORIZON reste le décideur : aucun fournisseur n'est codé en dur.

Ce qui est implémenté ici :
- l'**encaissement** par page de paiement hébergée (`POST /checkout-sessions/`) ;
- le **décaissement** vers un bénéficiaire Mobile Money
  (`POST /payouts/initialize/`) — scope `PAYOUT`/`BOTH` et **IP serveur
  whitelistée** côté SasPay ;
- la **vérification du webhook** (signature + horodatage) et la traduction des
  événements en statuts locaux.

Ce qui n'est PAS implémenté (l'API amont le permet, HORIZON ne l'expose pas
encore) :
- les **remboursements** : SasPay n'expose pas d'endpoint dédié dans sa
  documentation publique, donc l'adaptateur refuse honnêtement au lieu de
  prétendre.

Sécurité :
- la clé secrète (`sk_live_` / `sk_test_`) vit uniquement dans l'environnement ;
- le webhook est signé : la signature **et** l'horodatage sont vérifiés
  (tolérance 5 minutes), sinon un événement intercepté resterait rejouable ;
- aucune donnée bancaire ne transite par HORIZON : le client paie chez SasPay.

Point à confirmer par un test réel en sandbox : le rapprochement entre un
événement webhook et le paiement local. SasPay transmet l'identifiant de la
**transaction**, alors que HORIZON mémorise celui de la **session** de checkout.
Tant que ce point n'est pas vérifié sur un vrai événement, le statut peut être
réconcilié à la demande avec `GET /checkout-sessions/{id}/status/`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any, Mapping

import httpx

from .base import (
    MODE_CHECKOUT,
    MODE_INTENT,
    MODE_PAYOUT,
    ZERO_DECIMAL,
    PaymentProvider,
    PaymentRequest,
    PaymentResult,
    PayoutRequest,
    ProviderError,
    fallback_detail,
)

#: API en production et en bac à sable (mêmes routes, données distinctes).
LIVE_BASE = "https://api.saspay.me/api/v1"
SANDBOX_BASE = "https://sandbox-api.saspay.me/api/v1"

BASE_ENV = "HORIZON_SASPAY_BASE_URL"
KEY_ENV = "HORIZON_SASPAY_API_KEY"
SECRET_ENV = "HORIZON_SASPAY_WEBHOOK_SECRET"

#: Tolérance d'horodatage du webhook, en secondes (documentation SasPay).
TOLERANCE_S = 300

#: Événements SasPay -> statuts locaux HORIZON.
#: Catalogue COMPLET des événements auxquels HORIZON s'abonne (panel SasPay).
#: Un événement non listé reste **journalisé** (idempotent) mais ne modifie aucun
#: statut : on n'invente jamais une transition.
EVENT_STATUS = {
    # Paiements (payin) et décaissements (payout) — transaction.*
    "transaction.created": "processing",
    "transaction.success": "succeeded",
    "transaction.failed": "failed",
    "transaction.cancelled": "canceled",
    # Retraits du solde marchand — settlement.*
    "settlement.requested": "processing",
    "settlement.approved": "processing",
    "settlement.success": "succeeded",
    "settlement.failed": "failed",
    "settlement.cancelled": "canceled",
    # Transferts inter-wallet — wallet_transfer.*
    "wallet_transfer.requested": "processing",
    "wallet_transfer.completed": "succeeded",
    "wallet_transfer.rejected": "failed",
}

#: Champs où SasPay peut placer l'identifiant de l'objet de l'événement, du plus
#: précis au plus générique (transaction, payout, retrait, transfert…).
IDENTIFIER_FIELDS = (
    "transaction_id", "payout_id", "settlement_id", "transfer_id",
    "wallet_transfer_id", "id", "reference",
)


def _identifiant(data: Mapping[str, Any]) -> str:
    """Identifiant stable de l'objet de l'événement, sans jamais de secret.

    Cherche d'abord la clé d'idempotence HORIZON (``metadata``), puis les
    identifiants natifs du fournisseur, du plus précis au plus générique.
    """
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    key = str(metadata.get("horizon_idempotency_key") or "").strip()
    if key:
        return key
    for name in IDENTIFIER_FIELDS:
        value = str(data.get(name) or "").strip()
        if value:
            return value
    return ""

#: Statuts de session renvoyés par l'API -> statuts locaux.
SESSION_STATUS = {
    "paid": "succeeded",
    "success": "succeeded",
    "pending": "pending",
    "processing": "processing",
    "expired": "canceled",
    "cancelled": "canceled",
    "canceled": "canceled",
    "failed": "failed",
}

#: Statuts de décaissement renvoyés par l'API -> statuts locaux.
#: Un payout démarre « processing » (en cours) et se résout par succès ou échec.
PAYOUT_STATUS = {
    "created": "processing",
    "queued": "processing",
    "pending": "pending",
    "processing": "processing",
    "success": "succeeded",
    "succeeded": "succeeded",
    "paid": "succeeded",
    "completed": "succeeded",
    "failed": "failed",
    "rejected": "failed",
    "cancelled": "canceled",
    "canceled": "canceled",
    "expired": "canceled",
}

#: Indicatifs téléphoniques des pays couverts (Afrique de l'Ouest et du Centre).
#: Sert uniquement à déduire le numéro local (MSISDN) du numéro international.
COUNTRY_DIAL = {
    "BJ": "229", "BF": "226", "CM": "237", "CF": "236", "CG": "242", "CI": "225",
    "GA": "241", "GN": "224", "ML": "223", "NE": "227", "SN": "221", "TG": "228",
    "CD": "243", "TD": "235", "GW": "245", "MR": "222", "GQ": "240", "LR": "231",
    "SL": "232", "GH": "233", "NG": "234",
}


def _msisdn(phone: str, country: str) -> str:
    """Numéro local (MSISDN) déduit du numéro international et du pays.

    Exemple : (« +237677889900 », « CM ») -> « 677889900 ». Si l'indicatif n'est
    pas reconnu, on renvoie les chiffres tels quels : SasPay signalera un format
    invalide plutôt que HORIZON n'invente une découpe.
    """
    digits = "".join(ch for ch in phone if ch.isdigit())
    dial = COUNTRY_DIAL.get(str(country or "").upper(), "")
    if dial and digits.startswith(dial):
        digits = digits[len(dial):]
    return digits


def _base() -> str:
    """Base d'API : production par défaut, sandbox si configurée."""
    return (os.getenv(BASE_ENV) or LIVE_BASE).strip().rstrip("/")


def _amount(amount: int, currency: str) -> str:
    """Montant au format attendu par SasPay : chaîne décimale.

    Les devises sans décimale (XAF, XOF…) sont déjà exprimées en unité entière
    dans HORIZON ; les autres sont converties depuis la plus petite unité.
    """
    code = str(currency or "").strip().lower()
    if code in ZERO_DECIMAL:
        return f"{int(amount)}.00"
    return f"{int(amount) / 100:.2f}"


class SasPayProvider(PaymentProvider):
    kind = "saspay"
    label = "SasPay (Mobile Money / carte)"
    capabilities = (MODE_CHECKOUT, MODE_PAYOUT)
    env_vars = (KEY_ENV,)
    docs_url = "https://docs.saspay.me/"

    async def create(
        self,
        request: PaymentRequest,
        credentials: Mapping[str, str],
        mode: str = MODE_INTENT,
    ) -> PaymentResult:
        key = str(credentials.get(KEY_ENV) or os.getenv(KEY_ENV) or "").strip()
        if not key:
            raise ProviderError(
                f"SasPay n'est pas configuré : clé absente ({KEY_ENV})."
            )
        if mode != MODE_CHECKOUT:
            raise ProviderError(
                f"SasPay ne gère pas le mode « {mode} » : seule la page de "
                "paiement hébergée est prise en charge."
            )
        body: dict[str, Any] = {
            "amount": _amount(int(request.amount), request.currency),
            "currency": str(request.currency or "xaf").upper(),
            "description": request.detail
            or fallback_detail(self.label, int(request.amount), request.currency),
            "customer_email": request.customer_email or "client@horizon.local",
            "customer_name": request.customer_name or request.customer or "Client",
        }
        if request.success_url:
            body["return_url"] = request.success_url
        # Permet, si SasPay le renvoie dans l'événement, de retrouver le
        # paiement local sans dépendre de l'identifiant de transaction.
        if request.idempotency_key:
            body["metadata"] = {"horizon_idempotency_key": request.idempotency_key}

        async with httpx.AsyncClient(timeout=25.0) as client:
            response = await client.post(
                f"{_base()}/checkout-sessions/",
                json=body,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
            )
        payload = self._read(response)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        session_id = str(data.get("id") or "").strip()
        checkout_url = str(data.get("checkout_url") or data.get("url") or "").strip()
        if not session_id or not checkout_url:
            raise ProviderError(
                "SasPay n'a pas renvoyé d'identifiant de session ou d'URL de paiement."
            )
        return PaymentResult(
            provider=self.kind,
            id=session_id,
            status=SESSION_STATUS.get(
                str(data.get("status") or "").strip().lower(), "pending"
            ),
            amount=int(request.amount),
            currency=str(request.currency or "xaf").lower(),
            mode=MODE_CHECKOUT,
            detail=request.detail
            or fallback_detail(
                self.label, int(request.amount), request.currency, session_id
            ),
            checkout_url=checkout_url,
            raw=data,
        )

    async def payout(
        self,
        request: PayoutRequest,
        credentials: Mapping[str, str],
    ) -> PaymentResult:
        """Décaissement : envoie des fonds vers un numéro Mobile Money.

        Voie Mobile Money de HORIZON (Afrique centrale). Contraintes réelles de
        SasPay, renvoyées telles quelles si elles ne sont pas respectées :

        - la clé API doit être scopée ``PAYOUT`` ou ``BOTH`` ;
        - l'``IP`` du serveur doit être **whitelistée** (sinon ``403 ip_not_whitelisted``) ;
        - la devise doit correspondre au pays (sinon ``currency_country_mismatch``).

        Aucune donnée bancaire ne transite : HORIZON envoie au fournisseur un
        montant, un pays et un numéro de bénéficiaire.
        """
        key = str(credentials.get(KEY_ENV) or os.getenv(KEY_ENV) or "").strip()
        if not key:
            raise ProviderError(
                f"SasPay n'est pas configuré : clé absente ({KEY_ENV})."
            )
        phone = str(request.phone or "").strip()
        if not phone:
            raise ProviderError("Numéro du bénéficiaire requis (phone).")
        country = str(request.country or "").strip().upper()
        if not country:
            raise ProviderError("Pays du bénéficiaire requis (country, code ISO2).")
        network = str(request.network or "").strip()
        if not network:
            raise ProviderError(
                "Réseau Mobile Money requis (network, ex. « mtn_cm », « airtel_cm »)."
            )
        msisdn = str(request.msisdn or "").strip() or _msisdn(phone, country)

        body: dict[str, Any] = {
            "amount": _amount(int(request.amount), request.currency),
            "currency": str(request.currency or "xaf").upper(),
            "country": country,
            "method": network,
            "customer": {"phone": phone},
            "recipient": {"msisdn": msisdn},
            "description": request.detail
            or fallback_detail(self.label, int(request.amount), request.currency),
        }
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        # Idempotence : un retry réseau ne doit jamais créer un second décaissement.
        if request.idempotency_key:
            headers["Idempotency-Key"] = request.idempotency_key[:255]

        async with httpx.AsyncClient(timeout=25.0) as client:
            response = await client.post(
                f"{_base()}/payouts/initialize/", json=body, headers=headers
            )
        payload = self._read(response)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        payout_id = str(data.get("id") or "").strip()
        if not payout_id:
            raise ProviderError(
                "SasPay n'a pas renvoyé d'identifiant de décaissement."
            )
        return PaymentResult(
            provider=self.kind,
            id=payout_id,
            status=PAYOUT_STATUS.get(
                str(data.get("status") or "").strip().lower(), "processing"
            ),
            amount=int(request.amount),
            currency=str(request.currency or "xaf").lower(),
            mode=MODE_PAYOUT,
            detail=request.detail
            or fallback_detail(
                self.label, int(request.amount), request.currency, payout_id
            ),
            raw=data,
        )

    async def verify(
        self,
        payment: Mapping[str, Any],
        credentials: Mapping[str, str],
    ) -> PaymentResult:
        """État réel du paiement chez SasPay (source de vérité).

        - décaissement : `GET /payouts/{id}/verify/` ;
        - encaissement (checkout) : `GET /checkout-sessions/{id}/status/`.

        Aucun secret n'est renvoyé ; seul le statut l'est. Un refus du fournisseur
        remonte tel quel — jamais de statut inventé.
        """
        key = str(credentials.get(KEY_ENV) or os.getenv(KEY_ENV) or "").strip()
        if not key:
            raise ProviderError(
                f"SasPay n'est pas configuré : clé absente ({KEY_ENV})."
            )
        identifier = str(payment.get("id") or "").strip()
        if not identifier:
            raise ProviderError("Identifiant de paiement requis pour vérifier l'état.")
        mode = str(payment.get("mode") or "").strip().lower()
        if mode == MODE_PAYOUT:
            path = f"payouts/{identifier}/verify/"
            status_map = PAYOUT_STATUS
        else:
            path = f"checkout-sessions/{identifier}/status/"
            status_map = SESSION_STATUS
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                f"{_base()}/{path}",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            )
        payload = self._read(response)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        raw_status = str(data.get("status") or "").strip().lower()
        return PaymentResult(
            provider=self.kind,
            id=identifier,
            status=status_map.get(raw_status, raw_status or "pending"),
            amount=int(payment.get("amount") or 0),
            currency=str(payment.get("currency") or "xaf").lower(),
            mode=mode,
            detail=f"Vérification SasPay : {raw_status or 'inconnu'}.",
            raw=data,
        )

    def verify_webhook(
        self, payload: bytes, headers: Mapping[str, str]
    ) -> dict[str, Any]:
        """Vérifie l'horodatage **et** la signature HMAC du corps brut.

        La signature porte sur `horodatage.corps` : un attaquant ne peut donc pas
        rajeunir l'horodatage sans invalider la signature.
        """
        secret = (os.getenv(SECRET_ENV) or "").strip()
        if not secret:
            raise ProviderError(f"Webhook SasPay non configuré ({SECRET_ENV}).")
        lowered = {str(name).lower(): str(value) for name, value in headers.items()}
        signature = lowered.get("x-webhook-signature", "").strip()
        timestamp = lowered.get("x-webhook-timestamp", "").strip()
        if not signature or not timestamp:
            raise ProviderError(
                "En-têtes de signature SasPay absents (X-Webhook-Signature, "
                "X-Webhook-Timestamp)."
            )
        try:
            age = abs(time.time() - int(timestamp))
        except ValueError as error:
            raise ProviderError("Horodatage de webhook SasPay invalide.") from error
        if age > TOLERANCE_S:
            raise ProviderError("Webhook SasPay expiré (horodatage trop ancien).")
        # Signature calculée sur le corps BRUT reçu, jamais sur une re-sérialisation.
        signed = f"{timestamp}.".encode("utf-8") + payload
        computed = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed, signature):
            raise ProviderError("Signature de webhook SasPay invalide.")
        try:
            event = json.loads(payload.decode("utf-8"))
        except Exception as error:
            raise ProviderError("Charge utile SasPay illisible.") from error
        if not isinstance(event, dict):
            raise ProviderError("Charge utile SasPay inattendue.")
        event_type = str(event.get("event") or lowered.get("x-webhook-event") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        identifier = _identifiant(data)
        return {
            # Identifiant stable d'événement : garantit l'idempotence des rejeux.
            "id": f"{event_type}:{identifier}" if identifier else event_type,
            "type": event_type,
            "data": data,
        }

    def webhook_event(self, event: Mapping[str, Any]) -> tuple[str, str] | None:
        status = EVENT_STATUS.get(str(event.get("type") or ""))
        if not status:
            return None
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        identifier = _identifiant(data)
        if not identifier:
            return None
        return identifier, status

    def _read(self, response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except Exception as error:
            raise ProviderError(
                f"Réponse SasPay illisible (HTTP {response.status_code})."
            ) from error
        if not isinstance(payload, dict):
            raise ProviderError("Réponse SasPay inattendue.")
        if response.status_code >= 400 or payload.get("success") is False:
            error = payload.get("error")
            message = ""
            if isinstance(error, dict):
                message = str(error.get("code") or error.get("message") or "")
            elif isinstance(error, str):
                message = error
            raise ProviderError(
                f"SasPay a refusé la création : {message or 'refusé'} "
                f"(HTTP {response.status_code})."
            )
        return payload


