"""Durable, creator-only reminders for questions delivered by this version."""
import asyncio
import logging
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

log = logging.getLogger('reminders')

async def claim_due(pool):
    async with pool.acquire() as con, con.transaction():
        # If the service was offline across several deadlines, send only the newest
        # overdue reminder rather than flooding the creator on restart.
        await con.execute('''UPDATE question_reminders older SET status='skipped'
            WHERE older.status='pending' AND older.due_at<=now() AND EXISTS (
                SELECT 1 FROM question_reminders newer
                WHERE newer.question_id=older.question_id AND newer.stage_hours>older.stage_hours
                  AND newer.due_at<=now() AND newer.status='pending')''')
        row = await con.fetchrow('''SELECT r.question_id,r.stage_hours,q.creator_id
            FROM question_reminders r JOIN questions q ON q.id=r.question_id
            WHERE r.status='pending' AND r.due_at<=now()
            ORDER BY r.due_at,r.question_id FOR UPDATE OF r SKIP LOCKED LIMIT 1''')
        if row:
            await con.execute("UPDATE question_reminders SET status='sending' WHERE question_id=$1 AND stage_hours=$2", row['question_id'], row['stage_hours'])
        return row

async def send_one(bot, pool, row):
    qid, hours = row['question_id'], row['stage_hours']
    # Recheck at the last possible point; if a response is already saved, skip.
    q = await pool.fetchrow('''SELECT creator_id, skipped FROM questions WHERE id=$1 AND creator_id=$2
        AND delivery_status='sent' AND answer_kind IS NULL AND NOT legacy_answered''', qid, row['creator_id'])
    if not q:
        await pool.execute("UPDATE question_reminders SET status='skipped' WHERE question_id=$1 AND stage_hours=$2", qid, hours)
        return
    if q['skipped']:
        text = f'🔔 Вопрос #{qid} остаётся без ответа (с момента отправки прошло {hours} ч). Вы пропустили его; восстановите, если хотите ответить.'
        label, action = '↩️ Восстановить вопрос', f'restore:{qid}'
    else:
        text = f'🔔 На вопрос #{qid} пока нет ответа. С момента отправки прошло {hours} ч.'
        label, action = '✍️ Ответить', f'answer:{qid}'
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label,callback_data=action)]])
    try:
        await bot.send_message(q['creator_id'], text, reply_markup=markup)
    except TelegramRetryAfter as e:
        await pool.execute("UPDATE question_reminders SET status='pending',due_at=now()+$3*interval '1 second' WHERE question_id=$1 AND stage_hours=$2", qid, hours, int(e.retry_after)+1)
    except (TelegramForbiddenError, TelegramBadRequest):
        await pool.execute("UPDATE question_reminders SET status='failed' WHERE question_id=$1 AND stage_hours=$2", qid, hours)
    except TelegramAPIError:
        # The network may have failed after Telegram delivered it. No blind retry.
        await pool.execute("UPDATE question_reminders SET status='unknown' WHERE question_id=$1 AND stage_hours=$2", qid, hours)
    else:
        await pool.execute("UPDATE question_reminders SET status='sent' WHERE question_id=$1 AND stage_hours=$2", qid, hours)

async def worker(bot, pool, wakeup: asyncio.Event):
    recover = True
    while True:
        try:
            if recover:
                await pool.execute("UPDATE question_reminders SET status='unknown' WHERE status='sending'")
                recover = False
            wakeup.clear()
            item = await claim_due(pool)
            if item:
                await send_one(bot, pool, item)
                await asyncio.sleep(0.07)
            else:
                seconds = await pool.fetchval("SELECT EXTRACT(EPOCH FROM (MIN(due_at)-now())) FROM question_reminders WHERE status='pending'")
                try:
                    if seconds is None:
                        await wakeup.wait()
                    else:
                        await asyncio.wait_for(wakeup.wait(), timeout=max(float(seconds), 0.1))
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning('Reminder worker error: %s', type(e).__name__)
            recover = True
            await asyncio.sleep(10)
