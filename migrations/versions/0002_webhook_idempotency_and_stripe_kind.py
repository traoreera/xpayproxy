"""add webhook idempotency table + stripe_kind on pay_sessions

Revision ID: 0002_webhook_idempotency_and_stripe_kind
Revises: 0001_initial
Create Date: 2026-07-28

Audit xpayproxy :
- Constat 2 : les webhooks Stripe peuvent être redélivrés — `pay_processed_webhook_events`
  garde trace des `event.id` déjà traités pour rendre `dispatch_webhook` idempotent.
- Constat 5 (bug 2) : `pay_sessions.product_id` stockait indifféremment un `price_xxx`
  (abonnement) ou un `prod_xxx` (achat one-time) sans distinction — `stripe_kind`
  permet au webhook de savoir lequel des deux c'est.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembics import op

revision: str = "0002_webhook_idempotency_and_stripe_kind"
down_revision: Union[str, Sequence[str], None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pay_sessions",
        sa.Column(
            "stripe_kind",
            sa.Enum("price", "product", name="striperefkind"),
            nullable=False,
            server_default="product",
        ),
    )

    op.create_table(
        "pay_processed_webhook_events",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("pay_processed_webhook_events")
    with op.batch_alter_table("pay_sessions") as batch:
        batch.drop_column("stripe_kind")
    sa.Enum(name="striperefkind").drop(op.get_bind(), checkfirst=True)
