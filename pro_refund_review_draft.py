"""OFFLINE/TEST ONLY: record Telegram refund events for manual review.

This module does NOT perform refunds, modify access, cancel subscriptions,
fetch transactions, notify an admin, or reconcile state automatically.
Call only with an authenticated Telegram update in a future tested integration.
Never expose these functions directly to user input or connect to production.
"""
from pro_payments import InvalidPayment

class ConflictingRefund(InvalidPayment):
    pass

async def record_refund(pool,user_id,refund):
    if not isinstance(user_id,int) or isinstance(user_id,bool) or user_id<=0:
        raise InvalidPayment('Invalid user')
    charge=getattr(refund,'telegram_payment_charge_id',None)
    payload=getattr(refund,'invoice_payload',None)
    amount=getattr(refund,'total_amount',None)
    currency=getattr(refund,'currency',None)
    if currency!='XTR' or not isinstance(amount,int) or isinstance(amount,bool) or amount<=0 or not isinstance(charge,str) or not charge or not isinstance(payload,str) or not payload:
        raise InvalidPayment('Invalid refund event')
    conflict=False
    async with pool.acquire() as con,con.transaction():
        # Separate lock from payment lock; insert is unique on charge_id.
        inserted=await con.fetchval('''INSERT INTO pro_test_refunds(charge_id,creator_id,payload,currency,amount,state)
            VALUES($1,$2,$3,$4,$5,'manual_review') ON CONFLICT(charge_id) DO NOTHING RETURNING true''',charge,user_id,payload,currency,amount)
        if not inserted:
            old=await con.fetchrow('SELECT creator_id,payload,currency,amount FROM pro_test_refunds WHERE charge_id=$1',charge)
            if not old or (old['creator_id'],old['payload'],old['currency'],old['amount']) != (user_id,payload,currency,amount):
                await con.execute('''INSERT INTO pro_test_payment_anomalies(creator_id,charge_id,payload,reason)
                    VALUES($1,$2,$3,'ConflictingRefund')''',user_id,charge,payload)
                conflict=True
    if conflict:
        raise ConflictingRefund('Conflicting refund event requires manual review')
    return bool(inserted)

async def refund_review_counts(pool):
    """Read-only counts; recalculate matching even if payment arrives later.

    This summary is intended for authorized internal reviewers only. It makes
    no assertion about final payout, subscription status or refund policy.
    """
    return await pool.fetchrow('''SELECT count(*) AS total,
       count(*) FILTER (WHERE p.charge_id IS NULL) AS missing_payment,
       count(*) FILTER (WHERE p.charge_id IS NOT NULL AND p.creator_id=r.creator_id
         AND p.payload=r.payload AND p.currency=r.currency AND p.amount=r.amount) AS matched,
       count(*) FILTER (WHERE p.charge_id IS NOT NULL AND
         (p.creator_id<>r.creator_id OR p.payload<>r.payload OR p.currency<>r.currency OR p.amount<>r.amount)) AS mismatched
       FROM pro_test_refunds r LEFT JOIN pro_test_payments p ON p.charge_id=r.charge_id
       WHERE r.state='manual_review' ''')
