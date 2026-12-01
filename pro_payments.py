"""TEST-ONLY draft: persisted subscription payments; not connected to the bot.

No invoice creation, pre-checkout handling, subscription cancellation, refunds,
renewal reconciliation, or production activation is implemented here.
"""
from datetime import datetime, timezone

PRICE_STARS = 150
PERIOD_SECONDS = 30 * 24 * 60 * 60

SCHEMA = '''
CREATE TABLE IF NOT EXISTS pro_test_orders (
    payload TEXT PRIMARY KEY,
    creator_id BIGINT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('offered','approved','confirmed')),
    checkout_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pro_test_payments (
    charge_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL REFERENCES pro_test_orders(payload),
    creator_id BIGINT NOT NULL,
    currency TEXT NOT NULL,
    amount INTEGER NOT NULL,
    is_first BOOLEAN NOT NULL,
    expiration TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pro_test_payment_anomalies (
    id BIGSERIAL PRIMARY KEY, creator_id BIGINT NOT NULL, charge_id TEXT, payload TEXT, reason TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pro_test_refunds (
    charge_id TEXT PRIMARY KEY, creator_id BIGINT NOT NULL, payload TEXT NOT NULL, currency TEXT NOT NULL, amount INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'manual_review', created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pro_test_entitlements (
    creator_id BIGINT PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL,
    first_charge_id TEXT NOT NULL REFERENCES pro_test_payments(charge_id),
    order_payload TEXT NOT NULL REFERENCES pro_test_orders(payload),
    is_cancelled BOOLEAN NOT NULL DEFAULT false
);
'''

class InvalidPayment(ValueError):
    pass

async def _record_payment(pool, user_id, payment):
    """Process a Telegram-originated successful_payment, idempotently.

    The draft deliberately requires a previously validated, approved order.
    Caller must obtain the event from Telegram, never from user-supplied text.
    """
    if (payment.currency != 'XTR' or payment.total_amount != PRICE_STARS
        or not payment.is_recurring or not payment.telegram_payment_charge_id
        or not payment.invoice_payload or not payment.subscription_expiration_date):
        raise InvalidPayment('Unexpected payment fields')
    try:
        expires = datetime.fromtimestamp(payment.subscription_expiration_date, timezone.utc)
    except (OverflowError, OSError, ValueError, TypeError) as e:
        raise InvalidPayment('Invalid expiration') from e
    first = bool(payment.is_first_recurring)
    async with pool.acquire() as con, con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',user_id)
        order = await con.fetchrow('SELECT * FROM pro_test_orders WHERE payload=$1 FOR UPDATE', payment.invoice_payload)
        if not order or order['creator_id'] != user_id:
            raise InvalidPayment('Unknown order or payer')
        old = await con.fetchrow('SELECT * FROM pro_test_payments WHERE charge_id=$1',payment.telegram_payment_charge_id)
        if old:
            if old['payload'] != payment.invoice_payload or old['creator_id'] != user_id or old['expiration'] != expires or old['amount'] != payment.total_amount or old['is_first'] != first:
                raise InvalidPayment('Conflicting charge ID')
            return False
        if first and order['state'] != 'approved':
            raise InvalidPayment('Duplicate initial subscription')
        if not first and order['state'] != 'confirmed':
            raise InvalidPayment('Renewal without initial payment')
        if not first and not await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_entitlements WHERE creator_id=$1 AND order_payload=$2)', user_id, payment.invoice_payload):
            raise InvalidPayment('Renewal does not match current subscription')
        if first and await con.fetchval('SELECT EXISTS(SELECT 1 FROM pro_test_entitlements WHERE creator_id=$1 AND expires_at>now())', user_id):
            raise InvalidPayment('Creator already has an active subscription')
        await con.execute('''INSERT INTO pro_test_payments
            (charge_id,payload,creator_id,currency,amount,is_first,expiration) VALUES($1,$2,$3,$4,$5,$6,$7)''',
            payment.telegram_payment_charge_id,payment.invoice_payload,user_id,payment.currency,payment.total_amount,first,expires)
        if first:
            await con.execute("UPDATE pro_test_orders SET state='confirmed' WHERE payload=$1",payment.invoice_payload)
            await con.execute('''INSERT INTO pro_test_entitlements(creator_id,expires_at,first_charge_id,order_payload) VALUES($1,$2,$3,$4)
                ON CONFLICT(creator_id) DO UPDATE SET expires_at=EXCLUDED.expires_at,first_charge_id=EXCLUDED.first_charge_id,order_payload=EXCLUDED.order_payload,is_cancelled=false''',user_id,expires,payment.telegram_payment_charge_id,payment.invoice_payload)
        else:
            await con.execute('UPDATE pro_test_entitlements SET expires_at=GREATEST(expires_at,$2) WHERE creator_id=$1',user_id,expires)
        return True

async def record_payment(pool, user_id, payment):
    # A real successful payment must never disappear silently if validation fails.
    # Persist a review record outside the rolled-back entitlement transaction.
    import asyncpg
    try:
        return await _record_payment(pool,user_id,payment)
    except (InvalidPayment,asyncpg.UniqueViolationError) as exc:
        await pool.execute("INSERT INTO pro_test_payment_anomalies(creator_id,charge_id,payload,reason) VALUES($1,$2,$3,$4)",user_id,getattr(payment,'telegram_payment_charge_id',None),getattr(payment,'invoice_payload',None),type(exc).__name__)
        raise

async def cancel_renewal(pool, bot, user_id):
    """Draft cancellation: Telegram first, then persist; never shorten paid access.

    Network failures leave local cancellation state untouched, requiring a
    safe reconciliation with Telegram before displaying a confirmed result.
    """
    row=await pool.fetchrow('''SELECT first_charge_id, expires_at, is_cancelled
        FROM pro_test_entitlements WHERE creator_id=$1 AND expires_at>now()''',user_id)
    if not row:
        raise InvalidPayment('No active subscription')
    if row['is_cancelled']:
        return False
    await bot.edit_user_star_subscription(user_id=user_id,telegram_payment_charge_id=row['first_charge_id'],is_canceled=True)
    await pool.execute('UPDATE pro_test_entitlements SET is_cancelled=true WHERE creator_id=$1 AND first_charge_id=$2',user_id,row['first_charge_id'])
    return True

async def record_refund_for_review(pool,user_id,refund):
    """Retain incoming refund updates once for reconciliation; does not revoke access."""
    if refund.currency!='XTR' or refund.total_amount<=0 or not refund.telegram_payment_charge_id or not refund.invoice_payload:
        raise InvalidPayment('Invalid refund event')
    return bool(await pool.fetchval("""INSERT INTO pro_test_refunds(charge_id,creator_id,payload,currency,amount)
        VALUES($1,$2,$3,$4,$5) ON CONFLICT(charge_id) DO NOTHING RETURNING true""",
        refund.telegram_payment_charge_id,user_id,refund.invoice_payload,refund.currency,refund.total_amount))
