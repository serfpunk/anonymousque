"""TEST-ONLY invoice/pre-checkout draft. Not registered with the production bot."""
import secrets
from aiogram.types import LabeledPrice
from pro_payments import PERIOD_SECONDS, PRICE_STARS

class CheckoutError(Exception):
    pass

async def create_invoice(pool,bot,user_id,terms_agreed=False):
    if not terms_agreed:
        raise CheckoutError('Terms acceptance required')
    async with pool.acquire() as con, con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',user_id)
        if not await con.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)', user_id):
            raise CheckoutError('Creator not registered')
        if await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_entitlements WHERE creator_id=$1 AND expires_at>now())',user_id):
            raise CheckoutError('Subscription is already active')
        if await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_admin_grants WHERE creator_id=$1 AND expires_at>now())',user_id):
            raise CheckoutError('Gift access is already active')
        order=await con.fetchrow("SELECT * FROM pro_test_orders WHERE creator_id=$1 AND state IN ('offered','approved') ORDER BY created_at DESC LIMIT 1",user_id)
        if order and order['state']=='approved':
            raise CheckoutError('Payment is being processed; contact support before retrying')
        if order:
            payload=order['payload']
        else:
            payload=secrets.token_urlsafe(24)
            await con.execute("INSERT INTO pro_test_orders(payload,creator_id,state) VALUES($1,$2,'offered')",payload,user_id)
    # Link creation is outside the DB transaction. If Telegram is unavailable,
    # the offered order is reused; pre-checkout still accepts only this user.
    return await bot.create_invoice_link(title='Pro на 30 дней',
        description='150 звёзд каждые 30 дней. Автопродление можно отменить, оплаченный срок при этом сохраняется.',
        payload=payload,currency='XTR',provider_token='',
        prices=[LabeledPrice(label='Pro — 30 дней',amount=PRICE_STARS)],
        subscription_period=PERIOD_SECONDS)

async def approve_checkout(pool,checkout_id,user_id,payload,currency,amount):
    if not checkout_id or not payload or currency!='XTR' or amount!=PRICE_STARS:
        return False
    async with pool.acquire() as con, con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',user_id)
        order=await con.fetchrow('SELECT * FROM pro_test_orders WHERE payload=$1 AND creator_id=$2 FOR UPDATE',payload,user_id)
        if not order: return False
        if await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_admin_grants WHERE creator_id=$1 AND expires_at>now())',user_id): return False
        if order['state']=='approved' and order['checkout_id']==checkout_id: return True
        if order['state']!='offered': return False
        if await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_entitlements WHERE creator_id=$1 AND expires_at>now())',user_id): return False
        await con.execute("UPDATE pro_test_orders SET state='approved',checkout_id=$2 WHERE payload=$1",payload,checkout_id)
        return True
