"""TEST ONLY. Durable alert queue, no credentials, no personal question content.
Unknown send outcomes are never automatically retried.
"""
import asyncio,logging
from aiogram.exceptions import TelegramRetryAfter,TelegramForbiddenError,TelegramBadRequest
log=logging.getLogger('test_alert_queue')
TEST_BASE='https://api.telegram.org/bot{token}/test/{method}'
TEXTS={
 'payment':'ТЕСТ: платёж не удалось обработать или подтвердить. Проверьте /proaudit и /proreconcile.',
 'refund':'ТЕСТ: возврат или его отмена продления требуют проверки. Проверьте /proaudit и /proreconcile.',
 'cancel':'ТЕСТ: результат отмены продления неизвестен. Проверьте /proaudit.',
 'demo':'ТЕСТ: проверка очереди уведомлений. Настоящий платёж не выполнялся.'
}
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_alert_queue (
 id BIGSERIAL PRIMARY KEY,
 admin_id BIGINT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('payment','refund','cancel','demo')),
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','unknown','failed')),
 attempts INT NOT NULL DEFAULT 0,
 available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 claimed_at TIMESTAMPTZ,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);'''
async def enqueue(pool,admin_ids,kind):
    if kind not in TEXTS: raise ValueError('Unknown alert')
    ids=sorted({i for i in admin_ids if isinstance(i,int) and not isinstance(i,bool) and 0<i<2**63})
    if not ids: return 0
    async with pool.acquire() as con,con.transaction():
        await con.executemany('INSERT INTO pro_test_alert_queue(admin_id,kind) VALUES($1,$2)',[(i,kind) for i in ids])
    return len(ids)

async def process_one(pool,bot,admin_ids):
    # Old claims may already have reached Telegram. Do not blindly resend.
    await pool.execute("UPDATE pro_test_alert_queue SET state='unknown' WHERE state='sending' AND claimed_at < now()-interval '2 minutes'")
    async with pool.acquire() as con,con.transaction():
        row=await con.fetchrow('''UPDATE pro_test_alert_queue SET state='sending',claimed_at=now(),attempts=attempts+1
          WHERE id=(SELECT id FROM pro_test_alert_queue WHERE state='pending' AND available_at<=now()
          ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id,admin_id,kind,attempts''')
    if not row: return False
    ident=row['id']
    if row['admin_id'] not in admin_ids:
        await pool.execute("UPDATE pro_test_alert_queue SET state='failed' WHERE id=$1 AND state='sending'",ident); return True
    try:
        await asyncio.wait_for(bot.send_message(row['admin_id'],TEXTS[row['kind']]),timeout=15)
    except TelegramRetryAfter as exc:
        # Telegram rejected this request due to a rate limit, so safe to requeue.
        delay=min(max(int(exc.retry_after),1),3600)
        if row['attempts']>=10:
            await pool.execute("UPDATE pro_test_alert_queue SET state='failed' WHERE id=$1 AND state='sending'",ident)
        else:
            await pool.execute("UPDATE pro_test_alert_queue SET state='pending',available_at=now()+$2*interval '1 second',claimed_at=NULL WHERE id=$1 AND state='sending'",ident,delay)
    except (TelegramForbiddenError,TelegramBadRequest):
        await pool.execute("UPDATE pro_test_alert_queue SET state='failed' WHERE id=$1 AND state='sending'",ident)
    except Exception:
        # A network error or timeout cannot prove Telegram did not accept it.
        await pool.execute("UPDATE pro_test_alert_queue SET state='unknown' WHERE id=$1 AND state='sending'",ident)
    else:
        await pool.execute("UPDATE pro_test_alert_queue SET state='sent' WHERE id=$1 AND state='sending'",ident)
    return True

async def worker(pool,bot,admin_ids):
    while True:
        try: await process_one(pool,bot,admin_ids)
        except Exception: log.warning('Test alert worker error; no details logged')
        await asyncio.sleep(5)

async def counts(pool,uid):
    return await pool.fetchrow('''SELECT count(*) FILTER(WHERE state='pending') AS pending,
      count(*) FILTER(WHERE state='sending') AS sending,count(*) FILTER(WHERE state='sent') AS sent,
      count(*) FILTER(WHERE state='unknown') AS unknown,count(*) FILTER(WHERE state='failed') AS failed
      FROM pro_test_alert_queue WHERE admin_id=$1''',uid)
