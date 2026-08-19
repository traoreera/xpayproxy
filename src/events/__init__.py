from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

logger = logging.getLogger("xpayproxy.events")

# ── Noms d'événements ─────────────────────────────────────────────────────────

PAYMENT_SUCCEEDED       = "xpayproxy.payment.succeeded"
PAYMENT_FAILED          = "xpayproxy.payment.failed"
PAYMENT_EXPIRED         = "xpayproxy.payment.expired"
SUBSCRIPTION_CREATED    = "xpayproxy.subscription.created"
SUBSCRIPTION_UPDATED    = "xpayproxy.subscription.updated"
SUBSCRIPTION_CANCELLED  = "xpayproxy.subscription.cancelled"
SUBSCRIPTION_PAUSED     = "xpayproxy.subscription.paused"
SUBSCRIPTION_RESUMED    = "xpayproxy.subscription.resumed"
INVOICE_PAID            = "xpayproxy.invoice.paid"

if TYPE_CHECKING:
    from xcore.kernel.events import EventBus


class XPayEvents:
    def __init__(self, bus: "EventBus", ws: Any = None) -> None:
        self._bus = bus
        self._ws = ws

    async def emit(self, name: str, data: dict[str, Any]) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(name, data, source="xpayproxy")
        except Exception as exc:
            logger.warning("XPayEvents.emit(%s) ignoré : %s", name, exc)

    async def _ws_broadcast(self, event: str, data: dict[str, Any]) -> None:
        """Diffusion best-effort sur le canal 'xpayproxy' — un paiement
        confirmé ou un abonnement qui change de statut doit apparaître en
        temps réel côté client (même garanties que xlicense/xcompany/xstock :
        jamais bloquant, jamais d'exception propagée à l'appelant)."""
        if self._ws is None:
            return
        try:
            await self._ws.broadcast(channel="xpayproxy", event=event, data=data)
        except Exception:
            pass

    async def payment_succeeded(
        self,
        tenant_id: str | None,
        session_id: str,
        amount: float | None = None,
        currency: str | None = None,
        customer_email: str | None = None,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "session_id": session_id,
            "amount": amount,
            "currency": currency,
            "customer_email": customer_email,
        }
        await self.emit(PAYMENT_SUCCEEDED, data)
        await self._ws_broadcast("PAYMENT_SUCCEEDED", data)

    async def payment_failed(
        self,
        tenant_id: str | None,
        session_id: str | None = None,
        subscription_id: str | None = None,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "session_id": session_id,
            "subscription_id": subscription_id,
        }
        await self.emit(PAYMENT_FAILED, data)
        await self._ws_broadcast("PAYMENT_FAILED", data)

    async def payment_expired(
        self,
        session_id: str | None,
        tenant_id: str | None = None,
    ) -> None:
        data = {"session_id": session_id, "tenant_id": tenant_id}
        await self.emit(PAYMENT_EXPIRED, data)
        await self._ws_broadcast("PAYMENT_EXPIRED", data)

    async def subscription_created(
        self,
        tenant_id: str | None,
        subscription_id: str,
        plan_id: str | None = None,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "plan_id": plan_id,
        }
        await self.emit(SUBSCRIPTION_CREATED, data)
        await self._ws_broadcast("SUBSCRIPTION_CREATED", data)

    async def subscription_updated(
        self,
        tenant_id: str | None,
        subscription_id: str,
        plan_id: str | None = None,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "plan_id": plan_id,
        }
        await self.emit(SUBSCRIPTION_UPDATED, data)
        await self._ws_broadcast("SUBSCRIPTION_UPDATED", data)

    async def subscription_cancelled(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        }
        await self.emit(SUBSCRIPTION_CANCELLED, data)
        await self._ws_broadcast("SUBSCRIPTION_CANCELLED", data)

    async def subscription_paused(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        }
        await self.emit(SUBSCRIPTION_PAUSED, data)
        await self._ws_broadcast("SUBSCRIPTION_PAUSED", data)

    async def subscription_resumed(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        }
        await self.emit(SUBSCRIPTION_RESUMED, data)
        await self._ws_broadcast("SUBSCRIPTION_RESUMED", data)

    async def invoice_paid(
        self,
        tenant_id: str | None,
        subscription_id: str,
        period_end: Any = None,
    ) -> None:
        data = {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "period_end": period_end,
        }
        await self.emit(INVOICE_PAID, data)
        await self._ws_broadcast("INVOICE_PAID", data)


def register_events(plugin) -> None:
    """Enregistre les listeners d'événements entrants (xlicense → xpayproxy)."""
    from xcore.kernel.events import Event
    from ..repositories import SubscriptionRepository
    from ..models import SubscriptionStatus

    @plugin.ctx.events.on("xlicense.license.expired")
    async def _on_license_expired(event: Event) -> None:
        tenant_id = event.data.get("tenant_id")
        license_id = event.data.get("license_id")
        if not tenant_id:
            return
        async with plugin._db.session() as session:
            repo = SubscriptionRepository(session)
            record = await repo.get_active_for_tenant(tenant_id)
            if not record:
                return
            try:
                await plugin.xpay.unsubcribe(id=record.id, imediatly=False)
                await repo.set_status(
                    record.id,
                    SubscriptionStatus.CANCELLED,
                    cancel_at_period_end=True,
                )
                await session.commit()
                logger.info(
                    "[xpayproxy] Abonnement %s marqué cancel_at_period_end "
                    "(licence %s expirée pour tenant %s)",
                    record.id, license_id, tenant_id,
                )
            except Exception as exc:
                logger.exception(
                    "[xpayproxy] Erreur annulation Stripe pour tenant %s : %s",
                    tenant_id, exc,
                )

    @plugin.ctx.events.on("xlicense.license.transitioned")
    async def _on_license_transitioned(event: Event) -> None:
        to_state = event.data.get("to_state")
        tenant_id = event.data.get("tenant_id")

        if event.data.get("source") == "xpayproxy":
            return

        if to_state == "suspended" and tenant_id:
            async with plugin._db.session() as session:
                repo = SubscriptionRepository(session)
                record = await repo.get_active_for_tenant(tenant_id)
                if record:
                    try:
                        await plugin.xpay.unsubcribe(id=record.id, imediatly=False)
                        await repo.set_status(
                            record.id,
                            SubscriptionStatus.CANCELLED,
                            cancel_at_period_end=True,
                        )
                        await session.commit()
                    except Exception as exc:
                        logger.exception(
                            "[xpayproxy] Erreur annulation Stripe (transition suspended) : %s",
                            exc,
                        )
