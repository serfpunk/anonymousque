"""TEST ONLY: durable inbox for incoming Telegram test updates before dispatch.

Rebuilt from scratch after the original experimental copy was lost with the
sandbox that produced it (no file ever left the sandbox for this module).
The design follows the plan recorded for the lost version; it has not been
re-validated against real Telegram traffic, only against the tests below.

Goal: never silently drop or duplicate an update between "received from
Telegram" and "handled by the bot". Every raw getUpdates update is persisted,
together with the next offset, in a single Postgres transaction. A crash
between fetching and recording is therefore safe: nothing is acknowledged to
Telegram's offset mechanism until it is durably stored.

Ordinary done events older than DONE_RETENTION are deleted. Payment,
refund and pre_checkout events, and anything still pending, processing or
in review, are kept. /inboxreview lists review rows for an admin without
replaying them. This module still does not guarantee a 10-second
pre_checkout_query answer under load.
See README_PRO_INBOX_TEST.txt for the complete list of known limitations.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Update
from aiogram.utils.serialization import deserialize_telegram_object_to_python

TEST_API_BASE = 'https://api.telegram.org/bot{token}/test/{method}'
STALE_CURSOR_AFTER = timedelta(days=6)
DONE_RETENTION = timedelta(days=7)
MAX_BATCH = 100

log = logging.getLogger('event_inbox_testonly')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS pro_test_inbox_cursor (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    next_offset BIGINT,
    last_update_at TIMESTAMPTZ
);
INSERT INTO pro_test_inbox_cursor(singleton) VALUES (TRUE) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS pro_test_inbox_events (
    update_id BIGINT PRIMARY KEY,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','done','review')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
'''

router = Router(name='event_inbox_testonly')
router.message.filter(F.chat.type == 'private')


class StaleCursor(RuntimeError):
    """The cursor has not moved for STALE_CURSOR_AFTER; refuse to resume blindly."""


def _valid_update_id(update_id):
    return isinstance(update_id, int) and not isinstance(update_id, bool) and 0 <= update_id < 2 ** 63


def event_kind(payload):
    """Classify a stored update without reading message text or payment ids."""
    if not isinstance(payload, dict):
        return 'other'
    if 'pre_checkout_query' in payload:
        return 'pre_checkout_query'
    message = payload.get('message')
    if isinstance(message, dict):
        if message.get('successful_payment'):
            return 'successful_payment'
        if message.get('refunded_payment'):
            return 'refunded_payment'
        return 'message'
    return 'other'


def format_age(moment, now):
    delta = now - moment
    if delta.total_seconds() < 0:
        delta = timedelta(0)
    days = delta.days
    hours = delta.seconds // 3600
    minutes = (delta.seconds % 3600) // 60
    if days:
        return f'{days} д {hours} ч'
    if hours:
        return f'{hours} ч {minutes} мин'
    return f'{minutes} мин'


def _payload_dict(payload):
    if isinstance(payload, str):
        payload = json.loads(payload)
    return payload if isinstance(payload, dict) else {}


def update_payload(update):
    """Return a JSON-compatible dict for one getUpdates item.

    Incoming messages often contain aiogram Default sentinels (link preview
    and similar unset bot-level options). model_dump(mode='json') cannot
    serialize that type and raises PydanticSerializationError, which stops
    the test runner on the first such update. The aiogram helper drops those
    sentinels and leaves only values Telegram actually sent.
    """
    if isinstance(update, dict):
        return update
    return deserialize_telegram_object_to_python(update, include_api_method_name=False)


async def offset(pool):
    """Return the next getUpdates offset, or None if polling has never run.

    Raises StaleCursor if the cursor has been idle past STALE_CURSOR_AFTER:
    Telegram documents that update_id values are not guaranteed to stay
    predictable after a long gap, so resuming from a stale offset risks
    either an immediate replay of very old updates or silently missing some.
    """
    row = await pool.fetchrow('SELECT next_offset, last_update_at FROM pro_test_inbox_cursor')
    if row is None or row['next_offset'] is None:
        return None
    if row['last_update_at'] is not None and datetime.now(timezone.utc) - row['last_update_at'] > STALE_CURSOR_AFTER:
        raise StaleCursor('Inbox cursor is stale; manual review required before polling again')
    return row['next_offset']


async def save_batch(pool, updates):
    """Persist raw Telegram updates and advance the cursor in one transaction.

    `updates` is a list of plain JSON-compatible dicts, each with an
    'update_id' key, in the order returned by getUpdates. Already-known
    update_ids are treated idempotently if their stored payload matches
    exactly; a mismatch raises, since that should never happen and must not
    be silently papered over. Updates older than the current cursor are
    skipped defensively. Returns the list of newly inserted update_ids.
    """
    if not updates:
        return []
    inserted = []
    async with pool.acquire() as con, con.transaction():
        cursor = await con.fetchrow('SELECT next_offset FROM pro_test_inbox_cursor FOR UPDATE')
        current = cursor['next_offset'] if cursor else None
        max_id = None
        for u in updates:
            uid = u.get('update_id')
            if not _valid_update_id(uid):
                raise ValueError('Invalid update_id in batch')
            # Check for a previously stored copy first, regardless of cursor
            # position: an exact match is an idempotent replay, a mismatch is
            # a real conflict that must never be silently accepted.
            existing = await con.fetchrow('SELECT payload FROM pro_test_inbox_events WHERE update_id=$1', uid)
            if existing is not None:
                if json.loads(existing['payload']) != u:
                    raise ValueError(f'Conflicting stored payload for update_id {uid}')
                max_id = uid if max_id is None else max(max_id, uid)
                continue
            if current is not None and uid < current:
                continue
            await con.execute(
                "INSERT INTO pro_test_inbox_events(update_id,payload) VALUES($1,$2::jsonb)",
                uid, json.dumps(u))
            inserted.append(uid)
            max_id = uid if max_id is None else max(max_id, uid)
        if max_id is not None:
            await con.execute(
                'UPDATE pro_test_inbox_cursor SET next_offset=$1, last_update_at=now()',
                max(max_id + 1, current or 0))
    return inserted


async def fetch_once(pool, bot, allowed_updates=None, limit=MAX_BATCH):
    """Fetch one batch of updates from the Telegram TEST endpoint and store it.

    Refuses to run against anything but the test endpoint. Returns the list
    of newly inserted update_ids.
    """
    base = getattr(getattr(bot, 'session', None), 'api', None)
    base = getattr(base, 'base', None)
    if base != TEST_API_BASE:
        raise RuntimeError('Test Telegram endpoint required')
    current = await offset(pool)
    kwargs = {'limit': min(limit, MAX_BATCH), 'timeout': 0}
    if current is not None:
        kwargs['offset'] = current
    if allowed_updates is not None:
        kwargs['allowed_updates'] = list(allowed_updates)
    updates = await bot.get_updates(**kwargs)
    raw = [update_payload(u) for u in updates]
    return await save_batch(pool, raw)


async def review_summary(pool, now=None, limit=10):
    """List review events for an admin. Does not change their status.

    Each line has update_id, event kind and age. Message text, invoice
    payloads, charge ids and Telegram user ids are not included.
    """
    now = now or datetime.now(timezone.utc)
    total = await pool.fetchval("SELECT count(*) FROM pro_test_inbox_events WHERE status='review'")
    rows = await pool.fetch(
        '''SELECT update_id, payload, updated_at FROM pro_test_inbox_events
           WHERE status='review' ORDER BY update_id ASC LIMIT $1''', limit)
    lines = []
    for row in rows:
        kind = event_kind(_payload_dict(row['payload']))
        moment = row['updated_at']
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        lines.append(f'• {row["update_id"]}: {kind}, {format_age(moment, now)}')
    return total or 0, lines


async def purge_expired(pool, now=None):
    """Delete ordinary done events older than DONE_RETENTION.

    Keeps pending, processing and review rows, and done rows that carry a
    payment, a refund or a pre_checkout_query. Returns how many rows were
    deleted.
    """
    cutoff = (now or datetime.now(timezone.utc)) - DONE_RETENTION
    rows = await pool.fetch(
        '''DELETE FROM pro_test_inbox_events
           WHERE status='done' AND created_at < $1
             AND NOT (
               payload ? 'pre_checkout_query'
               OR COALESCE(payload->'message' ? 'successful_payment', false)
               OR COALESCE(payload->'message' ? 'refunded_payment', false)
             )
           RETURNING update_id''', cutoff)
    return len(rows)


async def retention_worker(pool, lock_connection, interval=3600, stop_event=None):
    """Purge expired ordinary events while the advisory lock is held.

    Runs once immediately, then about once per interval. A purge failure is
    logged without details and does not delete anything from that attempt.
    A closed lock connection skips that round; the runner restores the
    connection or stops on its own.
    """
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        if lock_connection.is_closed():
            log.critical('TEST: advisory lock connection closed; skipping retention')
        else:
            try:
                await purge_expired(pool)
            except Exception:
                log.critical('TEST: inbox retention failed; stored events were left unchanged')
        try:
            if stop_event is not None:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                return
            await asyncio.sleep(interval)
        except asyncio.TimeoutError:
            pass


async def recover_uncertain(pool):
    """On startup, move interrupted 'processing' events to 'review'.

    A crashed worker may already have triggered an external effect (such as
    sending a Telegram message) before it crashed, so these are never
    auto-retried; a human must look at them.
    """
    rows = await pool.fetch(
        "UPDATE pro_test_inbox_events SET status='review', updated_at=now() "
        "WHERE status='processing' RETURNING update_id")
    return len(rows)


async def claim(pool):
    """Claim one pending event, prioritizing pre_checkout_query.

    Uses FOR UPDATE SKIP LOCKED so concurrent callers never claim the same
    row; in this project only one worker process should run at a time
    (enforced by the advisory lock in run_pro_inbox_test.py), but the query
    is written to be safe regardless.
    Returns (update_id, payload_dict) or None if nothing is pending.
    """
    async with pool.acquire() as con, con.transaction():
        row = await con.fetchrow('''
            SELECT update_id, payload FROM pro_test_inbox_events
            WHERE status='pending'
            ORDER BY (payload ? 'pre_checkout_query') DESC, update_id ASC
            FOR UPDATE SKIP LOCKED LIMIT 1
        ''')
        if row is None:
            return None
        await con.execute(
            "UPDATE pro_test_inbox_events SET status='processing', updated_at=now() WHERE update_id=$1",
            row['update_id'])
        return row['update_id'], json.loads(row['payload'])


async def _record_matches(pool, payload):
    """Verify a successful_payment/refunded_payment update against stored records.

    Requires exactly one of the two event kinds, a valid chat id, and an
    exact match in pro_test_payments or pro_test_refunds on charge id,
    payer, invoice payload, currency, and amount. Returns False (never
    raises) when anything is missing, malformed, or unmatched, so the caller
    can leave the event in 'review' instead of marking it done.
    """
    message = payload.get('message') or {}
    pay = message.get('successful_payment')
    refund = message.get('refunded_payment')
    if bool(pay) == bool(refund):
        return False
    chat_id = (message.get('chat') or {}).get('id')
    if not isinstance(chat_id, int) or isinstance(chat_id, bool):
        return False
    event = pay or refund
    charge_id = event.get('telegram_payment_charge_id')
    invoice_payload = event.get('invoice_payload')
    currency = event.get('currency')
    amount = event.get('total_amount')
    if not charge_id or not invoice_payload or currency != 'XTR' or not isinstance(amount, int) or isinstance(amount, bool):
        return False
    table = 'pro_test_payments' if pay else 'pro_test_refunds'
    row = await pool.fetchrow(
        f"SELECT 1 FROM {table} WHERE charge_id=$1 AND creator_id=$2 AND payload=$3 AND currency=$4 AND amount=$5",
        charge_id, chat_id, invoice_payload, currency, amount)
    return row is not None


def _is_payment_event(payload):
    message = payload.get('message') or {}
    return bool(message.get('successful_payment') or message.get('refunded_payment'))


async def process_one(pool, bot, dp, workflow_data):
    """Claim and dispatch one pending event through the real aiogram pipeline.

    `workflow_data` is forwarded as-is to `dp.feed_update` (it must include
    `pool` itself, since aiogram handlers receive it by dependency
    injection); keeping it as one dict avoids passing `pool` twice.

    Marks 'done' only when the handler raised nothing AND, for payment
    events, the resulting record was verified by _record_matches. Any
    exception or unmatched payment leaves the event in 'review'. Never logs
    update content, which may include Telegram IDs, text, or payment data.
    Returns 'done', 'review', or None if nothing was pending.
    """
    claimed = await claim(pool)
    if claimed is None:
        return None
    update_id, payload = claimed
    try:
        update = Update.model_validate(payload)
        await dp.feed_update(bot, update, **workflow_data)
    except Exception:
        log.critical('TEST: inbox update processing raised; marked for review')
        await pool.execute(
            "UPDATE pro_test_inbox_events SET status='review', updated_at=now() WHERE update_id=$1", update_id)
        return 'review'
    if _is_payment_event(payload) and not await _record_matches(pool, payload):
        await pool.execute(
            "UPDATE pro_test_inbox_events SET status='review', updated_at=now() WHERE update_id=$1", update_id)
        return 'review'
    await pool.execute(
        "UPDATE pro_test_inbox_events SET status='done', updated_at=now() WHERE update_id=$1", update_id)
    return 'done'


async def receiver(pool, bot, lock_connection, allowed_updates=None, poll_interval=1.0, stop_event=None, lock_grace=45.0):
    """Poll Telegram and persist updates while the advisory lock is held.

    A closed lock connection is allowed to recover for lock_grace seconds,
    because an idle Neon connection can drop and the runner then opens a new
    one. If it stays closed, the receiver stops so two processes cannot
    consume Telegram's single getUpdates offset. Also stops (without
    raising) if the cursor becomes stale.
    """
    lock_closed_at = None
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        if lock_connection.is_closed():
            now = asyncio.get_running_loop().time()
            if lock_closed_at is None:
                lock_closed_at = now
                log.critical('TEST: advisory lock connection closed; waiting for it to be restored')
            elif now - lock_closed_at >= lock_grace:
                log.critical('TEST: advisory lock connection closed; stopping receiver')
                return
        else:
            lock_closed_at = None
            try:
                await fetch_once(pool, bot, allowed_updates=allowed_updates)
            except StaleCursor:
                log.critical('TEST: inbox cursor stale; stopping receiver for manual review')
                return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval) if stop_event is not None else await asyncio.sleep(poll_interval)
        except asyncio.TimeoutError:
            pass


async def dispatch_worker(pool, bot, dp, workflow_data, poll_interval=0.5, stop_event=None):
    """Repeatedly claim and process pending events until stop_event is set."""
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        result = await process_one(pool, bot, dp, workflow_data)
        if result is None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval) if stop_event is not None else await asyncio.sleep(poll_interval)
            except asyncio.TimeoutError:
                pass


@router.message(Command('inboxstatus'))
async def inbox_status(message, pool, admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.')
        return
    rows = await pool.fetch("SELECT status, count(*) AS n FROM pro_test_inbox_events GROUP BY status")
    counts = {r['status']: r['n'] for r in rows}
    await message.answer(
        'ТЕСТ: очередь входящих событий — '
        f'ожидают: {counts.get("pending", 0)}; обрабатываются: {counts.get("processing", 0)}; '
        f'готово: {counts.get("done", 0)}; на проверке: {counts.get("review", 0)}.')


@router.message(Command('inboxreview'))
async def inbox_review(message, pool, admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.')
        return
    total, lines = await review_summary(pool)
    if not lines:
        await message.answer('ТЕСТ: событий на проверке нет. Повторная обработка не выполняется.')
        return
    text = 'ТЕСТ: события на проверке (не больше 10). Повторно они не обрабатываются.\n' + '\n'.join(lines)
    if total > len(lines):
        text += f'\nЕщё на проверке: {total - len(lines)}.'
    await message.answer(text)
