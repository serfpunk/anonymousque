import os
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import asyncpg
import admin
import db
import main

@unittest.skipUnless(os.getenv('TEST_DATABASE_URL'), 'Set TEST_DATABASE_URL for integration test')
class HistoryGrowthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = 'history_' + uuid.uuid4().hex
        self.conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        await self.conn.execute(f'CREATE SCHEMA "{self.schema}"')
        self.pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], server_settings={'search_path':self.schema})
        await self.pool.execute(db.SCHEMA)
        await db.register(self.pool, 10)
        self.bot = NS(send_message=AsyncMock(), send_photo=AsyncMock(), send_voice=AsyncMock(), send_video=AsyncMock())
        self.message = NS(answer=AsyncMock())

    async def asyncTearDown(self):
        await self.pool.close()
        await self.conn.execute(f'DROP SCHEMA "{self.schema}" CASCADE')
        await self.conn.close()

    async def add_question(self, asker, body, status='sent', **values):
        row = await self.pool.fetchrow("INSERT INTO questions(asker_id,creator_id,kind,body,delivery_status) VALUES($1,10,'text',$2,$3) RETURNING id", asker,body,status)
        if values:
            await self.pool.execute('UPDATE questions SET answer_kind=$2, answer_body=$3, answer_delivery_status=$4 WHERE id=$1', row['id'], values.get('answer_kind'), values.get('answer_body'), values.get('answer_status','pending'))
        return row['id']

    async def test_history_ownership_and_pagination(self):
        await self.add_question(20, 'earlier')
        await self.add_question(21, 'private-other')
        await self.add_question(20, 'latest')
        await self.add_question(20, 'not-delivered', 'failed')
        await main.show_history(self.message, 20, 0, self.bot, self.pool)
        rendered = self.bot.send_message.await_args.args[1]
        self.assertIn('latest', rendered); self.assertIn('1/2', rendered)
        self.assertNotIn('private-other', rendered); self.assertNotIn('not-delivered', rendered)
        await main.show_history(self.message, 20, 1, self.bot, self.pool)
        self.assertIn('earlier', self.bot.send_message.await_args.args[1])
        await main.show_history(self.message, 22, 0, self.bot, self.pool)
        self.assertIn('ещё не отправили', self.message.answer.await_args.args[0])

    async def test_answer_hidden_until_delivered(self):
        qid = await self.add_question(20, 'question', answer_kind='text', answer_body='private answer', answer_status='failed')
        await main.show_history(self.message, 20, 0, self.bot, self.pool)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertNotIn('private answer', self.bot.send_message.await_args.args[1])
        await self.pool.execute("UPDATE questions SET answer_delivery_status='sent' WHERE id=$1", qid)
        self.bot.send_message.reset_mock()
        await main.show_history(self.message, 20, 0, self.bot, self.pool)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn('private answer', self.bot.send_message.await_args.args[1])

    async def test_media_and_legacy_answer(self):
        qid = await self.add_question(20, 'caption')
        await self.pool.execute("UPDATE questions SET kind='photo',file_id='photo',legacy_answered=true WHERE id=$1", qid)
        await main.show_history(self.message, 20, 0, self.bot, self.pool)
        self.assertEqual(self.bot.send_photo.await_args.args, (20, 'photo'))
        self.assertIn('текст ответа не сохранился', self.bot.send_photo.await_args.kwargs['caption'])

    async def test_growth_authorization_and_counts(self):
        await self.add_question(20, 'q')
        await self.pool.execute("INSERT INTO bot_users(user_id, first_seen) VALUES(20,now())")
        callback=NS(from_user=NS(id=99),answer=AsyncMock(),message=NS(answer=AsyncMock()))
        await admin.growth(callback,self.pool,frozenset({10}))
        callback.message.answer.assert_not_awaited()
        callback.from_user.id=10
        await admin.growth(callback,self.pool,frozenset({10}))
        text=callback.message.answer.await_args.args[0]
        today=datetime.now(timezone.utc).date().isoformat()
        line=next(line for line in text.splitlines() if today in line)
        self.assertIn('пользователей +1', line)
        self.assertIn('новых креаторов +1', line)
        self.assertIn('активных креаторов 1', line)
        self.assertIn('вопросов 1', line)
