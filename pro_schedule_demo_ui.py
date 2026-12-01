"""Demo-only scheduling UI. No production subscription logic."""
from datetime import datetime, timezone, timedelta
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import pro_demo_only, pro_features, pro_schedule, pro_timezone

router=Router(name='pro_schedule_demo_only')
router.message.filter(F.chat.type=='private')
router.callback_query.filter(F.message.chat.type=='private')

class ScheduleFlow(StatesGroup):
    time=State()

def buttons(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d)] for t,d in rows])

async def demo_schedule(pool, creator_id, question_id, when):
    """Separate demo-only insert; never call or ship this as production access."""
    if not isinstance(when,datetime) or when.tzinfo is None or when.utcoffset() is None:
        raise ValueError('Некорректное время.')
    now=datetime.now(timezone.utc)
    when=when.astimezone(timezone.utc)
    if when <= now or when > now+timedelta(days=90):
        raise ValueError('Дата должна быть в будущем, но не позднее 90 дней.')
    async with pool.acquire() as con, con.transaction():
        await pro_demo_only.demo_access(con,creator_id)
        q=await con.fetchrow('''SELECT q.id,c.channel_id FROM questions q JOIN creators c ON c.user_id=q.creator_id
            WHERE q.id=$1 AND q.creator_id=$2 AND q.answer_kind IS NOT NULL AND q.delivery_status='sent'
            AND q.published_answer_message_id IS NULL AND q.published_at IS NULL FOR UPDATE OF q''',question_id,creator_id)
        if not q or not q['channel_id']:
            raise ValueError('Вопрос недоступен, уже опубликован или канал не подключён.')
        return await con.fetchrow('''INSERT INTO pro_test_scheduled_posts(creator_id,question_id,channel_id,scheduled_at)
            VALUES($1,$2,$3,$4) ON CONFLICT(question_id) WHERE state='pending' DO NOTHING RETURNING *''',creator_id,question_id,q['channel_id'],when)

@router.message(Command('plan'))
async def plan(message,state,pool):
    try: await pro_demo_only.demo_access(pool,message.from_user.id)
    except pro_features.ProAccessRequired:
        await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    await state.clear()
    items=await pool.fetch('''SELECT q.id,q.body FROM questions q JOIN creators c ON c.user_id=q.creator_id
        WHERE q.creator_id=$1 AND c.channel_id IS NOT NULL AND q.delivery_status='sent' AND q.answer_kind IS NOT NULL
        AND q.published_answer_message_id IS NULL AND q.published_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM pro_test_scheduled_posts p WHERE p.question_id=q.id AND p.state='pending')
        ORDER BY q.id DESC LIMIT 10''',message.from_user.id)
    if not items:
        await message.answer('ТЕСТ: нет доступных отвеченных вопросов или не подключён канал. Подключите тестовый канал через /start.'); return
    options=[]
    for row in items:
        title=(row['body'] or '(без текста)').replace('\n',' ').replace('\r',' ')[:45]
        options.append((f'#{row["id"]}: {title}',f'plansel:{row["id"]}'))
    await message.answer('ТЕСТ: выберите отвеченный вопрос для публикации:',reply_markup=buttons(options))

@router.callback_query(F.data.startswith('plansel:'))
async def select(callback,state,pool):
    try: qid=int(callback.data.split(':',1)[1])
    except (ValueError,IndexError): await callback.answer('Некорректная кнопка.',show_alert=True); return
    row=await pool.fetchrow('''SELECT q.id FROM questions q JOIN creators c ON c.user_id=q.creator_id
      WHERE q.id=$1 AND q.creator_id=$2 AND c.channel_id IS NOT NULL AND q.delivery_status='sent'
      AND q.answer_kind IS NOT NULL AND q.published_answer_message_id IS NULL AND q.published_at IS NULL''',qid,callback.from_user.id)
    if not row: await callback.answer('Вопрос недоступен.',show_alert=True); return
    zone=await pro_timezone.get_timezone(pool,callback.from_user.id)
    await state.clear(); await state.set_state(ScheduleFlow.time); await state.update_data(question_id=qid)
    await callback.answer()
    await callback.message.answer(f'ТЕСТ: отправьте дату и время для вопроса #{qid} в формате ДД.ММ.ГГГГ ЧЧ:ММ. Часовой пояс: {zone}. /timezone — изменить, /cancel — отменить.')

@router.message(ScheduleFlow.time,F.text,~F.text.startswith('/'))
async def set_time(message,state,pool,schedule_wakeup):
    data=await state.get_data(); qid=data.get('question_id')
    if not qid:
        await state.clear(); await message.answer('ТЕСТ: выберите вопрос заново через /plan.'); return
    try:
        zone=await pro_timezone.get_timezone(pool,message.from_user.id)
        when=pro_timezone.local_to_utc(message.text.strip(),zone)
        row=await demo_schedule(pool,message.from_user.id,qid,when)
    except pro_features.ProAccessRequired:
        await state.clear(); await message.answer('ТЕСТ: доступ недоступен.'); return
    except ValueError as e:
        await message.answer(f'ТЕСТ: {e} Попробуйте ещё раз или /cancel.'); return
    await state.clear()
    if not row: await message.answer('ТЕСТ: этот вопрос уже запланирован. /plans — список.'); return
    schedule_wakeup.set()
    await message.answer(f'ТЕСТ: вопрос #{qid} запланирован на {message.text.strip()} ({zone}). /plans — проверить или отменить.')

@router.message(Command('timezone'))
async def timezone_menu(message,state,pool):
    try: await pro_demo_only.demo_access(pool,message.from_user.id)
    except pro_features.ProAccessRequired: await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    current=await pro_timezone.get_timezone(pool,message.from_user.id)
    await message.answer(f'ТЕСТ: текущий часовой пояс — {current}. Выберите город:',reply_markup=buttons([(name,f'demo_tz:{i}') for i,(name,_) in enumerate(pro_timezone.PRESETS)]))

@router.callback_query(F.data.startswith('demo_tz:'))
async def timezone_select(callback,pool):
    try:
        i=int(callback.data.split(':',1)[1])
        if i<0: raise ValueError
        name,zone=pro_timezone.PRESETS[i]
    except (IndexError,ValueError): await callback.answer('Некорректный часовой пояс.',show_alert=True); return
    try: await pro_timezone.set_timezone(pool,callback.from_user.id,zone)
    except pro_features.ProAccessRequired: await callback.answer('Нужен тестовый подарочный Pro.',show_alert=True); return
    await callback.answer(); await callback.message.answer(f'ТЕСТ: выбран {name} — {zone}.')

@router.message(Command('plans'))
async def list_plans(message,pool):
    rows=await pool.fetch('''SELECT id,question_id,scheduled_at,state FROM pro_test_scheduled_posts
       WHERE creator_id=$1 ORDER BY id DESC LIMIT 10''',message.from_user.id)
    if not rows: await message.answer('ТЕСТ: запланированных публикаций пока нет.'); return
    zone=pro_timezone.valid_zone(await pro_timezone.get_timezone(pool,message.from_user.id))
    names={'pending':'ожидает','sent':'опубликован','cancelled':'отменён','sending':'отправляется','failed':'ошибка','unknown':'результат неизвестен — проверьте канал','skipped':'пропущен'}
    lines=['ТЕСТ: последние публикации:']; opts=[]
    for row in rows:
        local=row['scheduled_at'].astimezone(zone).strftime('%d.%m.%Y %H:%M')
        lines.append(f'#{row["id"]}: вопрос #{row["question_id"]} — {local}, {names.get(row["state"],"неизвестный статус")}')
        if row['state']=='pending': opts.append((f'Отменить #{row["id"]}',f'plancancel:{row["id"]}'))
    await message.answer('\n'.join(lines),reply_markup=buttons(opts) if opts else None)

@router.callback_query(F.data.startswith('plancancel:'))
async def cancel_plan(callback,pool,schedule_wakeup):
    try: pid=int(callback.data.split(':',1)[1])
    except (IndexError,ValueError): await callback.answer('Некорректная кнопка.',show_alert=True); return
    ok=await pro_schedule.cancel(pool,callback.from_user.id,pid)
    schedule_wakeup.set()
    await callback.answer('Публикация отменена.' if ok else 'Уже отправляется или недоступна.',show_alert=True)
