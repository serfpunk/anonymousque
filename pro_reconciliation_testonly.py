"""TEST ONLY: bounded, read-only comparison of Telegram Stars transactions.
Does not change entitlements, cancel subscriptions, refund or repair data.
Never use with production Telegram or production database.
"""
import asyncio
TEST_BASE='https://api.telegram.org/bot{token}/test/{method}'
LIMIT=100
MAX_PAGES=10
TOTAL_TIMEOUT=30

async def scan(bot,pool,include_details=False):
    if getattr(bot.session.api,'base',None)!=TEST_BASE:
        raise RuntimeError('Test Telegram endpoint required')
    # Bounded offset pagination; incoming transactions can shift pages while
    # reading, so this is never a complete or point-in-time reconciliation.
    transactions=[]
    pages=0
    limit_reached=False
    async with asyncio.timeout(TOTAL_TIMEOUT):
        for page in range(MAX_PAGES):
            result=await asyncio.wait_for(bot.get_star_transactions(offset=page*LIMIT,limit=LIMIT),timeout=8)
            batch=list(result.transactions)
            if len(batch)>LIMIT: raise RuntimeError('Unexpected response')
            pages+=1
            transactions.extend(batch)
            if len(batch)<LIMIT: break
        else:
            limit_reached=True
    ids=[t.id for t in transactions if isinstance(getattr(t,'id',None),str) and t.id]
    # Queries are read-only; id alone cannot distinguish refund from payment.
    payments=await pool.fetch('SELECT charge_id,creator_id,payload,currency,amount FROM pro_test_payments WHERE charge_id=ANY($1::text[])',ids)
    refunds=await pool.fetch('SELECT charge_id,creator_id,payload,currency,amount FROM pro_test_refunds WHERE charge_id=ANY($1::text[])',ids)
    index=({'payment':{r['charge_id']:r for r in payments},'refund':{r['charge_id']:r for r in refunds}})
    counts=dict(scanned=len(transactions),matched=0,missing=0,mismatch=0,insufficient=0,other=0,pages=pages,limit_reached=limit_reached)
    details=[]
    for t in transactions:
        source=getattr(t,'source',None); receiver=getattr(t,'receiver',None)
        if (source is None)==(receiver is None):
            counts['other']+=1; continue
        partner=source if source is not None else receiver
        if getattr(partner,'type',None)!='user' or getattr(partner,'transaction_type',None)!='invoice_payment':
            counts['other']+=1; continue
        kind='payment' if source is not None else 'refund'
        charge=getattr(t,'id',None); uid=getattr(getattr(partner,'user',None),'id',None)
        payload=getattr(partner,'invoice_payload',None); amount=getattr(t,'amount',None)
        nano=getattr(t,'nanostar_amount',None)
        if not isinstance(charge,str) or not charge or not isinstance(uid,int) or isinstance(uid,bool) or uid<=0 or not isinstance(payload,str) or not payload or not isinstance(amount,int) or isinstance(amount,bool) or amount<=0 or nano not in (None,0):
            counts['insufficient']+=1;continue
        row=index[kind].get(charge)
        if row is None:
            counts['missing']+=1; issue='missing'
        elif row['creator_id']==uid and row['payload']==payload and row['amount']==amount and row['currency']=='XTR':
            counts['matched']+=1; issue=None
        else:
            counts['mismatch']+=1; issue='mismatch'
        if include_details and issue and len(details)<10:
            # Never return invoice payloads or payment credentials to the UI.
            details.append(dict(kind=kind,issue=issue,charge_id=charge,creator_id=uid,amount=amount,date=getattr(t,'date',None)))
    if include_details: counts['details']=details
    return counts
