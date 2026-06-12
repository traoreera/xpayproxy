from __future__ import annotations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..models import PaymentSession, PaymentStatus

class PaymentSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, obj: PaymentSession) -> PaymentSession:
        self.session.add(obj)
        await self.session.flush()
        await self.session.refresh(obj)
        return obj

    async def get(self, session_id: str) -> PaymentSession | None:
        return await self.session.get(PaymentSession, session_id)

    async def set_status(
        self,
        session_id: str,
        status: PaymentStatus,
        customer_email: str | None = None,
        amount: int | None = None,
        currency: str | None = None,
    ) -> PaymentSession | None:
        obj = await self.get(session_id)
        if obj is None:
            return None
        obj.status = status
        if customer_email:
            obj.customer_email = customer_email
        if amount is not None:
            obj.amount = amount
        if currency:
            obj.currency = currency
        await self.session.flush()
        await self.session.refresh(obj)
        return obj

    async def get_by_tenant(self, tenant_id: str) -> list[PaymentSession]:
        result = await self.session.execute(
            select(PaymentSession)
            .where(PaymentSession.tenant_id == tenant_id)
            .order_by(PaymentSession.created_at.desc())
        )
        return list(result.scalars().all())
