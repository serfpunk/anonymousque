"""Owner-only bot administration and durable broadcast queue."""
import asyncio
import logging
import secrets
from datetime import timezone
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

log = logging.getLogger('broadcast')
router = Router()
router.message.filter(F.chat.type == 'private')
router.callback_query.filter(F.message.chat.type == 'private')

class AdminFlow(StatesGroup):
    text = State()
    confirm = State()

def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])

def owner(uid, admin_ids):
    return uid in admin_ids

def menu():
    return kb(
        [('📊 Пользователи и вопросы', 'adm:stats'), ('📈 Рост за 7 дней', 'adm:growth')],
        [('📣 Сервисное уведомление', 'adm:service')],
        [('💼 Рекламная рассылка', 'adm:ads')],
        [('📋 Последние рассылки', 'adm:jobs')],
        [('↩️ Главное меню', 'menu:home')],
    )

ADMIN_MENU_TEXT = ('🔐 Админка\n\nСтатистика и рассылки — в кнопках ниже. '
                   'Обращения в поддержку приходят вам отдельными сообщениями. '
                   '/cancel — отменить подготовку рассылки.')

class SupportFlow(StatesGroup):
    question = State()
    reply = State()

async def begin_support(message, state):
    await state.clear()
    await state.set_state(SupportFlow.question)
    await message.answer('🆘 Напишите вопрос в поддержку одним текстовым сообщением до 2500 символов. Его получат администраторы бота вместе с вашим Telegram ID для ответа. /cancel — отмена.')

@router.message(Command('support'))
async def support_command(message: Message, state: FSMContext):
    await begin_support(message, state)

@router.callback_query(F.data == 'support')
async def support_button(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await begin_support(callback.message, state)

# Do not swallow /start and other commands while in support flow.
def not_command(message):
    return not (message.text or '').startswith('/')

@router.message(SupportFlow.question, not_command)
async def support_message(message: Message, state: FSMContext, bot: Bot, admin_ids):
    text = (message.text or '').strip()
    if not text or len(text.encode('utf-16-le')) // 2 > 2500:
        await message.answer('Отправьте текстовое сообщение до 2500 символов. /cancel — отмена.'); return
    if not admin_ids:
        await message.answer('Поддержка пока не настроена. Попробуйте позже.'); return
    delivered = 0
    for uid in sorted(admin_ids):
        try:
            await bot.send_message(uid, f'🆘 Обращение в поддержку\nTelegram ID: {message.from_user.id}\n\n{text}',
                reply_markup=kb([('✍️ Ответить пользователю',f'support:reply:{message.from_user.id}')]))
            delivered += 1
        except TelegramAPIError:
            log.warning('Could not deliver a support message to an admin')
    if delivered:
        await state.clear()
        await message.answer('✅ Обращение отправлено в поддержку. Ответ придёт в этот чат.')
    else:
        await message.answer('⚠️ Не удалось доставить обращение. Попробуйте позже. /cancel — отмена.')

@router.callback_query(F.data.startswith('support:reply:'))
async def support_reply_start(callback: CallbackQuery, state: FSMContext, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    try:
        uid = int(callback.data.split(':')[2])
        if uid <= 0: raise ValueError
    except (IndexError, ValueError):
        await callback.answer('Некорректная кнопка.', show_alert=True); return
    await state.clear(); await state.set_state(SupportFlow.reply); await state.update_data(support_user_id=uid)
    await callback.answer()
    await callback.message.answer('Напишите ответ пользователю одним текстовым сообщением до 2500 символов. /cancel — отмена.')

@router.message(SupportFlow.reply, not_command)
async def support_reply(message: Message, state: FSMContext, bot: Bot, admin_ids):
    if not owner(message.from_user.id, admin_ids): return
    text = (message.text or '').strip()
    if not text or len(text.encode('utf-16-le')) // 2 > 2500:
        await message.answer('Отправьте текст до 2500 символов. /cancel — отмена.'); return
    uid = (await state.get_data()).get('support_user_id')
    if not uid:
        await state.clear(); await message.answer('Действие устарело. Нажмите кнопку ответа снова.'); return
    try:
        await bot.send_message(uid, '🆘 Ответ поддержки\n\n' + text)
    except TelegramAPIError:
        await message.answer('⚠️ Не удалось доставить ответ. Пользователь мог заблокировать бота. Попробуйте ещё раз или отправьте /cancel.')
        return
    await state.clear(); await message.answer('✅ Ответ отправлен пользователю.')

class TrackUsers(BaseMiddleware):
    async def __call__(self, handler: Callable[[Any, dict], Awaitable[Any]], event: Any, data: dict):
        user = getattr(event, 'from_user', None)
        chat = event.chat if isinstance(event, Message) else getattr(getattr(event, 'message', None), 'chat', None)
        if user and chat and chat.type == 'private' and not user.is_bot:
            pool = data['pool']
            await pool.execute('''INSERT INTO bot_users(user_id,first_seen,last_seen,blocked)
                VALUES($1,now(),now(),false) ON CONFLICT(user_id)
                DO UPDATE SET last_seen=now(),blocked=false''', user.id)
        return await handler(event, data)

@router.message(Command('cancel'))
async def cancel_any(message: Message, state: FSMContext):
    await state.clear()
    await message.answer('Действие отменено. /start — открыть кабинет.')

@router.message(Command('myid'))
async def myid(message: Message):
    await message.answer(f'Ваш Telegram ID: {message.from_user.id}. Для настройки владельца добавьте его в ADMIN_IDS в настройках приложения.')

@router.message(Command('admin'))
async def admin_menu(message: Message, state: FSMContext, admin_ids):
    if not owner(message.from_user.id, admin_ids):
        return  # No admin functions or data are disclosed to other users.
    await state.clear()
    await message.answer(ADMIN_MENU_TEXT, reply_markup=menu())

@router.callback_query(F.data == 'adm:open')
async def admin_menu_button(callback: CallbackQuery, state: FSMContext, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    await state.clear()
    await callback.answer()
    await callback.message.answer(ADMIN_MENU_TEXT, reply_markup=menu())

@router.callback_query(F.data == 'adm:stats')
async def stats(callback: CallbackQuery, pool, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    row = await pool.fetchrow('''SELECT COUNT(*) AS total,
        COUNT(*) FILTER (WHERE first_seen >= now()-interval '7 days') AS new7,
        COUNT(*) FILTER (WHERE last_seen >= now()-interval '7 days') AS active7,
        COUNT(*) FILTER (WHERE last_seen >= now()-interval '30 days') AS active30,
        COUNT(*) FILTER (WHERE NOT blocked) AS eligible,
        COUNT(*) FILTER (WHERE blocked) AS blocked FROM bot_users''')
    creators = await pool.fetchrow('''SELECT COUNT(*) AS total,
        COUNT(*) FILTER (WHERE b.last_seen >= now()-interval '7 days') AS active7
        FROM creators c LEFT JOIN bot_users b ON b.user_id=c.user_id''')
    q = await pool.fetchrow('''SELECT COUNT(*) FILTER (WHERE delivery_status='sent') AS total,
        COUNT(*) FILTER (WHERE delivery_status='sent' AND created_at >= now()-interval '7 days') AS week,
        COUNT(*) FILTER (WHERE answer_delivery_status='sent') AS answers FROM questions''')
    await callback.answer()
    await callback.message.answer(f'📊 Статистика\nВсего известных пользователей: {row["total"]}\n'
        f'Впервые замечены за 7 дней: {row["new7"]}\nАктивны за 7 / 30 дней: {row["active7"]} / {row["active30"]}\n'
        f'Креаторов: {creators["total"]}, из них активны за 7 дней: {creators["active7"]}\n'
        f'Доставлено вопросов: {q["total"]}, за 7 дней: {q["week"]}\nДоставлено ответов: {q["answers"]}\n\n'
        f'Потенциальные получатели рассылок: {row["eligible"]}\nИзвестно о блокировке бота: {row["blocked"]}\n\n'
        'Активность — действия в личном чате с ботом. Для перенесённых пользователей дата первого действия может быть неизвестна.', reply_markup=menu())

@router.callback_query(F.data == 'adm:growth')
async def growth(callback: CallbackQuery, pool, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    rows = await pool.fetch("""WITH days AS (
        SELECT ((now() AT TIME ZONE 'UTC')::date - g.n)::date AS day FROM generate_series(0,6) AS g(n)
    ) SELECT d.day,
      (SELECT COUNT(*) FROM bot_users u WHERE (u.first_seen AT TIME ZONE 'UTC')::date=d.day) AS users,
      (SELECT COUNT(*) FROM creators c WHERE (c.created_at AT TIME ZONE 'UTC')::date=d.day) AS creators,
      (SELECT COUNT(*) FROM questions q WHERE q.delivery_status='sent' AND (q.created_at AT TIME ZONE 'UTC')::date=d.day) AS questions,
      (SELECT COUNT(DISTINCT q.creator_id) FROM questions q WHERE (q.delivery_status='sent' AND (q.created_at AT TIME ZONE 'UTC')::date=d.day) OR (q.answered_at AT TIME ZONE 'UTC')::date=d.day) AS active_creators
      FROM days d ORDER BY d.day DESC""")
    lines = [f'{r["day"]}: пользователей +{r["users"]}, новых креаторов +{r["creators"]}, активных креаторов {r["active_creators"]}, вопросов {r["questions"]}' for r in rows]
    await callback.answer()
    await callback.message.answer('📈 Рост за 7 календарных дней (UTC)\n\n' + '\n'.join(lines) +
        '\n\nАктивные креаторы — получившие вопрос или ответившие в этот день. Для части перенесённых пользователей дата первого действия неизвестна.', reply_markup=menu())

@router.callback_query(F.data == 'adm:jobs')
async def recent_jobs(callback: CallbackQuery, pool, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    jobs = await pool.fetch('''SELECT b.id,b.category,b.status,b.created_at,
        COUNT(r.user_id) FILTER (WHERE r.status='sent') AS sent,
        COUNT(r.user_id) FILTER (WHERE r.status='failed') AS failed,
        COUNT(r.user_id) FILTER (WHERE r.status='unknown') AS unknown
        FROM broadcasts b LEFT JOIN broadcast_recipients r ON r.broadcast_id=b.id
        GROUP BY b.id ORDER BY b.created_at DESC LIMIT 10''')
    await callback.answer()
    if not jobs:
        await callback.message.answer('Рассылок пока нет.'); return
    for job in jobs:
        label = 'Реклама' if job['category'] == 'ads' else 'Сервисное уведомление'
        await callback.message.answer(f'{label} · {job["created_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")} · {job["status"]}\nОтправлено: {job["sent"]} · Ошибки: {job["failed"]} · Неизвестно: {job["unknown"]}', reply_markup=job_keyboard(job['id']))

@router.callback_query(F.data.in_({'adm:service', 'adm:ads'}))
async def compose_start(callback: CallbackQuery, state: FSMContext, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    category = callback.data.split(':')[1]
    await state.set_state(AdminFlow.text)
    await state.update_data(category=category)
    await callback.answer()
    await callback.message.answer(('Напишите текст рекламной рассылки. Она будет отправлена доступным пользователям бота.' if category=='ads' else
        'Напишите текст сервисного уведомления. Не используйте этот тип для рекламы.') +
        '\n\nТолько текст до 3000 символов. Затем покажу предпросмотр и количество получателей. /cancel — отмена.')

@router.message(AdminFlow.text)
async def compose_text(message: Message, state: FSMContext, pool, admin_ids):
    if not owner(message.from_user.id, admin_ids): return
    text = (message.text or '').strip()
    if not text or len(text.encode('utf-16-le')) // 2 > 3000:
        await message.answer('Нужен текст до 3000 символов. /cancel — отмена.'); return
    data = await state.get_data()
    category = data['category']
    count = await pool.fetchval('SELECT COUNT(*) FROM bot_users WHERE NOT blocked')
    job_id = secrets.token_urlsafe(12)
    await state.update_data(body=text, job_id=job_id)
    await state.set_state(AdminFlow.confirm)
    preview = format_message(category, text)
    await message.answer(f'Предпросмотр для {count} получателей (состав может измениться):\n\n{preview}',
        reply_markup=kb([('✅ Запустить рассылку',f'adm:send:{job_id}')], [('❌ Отменить',f'adm:discard:{job_id}')]))

def format_message(category, body):
    return ('📣 Реклама\n\n' if category == 'ads' else '🔔 Уведомление сервиса\n\n') + body + '\n\nЧтобы прекратить сообщения, остановите бота в Telegram.'

@router.callback_query(F.data.startswith(('adm:send:', 'adm:discard:')))
async def confirm(callback: CallbackQuery, state: FSMContext, pool, admin_ids, broadcast_wakeup):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    action, job_id = callback.data.split(':')[1:]
    data = await state.get_data()
    if await state.get_state() != AdminFlow.confirm.state or data.get('job_id') != job_id:
        await callback.answer('Предпросмотр устарел. Создайте его заново через /admin.', show_alert=True); return
    if action == 'discard':
        await state.clear(); await callback.answer('Отменено')
        await callback.message.answer('Рассылка отменена.'); return
    category = data['category']
    # Create job + snapshot atomically. Repeated confirmation cannot create a second job.
    async with pool.acquire() as con, con.transaction():
        inserted = await con.fetchval('''INSERT INTO broadcasts(id,admin_id,category,body) VALUES($1,$2,$3,$4)
             ON CONFLICT(id) DO NOTHING RETURNING true''', job_id, callback.from_user.id, category, data['body'])
        if inserted:
            await con.execute('''INSERT INTO broadcast_recipients(broadcast_id,user_id)
                SELECT $1,user_id FROM bot_users WHERE NOT blocked''', job_id)
        count = await con.fetchval('SELECT COUNT(*) FROM broadcast_recipients WHERE broadcast_id=$1', job_id)
    broadcast_wakeup.set()
    await state.clear()
    await callback.answer('Добавлено в очередь')
    await callback.message.answer(f'Рассылка добавлена в очередь. Получателей: {count}.', reply_markup=job_keyboard(job_id))

def job_keyboard(job_id):
    return kb([('📊 Статус',f'adm:status:{job_id}'),('⏹ Остановить',f'adm:stop:{job_id}')])

@router.callback_query(F.data.startswith(('adm:status:', 'adm:stop:')))
async def manage_job(callback: CallbackQuery, pool, admin_ids):
    if not owner(callback.from_user.id, admin_ids):
        await callback.answer('Нет доступа.', show_alert=True); return
    action, job_id = callback.data.split(':')[1:]
    job = await pool.fetchrow('SELECT * FROM broadcasts WHERE id=$1', job_id)
    if not job:
        await callback.answer('Рассылка не найдена.', show_alert=True); return
    if action=='stop':
        changed = await pool.fetchval("UPDATE broadcasts SET status='cancelled',completed_at=now() WHERE id=$1 AND status IN ('queued','running') RETURNING true", job_id)
        await callback.answer('Остановлена' if changed else 'Уже завершена')
    else:
        await callback.answer()
    job = await pool.fetchrow('SELECT * FROM broadcasts WHERE id=$1',job_id)
    counts = await pool.fetch('SELECT status,COUNT(*) AS n FROM broadcast_recipients WHERE broadcast_id=$1 GROUP BY status',job_id)
    c = {row['status']:row['n'] for row in counts}
    await callback.message.answer(f'Статус: {job["status"]}\nОтправлено: {c.get("sent",0)}\nОшибки: {c.get("failed",0)}\n'
        f'Пропущено: {c.get("skipped",0)}\nВ очереди: {c.get("pending",0)}\n'
        f'В процессе: {c.get("sending",0)}\nРезультат неизвестен: {c.get("unknown",0)}\n'
        'При остановке сообщение, уже отправляемое Telegram, может всё же прийти.', reply_markup=job_keyboard(job_id))

async def recover(pool):
    # Never automatically retry an uncertain send after process death; it may already have succeeded.
    await pool.execute("UPDATE broadcast_recipients SET status='unknown' WHERE status='sending'")

async def next_recipient(pool):
    async with pool.acquire() as con, con.transaction():
        job = await con.fetchrow("SELECT * FROM broadcasts WHERE status IN ('queued','running') ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1")
        if not job: return None
        await con.execute("UPDATE broadcasts SET status='running' WHERE id=$1 AND status='queued'",job['id'])
        recipient = await con.fetchrow("SELECT * FROM broadcast_recipients WHERE broadcast_id=$1 AND status='pending' ORDER BY user_id LIMIT 1 FOR UPDATE SKIP LOCKED", job['id'])
        if not recipient:
            await con.execute("UPDATE broadcasts SET status='completed',completed_at=now() WHERE id=$1 AND status='running'",job['id'])
            return None
        u = await con.fetchrow('SELECT blocked FROM bot_users WHERE user_id=$1', recipient['user_id'])
        eligible = u and not u['blocked']
        if not eligible:
            await con.execute("UPDATE broadcast_recipients SET status='skipped' WHERE broadcast_id=$1 AND user_id=$2",job['id'],recipient['user_id'])
            return None
        await con.execute("UPDATE broadcast_recipients SET status='sending' WHERE broadcast_id=$1 AND user_id=$2",job['id'],recipient['user_id'])
        return job, recipient['user_id']

async def broadcast_worker(bot: Bot, pool, broadcast_wakeup: asyncio.Event):
    """Drain durable queue on startup or explicit wake-up; never poll an empty DB."""
    needs_recovery = True
    broadcast_wakeup.set()
    while True:
        await broadcast_wakeup.wait()
        broadcast_wakeup.clear()
        try:
            if needs_recovery:
                await recover(pool)
                needs_recovery = False
            while True:
                item = await next_recipient(pool)
                if not item:
                    # next_recipient may also have just skipped a user or completed a job.
                    remaining = await pool.fetchval("SELECT EXISTS(SELECT 1 FROM broadcasts WHERE status IN ('queued','running'))")
                    if remaining:
                        continue
                    break
                job, uid = item
                eligible = await pool.fetchval('''SELECT (b.status='running' AND NOT u.blocked)
                     FROM broadcasts b CROSS JOIN bot_users u WHERE b.id=$1 AND u.user_id=$2''',job['id'],uid)
                if not eligible:
                    await pool.execute("UPDATE broadcast_recipients SET status='skipped' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                    continue
                try:
                    await bot.send_message(uid,format_message(job['category'],job['body']))
                except TelegramRetryAfter as e:
                    await pool.execute("UPDATE broadcast_recipients SET status='pending' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                    await asyncio.sleep(e.retry_after + 1)
                    continue
                except TelegramForbiddenError:
                    async with pool.acquire() as con, con.transaction():
                        await con.execute('UPDATE bot_users SET blocked=true WHERE user_id=$1',uid)
                        await con.execute("UPDATE broadcast_recipients SET status='failed' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                except TelegramBadRequest:
                    await pool.execute("UPDATE broadcast_recipients SET status='failed' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                except TelegramAPIError:
                    await pool.execute("UPDATE broadcast_recipients SET status='unknown' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                else:
                    await pool.execute("UPDATE broadcast_recipients SET status='sent' WHERE broadcast_id=$1 AND user_id=$2",job['id'],uid)
                await asyncio.sleep(0.07)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning('Broadcast worker error: %s', type(e).__name__)
            needs_recovery = True
            broadcast_wakeup.set()
            await asyncio.sleep(10)
