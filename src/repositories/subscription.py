from __future__ import annotations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..models import SubscriptionRecord, SubscriptionStatus

class SubscriptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, obj: SubscriptionRecord) -> SubscriptionRecord:
        self.session.add(obj)
        await self.session.flush()
        await self.session.refresh(obj)
        return obj

    async def get(self, subscription_id: str) -> SubscriptionRecord | None:
        return await self.session.get(SubscriptionRecord, subscription_id)

    async def set_status(
        self,
        subscription_id: str,
        status: SubscriptionStatus,
        current_period_end: int | None = None,
        cancel_at_period_end: bool | None = None,
    ) -> SubscriptionRecord | None:
        obj = await self.get(subscription_id)
        if obj is None:
            return None
        obj.status = status
        if current_period_end is not None:
            obj.current_period_end = current_period_end
        if cancel_at_period_end is not None:
            obj.cancel_at_period_end = cancel_at_period_end
        await self.session.flush()
        await self.session.refresh(obj)
        return obj

    async def get_active_for_tenant(self, tenant_id: str) -> SubscriptionRecord | None:
        result = await self.session.execute(
            select(SubscriptionRecord)
            .where(SubscriptionRecord.tenant_id == tenant_id)
            .where(SubscriptionRecord.status == SubscriptionStatus.ACTIVE)
            .order_by(SubscriptionRecord.created_at.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def get_by_tenant(self, tenant_id: str) -> list[SubscriptionRecord]:
        result = await self.session.execute(
            select(SubscriptionRecord)
            .where(SubscriptionRecord.tenant_id == tenant_id)
            .order_by(SubscriptionRecord.created_at.desc())
        )
        return list(result.scalars().all())
