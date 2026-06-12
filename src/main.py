from __future__ import annotations

from fastapi import APIRouter
from xcore.sdk import AutoDispatchMixin, TrustedBase, get_logger
from extensions.xpay.service import PayProvider

from .models import Base
from .services import PaymentService
from .services.seed import seed_stripe_mapping
from .routes import build_router
from .ipc import IPCCommands
from .events import XPayEvents, register_events

logger = get_logger("xpayproxy")


class Plugin(IPCCommands, AutoDispatchMixin, TrustedBase):
    """
    XPayProxy Plugin — Gère les sessions de paiement Stripe et la synchronisation avec xlicense.
    """

    async def on_load(self) -> None:
        await super().on_load()
        
        # Services requis
        self.xpay = self.get_service_as("ext.xpay", PayProvider)
        self._db = self.get_service("db")
        self._cache = self.get_service("cache")

        # Initialisation DB
        async with self._db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Enregistrement des routes
        self.app = build_router(self)
        
        # Bus d'événements xpayproxy (domain events → autres plugins)
        self._events = XPayEvents(self.ctx.events)

        # Enregistrement des events
        register_events(self)

        # Seed paiement : synchronise le mapping plan→Stripe en DB (via IPC
        # xlicense) depuis le catalogue Stripe. Rejoué à chaque démarrage.
        # Tolérant aux échecs (ex. xlicense pas encore chargé) pour ne pas
        # bloquer le boot du plugin.
        try:
            await seed_stripe_mapping(self)
        except Exception as exc:
            logger.warning("[xpayproxy] seed mapping Stripe ignoré : %s", exc)

        # Déclaration RBAC : on publie les permissions du bloc `rbac` du manifeste
        # à Orchauth (qui les agrège). `requires: auth` garantit qu'il écoute déjà.
        await self._declare_rbac()

        logger.info(
            "[xpayproxy] prêt — tables DB initialisées, routes et events enregistrés"
        )

    async def _declare_rbac(self) -> None:
        rbac = (self.ctx.config or {}).get("rbac") or {}
        grants = rbac.get("grants") or []
        if not grants:
            return
        try:
            await self.ctx.events.emit(
                "rbac.declare",
                {"plugin": "xpay", "grants": grants},
                source="xpay",
            )
            logger.info("[xpayproxy] rbac.declare émis (%d grant(s))", len(grants))
        except Exception as exc:
            logger.warning("[xpayproxy] rbac.declare ignoré : %s", exc)

    def get_router(self) -> APIRouter | None:
        return self.app

    def get_payment_service(self, session) -> PaymentService:
        return PaymentService(
            session=session,
            xpay=self.xpay,
            caller=self.ctx.caller,
            events=self._events,
        )
