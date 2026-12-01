"""TEST ONLY owner-only gift confirmation. Not registered in production."""
import secrets
from aiogram import F,Router
from aiogram.filters import Command,CommandObject
from aiogram.fsm.state import State,StatesGroup
from aiogram.types import InlineKeyboardButton,InlineKeyboardMarkup
import pro_access_grants

router=Router(name='pro_grant_test_only')
router.message.filter(F.chat.type=='private')
router.callback_query.filter(F.message.chat.type=='private')
class GrantFlow(StatesGroup):
    confirm=State()

@router.message(Command('grantpro'))
async def grant_prompt(message,command:CommandObject,state,pool,admin_ids):
    if message.from_user.id not in admin_ids:
        await message.answer('Команда доступна только администратору.');return
    try:
        raw=(command.args or '').split()
        if len(raw)!=2 or not all(s.isascii() and s.isdigit() for s in raw): raise ValueError
        creator_id,days=map(int,raw)
        if not 0<creator_id<2**63 or not 1<=days<=pro_access_grants.MAX_DAYS: raise ValueError
    except ValueError:
        await message.answer('ТЕСТ: формат /grantpro ID дни. Пример: /grantpro 123456789 30');return
    if not await pool.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)',creator_id):
        await message.answer('ТЕСТ: креатор не найден. Он должен сначала отправить /start.');return
    await state.clear();await state.set_state(GrantFlow.confirm)
    grant_id=secrets.token_urlsafe(24)
    await state.update_data(grant_id=grant_id,creator_id=creator_id,days=days)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Подтвердить выдачу',callback_data='gtc:'+grant_id)],[InlineKeyboardButton(text='Отмена',callback_data='gtx:'+grant_id)]])
    await message.answer(f'ТЕСТ: выдать Pro креатору {creator_id} на {days} дн.?\nПовторная выдача прибавляет дни к действующему подарку. Оплаченная подписка и её автопродление не меняются.',reply_markup=kb)

@router.callback_query(F.data.startswith('gtx:'))
async def cancel(callback,state,admin_ids):
    if callback.from_user.id not in admin_ids: await callback.answer('Нет доступа.',show_alert=True);return
    data=await state.get_data()
    if callback.data[4:]!=data.get('grant_id'):
        await callback.answer('Подтверждение устарело.',show_alert=True);return
    await state.clear();await callback.answer('Отменено.')

@router.callback_query(F.data.startswith('gtc:'))
async def confirm(callback,state,pool,admin_ids):
    if callback.from_user.id not in admin_ids: await callback.answer('Нет доступа.',show_alert=True);return
    if await state.get_state()!=GrantFlow.confirm.state:
        await callback.answer('Подтверждение устарело.',show_alert=True);return
    data=await state.get_data()
    if callback.data[4:]!=data.get('grant_id'):
        await callback.answer('Подтверждение устарело.',show_alert=True);return
    if not all(k in data for k in ('grant_id','creator_id','days')):
        await state.clear();await callback.answer('Данные устарели.',show_alert=True);return
    try:
        expiry,created=await pro_access_grants.grant(pool,callback.from_user.id,admin_ids,data['creator_id'],data['days'],data['grant_id'])
    except (PermissionError,pro_access_grants.GrantError):
        await callback.answer('Выдача не выполнена. Проверьте данные.',show_alert=True);return
    await state.clear();await callback.answer()
    await callback.message.answer(f'ТЕСТ: подарочный Pro действует до {expiry:%d.%m.%Y %H:%M} UTC. '+('Выдача сохранена.' if created else 'Этот запрос уже выполнен.'))

@router.message(Command('prostatus'))
async def status(message,pool):
    row=await pro_access_grants.access(pool,message.from_user.id)
    def fmt(v): return v.strftime('%d.%m.%Y %H:%M UTC') if v else 'нет'
    await message.answer(f'ТЕСТ: оплаченный Pro: {fmt(row["paid_until"])}\nПодарочный Pro: {fmt(row["gift_until"])}\nСтатус автопродления здесь не проверяется. /procancel — управление продлением.')
