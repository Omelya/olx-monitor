"""Відправка листа: ретраї, темп на адресу.

Уся «ввічливість до пошти» зібрана тут, окремо від логіки доставки, — так само
як `app/telegram/sender.py` тримає ввічливість до Telegram.

**Темп на адресу свідомо жорсткіший за телеграмний.** У Telegram пауза між
повідомленнями в один чат — 1.5 с, тут — 5 с, а стеля на прохід 3 замість 10.
Причина не в лімітах Resend (вони набагато вищі), а в тому, що десяток листів
за хвилину на одну адресу — це поведінка розсилки: фільтри дивляться саме на
частоту, і репутація домену падає від неї, а не від обсягу. Дешевше довезти
пізніше, ніж довезти в спам.

**4xx — не помилка, а «спробуй пізніше».** Сіре списування (greylisting) —
штатна практика поштових релеїв: перший лист відхиляється кодом 4xx саме для
того, щоб перевірити, чи повторить відправник. Не повторити означає не
доставити взагалі.

**5xx не ретраїмо ніколи.** «Mailbox does not exist» через хвилину так само не
існує. Рішення, що робити з такою відмовою (вимкнути канал), ухвалює черга —
сюди воно не належить.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.config import settings
from app.mail.errors import MailTemporaryError
from app.mail.transport import MailTransport, OutgoingEmail

logger = logging.getLogger(__name__)

#: Функція сну — параметр, щоб тести не чекали по-справжньому.
Sleeper = Callable[[float], Awaitable[None]]


class MailSender:
    """Один відправник на прохід доставки; тримає темп по кожній адресі."""

    def __init__(
        self,
        transport: MailTransport,
        *,
        max_retries: int | None = None,
        min_interval_per_address: float | None = None,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._transport = transport
        self._max_retries = settings.email_send_max_retries if max_retries is None else max_retries
        self._min_interval = (
            settings.email_min_interval_per_address_seconds
            if min_interval_per_address is None
            else min_interval_per_address
        )
        self._sleep = sleep
        self._next_slot: dict[str, float] = {}

    async def send(self, message: OutgoingEmail) -> None:
        """Надіслати лист.

        Кидає помилки з `app/mail/errors.py`: рішення, що робити з конкретним
        наслідком (деактивувати канал, позначити `failed`, зупинити прохід),
        належить тому, хто веде чергу.
        """
        await self._pace(message.to)
        for attempt in range(self._max_retries + 1):
            try:
                await self._transport.send(message)
                return
            except MailTemporaryError as exc:
                if attempt >= self._max_retries:
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "Пошта %s: тимчасовий збій (%s) — повтор через %.1f с (спроба %s з %s)",
                    message.to,
                    exc,
                    delay,
                    attempt + 1,
                    self._max_retries + 1,
                )
                await self._sleep(delay)

    async def _pace(self, address: str) -> None:
        """Витримати паузу перед наступним листом на ту саму адресу."""
        now = self._now()
        due = self._next_slot.get(address)
        if due is not None and due > now:
            await self._sleep(due - now)
        self._next_slot[address] = self._now() + self._min_interval

    def _backoff(self, attempt: int) -> float:
        """1 → 2 → 4 с, але не більше за стелю."""
        return min(
            settings.email_retry_backoff_seconds * 2.0**attempt,
            settings.email_retry_backoff_max_seconds,
        )

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()
