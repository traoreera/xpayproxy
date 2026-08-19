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

        # Origines https autorisées comme cible de retour (success_path/
        # cancel_path/return_path) pour un frontend web — vide par défaut :
        # seuls le domaine Stripe configuré (PayConfig.domain) et les deep-links
        # erp:// fonctionnent tant qu'aucune origine web n'est déclarée ici.
        # Voir routes/payments.py::_is_allowed_return_path.
        env = self.ctx.env
        raw_web_origins = env.get("XPAY_WEB_REDIRECT_ORIGINS") or ""
        web_redirect_origins = frozenset(
            origin.strip() for origin in raw_web_origins.split(",") if origin.strip()
        )

        # Enregistrement des routes
        self.app = build_router(self, web_redirect_origins=web_redirect_origins)
        
        # Bus d'événements xpayproxy (domain events → autres plugins) —
        # ext.websocket optionnel, absent dans un déploiement qui ne le
        # déclare pas ne doit pas empêcher le chargement du plugin.
        ws = None
        try:
            ws = self.get_service("ext.websocket")
        except Exception as exc:
            logger.warning("[xpayproxy] ext.websocket indisponible : %s", exc)
        self._events = XPayEvents(self.ctx.events, ws=ws)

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
