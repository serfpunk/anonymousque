"""TEST ONLY: complimentary access is distinct from the paid Stars ledger."""
from pro_features import ProAccessRequired

MAX_DAYS=365000  # operational safety cap: 1000 years per grant
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_admin_grants (
 creator_id BIGINT PRIMARY KEY REFERENCES creators(user_id),
 expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS pro_test_admin_grant_audit (
 request_id TEXT PRIMARY KEY,
 admin_id BIGINT NOT NULL,
 creator_id BIGINT NOT NULL REFERENCES creators(user_id),
 days INTEGER NOT NULL CHECK(days>0),
 expires_at TIMESTAMPTZ NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);'''

class GrantError(ValueError): pass

async def grant(pool,admin_id,admin_ids,creator_id,days,request_id):
    if admin_id not in admin_ids: raise PermissionError('Administrator required')
    if not isinstance(creator_id,int) or isinstance(creator_id,bool) or not 0<creator_id<2**63:
        raise GrantError('Некорректный Telegram ID.')
    if not isinstance(days,int) or isinstance(days,bool) or not 1<=days<=MAX_DAYS:
        raise GrantError('Укажите срок от 1 до 365000 дней.')
    if not isinstance(request_id,str) or not 1<=len(request_id)<=80:
        raise GrantError('Некорректный запрос.')
    async with pool.acquire() as con,con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',creator_id)
        old=await con.fetchrow('SELECT admin_id,creator_id,days,expires_at FROM pro_test_admin_grant_audit WHERE request_id=$1',request_id)
        if old:
            if (old['admin_id'],old['creator_id'],old['days']) != (admin_id,creator_id,days):
                raise GrantError('Запрос не совпадает с ранее выполненным.')
            return old['expires_at'],False
        if not await con.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)',creator_id):
            raise GrantError('Креатор не найден. Попросите его сначала нажать /start.')
        expiry=await con.fetchval('''INSERT INTO pro_test_admin_grants(creator_id,expires_at)
          VALUES($1,now()+$2*interval '1 day') ON CONFLICT(creator_id) DO UPDATE
          SET expires_at=GREATEST(pro_test_admin_grants.expires_at,now())+$2*interval '1 day'
          RETURNING expires_at''',creator_id,days)
        await con.execute('INSERT INTO pro_test_admin_grant_audit(request_id,admin_id,creator_id,days,expires_at) VALUES($1,$2,$3,$4,$5)',request_id,admin_id,creator_id,days,expiry)
        return expiry,True

async def access(pool,creator_id):
    return await pool.fetchrow('''SELECT
      (SELECT e.expires_at FROM pro_test_entitlements e WHERE e.creator_id=$1 AND e.expires_at>now()
        AND NOT EXISTS (SELECT 1 FROM pro_test_payments p JOIN pro_test_refunds r ON r.charge_id=p.charge_id
          WHERE p.creator_id=e.creator_id AND p.payload=e.order_payload AND p.expiration=e.expires_at
            AND r.creator_id=p.creator_id AND r.payload=p.payload AND r.currency=p.currency AND r.amount=p.amount)) AS paid_until,
      (SELECT expires_at FROM pro_test_admin_grants WHERE creator_id=$1 AND expires_at>now()) AS gift_until''',creator_id)

async def require_pro(pool,creator_id):
    row=await access(pool,creator_id)
    if not row or not (row['paid_until'] or row['gift_until']):
        raise ProAccessRequired('Active paid or gifted Pro access required')
