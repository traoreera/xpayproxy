from fastapi import APIRouter
from .payments import build_payments_router
from .webhooks import build_webhooks_router

def build_router(plugin, web_redirect_origins: frozenset[str] = frozenset()) -> APIRouter:
    router = APIRouter()

    # On fusionne les routes
    router.include_router(build_payments_router(plugin, web_redirect_origins))
    router.include_router(build_webhooks_router(plugin))

    return router
