import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from telegram.error import TimedOut

from app import database
from app.bot import handlers
from app.models import Registration, Training


class PaymentRemindersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(engine.dispose)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContextPatch(database, "engine", engine)
        self.enterContextPatch(database, "AsyncSessionLocal", self.sessions)
        self.clock = self.enterContextPatch(handlers, "datetime")
        self.start = datetime(2026, 12, 21, 21, 30)
        self.clock.now.return_value = self.start - timedelta(hours=4)
        with patch.object(database, "datetime", self.clock):
            await database.init_models()

        async with self.sessions.begin() as session:
            training = Training(date_time=self.start)
            old = Training(date_time=self.start - timedelta(days=1))
            for user, event, paid, goalie in [
                (1, training, False, False),
                (2, training, True, False),
                (3, training, False, True),
                (-4, training, False, False),
                (5, old, False, False),
            ]:
                session.add(Registration(
                    training=event, user_id=user, paid=paid, goalkeeper=goalie,
                    registered_at=self.clock.now.return_value - timedelta(days=2),
                ))
        self.bot = AsyncMock()

    def enterContextPatch(self, module, name, *args):
        patcher = patch.object(module, name, *args)
        self.addCleanup(patcher.stop)
        return patcher.start()

    async def check_at(self, minutes, expected):
        self.clock.now.return_value = self.start + timedelta(minutes=minutes)
        self.assertEqual(await handlers.check_payment_reminders(self.bot), expected)

    async def test_schedule_restart_and_payment(self):
        for minute in (-180, -90, -30, 150, 210):
            await self.check_at(minute - 1, 0)
            await self.check_at(minute, 1)
            await self.check_at(minute + 0.5, 0)
            if minute == -30:
                await self.check_at(0, 0)
                await self.check_at(90, 0)
            if minute == 150:
                with patch.object(database, "datetime", self.clock):
                    await database.init_models()
        self.assertEqual(self.bot.send_message.await_count, 5)
        for call in self.bot.send_message.await_args_list:
            self.assertEqual(call.kwargs["chat_id"], 1)
            self.assertEqual(call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "pay_1")
        async with self.sessions.begin() as session:
            registration = await session.get(Registration, 1)
            registration.paid = True
        await self.check_at(270, 0)

    async def test_retry_after_timeout(self):
        self.bot.send_message.side_effect = [TimedOut(), None]
        await self.check_at(-180, 0)
        await self.check_at(-179.5, 1)
        await self.check_at(-179, 0)
