"""Refund bookkeeping for the one-star, 10-minute access.

Recording the refund is what ends access. There is no Telegram subscription
to cancel, so this does not call editUserStarSubscription.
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
    return 'not_started'
