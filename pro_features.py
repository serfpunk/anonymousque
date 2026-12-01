"""Creator Pro features: isolated draft, not connected to the production bot."""
import html
from urllib.parse import quote

STYLE_NAMES = {
    'quote': '💬 Цитата',
    'classic': '📝 Классика',
    'feature': '✦ Вопрос дня',
    'dialogue': '💭 Диалог',
    'letter': '💌 Письмо',
    'minimal': '◻️ Минимализм',
    'magazine': '📰 Журнал',
    'spotlight': '🌟 В центре внимания',
}

class ProAccessRequired(Exception):
    pass

async def require_pro(pool, creator_id):
    # Fail closed if the isolated test runner did not inject test-gift access.
    raise ProAccessRequired('Test gift access is not configured')

async def search_questions(pool, creator_id, query, offset=0):
    """Search only the creator's delivered questions, treating %, _ literally."""
    await require_pro(pool, creator_id)
    query = query.strip()
    if not 2 <= len(query) <= 100 or not isinstance(offset,int) or not 0 <= offset <= 100000:
        raise ValueError('Query must be 2–100 characters; offset must be non-negative')
    return await pool.fetch('''SELECT id,kind,body,created_at,answer_kind,answer_body,legacy_answered,skipped
        FROM questions WHERE creator_id=$1 AND delivery_status='sent' AND strpos(lower(body),lower($2))>0
        ORDER BY id DESC LIMIT 10 OFFSET $3''',creator_id,query,offset)

async def analytics(pool, creator_id, days):
    """UTC rolling windows of equal length, by question creation and answer times."""
    await require_pro(pool, creator_id)
    if days not in (7,30,90):
        raise ValueError('Supported periods: 7, 30, 90 days')
    return await pool.fetchrow('''SELECT
      count(*) FILTER(WHERE created_at>=now()-$2*interval '1 day') AS questions_current,
      count(*) FILTER(WHERE created_at>=now()-2*$2*interval '1 day' AND created_at<now()-$2*interval '1 day') AS questions_previous,
      count(*) FILTER(WHERE answered_at>=now()-$2*interval '1 day') AS answers_current,
      count(*) FILTER(WHERE answered_at>=now()-2*$2*interval '1 day' AND answered_at<now()-$2*interval '1 day') AS answers_previous,
      count(*) FILTER(WHERE published_at>=now()-$2*interval '1 day') AS published_current,
      count(*) FILTER(WHERE published_at>=now()-2*$2*interval '1 day' AND published_at<now()-$2*interval '1 day') AS published_previous
      FROM questions WHERE creator_id=$1 AND delivery_status='sent' ''',creator_id,days)

def render_text_post(question, answer, username, code, style='quote', signature=''):
    """Return one Telegram HTML message or None when not safely representable."""
    if style not in STYLE_NAMES or not username or not code:
        raise ValueError('Unsupported style or missing link')
    if len(signature.encode('utf-16-le')) // 2 > 100:
        raise ValueError('Signature is too long')
    question, answer = question or '', answer or ''
    q, a, sig = map(html.escape, (question, answer, signature))
    link = f'https://t.me/{quote(username,safe="")}?start={quote(code,safe="")}'
    if style == 'quote':
        body = f'❓ <b>Анонимный вопрос:</b>\n<blockquote>{q}</blockquote>\n\n💬 <b>Ответ:</b>\n{a}'
        plain = f'❓ Анонимный вопрос:\n{question}\n\n💬 Ответ:\n{answer}'
        label = 'Задать анонимный вопрос'
    elif style == 'classic':
        body = f'❓ <b>Вопрос:</b>\n{q}\n\n💬 <b>Ответ:</b>\n{a}'
        plain = f'❓ Вопрос:\n{question}\n\n💬 Ответ:\n{answer}'
        label = 'Задать анонимный вопрос'
    elif style == 'feature':
        body = f'✦ <b>ВОПРОС ДНЯ</b>\n\n<blockquote>{q}</blockquote>\n\n✦ <b>МОЙ ОТВЕТ</b>\n\n{a}'
        plain = f'✦ ВОПРОС ДНЯ\n\n{question}\n\n✦ МОЙ ОТВЕТ\n\n{answer}'
        label = 'Отправить свой вопрос'
    else:
        # Fixed templates only: user-provided text is always HTML-escaped.
        designs = {
            'dialogue': ('💭 ВОПРОС', '💬 ОТВЕТ', '──────────────', 'Продолжить диалог', True),
            'letter': ('💌 ПИСЬМО КРЕАТОРУ', '✍️ ОТВЕТ', '♡  ♡  ♡', 'Написать своё письмо', True),
            'minimal': ('ВОПРОС', 'ОТВЕТ', '· · ·', 'Задать вопрос', False),
            'magazine': ('📰 ВОПРОС ОТ ПОДПИСЧИКА', '🎙 КРЕАТОР ОТВЕЧАЕТ', '━━━━  ✦  ━━━━', 'Отправить вопрос', True),
            'spotlight': ('🌟 В ЦЕНТРЕ ВНИМАНИЯ', '✨ МОЙ ОТВЕТ', '✧  ✧  ✧', 'Задать свой вопрос', True),
        }
        q_heading, a_heading, divider, label, use_quote = designs[style]
        q_html = f'<blockquote>{q}</blockquote>' if use_quote else q
        body = f'<b>{q_heading}</b>\n\n{q_html}\n\n<b>{a_heading}</b>\n\n{a}'
        plain = f'{q_heading}\n\n{question}\n\n{a_heading}\n\n{answer}'
    if sig:
        body += f'\n\n{sig}'
        plain += f'\n\n{signature}'
    if style == 'feature':
        body += '\n\n━━━━━━━━━━━━━━\n💌 '
        plain += '\n\n━━━━━━━━━━━━━━\n💌 '
    elif style in ('dialogue', 'letter', 'minimal', 'magazine', 'spotlight'):
        body += f'\n\n{divider}\n'
        plain += f'\n\n{divider}\n'
    else:
        body += '\n\n'
        plain += '\n\n'
    body += f'<a href="{html.escape(link,quote=True)}">{label}</a>'
    plain += label
    return body if len(plain.encode('utf-16-le')) // 2 <= 4096 else None
