from typing import Any, Literal

from pydantic import BaseModel


class CheckoutRequest(BaseModel):
    product_id: str
    tenant_id: str
    license_id: str | None = None
    success_path: str = "/success"
    cancel_path: str = "/cancel"
    metadata: dict[str, Any] | None = None


class SubscribeRequest(BaseModel):
    price_id: str
    customer_email: str
    tenant_id: str
    license_id: str | None = None
    extend_days: int = 365
    success_path: str = "/success"
    cancel_path: str = "/cancel"
    metadata: dict[str, Any] | None = None


class PortalRequest(BaseModel):
    customer_email: str
    return_path: str = "/dashboard"


class BillingCheckoutRequest(BaseModel):
    """Checkout par plan (le serveur résout le tarif Stripe). Contrat frontend."""

    plan_id: str
    tenant_id: str
    license_id: str | None = None
    # Choix de l'utilisateur : abonnement récurrent ou paiement unique. Doit faire
    # partie des available_modes du plan (validé côté serveur), sinon 409.
    billing_mode: Literal["subscription", "one_time"]
    # Requis pour un plan en mode abonnement (Stripe a besoin de l'email client).
    customer_email: str | None = None
    success_path: str = "/success"
    cancel_path: str = "/cancel"
    metadata: dict[str, Any] | None = None
