"""After a confirmed refund of the current 150-star period, stop renewal once.

Access ends when the refund is recorded. This only calls editUserStarSubscription
for the current paid period, and an uncertain result stays for manual review.
"""
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_refund_cancel_attempts (
 charge_id TEXT PRIMARY KEY,
 creator_id BIGINT NOT NULL,
 first_charge_id TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('started','confirmed','unknown')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);'''

async def cancel_after_current_refund(pool, bot, uid, charge_id):
    async with pool.acquire() as con, con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)', uid)
        row = await con.fetchrow('''INSERT INTO pro_test_refund_cancel_attempts(charge_id,creator_id,first_charge_id,status)
            SELECT r.charge_id,e.creator_id,e.first_charge_id,'started'
            FROM pro_test_refunds r
            JOIN pro_test_payments p ON p.charge_id=r.charge_id
            JOIN pro_test_entitlements e ON e.creator_id=p.creator_id
            WHERE r.charge_id=$1 AND r.creator_id=$2 AND p.creator_id=r.creator_id
              AND p.payload=r.payload AND p.amount=r.amount AND p.currency=r.currency
              AND p.amount=150 AND p.payload=e.order_payload AND p.expiration=e.expires_at AND NOT e.is_cancelled
            ON CONFLICT(charge_id) DO NOTHING RETURNING first_charge_id''', charge_id, uid)
    if not row:
        return 'not_started'
    first = row['first_charge_id']
    try:
        result = await bot.edit_user_star_subscription(user_id=uid, telegram_payment_charge_id=first, is_canceled=True)
        if result is not True:
            raise RuntimeError('Cancellation not confirmed')
        async with pool.acquire() as con, con.transaction():
            await con.execute('SELECT pg_advisory_xact_lock($1::bigint)', uid)
            updated = await con.fetchval('''UPDATE pro_test_entitlements SET is_cancelled=true
                WHERE creator_id=$1 AND first_charge_id=$2 RETURNING true''', uid, first)
            status = 'confirmed' if updated else 'unknown'
            await con.execute('UPDATE pro_test_refund_cancel_attempts SET status=$2,updated_at=now() WHERE charge_id=$1', charge_id, status)
        return status
    except Exception:
        await pool.execute("UPDATE pro_test_refund_cancel_attempts SET status='unknown',updated_at=now() WHERE charge_id=$1", charge_id)
        return 'unknown'
