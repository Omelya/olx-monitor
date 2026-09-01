"""Відправка вебхуків: ретраї, темп на адресу.

Уся «ввічливість до чужого сервера» зібрана тут, окремо від логіки доставки, —
так само як `app/webpush/sender.py` тримає ввічливість до push-сервісів, а
`app/mail/sender.py` — до релея.

**Темп найм'якший із чотирьох каналів, і це не недогляд.** Пауза між запитами
на одну адресу — 0,5 с, стеля на прохід — 20. Причина в тому, хто на іншому
кінці: у Telegram, пошти й push адресат — людина, і частота обмежена тим,
скільки сповіщень вона витримає. Тут адресат — чужий код, який сам вирішує, що
робити з подією: складе в чергу, запише в базу, промовчить. Стримувати його
темпом «щоб не набриднути» немає сенсу — обмежують нас лише ліміти самого
приймача, і про них він скаже 429, а не образою.

**Ретраїмо тільки те, що має шанс поїхати з другого разу** — 5xx, 408, обрив,
таймаут. `4xx` і редирект не ретраяться ніколи: приймач сказав «ні» усвідомлено,
і повторення дасть те саме, лише втричі.

⚠️ **Ретрай вебхука — це можливий дубль на боці отримувача.** Таймаут не
означає, що запит не дійшов: він міг дійти, виконатися й не встигнути
відповісти. Саме тому в тілі є `event.id` (`app/webhook/messages.py`) — ключ,
за яким отримувач відсіє повтор. Мітка часу підпису при цьому **не**
оновлюється між спробами: інакше кожна спроба виглядала б як окрема подія.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.config import settings
from app.webhook.errors import WebhookRateLimitError, WebhookTemporaryError
from app.webhook.transport import WebhookTarget, WebhookTransport

logger = logging.getLogger(__name__)

#: Функція сну — параметр, щоб тести не чекали по-справжньому.
Sleeper = Callable[[float], Awaitable[None]]


class WebhookSender:
    """Один відправник на прохід доставки; тримає темп по кожній адресі."""

    def __init__(
        self,
        transport: WebhookTransport,
        *,
        max_retries: int | None = None,
        min_interval_per_url: float | None = None,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._transport = transport
        self._max_retries = (
            settings.webhook_send_max_retries if max_retries is None else max_retries
        )
        self._min_interval = (
            settings.webhook_min_interval_per_url_seconds
            if min_interval_per_url is None
            else min_interval_per_url
        )
        self._sleep = sleep
        self._next_slot: dict[str, float] = {}

    async def send(self, target: WebhookTarget, body: bytes, *, timestamp: int) -> None:
        """Надіслати одне тіло на одну адресу.

        Кидає помилки з `app/webhook/errors.py`: рішення, що робити з
        конкретним наслідком (деактивувати канал, позначити `failed`,
        відкласти), належить тому, хто веде чергу.

        `timestamp` приходить ззовні й **не** перераховується між спробами —
        див. докстрінг модуля.
        """
        url = target.url
        await self._pace(url)
        for attempt in range(self._max_retries + 1):
            try:
                await self._transport.send(target, body, timestamp=timestamp)
                return
            except WebhookRateLimitError as exc:
                # Пауза стосується всієї адреси — тримаємо її навіть тоді,
                # коли спроби вичерпані й виняток піде далі.
                self._postpone(url, exc.retry_after)
                if exc.retry_after > settings.webhook_max_retry_after_seconds:
                    logger.warning(
                        "Вебхук %s: просять чекати %.0f с — лишаю на наступний цикл",
                        _short(url),
                        exc.retry_after,
                    )
                    raise
                if attempt >= self._max_retries:
                    raise
                logger.info("Вебхук %s: 429, чекаю %.0f с", _short(url), exc.retry_after)
                await self._sleep(exc.retry_after)
            except WebhookTemporaryError as exc:
                if attempt >= self._max_retries:
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "Вебхук %s: тимчасовий збій (%s) — повтор через %.1f с (спроба %s з %s)",
                    _short(url),
                    exc,
                    delay,
                    attempt + 1,
                    self._max_retries + 1,
                )
                await self._sleep(delay)

    async def _pace(self, url: str) -> None:
        """Витримати паузу перед наступним запитом на ту саму адресу."""
        now = self._now()
        due = self._next_slot.get(url)
        if due is not None and due > now:
            await self._sleep(due - now)
        self._next_slot[url] = self._now() + self._min_interval

    def _postpone(self, url: str, seconds: float) -> None:
        self._next_slot[url] = max(self._next_slot.get(url, 0.0), self._now() + max(seconds, 0.0))

    def _backoff(self, attempt: int) -> float:
        """1 → 2 → 4 с, але не більше за стелю."""
        return min(
            settings.webhook_retry_backoff_seconds * 2.0**attempt,
            settings.webhook_retry_backoff_max_seconds,
        )

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()


def _short(url: str) -> str:
    """Адреса в лог — без шляху й параметрів.

    Повний URL вебхука не секрет, але в шляху люди регулярно тримають токен
    (`/hooks/T00000/B00000/xxxx` у Slack — рівно такий вигляд). У логах
    достатньо знати, до якого сервера ми ходили. Той самий прийом, що `_short`
    для endpoint у `app/webpush/sender.py`.
    """
    return url.split("/")[2] if url.count("/") > 2 else url[:32]
