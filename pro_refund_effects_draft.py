"""TEST ONLY: confirmed matching refund and current paid period.

No Telegram event handler or remote refund/cancellation integration. An unknown
or mismatching event is held for manual review, not used to change access.
Out-of-order reconciliation and retry recovery are NOT complete.
"""
import pro_refund_review_draft as review

async def apply_confirmed_current_period(pool,user_id,refund):
    # Only an authenticated Telegram event must ever reach this entry point.
    await review.record_refund(pool,user_id,refund)
    charge=refund.telegram_payment_charge_id
    async with pool.acquire() as con,con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',user_id)
        payment=await con.fetchrow('''SELECT creator_id,payload,currency,amount,expiration
            FROM pro_test_payments WHERE charge_id=$1''',charge)
        if not payment:
            return 'manual_review_missing_payment'
        if (payment['creator_id'],payment['payload'],payment['currency'],payment['amount']) != (user_id,refund.invoice_payload,refund.currency,refund.total_amount):
            return 'manual_review_mismatch'
        # Revoke this paid period only, not a newer paid renewal or a separate gift.
        row=await con.fetchrow('''UPDATE pro_test_entitlements SET expires_at=LEAST(expires_at,now())
          WHERE creator_id=$1 AND order_payload=$2 AND expires_at=$3 AND expires_at>now()
          RETURNING creator_id''',user_id,payment['payload'],payment['expiration'])
        return 'paid_period_revoked' if row else 'no_current_paid_period_changed'
