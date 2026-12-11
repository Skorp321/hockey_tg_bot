import httpx

from ..config import Config


def telegram_client(*, timeout=10, limits=None, retries=0):
    """Единый маршрут к Telegram для бота и запросов из админки."""
    proxy = None
    if Config.TELEGRAM_PROXY_URL:
        try:
            proxy = httpx.Proxy(Config.TELEGRAM_PROXY_URL)
        except (ValueError, httpx.InvalidURL):
            raise ValueError("Некорректный TELEGRAM_PROXY_URL") from None

    limits = limits or httpx.Limits()
    limits.keepalive_expiry = 120
    transport = httpx.AsyncHTTPTransport(proxy=proxy, limits=limits, retries=retries)
    return httpx.AsyncClient(transport=transport, timeout=timeout)
