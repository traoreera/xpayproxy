"""
xpayproxy — StripeWebhookMiddleware

Vérifie la signature Stripe-Signature (HMAC-SHA256 + timestamp) sur
POST /xpay/billing/webhook avant de laisser passer la requête.

Toutes les autres routes passent sans modification.

La vérification suit l'algorithme officiel Stripe :
    https://stripe.com/docs/webhooks/signatures
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

logger = logging.getLogger("xpayproxy.middleware.stripe_webhook")

_WEBHOOK_PATH = "/app/xpay/billing/webhook"
_TOLERANCE_SECONDS = 300  # 5 min — fenêtre anti-replay Stripe standard


class StripeWebhookMiddleware(BaseHTTPMiddleware):
    """
    Middleware ASGI de vérification de signature Stripe.

    Args:
        app:            ASGI app
        webhook_secret: secret Stripe (whsec_xxx), injecté via integration.yaml
        tolerance:      fenêtre anti-replay en secondes (défaut 300)
    """

    def __init__(
        self,
        app: Any,
        webhook_secret: str | None = None,
        tolerance: int = _TOLERANCE_SECONDS,
    ) -> None:
        super().__init__(app)
        self._secret = (webhook_secret or "").strip()
        self._tolerance = tolerance

        if not self._secret:
            logger.warning(
                "StripeWebhookMiddleware: webhook_secret non configuré — "
                "vérification désactivée (toutes les requêtes webhook seront acceptées)."
            )

    # ── dispatch ─────────────────────────────────────────────────────────────

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method != "POST" or not request.url.path.startswith(_WEBHOOK_PATH):
            return await call_next(request)

        if not self._secret:
            return await call_next(request)

        # Starlette lit le body en stream — on le met en cache pour que la
        # route downstream puisse aussi appeler request.body().
        body = await request.body()
        sig_header = request.headers.get("stripe-signature", "")

        error = self._verify(body, sig_header)
        if error:
            logger.warning("stripe webhook signature invalide: %s", error)
            return JSONResponse(
                status_code=400,
                content={"error": "invalid_signature", "detail": error},
            )

        return await call_next(request)

    # ── vérification ─────────────────────────────────────────────────────────

    def _verify(self, payload: bytes, sig_header: str) -> str | None:
        """
        Retourne None si la signature est valide, sinon un message d'erreur.
        Algorithme : https://stripe.com/docs/webhooks/signatures
        """
        if not sig_header:
            return "Header Stripe-Signature manquant."

        # Parse: t=<timestamp>,v1=<sig1>,v1=<sig2>,...
        parts: dict[str, list[str]] = {}
        for item in sig_header.split(","):
            if "=" not in item:
                continue
            k, _, v = item.partition("=")
            parts.setdefault(k.strip(), []).append(v.strip())

        timestamps = parts.get("t")
        signatures = parts.get("v1")

        if not timestamps or not signatures:
            return "Signature Stripe malformée (t ou v1 manquant)."

        try:
            ts = int(timestamps[0])
        except ValueError:
            return "Timestamp Stripe invalide."

        # Anti-replay : rejette les webhooks trop anciens
        if abs(int(time.time()) - ts) > self._tolerance:
            return f"Webhook expiré (timestamp hors tolérance de {self._tolerance}s)."

        signed_payload = f"{ts}.".encode() + payload
        expected = hmac.new(
            self._secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()

        if not any(hmac.compare_digest(expected, s) for s in signatures):
            return "Signature Stripe invalide."

        return None
