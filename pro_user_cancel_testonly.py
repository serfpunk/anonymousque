"""TEST ONLY. Cancel renewal once; uncertain network outcomes need manual review.
Never use with production Telegram or database.
"""
TEST_BASE='https://api.telegram.org/bot{token}/test/{method}'
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_user_cancel_attempts (
 first_charge_id TEXT PRIMARY KEY,
 creator_id BIGINT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('started','confirmed','unknown')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);'''

async def current(pool,uid):
    return await pool.fetchrow('''SELECT first_charge_id,is_cancelled,expires_at FROM pro_test_entitlements
      WHERE creator_id=$1 AND expires_at>now()''',uid)

async def cancel(pool,bot,uid,expected_first):
    if getattr(bot.session.api,'base',None)!=TEST_BASE:
        raise RuntimeError('Test Telegram endpoint required')
    async with pool.acquire() as con,con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',uid)
        row=await con.fetchrow('''SELECT first_charge_id,is_cancelled FROM pro_test_entitlements
            WHERE creator_id=$1 AND expires_at>now() FOR UPDATE''',uid)
        if not row or row['first_charge_id']!=expected_first: return 'stale'
        if row['is_cancelled']: return 'already'
        claimed=await con.fetchval('''INSERT INTO pro_test_user_cancel_attempts(first_charge_id,creator_id,status)
            VALUES($1,$2,'started') ON CONFLICT(first_charge_id) DO NOTHING RETURNING true''',expected_first,uid)
        if not claimed: return 'review'
    # A timeout may hide a successful Telegram action, so do not retry automatically.
    try:
        result=await bot.edit_user_star_subscription(user_id=uid,telegram_payment_charge_id=expected_first,is_canceled=True)
        if result is not True: raise RuntimeError('Telegram did not confirm')
        async with pool.acquire() as con,con.transaction():
            await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',uid)
            updated=await con.fetchval('''UPDATE pro_test_entitlements SET is_cancelled=true
                WHERE creator_id=$1 AND first_charge_id=$2 RETURNING true''',uid,expected_first)
            status='confirmed' if updated else 'unknown'
            await con.execute('''UPDATE pro_test_user_cancel_attempts SET status=$2,updated_at=now()
                WHERE first_charge_id=$1 AND creator_id=$3''',expected_first,status,uid)
        return status
    except Exception:
        await pool.execute('''UPDATE pro_test_user_cancel_attempts SET status='unknown',updated_at=now()
            WHERE first_charge_id=$1 AND creator_id=$2''',expected_first,uid)
        return 'unknown'
