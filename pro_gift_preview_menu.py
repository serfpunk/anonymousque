"""ONLY isolated test Telegram and test DB: Pro menu with test-only payments."""
from types import SimpleNamespace
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import pro_access_grants, pro_explore_testonly, pro_schedule_demo_ui, pro_style_demo, pro_billing_testonly

router=Router(name='pro_gift_preview_menu')
router.message.filter(F.chat.type=='private')
router.callback_query.filter(F.message.chat.type=='private')

def menu():
    rows=[ [('💳 150 звёзд в месяц','pg:billing'),('⏹ О продлении','pg:cancel')],
           [('🔎 Поиск','pg:search'),('📈 Статистика','pg:stats')],
           [('🗓 Планирование','pg:plan'),('📋 Планы','pg:plans')],
           [('🎨 Стиль','pg:style'),('✍️ Подпись','pg:signature')],
           [('🕒 Часовой пояс','pg:timezone'),('↩️ Главное меню','menu:home')] ]
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])

async def display(message,uid,pool):
    access=await pro_access_grants.access(pool,uid)
    def fmt(v): return v.strftime('%d.%m.%Y %H:%M UTC') if v else 'нет'
    await message.answer('Creator Pro\nОплаченный доступ до: '+fmt(access['paid_until'])+
       '\nПодарочный доступ до: '+fmt(access['gift_until'])+
       '\nПодписка: 150 звёзд каждые 30 дней. Продление отменяется, уже оплаченные дни остаются.',reply_markup=menu())

@router.message(Command('pro'))
async def command(message,state,pool):
    await state.clear()
    await display(message,message.from_user.id,pool)

@router.callback_query(F.data.startswith('pg:'))
async def navigation(cb,state,pool):
    uid=cb.from_user.id
    action=cb.data[3:]
    if action not in {'open','search','stats','plan','plans','style','signature','timezone','billing','cancel'}:
        await cb.answer('Неизвестная кнопка.',show_alert=True); return
    await cb.answer()
    msg=SimpleNamespace(from_user=cb.from_user,chat=cb.message.chat,answer=cb.message.answer)
    if action=='open':
        await state.clear(); await display(cb.message,uid,pool)
    elif action=='billing': await pro_billing_testonly.show_test(msg,pool)
    elif action=='cancel': await pro_billing_testonly.cancel_prompt(msg,pool,state)
    elif action=='search': await pro_explore_testonly.start_search(msg,state,pool)
    elif action=='stats': await pro_explore_testonly.stats_menu(msg,state,pool)
    elif action=='plan': await pro_schedule_demo_ui.plan(msg,state,pool)
    elif action=='plans': await pro_schedule_demo_ui.list_plans(msg,pool)
    elif action=='style': await pro_style_demo.show_styles(msg,state,pool)
    elif action=='signature': await pro_style_demo.signature_start(msg,state,pool)
    elif action=='timezone': await pro_schedule_demo_ui.timezone_menu(msg,state,pool)
