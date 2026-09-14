"""Склейка: кеш → черга домену → рушій. Тут живе порядок кроків.

Порядок не довільний, і міняти його не можна:

1. **кеш** — влучення не породжує ні черги, ні запиту назовні. Це прямий зміст
   критерію 5 М100 («повторний показ того самого VIN не породжує жодного нового
   запиту»): якби черга стояла першою, повтор коштував би секунди очікування на
   порожньому місці, а під навантаженням — ще й `429` від власного ліміту;
2. **черга домену** — і лише після того, як стало ясно, що йти таки треба;
3. **рушій** — один зовнішній запит;
4. **запис у кеш** — те, що має право туди лягти (розбір у `cache.py`).

⚠️ Один наслідок цього порядку варто назвати вголос: жодного зовнішнього запиту
не існує без пройденої черги. Тобто «обійти rate limit» у цьому сервісі можна
лише правкою цього файлу — і саме на цьому стоїть тест
`tests/test_rate_limit.py`, який вимагає §2.6 п. 5.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from fetcher.cache import CachedPage, ResponseCache
from fetcher.ratelimit import DomainRateLimiter, QueueTimeoutError
from fetcher.transport import FetchFailedError, Transport, backoff_delay

logger = logging.getLogger(__name__)

#: Статуси, які мають шанс відповісти інакше. Решту 4xx не повторюємо ніколи —
#: та сама норма, що в `app/olx/client.py` і `app/autoria/client.py`.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class UnsupportedUrlError(ValueError):
    """URL, у який сервіс не піде: не http(s) або без хоста.

    Окремий тип, бо це єдина перевірка, що стоїть **перед** усім іншим: без
    хоста немає ключа черги, а отже й rate limit. Пускати такий URL далі
    означало б завести шлях повз обмеження частоти.
    """


@dataclass(frozen=True, slots=True)
class FetchOutcome:
    """Відповідь сервісу споживачеві."""

    status: int
    html: str
    fetched_at: datetime
    #: Звідки взялася відповідь. Це не діагностика «на майбутнє», а те, чим
    #: перевіряється критерій 5 М100: споживач бачить, що повтор не коштував
    #: походу назовні.
    cached: bool
    host: str
    #: Скільки секунд запит простояв у черзі домену.
    waited_seconds: float = 0.0
    attempts: int = 0


def host_of(url: str) -> str:
    """Домен як ключ черги. Порт і схема відкидаються, регістр нормалізується.

    Порт відкидається свідомо: `example.com` і `example.com:8443` — це один
    чужий сервер, і дві черги до нього дали б подвійну частоту. Так само
    `WWW.Example.COM` і `www.example.com`.

    ⚠️ Піддомени НЕ згортаються до реєстрованого домену (`a.example.com` і
    `b.example.com` — дві різні черги). Згортання вимагало б списку публічних
    суфіксів (окрема залежність і власні граблі з `co.uk`), а виграш сумнівний:
    піддомени часто справді різні сервери. Якщо колись знадобиться — це правка
    рівно цієї функції.
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise UnsupportedUrlError(f"підтримуються лише http(s), а не {parts.scheme!r}")
    host = (parts.hostname or "").lower()
    if not host:
        raise UnsupportedUrlError("в URL немає хоста")
    return host


class FetchService:
    """Єдиний вхід до зовнішнього світу.

    Усі три складники — у конструктор: та сама форма, що в `DictionaryService`
    з `apps/api`, і саме вона дозволяє тесту підставити `fakeredis` і
    підставний транспорт, не піднімаючи ані Redis, ані мережі.
    """

    def __init__(
        self,
        *,
        cache: ResponseCache,
        limiter: DomainRateLimiter,
        transport: Transport,
        max_retries: int,
        backoff_seconds: float,
        backoff_max_seconds: float,
    ) -> None:
        self._cache = cache
        self._limiter = limiter
        self._transport = transport
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._backoff_max = backoff_max_seconds

    async def fetch(
        self,
        url: str,
        *,
        max_age_seconds: float | None = None,
        force: bool = False,
    ) -> FetchOutcome:
        """Прочитати сторінку — з кеша або назовні.

        `force=True` пропускає **читання** кеша, але не чергу: примусове
        оновлення лишається таким самим ввічливим, як звичайний запит. Запис у
        кеш при цьому відбувається як завжди.
        """
        host = host_of(url)

        if not force:
            cached = await self._cache.get(url, max_age_seconds=max_age_seconds)
            if cached is not None:
                logger.debug("кеш: влучення на %s (вік %.0f с)", url, cached.age_seconds)
                return FetchOutcome(
                    status=cached.status,
                    html=cached.html,
                    fetched_at=cached.fetched_at,
                    cached=True,
                    host=host,
                )

        result = await self._fetch_outside(url, host)
        await self._cache.set(
            url,
            CachedPage(status=result.status, html=result.html, fetched_at=result.fetched_at),
        )
        return result

    async def _fetch_outside(self, url: str, host: str) -> FetchOutcome:
        """Похід назовні з чергою, ретраями й бекофом.

        🔴 Кожна ітерація починається з `limiter.wait()` — включно з ретраями.
        Це навмисно: повтор — це такий самий зовнішній запит, і виводити його
        з-під обмеження частоти означало б дозволити 4 запити поспіль там, де
        дозволений один.
        """
        waited_total = 0.0
        attempt = 0
        #: Остання відповідь, за яку ми вже заплатили зовнішнім запитом.
        #: Потрібна на випадок, коли чергу переповнить саме ретрай — див. нижче.
        last: FetchOutcome | None = None

        while True:
            attempt += 1
            try:
                reservation = await self._limiter.wait(host)
            except QueueTimeoutError:
                # ⚠️ Черга переповнилася вже ПІСЛЯ того, як ми сходили назовні
                # (бекоф за 429/5xx відсунув слот далі, ніж споживач готовий
                # чекати). Відповідь у нас на руках і за неї вже заплачено
                # запитом до чужого сайту — віддати її чесніше, ніж підняти
                # `429` і викинути роботу: повтор усе одно почався б з нуля,
                # тобто сайт отримав би ті самі запити ще раз.
                #
                # Якщо ж ми не встигли сходити жодного разу (`last is None`) —
                # піднімаємо як було: це чесне «спробуй пізніше» ДО походу.
                if last is None:
                    raise
                logger.warning(
                    "%s: черга переповнилась після %d зовнішніх запитів — "
                    "віддаю останню отриману відповідь (%d) замість 429",
                    host,
                    attempt - 1,
                    last.status,
                )
                return last
            waited_total += reservation.wait_seconds

            try:
                result = await self._transport.get(url)
            except FetchFailedError:
                if attempt > self._max_retries:
                    raise
                await self._penalize(host, attempt)
                continue

            outcome = FetchOutcome(
                status=result.status,
                html=result.html,
                fetched_at=result.fetched_at,
                cached=False,
                host=host,
                waited_seconds=waited_total,
                attempts=attempt,
            )
            last = outcome

            if result.status not in RETRYABLE_STATUSES or attempt > self._max_retries:
                if result.status in RETRYABLE_STATUSES:
                    logger.warning(
                        "%s віддав %d і після %d спроб — віддаю як є",
                        host,
                        result.status,
                        attempt,
                    )
                return outcome

            logger.info("%s віддав %d — повтор %d", host, result.status, attempt)
            await self._penalize(host, attempt)

    async def _penalize(self, host: str, attempt: int) -> None:
        """Відсунути чергу домену на бекоф — розбір у докстрінгу `transport.py`."""
        delay = backoff_delay(attempt, base=self._backoff, maximum=self._backoff_max)
        await self._limiter.penalize(host, delay)


def utcnow() -> datetime:
    """Поточний час у UTC — одним іменем, щоб тести могли його підмінити."""
    return datetime.now(UTC)
