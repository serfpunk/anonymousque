"""TEST-ONLY schedule persistence; no worker or Telegram delivery implemented."""
from datetime import datetime, timedelta, timezone
from pro_features import ProAccessRequired

SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_scheduled_posts (
    id BIGSERIAL PRIMARY KEY,
    creator_id BIGINT NOT NULL REFERENCES creators(user_id),
    question_id BIGINT NOT NULL REFERENCES questions(id),
    channel_id BIGINT NOT NULL,
    scheduled_at TIMESTAMPTZ NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','cancelled','sending','sent','failed','unknown','skipped')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS pro_test_one_pending_post ON pro_test_scheduled_posts(question_id) WHERE state='pending';'''

async def schedule(pool, creator_id, question_id, when):
    """Schedule a creator's answered question; recheck Pro within transaction."""
    if not isinstance(when,datetime) or when.tzinfo is None or when.utcoffset() is None:
        raise ValueError('A timezone-aware datetime is required')
    now=datetime.now(timezone.utc); when=when.astimezone(timezone.utc)
    if when <= now or when > now+timedelta(days=90):
        raise ValueError('Scheduled time must be in the next 90 days')
    async with pool.acquire() as con, con.transaction():
        from pro_demo_only import demo_access
        await demo_access(con,creator_id)
        q=await con.fetchrow('''SELECT q.id,c.channel_id FROM questions q JOIN creators c ON c.user_id=q.creator_id
            WHERE q.id=$1 AND q.creator_id=$2 AND q.answer_kind IS NOT NULL AND q.delivery_status='sent'
              AND q.published_answer_message_id IS NULL FOR UPDATE OF q''',question_id,creator_id)
        if not q or not q['channel_id']: raise ValueError('Question unavailable, unanswered, published, or no channel')
        return await con.fetchrow('''INSERT INTO pro_test_scheduled_posts(creator_id,question_id,channel_id,scheduled_at)
            VALUES($1,$2,$3,$4) ON CONFLICT(question_id) WHERE state='pending' DO NOTHING RETURNING *''',creator_id,question_id,q['channel_id'],when)

async def cancel(pool, creator_id, scheduled_id):
    return await pool.fetchval("UPDATE pro_test_scheduled_posts SET state='cancelled' WHERE id=$1 AND creator_id=$2 AND state='pending' RETURNING true",scheduled_id,creator_id) or False

async def claim_due(pool):
    """Claim one due item once; expire/unsubscribe does not cancel existing jobs."""
    return await pool.fetchrow('''WITH candidate AS (
       SELECT id FROM pro_test_scheduled_posts WHERE state='pending' AND scheduled_at<=now()
       ORDER BY scheduled_at,id FOR UPDATE SKIP LOCKED LIMIT 1
    ) UPDATE pro_test_scheduled_posts p SET state='sending' FROM candidate c
      WHERE p.id=c.id RETURNING p.*''')

async def deliver_claimed(pool, item, publish):
    """Use an injected publisher; real Telegram integration is not yet written.

    `publish` must return sent, failed, unknown or skipped. It must atomically
    coordinate with normal publishing and must not retry an uncertain delivery.
    """
    q=await pool.fetchrow('''SELECT q.id FROM questions q JOIN creators c ON c.user_id=q.creator_id
        WHERE q.id=$1 AND q.creator_id=$2 AND q.delivery_status='sent' AND q.answer_kind IS NOT NULL
          AND q.published_answer_message_id IS NULL AND c.channel_id=$3''',
        item['question_id'],item['creator_id'],item['channel_id'])
    if not q:
        status='skipped'
    else:
        try:
            status=await publish(item['creator_id'],item['question_id'],item['channel_id'])
            if status not in ('sent','failed','unknown','skipped'):
                status='unknown'
        except Exception:
            status='unknown'
    await pool.execute("UPDATE pro_test_scheduled_posts SET state=$2 WHERE id=$1 AND state='sending'",item['id'],status)
    return status

async def recover_uncertain(pool):
    """After an interruption, never automatically repeat an uncertain send."""
    await pool.execute("UPDATE pro_test_scheduled_posts SET state='unknown' WHERE state='sending'")

async def worker(pool, publish, wakeup):
    """Test-only worker; caller supplies publisher and wakes it for new jobs."""
    import asyncio
    import logging
    log=logging.getLogger('pro_scheduler')
    recover=True
    while True:
        try:
            if recover:
                await recover_uncertain(pool)
                recover=False
            wakeup.clear()
            item=await claim_due(pool)
            if item:
                await deliver_claimed(pool,item,publish)
                await asyncio.sleep(0.07)
            else:
                seconds=await pool.fetchval("SELECT EXTRACT(EPOCH FROM (MIN(scheduled_at)-now())) FROM pro_test_scheduled_posts WHERE state='pending'")
                try:
                    if seconds is None: await wakeup.wait()
                    else: await asyncio.wait_for(wakeup.wait(),timeout=max(float(seconds),0.1))
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning('Scheduled post worker error: %s',type(e).__name__)
            recover=True
            await asyncio.sleep(10)
