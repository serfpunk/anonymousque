"""TEST ONLY: do not let user-tracking prevent a payment handler from running.
This does not persist a payment event when the database is unavailable.
"""
from aiogram.types import Message
from admin import TrackUsers

class PaymentSafeTracking(TrackUsers):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and (event.successful_payment is not None or event.refunded_payment is not None):
            return await handler(event,data)
        return await super().__call__(handler,event,data)
