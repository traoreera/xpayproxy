from __future__ import annotations
from typing import Any, Callable, Awaitable
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from xcore.kernel.api import AuthPayload
from xcore.sdk import get_logger
from extensions.xpay.providers.base import PaymentStatus as StripePaymentStatus
from ..models import (
    PaymentStatus,
    ProcessedWebhookEvent,
    StripeRefKind,
    SubscriptionRecord,
    SubscriptionStatus,
    PaymentSession,
)
from ..repositories.payment import PaymentSessionRepository
from ..repositories.subscription import SubscriptionRepository
from ..events import XPayEvents

logger = get_logger("xpayproxy")

class PaymentService:
    def __init__(
        self,
        session,
        xpay,
        caller: Callable[[str, str, dict], Awaitable[dict]] | None = None,
        events: XPayEvents | None = None,
    ) -> None:
        self.session = session
        self.xpay = xpay
        self.caller = caller
        self.events = events
        self.pay_repo = PaymentSessionRepository(session)
        self.sub_repo = SubscriptionRepository(session)

    # ── Helpers IPC ───────────────────────────────────────────────────────────

    async def license_transition(self, license_id: str, to_state: str, reason: str) -> None:
        if not self.caller:
            return
        try:
            result = await self.caller("xlicense", "xlicense.transition", {
                "license_id": license_id,
                "to_state": to_state,
                "reason": reason,
                "source": "xpayproxy",
            })
            if result.get("status") == "error":
                logger.warning(
                    "[xpayproxy] xlicense.transition échoué %s → %s : %s",
                    license_id, to_state, result.get("message"),
                )
        except Exception as exc:
            logger.exception("[xpayproxy] Erreur IPC xlicense.transition : %s", exc)

    async def license_renew(self, license_id: str, extend_days: int, reason: str) -> None:
        if not self.caller:
            return
        try:
            result = await self.caller("xlicense", "xlicense.renew", {
                "license_id": license_id,
                "extend_days": extend_days,
                "reason": reason,
            })
            if result.get("status") == "error":
                logger.warning(
                    "[xpayproxy] xlicense.renew échoué pour %s : %s",
                    license_id, result.get("message"),
                )
        except Exception as exc:
            logger.exception("[xpayproxy] Erreur IPC xlicense.renew : %s", exc)

    async def resolve_plan(self, price_id: str | None = None, product_id: str | None = None) -> str | None:
        """Résout le plan_id de licence depuis un tarif Stripe via xlicense."""
        if not self.caller or not (price_id or product_id):
            return None
        try:
            result = await self.caller("xlicense", "xlicense.resolve_plan", {
                "price_id": price_id,
                "product_id": product_id,
            })
            if result.get("status") == "error":
                logger.info(
                    "[xpayproxy] resolve_plan: aucun plan pour price=%s product=%s",
                    price_id, product_id,
                )
                return None
            return result.get("plan_id")
        except Exception as exc:
            logger.exception("[xpayproxy] Erreur IPC xlicense.resolve_plan : %s", exc)
            return None

    async def license_change_plan(
        self, license_id: str, plan_id: str, reason: str, activate: bool = True
    ) -> None:
        if not self.caller:
            return
        try:
            result = await self.caller("xlicense", "xlicense.change_plan", {
                "license_id": license_id,
                "plan_id": plan_id,
                "reason": reason,
                "activate": activate,
            })
            if result.get("status") == "error":
                logger.warning(
                    "[xpayproxy] xlicense.change_plan échoué %s → %s : %s",
                    license_id, plan_id, result.get("message") or result.get("msg"),
                )
        except Exception as exc:
            logger.exception("[xpayproxy] Erreur IPC xlicense.change_plan : %s", exc)

    @staticmethod
    def _extract_price_id(raw_event: dict) -> str | None:
        """Extrait le price_id du premier item d'un abonnement Stripe (raw event)."""
        try:
            obj = raw_event.get("data", {}).get("object", {})
            return obj["items"]["data"][0]["price"]["id"]
        except (KeyError, IndexError, TypeError):
            return None

    async def _apply_plan_or_activate(
        self, license_id: str, reason: str,
        price_id: str | None = None, product_id: str | None = None,
    ) -> None:
        """
        Résout le plan depuis le tarif Stripe et bascule la licence dessus (+ active).
        Si aucun plan ne correspond (mapping non configuré), retombe sur une simple
        activation d'état pour ne pas bloquer le client.
        """
        plan_id = await self.resolve_plan(price_id=price_id, product_id=product_id)
        if plan_id:
            await self.license_change_plan(license_id, plan_id, reason, activate=True)
        else:
            await self.license_transition(license_id, "active", reason)

    async def get_plans(self) -> list[dict]:
        """Liste les plans (avec mapping Stripe + billing_mode) via xlicense."""
        if not self.caller:
            return []
        try:
            result = await self.caller("xlicense", "xlicense.get_plans", {})
            return result.get("plans", []) if result.get("status") != "error" else []
        except Exception:
            return []

    async def get_plan(self, plan_id: str) -> dict | None:
        for p in await self.get_plans():
            if p.get("id") == plan_id:
                return p
        return None

    async def get_tenant_license(self, tenant_id: str) -> dict | None:
        if not self.caller:
            return None
        try:
            result = await self.caller("xlicense", "xlicense.get_tenant_licenses", {
                "tenant_id": tenant_id,
            })
            licenses = result.get("licenses", [])
            if not licenses:
                return None
            priority = {"active": 0, "suspended": 1, "expired": 2, "trial": 3}
            return sorted(licenses, key=lambda l: priority.get(l.get("state", "trial"), 99))[0]
        except Exception:
            return None

    async def resolve_customer_email(
        self, tenant_id: str, license_id: str | None = None, user_id: str | None = None,
    ) -> str | None:
        """
        Résout l'email Stripe d'un tenant depuis des sources fiables, jamais
        depuis un paramètre de requête non authentifié (audit xpayproxy
        Constat 1). Ordre de résolution :
          1. Le dernier abonnement Stripe du tenant — scopé à `license_id` si
             fourni, pour ne pas mélanger les emails de deux licences d'un même
             tenant multi-licence.
          2. Le dernier paiement one-time du tenant, même logique de scope.
          3. Le profil de l'utilisateur authentifié (`xauth.get_user`), pour un
             tenant qui n'a encore aucun historique Stripe (premier achat).
        """
        subs = await self.sub_repo.get_by_tenant(tenant_id)
        if license_id:
            subs = [s for s in subs if s.license_id == license_id] or subs
        if subs:
            return subs[0].customer_email

        payments = await self.pay_repo.get_by_tenant(tenant_id)
        if license_id:
            payments = [p for p in payments if p.license_id == license_id] or payments
        for p in payments:
            if p.customer_email:
                return p.customer_email

        if user_id and self.caller:
            try:
                result = await self.caller("auth", "xauth.get_user", {"user_id": user_id})
                user = result.get("user") or {}
                return user.get("email")
            except Exception:
                return None
        return None

    async def require_tenant_access(self, user: AuthPayload, tenant_id: str) -> None:
        if "admin:*" in user.get("permissions", []):
            return
        if not self.caller:
             raise HTTPException(status_code=503, detail="Service d'autorisation non disponible.")
        try:
            result = await self.caller("auth", "xauth.has_permission", {
                "user_id": user["sub"],
                "tenant_id": tenant_id,
                "permission": "license:read",
            })
        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Service d'autorisation (xauth) non disponible.",
            )
        if not result.get("has_permission", False):
            raise HTTPException(
                status_code=403,
                detail="Vous n'êtes pas membre de ce tenant.",
            )

    async def audit(self, user: AuthPayload, action: str, tenant_id: str, resource_id: str = "") -> None:
        if not self.caller:
            return
        try:
            await self.caller("auth", "xauth.log_event", {
                "action": action,
                "user_id": user.get("sub"),
                "tenant_id": tenant_id,
                "resource": "payment",
                "resource_id": resource_id,
            })
        except Exception:
            pass

    # ── Webhook Dispatch ───────────────────────────────────────────────────────

    async def dispatch_webhook(self, event) -> None:
        d = event.data
        et = event.event_type

        # Déduplication — Stripe peut redélivrer un même événement (retries
        # réseau, timeouts côté récepteur). On marque l'event.id AVANT de
        # traiter quoi que ce soit et on force un flush immédiat : une
        # redélivrance concurrente ou différée lève une IntegrityError sur la
        # clé primaire, détectée ici, avant tout effet de bord IPC vers
        # xlicense (audit xpayproxy Constat 2). Le marqueur et les effets du
        # webhook partagent la même transaction — commit conjoint côté route,
        # jamais l'un sans l'autre.
        stripe_event_id = None
        try:
            stripe_event_id = (event.raw or {}).get("id")
        except AttributeError:
            stripe_event_id = None

        if stripe_event_id:
            self.session.add(ProcessedWebhookEvent(id=stripe_event_id, event_type=et))
            try:
                await self.session.flush()
            except IntegrityError:
                await self.session.rollback()
                logger.info(
                    "[xpayproxy] Webhook Stripe déjà traité, ignoré : event_id=%s type=%s",
                    stripe_event_id, et,
                )
                return
        else:
            logger.warning(
                "[xpayproxy] Événement Stripe sans event.id — déduplication impossible pour type=%s",
                et,
            )

        if et == "payment.succeeded":
            session_id = d.get("object_id")
            record = await self.pay_repo.set_status(
                session_id,
                PaymentStatus.PAID,
                customer_email=d.get("customer_email"),
                amount=d.get("amount"),
                currency=d.get("currency"),
            )
            tenant_id = getattr(record, "tenant_id", None) if record else None
            if record and record.license_id:
                # `record.product_id` contient un price_id pour un abonnement,
                # un product_id pour un achat one-time (`stripe_kind`
                # distingue les deux) — auparavant toujours passé en tant que
                # `product_id`, ce qui faisait échouer silencieusement
                # resolve_plan() pour tout abonnement (audit Constat 5, bug 2).
                await self._apply_plan_or_activate(
                    record.license_id,
                    "Paiement validé via webhook",
                    price_id=record.product_id if record.stripe_kind == StripeRefKind.PRICE else None,
                    product_id=record.product_id if record.stripe_kind == StripeRefKind.PRODUCT else None,
                )
            if self.events:
                await self.events.payment_succeeded(
                    tenant_id=tenant_id,
                    session_id=session_id or "",
                    amount=d.get("amount"),
                    currency=d.get("currency"),
                    customer_email=d.get("customer_email"),
                )

        elif et == "payment.failed":
            sub_id = d.get("subscription_id")
            tenant_id = None
            if sub_id:
                record = await self.sub_repo.set_status(sub_id, SubscriptionStatus.PAST_DUE)
                tenant_id = getattr(record, "tenant_id", None) if record else None
                if record and record.license_id:
                    await self.license_transition(record.license_id, "suspended", "Paiement abonnement échoué")
            else:
                await self.pay_repo.set_status(d.get("object_id"), PaymentStatus.FAILED)
            if self.events:
                await self.events.payment_failed(
                    tenant_id=tenant_id,
                    session_id=d.get("object_id"),
                    subscription_id=sub_id,
                )

        elif et == "payment.expired":
            session_id = d.get("object_id")
            record = await self.pay_repo.set_status(session_id, PaymentStatus.EXPIRED)
            tenant_id = getattr(record, "tenant_id", None) if record else None
            if self.events:
                await self.events.payment_expired(session_id=session_id, tenant_id=tenant_id)

        elif et == "subscription.created":
            sub_id = d.get("subscription_id") or d.get("object_id")
            if not sub_id:
                return
            tenant_id, license_id, extend_days = await self._resolve_subscription_context(d, event.raw)
            price_id = self._extract_price_id(event.raw)
            if not await self.sub_repo.get(sub_id):
                await self.sub_repo.create(SubscriptionRecord(
                    id=sub_id,
                    tenant_id=tenant_id or "",
                    license_id=license_id,
                    price_id=price_id or d.get("object_id", ""),
                    customer_email=d.get("customer_email") or "",
                    status=SubscriptionStatus.ACTIVE,
                    current_period_end=d.get("current_period_end"),
                    extend_days=extend_days,
                ))
            if license_id:
                await self._apply_plan_or_activate(
                    license_id, "Abonnement créé", price_id=price_id,
                )
            plan_id = await self.resolve_plan(price_id=price_id) if price_id else None
            if self.events:
                await self.events.subscription_created(
                    tenant_id=tenant_id, subscription_id=sub_id, plan_id=plan_id,
                )

        elif et == "subscription.updated":
            sub_id = d.get("subscription_id") or d.get("object_id")
            if not sub_id:
                return
            price_id = self._extract_price_id(event.raw)
            record = await self.sub_repo.get(sub_id)
            if record is None:
                return
            record.price_id = price_id or record.price_id
            await self.sub_repo.set_status(
                sub_id,
                SubscriptionStatus.ACTIVE,
                current_period_end=d.get("current_period_end"),
            )
            plan_id = None
            if record.license_id and price_id:
                plan_id = await self.resolve_plan(price_id=price_id)
                if plan_id:
                    await self.license_change_plan(
                        record.license_id, plan_id, "Changement de plan via portail",
                    )
            if self.events:
                await self.events.subscription_updated(
                    tenant_id=record.tenant_id, subscription_id=sub_id, plan_id=plan_id,
                )

        elif et == "subscription.cancelled":
            sub_id = d.get("subscription_id") or d.get("object_id")
            record = await self.sub_repo.set_status(sub_id, SubscriptionStatus.CANCELLED)
            if record and record.license_id:
                await self.license_transition(record.license_id, "suspended", "Abonnement annulé")
            if self.events:
                await self.events.subscription_cancelled(
                    tenant_id=getattr(record, "tenant_id", None) if record else None,
                    subscription_id=sub_id or "",
                )

        elif et == "subscription.paused":
            sub_id = d.get("subscription_id") or d.get("object_id")
            record = await self.sub_repo.set_status(sub_id, SubscriptionStatus.PAUSED)
            if record and record.license_id:
                await self.license_transition(record.license_id, "suspended", "Abonnement suspendu")
            if self.events:
                await self.events.subscription_paused(
                    tenant_id=getattr(record, "tenant_id", None) if record else None,
                    subscription_id=sub_id or "",
                )

        elif et == "subscription.resumed":
            sub_id = d.get("subscription_id") or d.get("object_id")
            record = await self.sub_repo.set_status(sub_id, SubscriptionStatus.ACTIVE)
            if record and record.license_id:
                await self.license_transition(record.license_id, "active", "Abonnement repris")
            if self.events:
                await self.events.subscription_resumed(
                    tenant_id=getattr(record, "tenant_id", None) if record else None,
                    subscription_id=sub_id or "",
                )

        elif et == "invoice.paid":
            sub_id = d.get("subscription_id")
            if not sub_id:
                return
            try:
                period_end = event.raw["data"]["object"]["lines"]["data"][0]["period"]["end"]
            except (KeyError, IndexError):
                period_end = None
            record = await self.sub_repo.set_status(sub_id, SubscriptionStatus.ACTIVE, current_period_end=period_end)
            if record and record.license_id:
                await self.license_renew(
                    record.license_id,
                    extend_days=record.extend_days,
                    reason="Renouvellement automatique d'abonnement",
                )
            if self.events:
                await self.events.invoice_paid(
                    tenant_id=getattr(record, "tenant_id", None) if record else None,
                    subscription_id=sub_id,
                    period_end=period_end,
                )

    async def _resolve_subscription_context(
        self, event_data: dict, raw_event: dict
    ) -> tuple[str | None, str | None, int]:
        try:
            raw_sub = raw_event.get("data", {}).get("object", {})
            meta = raw_sub.get("metadata", {})
            tenant_id = meta.get("tenant_id")
            license_id = meta.get("license_id") or None
            extend_days = int(meta.get("extend_days", "365"))
            if tenant_id:
                return tenant_id, license_id, extend_days
        except Exception:
            pass
        return None, None, 365
