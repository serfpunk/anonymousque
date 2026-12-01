"""Test-only access and synthetic data. Never deploy to a real bot/database."""
from aiogram import F, Router
from aiogram.filters import Command
import pro_features

router=Router(name='pro_demo_only')
router.message.filter(F.chat.type=='private')

async def demo_access(pool, user_id):
    # No payment, no subscription or ledger entries are created.
    if not await pool.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)', user_id):
        raise pro_features.ProAccessRequired('Start the test bot first')

@router.message(Command('demo_data'))
async def demo_data(message, pool):
    uid=message.from_user.id
    async with pool.acquire() as con, con.transaction():
        await con.execute('SELECT pg_advisory_xact_lock($1::bigint)',uid)
        if not await con.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=$1)',uid):
            await message.answer('ТЕСТ: сначала отправьте /start.')
            return
        created=await con.fetchval('INSERT INTO pro_demo_seed(creator_id) VALUES($1) ON CONFLICT DO NOTHING RETURNING true',uid)
        if created:
            await con.execute('''INSERT INTO questions
                (asker_id,creator_id,kind,body,answer_kind,answer_body,delivery_status,answered_at,published_at,created_at)
                VALUES (0,$1,'text','ТЕСТ: Какой кофе ты любишь?','text','ТЕСТ: Капучино','sent',now()-interval '1 day',now()-interval '1 day',now()-interval '2 days'),
                       (0,$1,'text','ТЕСТ: Как начался твой канал?','text','ТЕСТ: С увлечения','sent',now()-interval '8 days',NULL,now()-interval '9 days')''',uid)
    await message.answer('ТЕСТ: вымышленные вопросы добавлены.' if created else 'ТЕСТ: вымышленные вопросы уже были добавлены. Дубликаты не созданы.')

SCHEMA='CREATE TABLE IF NOT EXISTS pro_demo_seed (creator_id BIGINT PRIMARY KEY)'
