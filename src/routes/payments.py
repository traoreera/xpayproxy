from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from xcore.kernel.api import AuthPayload, get_current_user

from extensions.xpay.providers.base import CheckoutResult
from extensions.xpay.providers.base import PaymentStatus as StripePaymentStatus
from extensions.xpay.providers.base import (
    SubscriptionStatus as StripeSubscriptionStatus,
)

from ..models import PaymentSession, PaymentStatus, StripeRefKind, SubscriptionStatus
from ..schemas import (
    BillingCheckoutRequest,
    CheckoutRequest,
    PortalRequest,
    SubscribeRequest,
)
from ..templating import render


# Route de rebond https (préfixe plugin /app/xpay inclus : Stripe revient sur
# l'API, pas le front). Cf. billing_return ci-dessous.
_RETURN_ROUTE = "/app/xpay/billing/return"


def _wrap_deeplink(path: str) -> str:
    """Emballe un deep-link (schéma non http) dans la route de rebond https.

    Stripe n'accepte que http(s) en success_url/cancel_url. Si le client envoie
    directement 'erp://billing-success', on le transforme en
    '/app/xpay/billing/return?target=erp%3A%2F%2Fbilling-success'. Un chemin
    relatif ou une URL http(s) est renvoyé tel quel.
    """
    scheme = urlsplit(path).scheme
    if scheme and scheme not in ("http", "https"):
        return f"{_RETURN_ROUTE}?{urlencode({'target': path})}"
    return path


def _is_allowed_return_path(path: str, allowed_origins: frozenset[str]) -> bool:
    """
    Valide un success_path/cancel_path/return_path fourni par le CLIENT avant
    qu'il ne devienne le success_url/cancel_url Stripe (StripeProvider._callback_url
    joint tel quel toute URL absolue, sans aucune vérification d'hôte — seul le
    schéma était contrôlé jusqu'ici, via _wrap_deeplink/_ALLOWED_RETURN_SCHEMES).
    Sans ce contrôle, `success_path=https://evil.com/...` renverrait le
    navigateur vers un site tiers après paiement, avec le session_id Stripe en
    query string (open-redirect — même défaut que le callback OAuth corrigé
    côté auth, voir utils/deeplink.py::is_allowed_redirect_target).

    - chemin relatif (pas de schéma) → toujours autorisé, résolu contre le
      domaine Stripe configuré (StripeProvider._domain(), déjà de confiance).
    - schéma non http(s) (erp://, app://...) → toujours autorisé ici, validé
      séparément par _wrap_deeplink + billing_return (_ALLOWED_RETURN_SCHEMES).
    - schéma http/https → autorisé seulement si l'origine (scheme+host+port)
      est le domaine configuré ou dans la liste blanche XPAY_WEB_REDIRECT_ORIGINS.
    """
    parts = urlsplit(path)
    if not parts.scheme or parts.scheme not in ("http", "https"):
        return True
    origin = f"{parts.scheme}://{parts.netloc}"
    return origin in allowed_origins


def build_payments_router(
    plugin, web_redirect_origins: frozenset[str] = frozenset()
) -> APIRouter:
    router = APIRouter(tags=["payments"])

    def _allowed_origins() -> frozenset[str]:
        return frozenset({plugin.xpay.provider._domain()}) | web_redirect_origins

    def _require_allowed_return(path: str) -> None:
        if not _is_allowed_return_path(path, _allowed_origins()):
            parts = urlsplit(path)
            raise HTTPException(
                status_code=400,
                detail=f"Origine de retour non autorisée : '{parts.scheme}://{parts.netloc}'.",
            )

    @router.get("/upgrade")
    async def upgrade_redirect(
        tenant_id: str,
        license_id: str | None = None,
        price_id: str | None = None,
        product_id: str | None = None,
        success_path: str = "/success",
        cancel_path: str = "/cancel",
        current_user: AuthPayload = Depends(get_current_user),
    ):
        """
        Auparavant accessible sans authentification, avec un `customer_email`
        fourni en clair par l'appelant : un attaquant connaissant l'email d'un
        client cible pouvait obtenir l'URL de son portail de facturation Stripe
        pour n'importe quel tenant suspendu (audit xpayproxy Constat 1). Exige
        désormais un accès vérifié au tenant, et ne dérive plus jamais l'email
        d'un paramètre non authentifié — uniquement de l'abonnement/paiement
        Stripe réellement associé à ce tenant (et à cette licence si plusieurs
        licences existent pour le même tenant).
        """
        _require_allowed_return(success_path)
        _require_allowed_return(cancel_path)

        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.require_tenant_access(current_user, tenant_id)

            lic = await service.get_tenant_license(tenant_id)
            state = lic.get("state") if lic else None
            resolved_license_id = license_id or (lic.get("id") if lic else None)
            if resolved_license_id:
                resolved_license_id = str(resolved_license_id)

            customer_email = await service.resolve_customer_email(
                tenant_id, license_id=resolved_license_id, user_id=current_user["sub"],
            )

            if state == "suspended" and customer_email:
                try:
                    url = await plugin.xpay.provider.create_portal(
                        customer_email=customer_email,
                        return_path=cancel_path,
                    )
                    return RedirectResponse(url=url, status_code=302)
                except Exception:
                    pass

            try:
                if price_id:
                    if not customer_email:
                        raise HTTPException(
                            status_code=400,
                            detail="Impossible de résoudre l'email du client pour cet abonnement.",
                        )
                    result: CheckoutResult = await plugin.xpay.subcribe(
                        price_id=price_id,
                        customer_email=customer_email,
                        success_path=success_path,
                        cancel_path=cancel_path,
                        metadata={
                            "tenant_id": tenant_id,
                            "license_id": resolved_license_id or "",
                        },
                    )
                elif product_id:
                    result = await plugin.xpay.checkout(
                        product_id=product_id,
                        success_path=success_path,
                        cancel_path=cancel_path,
                        metadata={
                            "tenant_id": tenant_id,
                            "license_id": resolved_license_id or "",
                        },
                    )
                else:
                    raise HTTPException(
                        status_code=400,
                        detail="Fournir price_id (abonnement) ou product_id (paiement unique)",
                    )
            except HTTPException:
                raise
            except ValueError as e:
                raise HTTPException(status_code=404, detail=str(e))

            await service.pay_repo.create(
                PaymentSession(
                    id=result.session_id,
                    tenant_id=tenant_id,
                    license_id=resolved_license_id,
                    product_id=price_id or product_id or "",
                    stripe_kind=StripeRefKind.PRICE if price_id else StripeRefKind.PRODUCT,
                )
            )
            await session.commit()

        return RedirectResponse(url=result.url, status_code=302)

    @router.post("/checkout")
    async def create_checkout(
        body: CheckoutRequest,
        current_user: AuthPayload = Depends(get_current_user),
    ) -> dict:
        _require_allowed_return(body.success_path)
        _require_allowed_return(body.cancel_path)

        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.require_tenant_access(current_user, body.tenant_id)
            try:
                result: CheckoutResult = await plugin.xpay.checkout(
                    product_id=body.product_id,
                    success_path=body.success_path,
                    cancel_path=body.cancel_path,
                    metadata={
                        **(body.metadata or {}),
                        "tenant_id": body.tenant_id,
                        "license_id": body.license_id or "",
                    },
                )
            except ValueError as e:
                raise HTTPException(status_code=404, detail=str(e))

            await service.pay_repo.create(
                PaymentSession(
                    id=result.session_id,
                    tenant_id=body.tenant_id,
                    license_id=body.license_id,
                    product_id=body.product_id,
                    stripe_kind=StripeRefKind.PRODUCT,
                )
            )
            await session.commit()
            await service.audit(
                current_user,
                "payment.checkout.created",
                body.tenant_id,
                result.session_id,
            )

        return {
            "url": result.url,
            "session_id": result.session_id,
            "provider": result.provider,
        }

    @router.get("/verify/{session_id}")
    async def verify_payment(session_id: str) -> dict:
        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            try:
                status: StripePaymentStatus = await plugin.xpay.verify(
                    session_id=session_id
                )
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

            record = await service.pay_repo.set_status(
                session_id,
                PaymentStatus.PAID if status.paid else PaymentStatus.FAILED,
                customer_email=status.customer_email,
                amount=status.amount,
                currency=status.currency,
            )
            await session.commit()

            if status.paid and record and record.license_id:
                await service.license_transition(
                    record.license_id, "active", "Paiement one-time validé"
                )

        return {
            "paid": status.paid,
            "session_id": status.session_id,
            "customer_email": status.customer_email,
            "amount": status.amount,
            "currency": status.currency,
        }

    @router.post("/subscribe")
    async def create_subscription(
        body: SubscribeRequest,
        current_user: AuthPayload = Depends(get_current_user),
    ) -> dict:
        _require_allowed_return(body.success_path)
        _require_allowed_return(body.cancel_path)

        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.require_tenant_access(current_user, body.tenant_id)
            try:
                result: CheckoutResult = await plugin.xpay.subcribe(
                    price_id=body.price_id,
                    customer_email=body.customer_email,
                    success_path=body.success_path,
                    cancel_path=body.cancel_path,
                    metadata={
                        **(body.metadata or {}),
                        "tenant_id": body.tenant_id,
                        "license_id": body.license_id or "",
                        "extend_days": str(body.extend_days),
                    },
                )
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

            await service.pay_repo.create(
                PaymentSession(
                    id=result.session_id,
                    tenant_id=body.tenant_id,
                    license_id=body.license_id,
                    product_id=body.price_id,
                    stripe_kind=StripeRefKind.PRICE,
                )
            )
            await session.commit()
            await service.audit(
                current_user,
                "payment.subscribe.created",
                body.tenant_id,
                result.session_id,
            )

        return {
            "url": result.url,
            "session_id": result.session_id,
            "provider": result.provider,
        }

    @router.get("/subscription")
    async def get_subscription(tenant_id: str) -> dict:
        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            record = await service.sub_repo.get_active_for_tenant(tenant_id)

            if not record:
                raise HTTPException(
                    status_code=404, detail=f"Aucun abonnement actif pour : {tenant_id}"
                )

            return {
                "subscription_id": record.id,
                "tenant_id": record.tenant_id,
                "license_id": record.license_id,
                "price_id": record.price_id,
                "status": record.status.value,
                "current_period_end": record.current_period_end,
                "cancel_at_period_end": record.cancel_at_period_end,
            }

    @router.delete("/subscription/{subscription_id}")
    async def cancel_subscription(
        subscription_id: str,
        immediately: bool = False,
        current_user: AuthPayload = Depends(get_current_user),
    ) -> dict:
        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            sub_record = await service.sub_repo.get(subscription_id)

            if sub_record:
                await service.require_tenant_access(current_user, sub_record.tenant_id)
            elif not ("admin:*" in current_user.get("permissions", [])):
                raise HTTPException(status_code=404, detail="Abonnement introuvable")

            try:
                status: StripeSubscriptionStatus = await plugin.xpay.unsubcribe(
                    id=subscription_id,
                    imediatly=immediately,
                )
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

            record = await service.sub_repo.set_status(
                subscription_id,
                SubscriptionStatus.CANCELLED
                if immediately
                else SubscriptionStatus.ACTIVE,
                cancel_at_period_end=not immediately,
            )
            await session.commit()

            if record and record.license_id and immediately:
                await service.license_transition(
                    record.license_id, "suspended", "Abonnement annulé immédiatement"
                )

            if sub_record:
                await service.audit(
                    current_user,
                    "payment.subscription.cancelled",
                    sub_record.tenant_id,
                    subscription_id,
                )

        return {
            "active": status.active,
            "subscription_id": status.subscription_id,
            "cancel_at_period_end": status.cancel_at_period_end,
        }

    @router.get("/history/{tenant_id}")
    async def get_history(tenant_id: str) -> dict:
        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            payments = await service.pay_repo.get_by_tenant(tenant_id)
            subscriptions = await service.sub_repo.get_by_tenant(tenant_id)

        return {
            "tenant_id": tenant_id,
            "payments": [
                {
                    "session_id": p.id,
                    "product_id": p.product_id,
                    "status": p.status.value,
                    "amount": p.amount,
                    "currency": p.currency,
                    "customer_email": p.customer_email,
                    "created_at": p.created_at.isoformat(),
                }
                for p in payments
            ],
            "subscriptions": [
                {
                    "subscription_id": s.id,
                    "price_id": s.price_id,
                    "status": s.status.value,
                    "current_period_end": s.current_period_end,
                    "cancel_at_period_end": s.cancel_at_period_end,
                    "created_at": s.created_at.isoformat(),
                }
                for s in subscriptions
            ],
        }

    @router.post("/portal")
    async def billing_portal(body: PortalRequest) -> dict:
        _require_allowed_return(body.return_path)
        try:
            url: str = await plugin.xpay.provider.create_portal(
                customer_email=body.customer_email,
                return_path=body.return_path,
            )
            return {"url": url}
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))

    # ── Contrat frontend ────────────────────────────────────────────────────────

    @router.post("/billing/checkout")
    async def billing_checkout(
        body: BillingCheckoutRequest,
        current_user: AuthPayload = Depends(get_current_user),
    ) -> dict:
        """
        Démarre un paiement à partir d'un plan_id (le front n'a pas à connaître
        les price_id Stripe). Le serveur choisit Checkout one-time ou Subscription
        selon le billing_mode du plan.
        """
        _require_allowed_return(body.success_path)
        _require_allowed_return(body.cancel_path)

        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.require_tenant_access(current_user, body.tenant_id)
            plan = await service.get_plan(body.plan_id)
            if plan is None:
                raise HTTPException(status_code=404, detail="Plan introuvable")

            # Licence cible : fournie par le front, sinon résolue depuis le tenant.
            # Indispensable pour que le webhook puisse basculer la bonne licence.
            license_id = body.license_id
            if not license_id:
                lic = await service.get_tenant_license(body.tenant_id)
                license_id = lic.get("id") if lic else None

            if license_id:
                license_id = str(license_id)

            # Le mode est choisi par l'utilisateur ; on vérifie que le plan le
            # propose réellement (available_modes dérivé des ids Stripe en DB).
            mode = body.billing_mode
            available = plan.get("available_modes") or []
            if mode not in available:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Ce plan ne propose pas le mode '{mode}'. "
                        f"Modes disponibles : {available or 'aucun (mapping Stripe manquant)'}"
                    ),
                )

            base_meta = {
                **(body.metadata or {}),
                "tenant_id": body.tenant_id,
                "license_id": license_id or "",
                "plan_id": body.plan_id,
            }

            # Deep-links (erp://, app://) emballés automatiquement dans la route
            # de rebond https : Stripe n'accepte que http(s) en success/cancel_url.
            success_path = _wrap_deeplink(body.success_path)
            cancel_path = _wrap_deeplink(body.cancel_path)

            try:
                if mode == "subscription":
                    if not body.customer_email:
                        raise HTTPException(
                            status_code=400,
                            detail="customer_email requis pour un abonnement",
                        )
                    result: CheckoutResult = await plugin.xpay.subcribe(
                        price_id=plan["stripe_price_id"],
                        customer_email=body.customer_email,
                        success_path=success_path,
                        cancel_path=cancel_path,
                        metadata=base_meta,
                    )
                    product_ref = plan["stripe_price_id"]
                else:  # one_time
                    result = await plugin.xpay.checkout(
                        product_id=plan["stripe_product_id"],
                        success_path=success_path,
                        cancel_path=cancel_path,
                        metadata=base_meta,
                    )
                    product_ref = plan["stripe_product_id"]
            except HTTPException:
                raise
            except (ValueError, KeyError) as e:
                raise HTTPException(status_code=400, detail=str(e))

            await service.pay_repo.create(
                PaymentSession(
                    id=result.session_id,
                    tenant_id=body.tenant_id,
                    license_id=license_id,
                    product_id=product_ref or "",
                    stripe_kind=StripeRefKind.PRICE if mode == "subscription" else StripeRefKind.PRODUCT,
                )
            )
            await session.commit()
            await service.audit(
                current_user,
                "payment.checkout.created",
                body.tenant_id,
                result.session_id,
            )

        return {
            "url": result.url,
            "session_id": result.session_id,
            "provider": result.provider,
            "billing_mode": mode,
        }

    # Schémas de deep-link autorisés pour le rebond (anti open-redirect).
    _ALLOWED_RETURN_SCHEMES = {"erp", "http", "https"}

    @router.get("/billing/return", response_class=HTMLResponse)
    async def billing_return(target: str, session_id: str | None = None):
        """
        Page de rebond HTTPS : Stripe n'accepte que des URLs http(s) en
        success_url/cancel_url. Cette route reçoit le retour Stripe puis
        redirige le navigateur vers le deep-link de l'app (ex. erp://...).

        Le client passe success_path=/app/xpay/billing/return?target=erp://billing-success
        (le préfixe /app/xpay est requis : Stripe revient sur l'API, pas le front).
        """
        scheme = urlsplit(target).scheme
        if scheme not in _ALLOWED_RETURN_SCHEMES:
            raise HTTPException(
                status_code=400,
                detail=f"Schéma de retour non autorisé : '{scheme or target}'.",
            )

        # Propage le session_id Stripe au deep-link, sans casser une query existante.
        deeplink = target
        if session_id:
            sep = "&" if "?" in deeplink else "?"
            deeplink = f"{deeplink}{sep}{urlencode({'session_id': session_id})}"

        # Rendu Jinja2 (autoescape HTML + `tojson` pour le contexte JS) plutôt
        # que la concaténation de chaînes précédente : seul le schéma de
        # `target` était vérifié, pas le reste de l'URL — un guillemet simple
        # dans `target` sortait de l'attribut `href='...'` et injectait du
        # HTML/JS arbitraire (audit xpayproxy Constat 3). Même moteur que
        # `xauth/services/email/base.py`.
        html = render(
            "billing_return",
            {
                "title": "Redirection…",
                "message": "Redirection vers l'application…",
                "deep_link": deeplink,
            },
        )
        return HTMLResponse(content=html)

    @router.get("/billing/overview")
    async def billing_overview(
        tenant_id: str,
        current_user: AuthPayload = Depends(get_current_user),
    ) -> dict:
        """
        Vue agrégée pour le frontend : licence courante + abonnement actif + plans
        disponibles (avec un flag `current` sur le plan de la licence). Un seul appel.
        """
        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.require_tenant_access(current_user, tenant_id)

            lic = await service.get_tenant_license(tenant_id)
            current_plan_id = (
                str(lic["plan_id"]) if lic and lic.get("plan_id") else None
            )

            plans = await service.get_plans()
            for p in plans:
                p["current"] = p.get("id") == current_plan_id

            sub = await service.sub_repo.get_active_for_tenant(tenant_id)

        return {
            "tenant_id": tenant_id,
            "license": lic,
            "subscription": (
                {
                    "subscription_id": sub.id,
                    "price_id": sub.price_id,
                    "status": sub.status.value,
                    "current_period_end": sub.current_period_end,
                    "cancel_at_period_end": sub.cancel_at_period_end,
                }
                if sub
                else None
            ),
            "plans": plans,
        }

    return router
