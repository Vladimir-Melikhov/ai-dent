"""Клиент Claude API: напрямую или через прокси."""

from urllib.parse import urlsplit

import anthropic

from ..config import Settings, get_settings

DEFAULT_BASE_URL = "https://api.anthropic.com"
READ_TIMEOUT = 20.0  # секунд без единого байта в потоке ответа
# Фолбэк при отказе классификатора, контроль привязки блоков мышления и заметки между вызовами инструментов
BETAS = ["server-side-fallback-2026-07-01", "thinking-binding-controls-2026-08-01", "thinking-display-updates-2026-08-18"]


def _client_kwargs(settings: Settings) -> dict:
    # Адрес передаётся явно: иначе SDK возьмёт ANTHROPIC_BASE_URL из окружения, и пустая строка его сломает
    return {
        "api_key": settings.anthropic_api_key,
        "base_url": settings.anthropic_base_url or DEFAULT_BASE_URL,
        # 429 и перегрузку SDK повторяет с паузой (учитывает retry-after)
        "max_retries": 4,
        # Поток, в котором 20 секунд не пришло ни байта, — зависание. Замер 15.12.2026 на 115 ответах: первые
        # данные — до 5,8 с, самая длинная пауза в потоке — 4,5 с; зависший поток держал клиента до 600 секунд
        # по умолчанию SDK. Обрыв потока агент повторяет один раз, потом пишет клиенту, что ассистент недоступен
        "timeout": anthropic.Timeout(600.0, read=READ_TIMEOUT, connect=10.0),
    }


def create_client(settings: Settings | None = None) -> anthropic.Anthropic:
    settings = settings or get_settings()
    kwargs = _client_kwargs(settings)
    if settings.anthropic_proxy_url:
        kwargs["http_client"] = anthropic.DefaultHttpxClient(proxy=settings.anthropic_proxy_url)
    return anthropic.Anthropic(**kwargs)


def create_async_client(settings: Settings | None = None) -> anthropic.AsyncAnthropic:
    settings = settings or get_settings()
    kwargs = _client_kwargs(settings)
    if settings.anthropic_proxy_url:
        kwargs["http_client"] = anthropic.DefaultAsyncHttpxClient(proxy=settings.anthropic_proxy_url)
    return anthropic.AsyncAnthropic(**kwargs)


def describe_route(settings: Settings | None = None) -> str:
    """Как идут запросы — без логинов и паролей из адреса прокси."""
    settings = settings or get_settings()
    if settings.anthropic_proxy_url:
        return f"через HTTP-прокси {urlsplit(settings.anthropic_proxy_url).hostname}"
    if settings.anthropic_base_url:
        return f"через обратный прокси {urlsplit(settings.anthropic_base_url).hostname}"
    return "напрямую (api.anthropic.com)"
