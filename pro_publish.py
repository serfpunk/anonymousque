"""TEST-ONLY scheduled publisher; not registered with the running bot."""
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, LinkPreviewOptions
import db

async def publish_scheduled(bot, pool, creator_id, question_id, channel_id, helpers):
    """Uses the existing DB publication claim. Unknown sends are never retried here."""
    q=await db.question(pool,question_id,creator_id)
    creator=await db.creator(pool,creator_id)
    if not q or not creator or creator['channel_id'] != channel_id:
        return 'skipped'
    if q['published_answer_message_id']:
        return 'skipped'
    if not q['answer_kind'] or (q['published_channel_id'] and q['published_channel_id']!=channel_id):
        return 'failed'
    try:
        await helpers.verify_channel(bot,channel_id,creator_id)
    except (TelegramAPIError,ValueError):
        return 'failed'
    q=await db.claim_publish(pool,question_id,creator_id)
    if not q:
        # A concurrent manual publication could be in progress; don't retry blindly.
        return 'unknown'
    try:
        post=None
        if not q['published_question_message_id'] and q['kind']=='text' and q['answer_kind']=='text':
            me=await bot.get_me()
            if me.username:
                post=helpers.combined_post(q['body'],q['answer_body'],me.username,creator['public_code'])
        if post is not None:
            msg=await bot.send_message(channel_id,post,parse_mode='HTML',link_preview_options=LinkPreviewOptions(is_disabled=True))
            await pool.execute('''UPDATE questions SET published_channel_id=$3,published_question_message_id=$4,
                published_answer_message_id=$4,published_at=now(),publish_claimed_at=NULL WHERE id=$1 AND creator_id=$2''',question_id,creator_id,channel_id,msg.message_id)
        else:
            me=await bot.get_me()
            link_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Задать анонимный вопрос',url=helpers.question_link(me.username,creator['public_code']))]]) if me.username else None
            footer=helpers.question_footer(me.username,creator['public_code']) if me.username else None
            if not q['published_question_message_id']:
                qm=await helpers.send_item(bot,channel_id,q['kind'],q['file_id'],q['body'],f'❓ Анонимный вопрос #{question_id}',link_markup,footer=footer)
                await pool.execute('UPDATE questions SET published_channel_id=$3,published_question_message_id=$4 WHERE id=$1 AND creator_id=$2',question_id,creator_id,channel_id,qm.message_id)
            am=await helpers.send_item(bot,channel_id,q['answer_kind'],q['answer_file_id'],q['answer_body'] or '',f'💬 Ответ на вопрос #{question_id}',link_markup)
            await pool.execute('UPDATE questions SET published_answer_message_id=$3,published_at=now(),publish_claimed_at=NULL WHERE id=$1 AND creator_id=$2',question_id,creator_id,am.message_id)
    except Exception:
        # Could have succeeded remotely; don't retry automatically.
        return 'unknown'
    return 'sent'
