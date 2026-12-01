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
VERSION='test-draft-v1'
log=logging.getLogger('pro_billing_testonly')
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_terms_acceptances (
 creator_id BIGINT NOT NULL,
 version TEXT NOT NULL,
 accepted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(creator_id,version)
);'''
TEST_TERMS=('Pro: 1 звезда за 10 минут. Автопродления нет. '
 'Пока эти 10 минут идут, второй счёт не создаётся, и срок не суммируется. '
 'Подарочный доступ эта оплата не заменяет. По вопросам платежей — /paysupport.')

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
    await message.answer(TEST_TERMS,reply_markup=kb('Согласен, 1 звезда на 10 минут','billingtest:agree'))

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
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Оплатить 1 звезду',url=link)]])
    await cb.message.answer('1 звезда за 10 минут. Автопродления нет, повторная оплата срок не увеличивает.',reply_markup=markup)

@router.pre_checkout_query()
async def precheckout(query,bot,pool):
    try: ok=await asyncio.wait_for(pro_checkout.approve_checkout(pool,query.id,query.from_user.id,query.invoice_payload,query.currency,query.total_amount),timeout=6)
    except Exception: ok=False
    await bot.answer_pre_checkout_query(query.id,ok=ok,error_message=None if ok else 'Не удалось подтвердить тестовую подписку.')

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
        await message.answer('Оплата в 1 звезду записана. Доступ на 10 минут.' if status['paid_until'] else 'Платёж записан, но доступ требует проверки. /paysupport')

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

@router.message(Command('prorefund'))
async def refund_own(message, bot, pool):
    uid = message.from_user.id
    row = await pool.fetchrow('''SELECT charge_id FROM pro_test_payments
        WHERE creator_id=$1 AND currency='XTR' AND amount=1
          AND NOT EXISTS (SELECT 1 FROM pro_test_refunds r WHERE r.charge_id=pro_test_payments.charge_id)
        ORDER BY created_at DESC LIMIT 1''', uid)
    if not row:
        await message.answer('Нет вашей оплаты в 1 звезду, которую ещё можно вернуть.')
        return
    try:
        ok = await bot.refund_star_payment(user_id=uid, telegram_payment_charge_id=row['charge_id'])
    except Exception:
        await message.answer('Telegram не подтвердил возврат. Повторно звезда не списывается. Если она не вернётся, напишите /paysupport.')
        return
    if ok is not True:
        await message.answer('Telegram не подтвердил возврат.')
        return
    await message.answer('Запрос возврата отправлен. Когда Telegram подтвердит, звезда вернётся на баланс, а оплаченный доступ исчезнет. Проверьте /prostatus.')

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
    row=await pro_access_grants.access(pool,message.from_user.id)
    if not row or not row['paid_until']:
        await message.answer('Активного оплаченного доступа нет. Подарочный доступ эта команда не отменяет.');return
    await state.clear()
    await message.answer('Автопродления нет. Оплаченные 10 минут закончатся сами, отменять в Telegram нечего.')

@router.callback_query(F.data.startswith('pcx:'))
async def cancel_no(cb,state):
    data=await state.get_data()
    if await state.get_state()!=CancelFlow.confirm.state or cb.data[4:]!=data.get('cancel_token'):
        await cb.answer('Подтверждение устарело.',show_alert=True);return
    await state.clear();await cb.answer('Оставили без изменений.')
    await cb.message.answer('ТЕСТ: запрос отмены не отправлен.')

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
      'confirmed':'ТЕСТ: Telegram подтвердил отмену автопродления. Оплаченный доступ остаётся до конца периода; подарок не изменился.',
      'already':'ТЕСТ: по данным бота продление уже отменено; состояние в Telegram отдельно не проверялось.',
      'stale':'ТЕСТ: подписка изменилась или закончилась. Откройте /procancel заново.',
      'review':'ТЕСТ: исход предыдущей попытки требует проверки. Обратитесь в /paysupport.',
      'unknown':'ТЕСТ: не удалось подтвердить отмену. Статус неизвестен; обратитесь в /paysupport. Не оплачивайте повторно.'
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
