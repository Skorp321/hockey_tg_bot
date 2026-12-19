import asyncio
import unittest
from unittest.mock import patch

from telegram.error import RetryAfter

from app.bot import handlers


class PollingTest(unittest.IsolatedAsyncioTestCase):
    async def test_stalled_polling_restarts_once_without_dropping_updates(self):
        received = asyncio.Event()
        starts = []

        async def api(request, url, method, request_data=None, **kwargs):
            if url.endswith('/deleteWebhook'):
                starts.append(request_data.json_parameters['drop_pending_updates'])
                return 200, b'{"ok":true,"result":true}'
            if url.endswith('/getMe'):
                return 200, b'{"ok":true,"result":{"id":1,"is_bot":true,"first_name":"test"}}'
            self.assertTrue(url.endswith('/getUpdates'))
            received.set()
            return 200, b'{"ok":true,"result":[]}'

        with patch.object(handlers.TelegramRequest, 'do_request', api):
            async with handlers.build_application() as app:
                try:
                    await handlers.ensure_polling(app)
                    await asyncio.wait_for(received.wait(), 2)
                    await handlers.ensure_polling(app)
                    self.assertEqual(starts, ['false'])
                    received.clear()
                    app.bot.request.polling_deadline = 0
                    await handlers.ensure_polling(app)
                    await asyncio.wait_for(received.wait(), 2)
                    self.assertEqual(starts, ['false', 'false'])
                finally:
                    if app.updater.running:
                        await app.updater.stop()

    async def test_retry_after_extends_deadline(self):
        async with handlers.TelegramRequest() as request:
            with patch.object(handlers.HTTPXRequest, 'post', side_effect=RetryAfter(300)), \
                    patch.object(handlers, 'monotonic', return_value=10):
                with self.assertRaises(RetryAfter):
                    await request.post('https://example.test/getUpdates')
                self.assertEqual(request.polling_deadline, 310 + handlers.POLLING_GRACE)
