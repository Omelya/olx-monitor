"""Відправка push: ретраї, темп на підписку.

Уся «ввічливість до push-сервісу» зібрана тут, окремо від логіки доставки, —
так само як `app/telegram/sender.py` тримає ввічливість до Telegram, а
`app/mail/sender.py` — до релея.

**Темп м'якший за поштовий, ближчий до телеграмного.** Push — це системне
сповіщення на пристрої, а не лист: спам-фільтрів у нього немає, репутації
домену теж, і єдине, що стримує частоту, — сама людина. Тому пауза між
повідомленнями в одну підписку 1 с, а не 5, і стеля на прохід 10, а не 3.
Спільний із Telegram механізм склеювання (`tag = listing:<id>`) додатково не дає
одному оголошенню задзвонити двічі.

**Мертву підписку не ретраїмо ніколи.** 404/410 — це не збій, а нормальний
кінець життя підписки, і повторювати запит немає в що. Рішення (деактивувати
канал) ухвалює черга — сюди воно не належить.

**429 — вказівка, а не помилка**, як і в Telegram: чекаємо рівно стільки,
скільки просять, якщо це в межах `WEBPUSH_MAX_RETRY_AFTER_SECONDS`. Просять
довше — виняток летить далі, і сповіщення лишається `pending` до наступного
циклу, а не тримає процес воркера на чужому очікуванні.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.config import settings
from app.webpush.errors import WebPushRateLimitError, WebPushTemporaryError
from app.webpush.transport import PushSubscription, WebPushTransport

logger = logging.getLogger(__name__)

#: Функція сну — параметр, щоб тести не чекали по-справжньому.
Sleeper = Callable[[float], Awaitable[None]]


class WebPushSender:
    """Один відправник на прохід доставки; тримає темп по кожній підписці."""

    def __init__(
        self,
        transport: WebPushTransport,
        *,
        max_retries: int | None = None,
        min_interval_per_subscription: float | None = None,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._transport = transport
        self._max_retries = (
            settings.webpush_send_max_retries if max_retries is None else max_retries
        )
        self._min_interval = (
            settings.webpush_min_interval_per_subscription_seconds
            if min_interval_per_subscription is None
            else min_interval_per_subscription
        )
        self._sleep = sleep
        self._next_slot: dict[str, float] = {}

    async def send(self, subscription: PushSubscription, payload: bytes) -> None:
        """Надіслати навантаження в одну підписку.

        Кидає помилки з `app/webpush/errors.py`: рішення, що робити з
        конкретним наслідком (деактивувати канал, позначити `failed`, зупинити
        прохід), належить тому, хто веде чергу.
        """
        endpoint = subscription.endpoint
        await self._pace(endpoint)
        for attempt in range(self._max_retries + 1):
            try:
                await self._transport.send(subscription, payload)
                return
            except WebPushRateLimitError as exc:
                # Пауза стосується всієї підписки — тримаємо її навіть тоді,
                # коли спроби вичерпані й виняток піде далі.
                self._postpone(endpoint, exc.retry_after)
                if exc.retry_after > settings.webpush_max_retry_after_seconds:
                    logger.warning(
                        "Push %s: просять чекати %.0f с — лишаю на наступний цикл",
                        _short(endpoint),
                        exc.retry_after,
                    )
                    raise
                if attempt >= self._max_retries:
                    raise
                logger.info("Push %s: 429, чекаю %.0f с", _short(endpoint), exc.retry_after)
                await self._sleep(exc.retry_after)
            except WebPushTemporaryError as exc:
                if attempt >= self._max_retries:
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "Push %s: тимчасовий збій (%s) — повтор через %.1f с (спроба %s з %s)",
                    _short(endpoint),
                    exc,
                    delay,
                    attempt + 1,
                    self._max_retries + 1,
                )
                await self._sleep(delay)

    async def _pace(self, endpoint: str) -> None:
        """Витримати паузу перед наступним повідомленням у ту саму підписку."""
        now = self._now()
        due = self._next_slot.get(endpoint)
        if due is not None and due > now:
            await self._sleep(due - now)
        self._next_slot[endpoint] = self._now() + self._min_interval

    def _postpone(self, endpoint: str, seconds: float) -> None:
        self._next_slot[endpoint] = max(
            self._next_slot.get(endpoint, 0.0), self._now() + max(seconds, 0.0)
        )

    def _backoff(self, attempt: int) -> float:
        """1 → 2 → 4 с, але не більше за стелю."""
        return min(
            settings.webpush_retry_backoff_seconds * 2.0**attempt,
            settings.webpush_retry_backoff_max_seconds,
        )

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()


def _short(endpoint: str) -> str:
    """Endpoint у лог — без ідентифікатора підписки.

    Повний URL — це фактично ключ до сповіщень людини: хто його має, той може
    слати їй push. У логах достатньо знати, який це push-сервіс.
    """
    return endpoint.split("/")[2] if endpoint.count("/") > 2 else endpoint[:32]
