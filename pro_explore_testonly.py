"""Test-only Pro search and analytics UI. Never register in the production bot."""
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import pro_features

router = Router(name='pro_explore_test_only')
router.message.filter(F.chat.type == 'private')
router.callback_query.filter(F.message.chat.type == 'private')

class SearchFlow(StatesGroup):
    query = State()

async def allowed(pool, uid):
    try:
        await pro_features.require_pro(pool, uid)
        return True
    except pro_features.ProAccessRequired:
        return False

@router.message(Command('prosearch'))
async def start_search(message, state, pool):
    if not await allowed(pool, message.from_user.id):
        await message.answer('ТЕСТ: для поиска необходим активный Pro. /pro — сведения о подписке.')
        return
    await state.clear()
    await state.set_state(SearchFlow.query)
    await message.answer('ТЕСТ: отправьте слово или фразу для поиска среди ваших вопросов (2–100 символов). /cancel — отменить.')

@router.message(SearchFlow.query, F.text, ~F.text.startswith('/'))
async def search(message, state, pool):
    try:
        rows = await pro_features.search_questions(pool, message.from_user.id, message.text)
    except pro_features.ProAccessRequired:
        await state.clear()
        await message.answer('ТЕСТ: доступ Pro закончился. Поиск недоступен.')
        return
    except ValueError:
        await message.answer('Введите от 2 до 100 символов. /cancel — отменить.')
        return
    await state.clear()
    if not rows:
        await message.answer('ТЕСТ: совпадений не найдено. /prosearch — новый поиск.')
        return
    lines = ['ТЕСТ: последние совпадения (не более 10):']
    for row in rows:
        body = row['body'] or '(без текста)'
        preview = body[:140] + ('…' if len(body) > 140 else '')
        preview = preview.replace('\r', ' ').replace('\n', ' ')
        lines.append(f'\n❓ #{row["id"]}: {preview}')
    lines.append('\n/prosearch — новый поиск.')
    await message.answer('\n'.join(lines))

@router.message(Command('prostats'))
async def stats_menu(message, state, pool):
    if not await allowed(pool, message.from_user.id):
        await message.answer('ТЕСТ: для расширенной статистики необходим активный Pro. /pro — сведения о подписке.')
        return
    await state.clear()
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f'{days} дней', callback_data=f'prostats:{days}') for days in (7,30,90)]])
    await message.answer('ТЕСТ: выберите период для сравнения с предыдущим таким же периодом. Время расчёта — UTC.', reply_markup=markup)

@router.callback_query(F.data.startswith('prostats:'))
async def stats_result(callback, pool):
    try:
        days = int(callback.data.split(':', 1)[1])
        if days not in (7,30,90): raise ValueError
    except (ValueError, IndexError):
        await callback.answer('Некорректный период.', show_alert=True)
        return
    try:
        row = await pro_features.analytics(pool, callback.from_user.id, days)
    except pro_features.ProAccessRequired:
        await callback.answer('Доступ Pro закончился.', show_alert=True)
        return
    await callback.answer()
    def comparison(label, key):
        cur, prev = row[key+'_current'], row[key+'_previous']
        return f'{label}: {cur} (предыдущий период: {prev}; изменение: {cur-prev:+d})'
    await callback.message.answer('\n'.join([
        f'ТЕСТ: статистика за последние {days} дней (UTC):',
        comparison('Вопросы', 'questions'),
        comparison('Ответы', 'answers'),
        comparison('Публикации', 'published'),
        'Учитываются доставленные вопросы; ответы и публикации — по времени события.'
    ]))
