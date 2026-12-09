import redis
from django.conf import settings
from django.utils import timezone

from .constans import (
    OTP_ATTEMPTS_KEY,
    OTP_IP_HOURLY_LIMIT,
    OTP_IP_KEY,
    OTP_KEY,
    OTP_MAX_ATTEMPTS,
    OTP_PHONE_DAILY_LIMIT,
    OTP_PHONE_DAY_KEY,
    OTP_RESEND_COOLDOWN,
    OTP_RESEND_KEY,
    OTP_TOTAL_KEY,
    OTP_TTL,
)
from .sms import check_otp, send_otp

redis_client = redis.from_url(settings.REDIS_URL, decode_responses=True)

# Результаты проверки кода
OTP_OK = "ok"
OTP_INVALID = "invalid"
OTP_LOCKED = "locked"


def resend_wait_seconds(phone: str) -> int:
    """Сколько секунд ждать до повторной отправки кода на номер (0 — можно отправлять)."""
    ttl = redis_client.ttl(OTP_RESEND_KEY.format(phone=phone))
    return ttl if ttl and ttl > 0 else 0


def ip_limit_exceeded(ip: str) -> bool:
    """Считает запрос кода с IP; True — часовой лимит исчерпан."""
    key = OTP_IP_KEY.format(ip=ip)
    count = redis_client.incr(key)
    if count == 1:
        redis_client.expire(key, 3600)
    return count > OTP_IP_HOURLY_LIMIT


def _count(key: str, ttl: int) -> int:
    count = redis_client.incr(key)
    if count == 1:
        redis_client.expire(key, ttl)
    return count


def phone_daily_limit_exceeded(phone: str) -> bool:
    """Считает запрос кода на номер; True — суточный лимит номера исчерпан."""
    return _count(OTP_PHONE_DAY_KEY.format(phone=phone), 24 * 3600) > OTP_PHONE_DAILY_LIMIT


def total_daily_limit_exceeded() -> bool:
    """Считает SMS за сутки по Москве; на первом превышении — сообщение в Telegram."""
    from apps.orders.telegram import send_telegram

    limit = settings.SMS_DAILY_LIMIT
    if not limit:
        return False
    count = _count(OTP_TOTAL_KEY.format(date=f"{timezone.localdate():%Y%m%d}"), 2 * 24 * 3600)
    if count == limit + 1:
        send_telegram(
            f"Вход по SMS остановлен до полуночи: за сутки запрошено {limit} кодов (SMS_DAILY_LIMIT). "
            "Если это не наплыв клиентов — кто-то накручивает SMS. Поднять лимит: SMS_DAILY_LIMIT в .env"
        )
    return count > limit


def send_and_store_otp(phone: str) -> None:
    """Отправляет код; SmsError — не отправлен, повторить можно сразу."""
    reference = send_otp(phone)
    pipe = redis_client.pipeline()
    pipe.set(OTP_KEY.format(phone=phone), reference, ex=OTP_TTL)
    pipe.delete(OTP_ATTEMPTS_KEY.format(phone=phone))
    pipe.set(OTP_RESEND_KEY.format(phone=phone), 1, ex=OTP_RESEND_COOLDOWN)
    pipe.execute()


def verify_otp(phone: str, code: str) -> str:
    """OTP_OK / OTP_INVALID / OTP_LOCKED; SmsError — провайдер не ответил."""
    code_key = OTP_KEY.format(phone=phone)
    attempts_key = OTP_ATTEMPTS_KEY.format(phone=phone)

    stored = redis_client.get(code_key)
    if stored is None:
        return OTP_INVALID

    attempts = redis_client.incr(attempts_key)
    if attempts == 1:
        redis_client.expire(attempts_key, OTP_TTL)
    if attempts > OTP_MAX_ATTEMPTS:
        # код сгорает — нужно запросить новый
        redis_client.delete(code_key, attempts_key)
        return OTP_LOCKED

    if check_otp(stored, code):
        redis_client.delete(code_key, attempts_key)
        return OTP_OK
    if attempts == OTP_MAX_ATTEMPTS:
        redis_client.delete(code_key, attempts_key)
        return OTP_LOCKED
    return OTP_INVALID
