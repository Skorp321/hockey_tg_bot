import json
import unittest
import httpx
from datetime import datetime, timedelta
from unittest.mock import patch

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from telegram import Update

from app import database, create_app
from app.web.security import require_login
from app.bot import handlers
from app.config import Config
from app.models import Player, Registration, Training


class TelegramButtonsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine('sqlite+aiosqlite://')
        self.addAsyncCleanup(engine.dispose)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.messages = []
        self.answers = []
        self.user = dict(id=42, is_bot=False, first_name='Иван', username='ivan_test')
        self.chat = dict(id=42, type='private')
        self.bot = dict(id=123, is_bot=True, first_name='Бот', username='genhokmanager_bot')
        for target, key, value in [
            (database, 'engine', engine),
            (database, 'AsyncSessionLocal', self.sessions),
            (Config, 'TELEGRAM_TOKEN', '123:test'),
            (Config, 'TELEGRAM_PROXY_URL', None),
            (handlers.TelegramRequest, 'do_request', self.telegram_api),
        ]:
            override = patch.object(target, key, value)
            override.start()
            self.addCleanup(override.stop)
        await database.init_models()
        self.app = handlers.build_application()
        self.addAsyncCleanup(self.app.shutdown)
        await self.app.initialize()

    async def telegram_api(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit('/', 1)[1]
        params = request_data.json_parameters if request_data else {}
        if endpoint == 'getMe':
            result = self.bot
        elif endpoint == 'answerCallbackQuery':
            self.answers.append(params.get('text', ''))
            result = True
        elif endpoint in ('sendMessage', 'editMessageText'):
            self.messages.append(params)
            result = {'message_id': 1, 'date': 1, 'chat': self.chat, 'text': params['text']}
        else:
            raise AssertionError(endpoint)
        return 200, json.dumps({'ok': True, 'result': result}).encode()

    async def dispatch(self, **payload):
        self.messages.clear()
        self.answers.clear()
        update = Update.de_json({'update_id': 1, **payload}, self.app.bot)
        await self.app.process_update(update)

    async def command(self, text='/start'):
        await self.dispatch(message={
            'message_id': 1, 'date': 1, 'chat': self.chat, 'from': self.user, 'text': text,
            'entities': [{'type': 'bot_command', 'offset': 0, 'length': len(text.split()[0])}],
        })

    def buttons(self):
        markup = json.loads(self.messages[-1]['reply_markup'])
        return [button for row in markup['inline_keyboard'] for button in row]

    def callbacks(self):
        return [button['callback_data'] for button in self.buttons()]

    async def click(self, data, *, stale=False):
        if not stale:
            self.assertIn(data, self.callbacks())
        await self.dispatch(callback_query={
            'id': '123', 'from': self.user, 'chat_instance': 'test', 'data': data,
            'message': {'message_id': 2, 'date': 1, 'chat': self.chat, 'from': self.bot},
        })
        self.assertEqual(len(self.answers), 1, (data, self.answers))
        return self.answers[0]

    async def training(self, days=1, **fields):
        async with self.sessions.begin() as session:
            event = Training(date_time=datetime.now() + timedelta(days=days), max_participants=2)
            session.add(event)
            if fields:
                session.add(Registration(training=event, **fields))
        return event

    async def registrations(self):
        async with self.sessions() as session:
            return (await session.scalars(select(Registration).order_by(Registration.id))).all()

    async def test_command_keyboards(self):
        for command in ('/commands', '/participants'):
            with self.subTest(command=command):
                await self.command(command)
                self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])
        with patch.object(Config, 'ADMIN_IDS', []):
            await self.command('/test_weekly_post')
            self.assertIn('нет прав', self.messages[-1]['text'])

    async def test_weekly_link_menu_and_empty_schedule(self):
        with patch.multiple(Config, ADMIN_IDS=[42], CHANNEL_ID='42', MESSAGE_THREAD_ID=None,
                            WEEKLY_POST_ENABLED=True):
            await self.command('/test_weekly_post')
        self.assertIn('успешно', self.messages.pop()['text'])
        self.assertEqual(self.buttons()[0]['url'], 'https://t.me/genhokmanager_bot?start=register')
        await self.command('/start register')
        self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])
        self.assertIn('Нет запланированных', await self.click('schedule'))
        self.assertIn('нет активных', await self.click('my_registrations'))
        self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])

    async def test_registration_participants_and_return(self):
        await self.training()
        await self.command()
        await self.click('schedule')
        await self.click('start')
        await self.click('schedule')
        self.assertIn('успешно', await self.click('register_1'))
        self.assertEqual([r.user_id for r in await self.registrations()], [42])
        await self.click('schedule')
        self.assertIn('уже записаны', await self.click('register_1'))
        await self.command()
        await self.click('my_registrations')
        await self.click('view_participants')
        self.assertIn(r'ivan\_test', self.messages[-1]['text'])
        await self.click('start')
        self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])

    async def test_registration_with_legacy_preferences(self):
        await self.training()
        for position, role, color in [
            ('rw', 'forward', 'dark'),
            ('lw', 'forward', 'light'),
            ('c', 'forward', 'red'),
            ('ld', 'defender', 'green'),
            ('rd', 'defender', 'yellow'),
        ]:
            with self.subTest(position=position):
                async with self.sessions.begin() as session:
                    await session.execute(text('DELETE FROM registrations'))
                    await session.execute(text('DELETE FROM user_preferences'))
                    await session.execute(text("""
                        INSERT INTO user_preferences
                            (user_id, preferred_position_type, preferred_jersey_type, goalkeeper, updated_at)
                        VALUES (42, :position, :color, false, CURRENT_TIMESTAMP)
                    """), {'position': position, 'color': color})
                await self.command()
                await self.click('schedule')
                self.assertIn('успешно', await self.click('register_1'))
                registration, = await self.registrations()
                self.assertEqual(registration.position_type.role, role)
                if color in ('light', 'dark'):
                    self.assertEqual(registration.jersey_type.value, color)
                else:
                    self.assertIsNone(registration.jersey_type)
                await self.click('my_registrations')
                self.assertIn('cancel_registration', self.callbacks())

    async def test_schedule_includes_all_upcoming_games_and_trainings(self):
        now = datetime.now()
        async with self.sessions.begin() as session:
            session.add(Training(date_time=now - timedelta(days=1)))
            for day in range(23, 0, -1):
                session.add(Training(date_time=now + timedelta(days=day),
                                     event_type='game' if day % 2 else 'training'))
        await self.command()
        await self.click('schedule')
        callbacks = []
        for message in self.messages:
            self.assertLessEqual(len(message['text']), 4096)
            buttons = json.loads(message['reply_markup'])['inline_keyboard']
            for row in buttons[:-1]:
                callbacks.append(row[0]['callback_data'])
                label = 'Игра' if len(callbacks) % 2 else 'Тренировка'
                self.assertIn(label, row[0]['text'])
            self.assertEqual(buttons[-1][0]['callback_data'], 'start')
        self.assertEqual(callbacks, [f'register_{i}' for i in range(24, 1, -1)])
        await self.click('register_2')
        self.assertEqual(await self.registrations(), [])
        self.assertIn('игре', await self.click('game_yes_2'))
        self.assertEqual((await self.registrations())[0].training_id, 2)

    async def test_game_attendance_and_admin_confirmation(self):
        now = datetime.now()
        async with self.sessions.begin() as session:
            for uid, name, role in [(42, 'Иванов', 'defender'), (43, 'Петров', 'forward')]:
                session.add(Player(user_id=uid, display_name=name, game_name=name, game_role=role,
                                   game_order=uid, first_registration=now, last_registration=now))
        app = create_app()
        app.dependency_overrides[require_login] = lambda: True
        async with httpx.AsyncClient(app=app, base_url='http://test') as client:
            response = await client.post('/training', data={
                'date_time': (now + timedelta(days=1)).strftime('%Y-%m-%dT17:00'),
                'event_type': 'game', 'game_title': 'М9 — СБЛ', 'venue': 'Арена',
                'meeting_time': '16:15', 'max_participants': 2,
            })
            self.assertTrue(response.json()['success'])
            await self.command()
            await self.click('schedule')
            await self.click('register_1')
            self.assertEqual(self.callbacks(), ['game_yes_1', 'game_no_1'])
            for line in ['М9 — СБЛ', 'Арена', '16:15', 'Защитники', '1. Иванов', 'Нападающие']:
                self.assertIn(line, self.messages[-1]['text'])
            await self.click('game_yes_1')
            self.assertIn('Иванов +', self.messages[-2]['text'])
            self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])
            await self.click('schedule')
            await self.click('register_1')
            await self.click('game_yes_1')
            self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])
            await self.click('schedule')
            await self.click('register_1')
            self.assertEqual(len(await self.registrations()), 1)
            await self.click('game_no_1')
            self.assertEqual(self.callbacks(), ['game_yes_1', 'game_no_1'])
            self.assertIn('Иванов -', self.messages[-1]['text'])
            self.assertEqual(await self.registrations(), [])
            response = await client.post('/training/1/confirm/43')
            self.assertTrue(response.json()['success'])
            data = (await client.get('/training/1/participants')).json()
            self.assertEqual([p['user_id'] for p in data['participants']], [43])
            self.assertEqual(data['roster']['Защитники'][0]['status'], '-')
            self.assertTrue((await client.post('/training/1/confirm/42')).json()['success'])
            await self.command()
            await self.click('schedule')
            await self.click('register_1')
            self.assertIn('Иванов +', self.messages[-1]['text'])
            self.assertIn('Петров +', self.messages[-1]['text'])
            self.assertEqual(len(await self.registrations()), 2)

    async def test_game_private_chat_and_binding(self):
        now = datetime.now()
        async with self.sessions.begin() as session:
            session.add(Training(date_time=now + timedelta(days=1), event_type='game', max_participants=2))
            session.add(Player(user_id=-1, display_name='Игрок', game_order=1, game_role='forward',
                               first_registration=now, last_registration=now))
        self.chat['type'] = 'group'
        for button in ['register_1', 'game_yes_1', 'game_no_1']:
            self.assertIn('личном чате', await self.click(button, stale=True))
            self.assertFalse(self.messages)
        self.chat['type'] = 'private'
        await self.click('register_1', stale=True)
        self.assertIn('привязать', await self.click('game_yes_1'))
        app = create_app()
        app.dependency_overrides[require_login] = lambda: True
        async with httpx.AsyncClient(app=app, base_url='http://test') as client:
            response = await client.post('/player/-1/telegram', data={'username': '@Ivan_Test'})
            self.assertTrue(response.json()['success'])
        await self.click('register_1', stale=True)
        await self.click('game_yes_1')
        self.assertEqual(self.callbacks(), ['schedule', 'my_registrations'])
        self.assertEqual([r.user_id for r in await self.registrations()], [42])

    async def test_full_and_expired_training(self):
        event = await self.training(user_id=11)
        async with self.sessions.begin() as session:
            session.add(Registration(training_id=event.id, user_id=12))
        await self.training(-1)
        await self.command()
        await self.click('schedule')
        self.assertNotIn('register_2', self.callbacks())
        self.assertIn('заняты', await self.click('register_1'))
        self.assertIn('прошла', await self.click('register_2', stale=True))
        self.assertEqual(len(await self.registrations()), 2)

    async def test_payment_and_single_cancellation(self):
        await self.training(user_id=42)
        await self.command()
        await self.click('my_registrations')
        await self.click('mark_payment')
        self.assertTrue((await self.registrations())[0].paid)
        self.assertNotIn('mark_payment', self.callbacks())
        await self.click('cancel_registration')
        self.assertEqual(await self.registrations(), [])
        self.assertIn('schedule', self.callbacks())

    async def test_choose_cancellation_and_back(self):
        await self.training(user_id=42)
        await self.training(2, user_id=42)
        await self.command()
        await self.click('my_registrations')
        await self.click('cancel_registration')
        self.assertEqual(self.callbacks(), ['cancel_1', 'cancel_2', 'my_registrations'])
        await self.click('my_registrations')
        await self.click('cancel_registration')
        await self.click('cancel_2')
        self.assertEqual([r.id for r in await self.registrations()], [1])

    async def test_reminder_buttons_and_repeat_payment(self):
        await self.training(user_id=42)
        event = await self.training(-1, user_id=42)
        async with self.sessions() as session:
            reg = await session.get(Registration, 2)
            self.assertTrue(await handlers.send_payment_reminder(session, reg, event, self.app.bot))
        self.assertEqual(self.callbacks(), ['pay_2', 'my_registrations'])
        reminder = self.messages[-1]
        await self.click('my_registrations')
        self.assertIn('mark_payment', self.callbacks())
        self.messages.append(reminder)
        await self.click('pay_2')
        self.assertEqual([r.paid for r in await self.registrations()], [False, True])
        self.assertIn('уже', await self.click('pay_2', stale=True))

    async def test_foreign_and_expired_buttons(self):
        await self.training(user_id=99)
        await self.training(-1, user_id=42)
        for data in ('pay_1', 'cancel_1', 'cancel_2'):
            self.assertIn('не найден', await self.click(data, stale=True))
        self.assertEqual([r.paid for r in await self.registrations()], [False, False])

    async def test_goalkeeper_has_no_payment_button(self):
        await self.training(user_id=42, goalkeeper=True)
        await self.command()
        await self.click('my_registrations')
        self.assertNotIn('mark_payment', self.callbacks())
        self.assertIn('нет неоплаченных', await self.click('mark_payment', stale=True))
        self.assertIn('не найдена', await self.click('pay_1', stale=True))
        self.assertFalse((await self.registrations())[0].paid)
