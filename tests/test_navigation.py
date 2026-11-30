import asyncio, os, unittest, uuid
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import asyncpg
from aiogram import Bot, Dispatcher
from aiogram.types import Update, Message, Chat, User, CallbackQuery
import admin, db, main

URL = os.getenv('TEST_DATABASE_URL')

def keys(markup):
    return {button.callback_data for row in markup.inline_keyboard for button in row}

class NavigationLayoutTests(unittest.TestCase):
    def test_existing_buttons_remain_and_admin_is_hidden(self):
        regular = keys(main.home_keyboard(False))
        self.assertTrue({'inbox','history:0','stats','settings','channel','support'} <= regular)
        self.assertNotIn('adm:open',regular)
        self.assertNotIn('unlink',regular)
        privileged = keys(main.home_keyboard(True, True))
        self.assertIn('adm:open',privileged)
        self.assertIn('unlink',privileged)
        self.assertNotIn('gd:pro',privileged)
    def test_admin_actions_and_back_remain(self):
        self.assertEqual(keys(admin.menu()), {'adm:stats','adm:growth','adm:service','adm:ads','adm:jobs','menu:home'})

class NavigationAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_forged_admin_button_denied(self):
        cb=NS(from_user=NS(id=99),answer=AsyncMock(),message=NS(answer=AsyncMock()))
        state=NS(clear=AsyncMock())
        await admin.admin_menu_button(cb,state,{1})
        cb.answer.assert_awaited_once_with('Нет доступа.',show_alert=True)
        cb.message.answer.assert_not_awaited()
        state.clear.assert_not_awaited()
    async def test_return_uses_clicker_not_bot(self):
        cb=NS(from_user=NS(id=8),answer=AsyncMock(),message=NS(from_user=NS(id=12345),answer=AsyncMock()))
        bot=NS(get_me=AsyncMock(return_value=NS(username='testbot')))
        state=NS(clear=AsyncMock())
        original=main.db.register
        main.db.register=AsyncMock(return_value={'channel_title':None,'channel_id':None,'public_code':'abc'})
        try:
            await main.home_callback(cb,state,bot,'pool',{8})
            main.db.register.assert_awaited_once_with('pool',8)
            self.assertIn('adm:open',keys(cb.message.answer.await_args.kwargs['reply_markup']))
        finally:
            main.db.register=original

@unittest.skipUnless(URL,'Set TEST_DATABASE_URL for isolated integration tests')
class NavigationDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema='nav_'+uuid.uuid4().hex
        self.connection=await asyncpg.connect(URL)
        await self.connection.execute(f'CREATE SCHEMA "{self.schema}"')
        self.pool=await asyncpg.create_pool(URL,server_settings={'search_path':self.schema},min_size=1,max_size=2)
        await self.pool.execute(db.SCHEMA)
        self.bot=Bot('123456:abcdefghijklmnopqrstuvwxyzABCDE')
        self.sent=[]
        async def fake(bot_,method,timeout=None):
            self.sent.append(method)
            if method.__api_method__=='getMe': return User(id=123456,is_bot=True,first_name='bot',username='test_bot')
            return True
        self.bot.session.make_request=fake
        self.dp=Dispatcher(); self.dp.message.outer_middleware(admin.TrackUsers()); self.dp.callback_query.outer_middleware(admin.TrackUsers())
        self.dp.include_router(admin.router); self.dp.include_router(main.r)
        self.opts=dict(pool=self.pool,rate_limit=60,admin_ids=frozenset({1}),broadcast_wakeup=asyncio.Event(),reminder_wakeup=asyncio.Event())
    async def asyncTearDown(self):
        await self.bot.session.close(); await self.pool.close()
        await self.connection.execute(f'DROP SCHEMA "{self.schema}" CASCADE'); await self.connection.close()
    def msg(self,uid,text,num):
        return Update(update_id=num,message=Message(message_id=num,date=1700000000,chat=Chat(id=uid,type='private'),from_user=User(id=uid,is_bot=False,first_name='U'),text=text))
    def cb(self,uid,data,num):
        msg=Message(message_id=1,date=1700000000,chat=Chat(id=uid,type='private'),from_user=User(id=123456,is_bot=True,first_name='bot'),text='menu')
        return Update(update_id=num,callback_query=CallbackQuery(id=str(num),from_user=User(id=uid,is_bot=False,first_name='U'),chat_instance='x',data=data,message=msg))
    async def test_dispatch_admin_and_user_navigation(self):
        await self.dp.feed_update(self.bot,self.msg(1,'/global',1),**self.opts)
        self.assertIn('adm:open',keys(self.sent[-1].reply_markup))
        await self.dp.feed_update(self.bot,self.cb(1,'adm:open',2),**self.opts)
        self.assertIn('menu:home',keys(self.sent[-1].reply_markup))
        await self.dp.feed_update(self.bot,self.cb(1,'menu:home',3),**self.opts)
        self.assertIn('adm:open',keys(self.sent[-1].reply_markup))
        self.assertFalse(await self.pool.fetchval('SELECT EXISTS(SELECT 1 FROM creators WHERE user_id=123456)'))
        await self.dp.feed_update(self.bot,self.msg(2,'/global',4),**self.opts)
        self.assertNotIn('adm:open',keys(self.sent[-1].reply_markup))
        await self.dp.feed_update(self.bot,self.cb(2,'adm:open',5),**self.opts)
        self.assertEqual(self.sent[-1].__api_method__,'answerCallbackQuery')
        self.assertTrue(self.sent[-1].show_alert)
        await self.dp.feed_update(self.bot,self.msg(2,'/start',6),**self.opts)
        self.assertIn('Кабинет креатора',self.sent[-1].text)
