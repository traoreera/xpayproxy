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
    def __init__(self, bus: "EventBus") -> None:
        self._bus = bus

    async def emit(self, name: str, data: dict[str, Any]) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(name, data, source="xpayproxy")
        except Exception as exc:
            logger.warning("XPayEvents.emit(%s) ignoré : %s", name, exc)

    async def payment_succeeded(
        self,
        tenant_id: str | None,
        session_id: str,
        amount: float | None = None,
        currency: str | None = None,
        customer_email: str | None = None,
    ) -> None:
        await self.emit(PAYMENT_SUCCEEDED, {
            "tenant_id": tenant_id,
            "session_id": session_id,
            "amount": amount,
            "currency": currency,
            "customer_email": customer_email,
        })

    async def payment_failed(
        self,
        tenant_id: str | None,
        session_id: str | None = None,
        subscription_id: str | None = None,
    ) -> None:
        await self.emit(PAYMENT_FAILED, {
            "tenant_id": tenant_id,
            "session_id": session_id,
            "subscription_id": subscription_id,
        })

    async def payment_expired(
        self,
        session_id: str | None,
        tenant_id: str | None = None,
    ) -> None:
        await self.emit(PAYMENT_EXPIRED, {"session_id": session_id, "tenant_id": tenant_id})

    async def subscription_created(
        self,
        tenant_id: str | None,
        subscription_id: str,
        plan_id: str | None = None,
    ) -> None:
        await self.emit(SUBSCRIPTION_CREATED, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "plan_id": plan_id,
        })

    async def subscription_updated(
        self,
        tenant_id: str | None,
        subscription_id: str,
        plan_id: str | None = None,
    ) -> None:
        await self.emit(SUBSCRIPTION_UPDATED, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "plan_id": plan_id,
        })

    async def subscription_cancelled(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        await self.emit(SUBSCRIPTION_CANCELLED, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        })

    async def subscription_paused(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        await self.emit(SUBSCRIPTION_PAUSED, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        })

    async def subscription_resumed(
        self,
        tenant_id: str | None,
        subscription_id: str,
    ) -> None:
        await self.emit(SUBSCRIPTION_RESUMED, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
        })

    async def invoice_paid(
        self,
        tenant_id: str | None,
        subscription_id: str,
        period_end: Any = None,
    ) -> None:
        await self.emit(INVOICE_PAID, {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "period_end": period_end,
        })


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
