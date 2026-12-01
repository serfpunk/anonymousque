"""Test-only post styling UI and publisher. Never deploy this in production."""
from types import SimpleNamespace
from aiogram import F,Router
from aiogram.filters import Command
from aiogram.fsm.state import State,StatesGroup
from aiogram.types import InlineKeyboardButton,InlineKeyboardMarkup,LinkPreviewOptions
import db,main,pro_demo_only,pro_features,pro_publish

SCHEMA='''CREATE TABLE IF NOT EXISTS pro_demo_post_styles (
    creator_id BIGINT PRIMARY KEY REFERENCES creators(user_id),
    style TEXT NOT NULL DEFAULT 'quote' CHECK (style IN ('quote','classic','feature','dialogue','letter','minimal','magazine','spotlight')),
    signature TEXT NOT NULL DEFAULT ''
);
ALTER TABLE pro_demo_post_styles DROP CONSTRAINT IF EXISTS pro_demo_post_styles_style_check;
ALTER TABLE pro_demo_post_styles ADD CONSTRAINT pro_demo_post_styles_style_check CHECK (style IN ('quote','classic','feature','dialogue','letter','minimal','magazine','spotlight'));'''
router=Router(name='pro_style_demo_only')
router.message.filter(F.chat.type=='private')
router.callback_query.filter(F.message.chat.type=='private')
class SignatureFlow(StatesGroup):
    text=State()

async def style_for(pool,uid):
    row=await pool.fetchrow('SELECT style,signature FROM pro_demo_post_styles WHERE creator_id=$1',uid)
    return (row['style'],row['signature']) if row else ('quote','')

async def set_style(pool,uid,style):
    if style not in pro_features.STYLE_NAMES: raise ValueError('Unknown style')
    await pool.execute('''INSERT INTO pro_demo_post_styles (creator_id,style) VALUES ($1,$2)
        ON CONFLICT (creator_id) DO UPDATE SET style=EXCLUDED.style''',uid,style)

async def set_signature(pool,uid,text):
    if not isinstance(text,str) or len(text.encode('utf-16-le'))//2>100:
        raise ValueError('Подпись не должна превышать 100 символов.')
    await pool.execute('''INSERT INTO pro_demo_post_styles (creator_id,signature) VALUES ($1,$2)
        ON CONFLICT (creator_id) DO UPDATE SET signature=EXCLUDED.signature''',uid,text)

async def demo_allowed(pool,uid):
    try: await pro_demo_only.demo_access(pool,uid); return True
    except pro_features.ProAccessRequired: return False

@router.message(Command('poststyle'))
async def show_styles(message,state,pool):
    if not await demo_allowed(pool,message.from_user.id):
        await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    await state.clear()
    style,signature=await style_for(pool,message.from_user.id)
    label=pro_features.STYLE_NAMES[style]
    items=list(pro_features.STYLE_NAMES.items())
    rows=[[InlineKeyboardButton(text=label,callback_data='dstyle:'+key) for key,label in items[i:i+2]] for i in range(0,len(items),2)]
    rows.append([InlineKeyboardButton(text='👀 Предпросмотр',callback_data='dstyle:preview')])
    markup=InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer(f'ТЕСТ: оформление текстовых постов\nСтиль: {label}\nПодпись: {signature or "нет"}\n\n/signature — изменить подпись; /clearsignature — убрать. Фото, видео, голосовые и длинные посты пока публикуются без шаблона и подписи.',reply_markup=markup)

@router.callback_query(F.data.in_({'dstyle:'+style for style in pro_features.STYLE_NAMES}))
async def change_style(callback,pool):
    if not await demo_allowed(pool,callback.from_user.id):
        await callback.answer('Нужен тестовый подарочный Pro.',show_alert=True); return
    style=callback.data.split(':',1)[1]
    await set_style(pool,callback.from_user.id,style)
    await callback.answer('Стиль сохранён.')
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='👀 Предпросмотр',callback_data='dstyle:preview')]])
    await callback.message.answer(f'ТЕСТ: стиль «{pro_features.STYLE_NAMES[style]}» сохранён. Для выбора другого отправьте /poststyle.',reply_markup=markup)

@router.message(Command('signature'))
async def signature_start(message,state,pool):
    if not await demo_allowed(pool,message.from_user.id):
        await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    await state.clear(); await state.set_state(SignatureFlow.text)
    await message.answer('ТЕСТ: отправьте подпись до 100 символов. /cancel — отмена; /clearsignature — убрать подпись.')

@router.message(SignatureFlow.text,F.text,~F.text.startswith('/'))
async def signature_save(message,state,pool):
    if not await demo_allowed(pool,message.from_user.id):
        await state.clear(); await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    text=message.text.strip()
    if not text:
        await message.answer('ТЕСТ: подпись не может быть пустой. /clearsignature — убрать.'); return
    try: await set_signature(pool,message.from_user.id,text)
    except ValueError:
        await message.answer('ТЕСТ: подпись слишком длинная. Отправьте не более 100 символов.'); return
    await state.clear(); await message.answer('ТЕСТ: подпись сохранена. /poststyle — предпросмотр.')

@router.message(Command('clearsignature'))
async def clear_signature(message,state,pool):
    if not await demo_allowed(pool,message.from_user.id):
        await message.answer('ТЕСТ: нужен активный тестовый подарочный Pro.'); return
    await set_signature(pool,message.from_user.id,''); await state.clear()
    await message.answer('ТЕСТ: подпись удалена. /poststyle — настройки.')

@router.callback_query(F.data=='dstyle:preview')
async def preview(callback,bot,pool):
    if not await demo_allowed(pool,callback.from_user.id):
        await callback.answer('Нужен тестовый подарочный Pro.',show_alert=True); return
    creator=await db.creator(pool,callback.from_user.id)
    me=await bot.get_me()
    if not creator or not me.username:
        await callback.answer('Не удалось создать предпросмотр.',show_alert=True); return
    style,sig=await style_for(pool,callback.from_user.id)
    post=pro_features.render_text_post('Какой кофе ты любишь?','Капучино ☕',me.username,creator['public_code'],style,sig)
    await callback.answer()
    await callback.message.answer('ТЕСТ: пример оформления. Это сообщение не опубликовано в канале.')
    await callback.message.answer(post,parse_mode='HTML',link_preview_options=LinkPreviewOptions(is_disabled=True))

async def publish_styled(bot,pool,creator_id,question_id,channel_id):
    style,sig=await style_for(pool,creator_id)
    # Scope styling to this call, never patch the global publication function.
    def render(q,a,username,code):
        return pro_features.render_text_post(q,a,username,code,style,sig)
    helpers=SimpleNamespace(verify_channel=main.verify_channel,combined_post=render,send_item=main.send_item,question_link=main.question_link,question_footer=main.question_footer)
    return await pro_publish.publish_scheduled(bot,pool,creator_id,question_id,channel_id,helpers)

@router.callback_query(F.data.startswith('publish:'))
async def publish_now(callback,bot,pool):
    try: qid=int(callback.data.split(':',1)[1])
    except (ValueError,IndexError): await callback.answer('Некорректная кнопка.',show_alert=True); return
    if not await demo_allowed(pool,callback.from_user.id):
        return await main.publish(callback,bot,pool)
    creator=await db.creator(pool,callback.from_user.id)
    question=await db.question(pool,qid,callback.from_user.id)
    if not question or not creator or not creator['channel_id']:
        await callback.answer('Вопрос недоступен или канал не подключён.',show_alert=True); return
    if question['published_answer_message_id']:
        await callback.answer('Ответ уже опубликован.',show_alert=True); return
    await callback.answer()
    status=await publish_styled(bot,pool,callback.from_user.id,qid,creator['channel_id'])
    messages={'sent':'ТЕСТ: вопрос и ответ опубликованы в тестовом канале.',
              'failed':'ТЕСТ: не удалось опубликовать. Проверьте права бота и канал.',
              'skipped':'ТЕСТ: вопрос недоступен или уже опубликован.',
              'unknown':'ТЕСТ: результат отправки неизвестен. Проверьте канал перед повтором.'}
    await callback.message.answer(messages.get(status,messages['unknown']))
