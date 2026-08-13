"""Відправка повідомлення: ретраї, ліміти Telegram і темп на чат.

Уся «ввічливість до Telegram» зібрана тут, окремо від логіки доставки.

**429 — не помилка, а вказівка.** Telegram сам каже в `retry_after`, скільки
чекати; власний бекоф поверх цього лише подовжив би паузу. Але й спати
скільки завгодно не можна: якщо просять чекати довше за стелю, ми відпускаємо
сповіщення назад у чергу — процес воркера потрібен іншим задачам.

**Темп на чат.** Ліміт Bot API — близько одного повідомлення на секунду в один
чат, і перевищення карається саме 429. Коли фільтр за раз знаходить два
десятки новинок, різниця між «прийшло рівно» і «прийшло з блокуванням» — це
пауза між відправками, яку тримає `_pace()`.

**Фото — необов'язкове.** Telegram завантажує картинку за URL сам, і будь-яка
проблема на боці CDN OLX перетворюється на 400. Втратити через це сповіщення
було б безглуздо, тому на постійній помилці фото відкидається й те саме
повідомлення йде текстом.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.config import settings
from app.telegram.errors import (
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramTemporaryError,
)
from app.telegram.messages import TelegramMessage
from app.telegram.transport import TelegramTransport

logger = logging.getLogger(__name__)

#: Функція сну — параметр, щоб тести не чекали по-справжньому.
Sleeper = Callable[[float], Awaitable[None]]


class TelegramSender:
    """Один відправник на прохід доставки; тримає темп по кожному чату."""

    def __init__(
        self,
        transport: TelegramTransport,
        *,
        max_retries: int | None = None,
        min_interval_per_chat: float | None = None,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._transport = transport
        self._max_retries = (
            settings.telegram_send_max_retries if max_retries is None else max_retries
        )
        self._min_interval = (
            settings.telegram_min_interval_per_chat_seconds
            if min_interval_per_chat is None
            else min_interval_per_chat
        )
        self._sleep = sleep
        self._next_slot: dict[int, float] = {}

    async def send(self, chat_id: int, message: TelegramMessage) -> None:
        """Надіслати повідомлення в чат.

        Кидає помилки з `app/telegram/errors.py`: рішення, що робити з
        конкретним наслідком (деактивувати канал, позначити `failed`,
        лишити в черзі), належить тому, хто веде чергу.
        """
        await self._pace(chat_id)
        photo = message.photo_url
        try:
            await self._attempt(chat_id, message.text, photo)
        except TelegramPermanentError:
            if photo is None:
                raise
            logger.warning(
                "Чат %s: Telegram не прийняв фото — надсилаю те саме без картинки", chat_id
            )
            await self._attempt(chat_id, message.text, None)

    async def _attempt(self, chat_id: int, text: str, photo: str | None) -> None:
        """Одна відправка з ретраями на тимчасових збоях і 429."""
        for attempt in range(self._max_retries + 1):
            try:
                if photo is None:
                    await self._transport.send_message(chat_id=chat_id, text=text)
                else:
                    await self._transport.send_photo(chat_id=chat_id, photo=photo, caption=text)
                return
            except TelegramRateLimitError as exc:
                # Пауза, яку призначив Telegram, стосується всього чату —
                # тримаємо її навіть якщо спроби вичерпані.
                self._postpone(chat_id, exc.retry_after)
                if exc.retry_after > settings.telegram_max_retry_after_seconds:
                    logger.warning(
                        "Чат %s: Telegram просить чекати %.0f с — лишаю на наступний цикл",
                        chat_id,
                        exc.retry_after,
                    )
                    raise
                if attempt >= self._max_retries:
                    raise
                logger.info("Чат %s: 429, чекаю %.0f с", chat_id, exc.retry_after)
                await self._sleep(exc.retry_after)
            except TelegramTemporaryError as exc:
                if attempt >= self._max_retries:
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "Чат %s: тимчасовий збій (%s) — повтор через %.1f с (спроба %s з %s)",
                    chat_id,
                    exc,
                    delay,
                    attempt + 1,
                    self._max_retries + 1,
                )
                await self._sleep(delay)

    async def _pace(self, chat_id: int) -> None:
        """Витримати паузу перед наступним повідомленням у цей самий чат."""
        now = self._now()
        due = self._next_slot.get(chat_id)
        if due is not None and due > now:
            await self._sleep(due - now)
        self._next_slot[chat_id] = self._now() + self._min_interval

    def _postpone(self, chat_id: int, seconds: float) -> None:
        self._next_slot[chat_id] = max(
            self._next_slot.get(chat_id, 0.0), self._now() + max(seconds, 0.0)
        )

    def _backoff(self, attempt: int) -> float:
        """1 → 2 → 4 с, але не більше за стелю."""
        return min(
            settings.telegram_retry_backoff_seconds * 2.0**attempt,
            settings.telegram_retry_backoff_max_seconds,
        )

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()
