"""TEST ONLY: Stars checkout/refund event UI. Never register in production."""
import asyncio,secrets,logging
from aiogram import F,Router
from aiogram.filters import Command
from aiogram.fsm.state import State,StatesGroup
from aiogram.types import InlineKeyboardButton,InlineKeyboardMarkup,LabeledPrice
import admin,pro_checkout,pro_payments,pro_access_grants,pro_refund_review_draft,pro_refund_cancel_testonly,pro_reconciliation_testonly,pro_user_cancel_testonly,pro_alert_queue_testonly,pro_issues_testonly

router=Router(name='pro_billing_testonly')
router.message.filter(F.chat.type=='private')
router.callback_query.filter(F.message.chat.type=='private')
VERSION='pro-150-30d'
log=logging.getLogger('pro_billing_testonly')
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_terms_acceptances (
 creator_id BIGINT NOT NULL,
 version TEXT NOT NULL,
 accepted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(creator_id,version)
);
CREATE TABLE IF NOT EXISTS pro_refund_requests (
 id BIGSERIAL PRIMARY KEY,
 creator_id BIGINT NOT NULL,
 charge_id TEXT NOT NULL,
 amount INTEGER NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('pending','approving','approved','rejected','failed')),
 admin_id BIGINT,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 decided_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS pro_refund_requests_one_open
 ON pro_refund_requests(charge_id) WHERE status IN ('pending','approving');'''
TEST_TERMS=('Pro: 150 звёзд каждые 30 дней. Telegram продлевает подписку сам, пока её не отменить. '
 'Отмена продления не забирает уже оплаченные дни. '
 'Пока оплаченный срок идёт, второй счёт не создаётся. '
 'Подарочный доступ эта оплата не заменяет. Возврат звезды — только после подтверждения администратора, команда /prorefund. '
 'По вопросам платежей — /paysupport.')

def kb(label,data):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label,callback_data=data)]])

async def alert_admins(pool,admin_ids,kind):
    try: return await pro_alert_queue_testonly.enqueue(pool,admin_ids,kind)
    except Exception:
        # Do not log exception text, secrets, payloads or user details.
        log.critical('TEST: failed to persist payment alert; manual review required')
        return 0  # Database unavailable: no persistence guaranteed.

@router.message(Command('proalerttest'))
async def alert_test(message,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    n=await alert_admins(pool,{message.from_user.id},'demo')
    await message.answer('ТЕСТ: уведомление добавлено в очередь. Ожидайте отдельное сообщение.' if n else 'ТЕСТ: не удалось сохранить уведомление в очереди.')

@router.message(Command('proalertqueue'))
async def alert_queue(message,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    c=await pro_alert_queue_testonly.counts(pool,message.from_user.id)
    await message.answer(f'ТЕСТ: очередь уведомлений — ожидают: {c["pending"]}; отправляются: {c["sending"]}; отправлены: {c["sent"]}; результат неизвестен: {c["unknown"]}; ошибка: {c["failed"]}. Счётчики накопительные.')

@router.message(Command('terms'))
async def terms(message):
    await message.answer(TEST_TERMS)

@router.message(Command('protest'))
async def show_test(message,pool):
    row=await pro_access_grants.access(pool,message.from_user.id)
    if row['paid_until'] or row['gift_until']:
        await message.answer('Доступ Pro уже активен. Новый счёт не создаётся, срок не продлевается. /prostatus — сведения.');return
    await message.answer(TEST_TERMS,reply_markup=kb('Согласен, 150 звёзд за 30 дней','billingtest:agree'))

@router.callback_query(F.data=='billingtest:agree')
async def agree(cb,bot,pool):
    uid=cb.from_user.id
    if not await pool.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)',uid):
        await cb.answer('Сначала отправьте /start.',show_alert=True);return
    row=await pro_access_grants.access(pool,uid)
    if row['paid_until'] or row['gift_until']:
        await cb.answer('Доступ уже активен: новый счёт не создаётся.',show_alert=True);return
    await pool.execute('''INSERT INTO pro_test_terms_acceptances(creator_id,version) VALUES($1,$2)
        ON CONFLICT(creator_id,version) DO UPDATE SET accepted_at=now()''',uid,VERSION)
    try:
        link=await pro_checkout.create_invoice(pool,bot,uid,terms_agreed=True)
    except pro_checkout.CheckoutError:
        await cb.answer('Не удалось создать новый счёт. Обратитесь в поддержку.',show_alert=True);return
    except Exception:
        await cb.answer('Не удалось создать тестовый счёт.',show_alert=True);return
    await cb.answer()
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Оплатить 150 звёзд',url=link)]])
    await cb.message.answer('150 звёзд за 30 дней. Дальше Telegram продлевает подписку сам. Отмена через /procancel оставляет уже оплаченные дни.',reply_markup=markup)

@router.pre_checkout_query()
async def precheckout(query,bot,pool):
    try: ok=await asyncio.wait_for(pro_checkout.approve_checkout(pool,query.id,query.from_user.id,query.invoice_payload,query.currency,query.total_amount),timeout=6)
    except Exception: ok=False
    await bot.answer_pre_checkout_query(query.id,ok=ok,error_message=None if ok else 'Не удалось подтвердить подписку.')

@router.message(F.successful_payment)
async def successful(message,pool,bot,admin_ids):
    try:
        inserted=await pro_payments.record_payment(pool,message.chat.id,message.successful_payment)
        status=await pro_access_grants.access(pool,message.chat.id)
        # Handles a refund event that arrived before its matching payment.
        if not status['paid_until']:
            cancel_result=await pro_refund_cancel_testonly.cancel_after_current_refund(pool,bot,message.chat.id,message.successful_payment.telegram_payment_charge_id)
            if cancel_result!='confirmed': await alert_admins(pool,admin_ids,'refund')
    except Exception:
        log.critical('TEST: payment processing failed; manual review required')
        await alert_admins(pool,admin_ids,'payment')
        await message.answer('ТЕСТ: доступ не подтверждён. Обратитесь в /paysupport и сохраните чек.');return
    if inserted:
        await message.answer('Подписка записана: 150 звёзд, доступ до конца оплаченных 30 дней. Продление отменяется командой /procancel.' if status['paid_until'] else 'Платёж записан, но доступ требует проверки. /paysupport')

@router.message(F.refunded_payment)
async def refunded(message,pool,bot,admin_ids):
    # Only a Telegram-originated service message is eligible. Chat ID identifies
    # this private chat; identity/amount mismatches remain manual-review records.
    try:
        await pro_refund_review_draft.record_refund(pool,message.chat.id,message.refunded_payment)
        result=await pro_refund_cancel_testonly.cancel_after_current_refund(pool,bot,message.chat.id,message.refunded_payment.telegram_payment_charge_id)
        if result=='unknown': await alert_admins(pool,admin_ids,'refund')
        text={'confirmed':'Возврат записан. Автопродления у этой оплаты нет.', 'unknown':'Возврат записан, нужна проверка. /paysupport', 'not_started':'Возврат записан. Автопродления нет, доступ по этому платежу прекращается.'}[result]
        await message.answer(text+' /prostatus — текущий доступ.')
    except Exception:
        await alert_admins(pool,admin_ids,'refund')
        await message.answer('ТЕСТ: событие возврата требует проверки. /paysupport')

async def _notify_admins(bot, admin_ids, text, markup=None):
    for admin_id in sorted(admin_ids):
        try:
            await bot.send_message(admin_id, text, reply_markup=markup)
        except Exception:
            log.critical('refund request notice was not delivered')

@router.message(Command('prorefund'))
async def refund_own(message, bot, pool, admin_ids):
    uid = message.from_user.id
    row = await pool.fetchrow('''SELECT charge_id, amount, created_at FROM pro_test_payments
        WHERE creator_id=$1 AND currency='XTR'
          AND NOT EXISTS (SELECT 1 FROM pro_test_refunds r WHERE r.charge_id=pro_test_payments.charge_id)
        ORDER BY created_at DESC LIMIT 1''', uid)
    if not row:
        await message.answer('Нет вашей оплаты, которую ещё можно вернуть.')
        return
    open_row = await pool.fetchrow('''SELECT id, status FROM pro_refund_requests
        WHERE charge_id=$1 AND status IN ('pending','approving')''', row['charge_id'])
    if open_row:
        await message.answer('Запрос уже у администратора. Звезда вернётся только после подтверждения.')
        return
    request_id = await pool.fetchval('''INSERT INTO pro_refund_requests(creator_id,charge_id,amount,status)
        VALUES($1,$2,$3,'pending') ON CONFLICT DO NOTHING RETURNING id''', uid, row['charge_id'], row['amount'])
    if not request_id:
        await message.answer('Запрос уже у администратора. Звезда вернётся только после подтверждения.')
        return
    when = row['created_at'].strftime('%d.%m.%Y %H:%M UTC')
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Подтвердить возврат', callback_data=f'rfy:{request_id}')],
        [InlineKeyboardButton(text='Отклонить', callback_data=f'rfn:{request_id}')]])
    await _notify_admins(bot, admin_ids,
        f'Запрос возврата\nПользователь: {uid}\nСумма: {row["amount"]} ⭐\nОплата: {when}\nЗвезда не возвращается, пока вы не подтвердите.',
        markup)
    await message.answer('Запрос отправлен администратору. Звезда вернётся только после подтверждения. Проверьте /prostatus.')

def _refund_request_id(data):
    raw = data[4:]
    if not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    return value if 0 < value < 2**63 else None

@router.callback_query(F.data.startswith('rfn:'))
async def refund_reject(cb, bot, pool, admin_ids):
    if cb.from_user.id not in admin_ids:
        await cb.answer('Нет доступа.', show_alert=True)
        return
    request_id = _refund_request_id(cb.data)
    if request_id is None:
        await cb.answer('Запрос устарел.', show_alert=True)
        return
    row = await pool.fetchrow('''UPDATE pro_refund_requests SET status='rejected', admin_id=$2, decided_at=now()
        WHERE id=$1 AND status='pending' RETURNING creator_id, amount''', request_id, cb.from_user.id)
    if not row:
        await cb.answer('Этот запрос уже разобран.', show_alert=True)
        return
    await cb.answer('Возврат отклонён.')
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    try:
        await bot.send_message(row['creator_id'], f'Возврат {row["amount"]} ⭐ отклонён. Оплата и доступ не изменились.')
    except Exception:
        log.critical('refund rejection was not delivered')

@router.callback_query(F.data.startswith('rfy:'))
async def refund_approve(cb, bot, pool, admin_ids):
    if cb.from_user.id not in admin_ids:
        await cb.answer('Нет доступа.', show_alert=True)
        return
    request_id = _refund_request_id(cb.data)
    if request_id is None:
        await cb.answer('Запрос устарел.', show_alert=True)
        return
    row = await pool.fetchrow('''UPDATE pro_refund_requests SET status='approving', admin_id=$2, decided_at=now()
        WHERE id=$1 AND status='pending' RETURNING creator_id, charge_id, amount''', request_id, cb.from_user.id)
    if not row:
        await cb.answer('Этот запрос уже разобран.', show_alert=True)
        return
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    still = await pool.fetchval('''SELECT EXISTS(SELECT 1 FROM pro_test_payments p
        WHERE p.charge_id=$1 AND p.creator_id=$2 AND p.amount=$3 AND p.currency='XTR'
          AND NOT EXISTS (SELECT 1 FROM pro_test_refunds r WHERE r.charge_id=p.charge_id))''',
        row['charge_id'], row['creator_id'], row['amount'])
    if not still:
        await pool.execute('''UPDATE pro_refund_requests SET status='failed', decided_at=now() WHERE id=$1 AND status='approving' ''', request_id)
        await cb.message.answer('Эту оплату уже нельзя вернуть.')
        return
    try:
        ok = await bot.refund_star_payment(user_id=row['creator_id'], telegram_payment_charge_id=row['charge_id'])
    except Exception:
        ok = False
    if ok is not True:
        await pool.execute('''UPDATE pro_refund_requests SET status='failed', decided_at=now() WHERE id=$1 AND status='approving' ''', request_id)
        await cb.message.answer('Telegram не подтвердил возврат. Звезда не списана повторно.')
        try:
            await bot.send_message(row['creator_id'], 'Администратор подтвердил возврат, но Telegram его не принял. Напишите /paysupport.')
        except Exception:
            log.critical('refund failure was not delivered')
        return
    await pool.execute('''UPDATE pro_refund_requests SET status='approved', decided_at=now() WHERE id=$1 AND status='approving' ''', request_id)
    await cb.message.answer(f'Возврат {row["amount"]} ⭐ отправлен в Telegram.')
    try:
        await bot.send_message(row['creator_id'], 'Возврат подтверждён. Когда Telegram зачислит звезду, оплаченный доступ исчезнет. Проверьте /prostatus.')
    except Exception:
        log.critical('refund approval was not delivered')

@router.message(Command('paysupport'))
async def paysupport(message,state):
    await admin.begin_support(message,state)

@router.message(Command('proaudit'))
async def audit(message,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    r=await pro_refund_review_draft.refund_review_counts(pool)
    pending=await pool.fetchval("SELECT (SELECT count(*) FROM pro_test_refund_cancel_attempts WHERE status IN ('started','unknown')) + (SELECT count(*) FROM pro_test_user_cancel_attempts WHERE status IN ('started','unknown'))")
    anomalies=await pool.fetchval("SELECT count(*) FROM pro_test_payment_anomalies")
    await message.answer(f'ТЕСТ: записи о проблемных платежах: {anomalies}; отмены с неизвестным исходом: {pending}. Возвраты на проверке: {r["total"]}; совпали с платежом: {r["matched"]}; без платежа: {r["missing_payment"]}; несовпадения: {r["mismatched"]}. Автосверки с Telegram здесь нет.')

@router.message(Command('proreconcile'))
async def reconcile(message,bot,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    try:
        r=await pro_reconciliation_testonly.scan(bot,pool)
    except Exception:
        await message.answer('ТЕСТ: сверку выполнить не удалось; выводов о платежах делать нельзя. Повторите позже.');return
    limit_note = 'Достигнут лимит, возможно, есть более старые операции. ' if r['limit_reached'] else ''
    await message.answer(f'ТЕСТ: просмотрено операций Telegram: {r["scanned"]} (страниц: {r["pages"]}, не более 1000).\n'
        f'Совпали с локальными записями: {r["matched"]}; не найдены локально: {r["missing"]}; несовпадения: {r["mismatch"]}; недостаточно данных: {r["insufficient"]}; другие или нераспознанные: {r["other"]}.\n'
        + limit_note + 'Это ограниченная проверка: платежи и доступ не меняются. При новых операциях страницы могут сместиться; полнота локальных записей и статус автопродления не проверяются.')


@router.message(Command('promissing'))
async def missing_for_review(message,bot,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    try:
        result=await pro_reconciliation_testonly.scan(bot,pool,include_details=True)
    except Exception:
        await message.answer('ТЕСТ: разбор не выполнен. Данные о платежах не менялись.');return
    from html import escape
    from datetime import datetime,timezone
    lines=['ТЕСТ: операции для ручной проверки (не более 10):']
    for item in result['details']:
        kind='платёж' if item['kind']=='payment' else 'возврат'
        issue='нет записи в базе' if item['issue']=='missing' else 'есть несовпадение'
        raw=item['charge_id']
        # Ignore control characters and absurd IDs, without exposing payloads.
        charge=escape(raw) if 0<len(raw)<=128 and raw.isascii() and all(32<=ord(ch)<127 for ch in raw) else '[идентификатор скрыт]'
        stamp=item['date']
        when=stamp.astimezone(timezone.utc).strftime('%d.%m.%Y %H:%M UTC') if isinstance(stamp,datetime) and stamp.tzinfo is not None else 'время не указано'
        lines.append(f'• {kind}: {issue}\n  ID операции: {charge}; ID пользователя: {item["creator_id"]}; {item["amount"]} ⭐; {when}')
    if not result['details']: lines.append('Таких операций в проверенных страницах не найдено.')
    lines.append('\nТолько для администратора. Не отправляйте эти данные в общий чат. Счётчики могут повторять события при смещении страниц. '
                 'Это не полная сверка; срок подписки и состояние продления здесь не подтверждаются. Доступ и платежи не изменялись.')
    if result['limit_reached']: lines.append('Достигнут лимит в 1000 операций; более старые могли остаться вне проверки.')
    await message.answer('\n'.join(lines))


class CancelFlow(StatesGroup):
    confirm=State()

@router.message(Command('procancel'))
async def cancel_prompt(message,pool,state):
    paid = await pro_user_cancel_testonly.current(pool, message.from_user.id)
    if not paid:
        await message.answer('Активной оплаченной подписки нет. Подарочный доступ эта команда не отменяет.');return
    if paid['is_cancelled']:
        await message.answer('Автопродление уже отменено. Оплаченные дни сохраняются до конца срока.');return
    await state.clear(); await state.set_state(CancelFlow.confirm)
    token = secrets.token_urlsafe(18)
    await state.update_data(cancel_token=token, first_charge_id=paid['first_charge_id'])
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Да, отменить продление', callback_data='pct:'+token)],
        [InlineKeyboardButton(text='Нет, оставить как есть', callback_data='pcx:'+token)]])
    await message.answer('Отменить автопродление? Оплаченные дни останутся до конца срока. Подарочный доступ не изменится.', reply_markup=markup)

@router.callback_query(F.data.startswith('pcx:'))
async def cancel_no(cb,state):
    data=await state.get_data()
    if await state.get_state()!=CancelFlow.confirm.state or cb.data[4:]!=data.get('cancel_token'):
        await cb.answer('Подтверждение устарело.',show_alert=True);return
    await state.clear();await cb.answer('Оставили без изменений.')
    await cb.message.answer('Продление остаётся включённым.')

@router.callback_query(F.data.startswith('pct:'))
async def cancel_yes(cb,bot,pool,state,admin_ids):
    data=await state.get_data()
    if await state.get_state()!=CancelFlow.confirm.state or cb.data[4:]!=data.get('cancel_token') or not data.get('first_charge_id'):
        await cb.answer('Подтверждение устарело.',show_alert=True);return
    await state.clear();await cb.answer()
    try:
        result=await pro_user_cancel_testonly.cancel(pool,bot,cb.from_user.id,data['first_charge_id'])
    except Exception:
        result='unknown'
    if result in ('unknown','review'): await alert_admins(pool,admin_ids,'cancel')
    text={
      'confirmed':'Автопродление отменено. Оплаченные дни остаются до конца срока, подарок не изменился.',
      'already':'Продление уже отменено.',
      'stale':'Подписка изменилась или закончилась. Откройте /procancel заново.',
      'review':'Прошлую попытку отмены нужно проверить. Напишите /paysupport.',
      'unknown':'Не удалось подтвердить отмену. Напишите /paysupport и не оплачивайте повторно.'
    }[result]
    await cb.message.answer(text)

async def show_issues(message,pool,uid,admin_ids):
    if uid not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    try:
        counts,rows=await pro_issues_testonly.overview(pool,uid)
        text=pro_issues_testonly.render(counts,rows)
    except Exception:
        await message.answer('ТЕСТ: не удалось загрузить обзор. Повторите позже.');return
    await message.answer(text,reply_markup=kb('Обновить','proissues:refresh'))

@router.message(Command('proissues'))
async def issues_command(message,pool,admin_ids):
    await show_issues(message,pool,message.from_user.id,admin_ids)

@router.callback_query(F.data=='proissues:refresh')
async def issues_refresh(cb,pool,admin_ids):
    if cb.from_user.id not in admin_ids:
        await cb.answer('Доступно только администратору.',show_alert=True);return
    await cb.answer()
    await show_issues(cb.message,pool,cb.from_user.id,admin_ids)
