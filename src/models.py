from __future__ import annotations

import enum
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.orm import Mapped, declarative_base, mapped_column

Base = declarative_base()


class PaymentStatus(str, enum.Enum):
    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    EXPIRED = "expired"


class SubscriptionStatus(str, enum.Enum):
    ACTIVE = "active"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    PAST_DUE = "past_due"


class StripeRefKind(str, enum.Enum):
    """Nature de la référence Stripe stockée dans `PaymentSession.product_id`.

    Cette colonne stocke historiquement un `price_xxx` (abonnement) ou un
    `prod_xxx` (achat one-time) selon le mode de checkout — sans que rien ne
    distingue les deux au moment de la lecture. Le webhook `payment.succeeded`
    passait systématiquement cette valeur en tant que `product_id` à
    `resolve_plan()`, qui échoue silencieusement pour un abonnement (recherche
    par `stripe_product_id` d'une valeur qui est en fait un `price_id`) —
    audit xpayproxy Constat 5, bug 2.
    """

    PRICE = "price"
    PRODUCT = "product"


class PaymentSession(Base):
    """Trace chaque session de paiement one-time créée via Stripe Checkout."""

    __tablename__ = "pay_sessions"

    # Stripe checkout session ID (cs_xxx) utilisé comme clé primaire
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    license_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    product_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # Nature de `product_id` (price_xxx vs prod_xxx) — indispensable pour que
    # le webhook sache appeler resolve_plan(price_id=...) ou (product_id=...).
    stripe_kind: Mapped[StripeRefKind] = mapped_column(
        SqlEnum(StripeRefKind), nullable=False, default=StripeRefKind.PRODUCT
    )
    status: Mapped[PaymentStatus] = mapped_column(
        SqlEnum(PaymentStatus), nullable=False, default=PaymentStatus.PENDING
    )
    customer_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class SubscriptionRecord(Base):
    """Trace chaque abonnement Stripe associé à un tenant et une licence."""

    __tablename__ = "pay_subscriptions"

    # Stripe subscription ID (sub_xxx) utilisé comme clé primaire
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    license_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    price_id: Mapped[str] = mapped_column(String(255), nullable=False)
    customer_email: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[SubscriptionStatus] = mapped_column(
        SqlEnum(SubscriptionStatus), nullable=False, default=SubscriptionStatus.ACTIVE
    )
    # Timestamp Unix de fin de la période en cours (fourni par Stripe)
    current_period_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    # Durée de renouvellement en jours (utilisée pour recalculer l'expiry de la licence)
    extend_days: Mapped[int] = mapped_column(Integer, nullable=False, default=365)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ProcessedWebhookEvent(Base):
    """Marque chaque événement Stripe déjà traité (déduplication de webhook).

    Stripe redélivre parfois un même événement (retries réseau, timeouts côté
    récepteur) — sans cette table, `dispatch_webhook` ré-appliquait l'effet
    (ex. `license_renew`) à chaque redélivrance. La clé primaire (`event.id`
    Stripe, ex. `evt_xxx`) garantit l'unicité au niveau DB : une tentative de
    ré-insertion lève une `IntegrityError` détectée à `flush()`, avant que le
    moindre effet de bord (IPC vers xlicense) ne soit exécuté pour ce doublon.
    Audit xpayproxy Constat 2.
    """

    __tablename__ = "pay_processed_webhook_events"

    # Stripe event ID (evt_xxx) — clé primaire, garantit l'unicité du traitement.
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
