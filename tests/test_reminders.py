import os
import unittest
import uuid
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import asyncpg
import db
import main
import reminders

@unittest.skipUnless(os.getenv('TEST_DATABASE_URL'), 'Set TEST_DATABASE_URL for integration test')
class ReminderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema='reminders_'+uuid.uuid4().hex
        self.conn=await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        await self.conn.execute(f'CREATE SCHEMA "{self.schema}"')
        self.pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],server_settings={'search_path':self.schema})
        await self.pool.execute(db.SCHEMA)
        await db.register(self.pool, 10)
        self.bot=NS(get_me=AsyncMock(return_value=NS(username='bot')),send_message=AsyncMock())

    async def asyncTearDown(self):
        await self.pool.close(); await self.conn.execute(f'DROP SCHEMA "{self.schema}" CASCADE'); await self.conn.close()

    async def ask(self):
        state=NS(get_data=AsyncMock(return_value={'creator_id':10}),clear=AsyncMock())
        msg=NS(text='Hello',caption=None,photo=None,voice=None,video=None,from_user=NS(id=20),answer=AsyncMock())
        await main.ask(msg,state,self.bot,self.pool,60)
        return await self.pool.fetchval('SELECT id FROM questions WHERE asker_id=20')

    async def test_only_new_delivered_questions_get_three_scheduled(self):
        await self.pool.execute("INSERT INTO questions(asker_id,creator_id,kind,body,delivery_status,created_at) VALUES(99,10,'text','old','sent',now()-interval '48 hours')")
        await self.pool.execute(db.SCHEMA)
        self.assertEqual(await self.pool.fetchval('SELECT COUNT(*) FROM question_reminders'),0)
        qid=await self.ask()
        rows=await self.pool.fetch('''SELECT r.stage_hours, EXTRACT(EPOCH FROM (r.due_at-q.created_at))::int AS seconds
            FROM question_reminders r JOIN questions q ON q.id=r.question_id WHERE q.id=$1 ORDER BY stage_hours''',qid)
        self.assertEqual([(r['stage_hours'],r['seconds']) for r in rows],[(5,18000),(10,36000),(24,86400)])
        self.assertIsNone(await reminders.claim_due(self.pool))

    async def test_reminders_and_answer_stop(self):
        qid=await self.ask()
        self.bot.send_message.reset_mock()
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=5",qid)
        row=await reminders.claim_due(self.pool)
        self.assertEqual(row['stage_hours'],5)
        await reminders.send_one(self.bot,self.pool,row)
        self.assertEqual(self.bot.send_message.await_count,1)
        self.assertIn('5 ч',self.bot.send_message.await_args.args[1])
        self.assertEqual(await self.pool.fetchval('SELECT status FROM question_reminders WHERE question_id=$1 AND stage_hours=5',qid),'sent')
        await db.save_answer(self.pool,qid,10,'text',None,'answer')
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=10",qid)
        row=await reminders.claim_due(self.pool); await reminders.send_one(self.bot,self.pool,row)
        self.assertEqual(self.bot.send_message.await_count,1)
        self.assertEqual(await self.pool.fetchval('SELECT status FROM question_reminders WHERE question_id=$1 AND stage_hours=10',qid),'skipped')

    async def test_overdue_stages_do_not_flood_after_downtime(self):
        qid=await self.ask(); self.bot.send_message.reset_mock()
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1",qid)
        row=await reminders.claim_due(self.pool)
        self.assertEqual(row['stage_hours'],24)
        await reminders.send_one(self.bot,self.pool,row)
        self.assertIsNone(await reminders.claim_due(self.pool))
        statuses=await self.pool.fetch('SELECT stage_hours,status FROM question_reminders WHERE question_id=$1 ORDER BY stage_hours',qid)
        self.assertEqual([r['status'] for r in statuses], ['skipped','skipped','sent'])
        self.assertEqual(self.bot.send_message.await_count,1)

    async def test_skipped_question_offers_restore(self):
        qid=await self.ask(); self.bot.send_message.reset_mock()
        await self.pool.execute("UPDATE questions SET skipped=true WHERE id=$1",qid)
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=5",qid)
        row=await reminders.claim_due(self.pool); await reminders.send_one(self.bot,self.pool,row)
        self.assertEqual(self.bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data, f'restore:{qid}')
        self.assertIn('пропустили', self.bot.send_message.await_args.args[1])

    async def test_answer_after_claim_prevents_send(self):
        qid=await self.ask(); self.bot.send_message.reset_mock()
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=5",qid)
        row=await reminders.claim_due(self.pool)
        await db.save_answer(self.pool,qid,10,'text',None,'answer')
        await reminders.send_one(self.bot,self.pool,row)
        self.bot.send_message.assert_not_awaited()

    async def test_no_duplicate_claim(self):
        qid=await self.ask(); self.bot.send_message.reset_mock()
        await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=5",qid)
        row=await reminders.claim_due(self.pool)
        self.assertIsNone(await reminders.claim_due(self.pool))
        await reminders.send_one(self.bot,self.pool,row)
        self.assertIsNone(await reminders.claim_due(self.pool))

    async def test_worker_waits_until_woken_and_handles_new_question(self):
        import asyncio
        wakeup=asyncio.Event()
        worker=asyncio.create_task(reminders.worker(self.bot,self.pool,wakeup))
        try:
            await asyncio.sleep(.2)
            qid=await self.ask(); self.bot.send_message.reset_mock()
            await self.pool.execute("UPDATE question_reminders SET due_at=now()-interval '1 second' WHERE question_id=$1 AND stage_hours=5",qid)
            wakeup.set()
            for _ in range(30):
                if await self.pool.fetchval('SELECT status FROM question_reminders WHERE question_id=$1 AND stage_hours=5',qid)=='sent': break
                await asyncio.sleep(.05)
            self.assertEqual(await self.pool.fetchval('SELECT status FROM question_reminders WHERE question_id=$1 AND stage_hours=5',qid),'sent')
            self.assertEqual(self.bot.send_message.await_count,1)
        finally:
            worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)
