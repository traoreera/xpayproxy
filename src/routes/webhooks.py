from fastapi import APIRouter, Request, HTTPException

def build_webhooks_router(plugin) -> APIRouter:
    router = APIRouter(tags=["webhooks"])

    @router.post("/webhook")
    async def stripe_webhook(request: Request) -> dict:
        payload = await request.body()
        signature = request.headers.get("stripe-signature", "")

        try:
            event = plugin.xpay.provider.parse_webhook(payload, signature)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Webhook invalide : {e}")

        async with plugin._db.session() as session:
            service = plugin.get_payment_service(session)
            await service.dispatch_webhook(event)
            await session.commit()
            
        return {"received": True, "event_type": event.event_type}

    return router
