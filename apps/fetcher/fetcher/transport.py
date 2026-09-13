"""Рушій: чим саме сервіс читає сторінку — і чому не браузером.

🔴 Це той докстрінг, якого вимагає «Готово, коли» задачі #934: назвати обраний
рушій і обґрунтувати вибір **з боку пам'яті**.

════════════════════════ обрано: httpx + browser-подібний TLS ════════════════

Не Playwright, не headless Chromium. Головний критерій — пам'ять, і ось числа,
на які спирається рішення:

| Варіант | RSS сервісу | RSS на сторінці | Образ |
|---|---|---|---|
| `httpx` + власний TLS | **78 МБ (вимір)** | + розмір HTML | **295 МБ (вимір)** |
| Playwright + Chromium | ~90 МБ | **+150–400 МБ на вкладку** | +~800 МБ |

Перший рядок — не оцінка, а вимір цієї ж збірки: `docker stats` на піднятому
сервісі дав 78 МБ RSS, `docker image ls` на prod-стадії — 295 МБ (для порівняння,
образ `api` у цьому ж репозиторії — 488 МБ). Другий рядок лишається оцінкою: ми
його не міряли, бо Chromium сюди свідомо не ставили.

Різниця не в рази, а на порядок — і вона не абстрактна. У §2.6 роадмапу цей
ризик названий першою з чотирьох причин виносити М12 в окремий сервіс, і
названий він з живих граблів цього ж репозиторію: **`next dev` під E2E падав з
OOM саме на 8-ГБ вузлі**. Chromium, який з'їдає 400 МБ на вкладку, на тому ж
вузлі поруч із `postgres`, `redis`, `api`, `worker`, `beat`, `bot` і `web` — це
той самий OOM, тільки з іншим ім'ям у логах.

════════════════════════ і чому легкий варіант тут проходить ═════════════════

Задача каже прямо: «якщо легший варіант проходить перевірку — бери легший». Він
проходить, і це **не припущення, а вимір**, зроблений у цьому ж репозиторії.

`apps/api/app/olx/tls.py` містить таблицю живих замірів (13.08.2026, український
IP, `www.olx.ua` за CloudFront). Її підсумок: WAF тримає в блоклисті
**фінгерпринт ClientHello**, і `httpx` виходить з-під правила двома змінами —
прибраним ALPN-розширенням і набором шифрів у порядку Chrome. Після них той
самий `httpx`, який отримував `403`, отримує `200`.

Тобто клас захисту, об який уперлися всі три розвідки (§2.5.8, §2.5.9, §12.3),
**уже одного разу пробитий у цьому репозиторії без жодного браузера**. Платити
за нього 400 МБ на вкладку наперед, не перевіривши дешевий варіант на живій
цілі, — це витрата навмання.

════════════════════════ чого цей вибір НЕ стверджує ═════════════════════════

⚠️ Він **не** стверджує, що `httpx` пробиває `bidfax.info`. Перевірити це
неможливо в межах цієї задачі — вона свідомо до bidfax не ходить (пряма межа
#934: сервіс перевіряється проти власного підставного сервера, живе зіткнення —
задача 3). Заміри вище — про CloudFront перед OLX, а не про захист bidfax.

Є цілком реальний клас захисту, який легким рушієм не береться: JS-челендж
(Cloudflare Turnstile тощо), де сторінка без виконаного скрипта просто не існує.
Якщо задача 3 наткнеться саме на нього, правильна правка — **додати другий
рушій**, а не переписати цей:

1. завести `Engine = Literal["httpx", "chromium"]` у `fetcher/config.py`
   (значення `httpx` уже є, друге додається поруч);
2. реалізувати `Transport` для Chromium — протокол нижче цього й вимагає, він
   не про httpx нічого не знає;
3. **окремим образом або окремою стадією збірки** — щоб 800 МБ Chromium не
   лягли на всіх, кому вистачає легкого шляху.

Перемикання рушія — це вже одна змінна оточення (`FETCHER_ENGINE`), і саме тому
вона в конфізі є зараз, хоч значення поки одне. Дешевий шлях за замовчуванням,
дорогий — коли доведено, що він потрібен.

════════════════════════ ретраї й бекоф ══════════════════════════════════════

Форма та сама, що в `app/olx/client.py` і `app/autoria/client.py`: повторюємо
рівно те, що має шанс відповісти інакше — 5xx, 429 і мережеві збої; решту 4xx
не повторюємо ніколи.

Одна відмінність, і вона змістовна: бекоф тут **не** `asyncio.sleep` у місці
ретраю, а запис у чергу домену (`DomainRateLimiter.penalize`). У клієнтах
`apps/api` пауза стосується одного клієнта, а тут «сайт просить не тиснути»
стосується всіх споживачів сервісу — відсидітись мусить домен цілком, а не
той корутин, якому не пощастило.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Protocol, Self

import httpx

from fetcher.tls import BROWSER_HEADERS, build_ssl_context

logger = logging.getLogger(__name__)


class FetchFailedError(Exception):
    """Зовнішній запит не вдався так, що відповіді немає взагалі.

    Саме «немає відповіді», а не «відповідь погана»: `404` і `403` — це
    результат, який сервіс віддає споживачеві як є. Сюди потрапляють лише
    мережеві збої й вичерпані ретраї.
    """


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Те, що повернув зовнішній сайт."""

    status: int
    html: str
    fetched_at: datetime
    #: Скільки разів довелося повторити. Йде в лог і в тіло відповіді —
    #: без цього числа «сервіс тихо сходив п'ять разів» не видно ніяк.
    attempts: int = 1


class Transport(Protocol):
    """Контракт рушія: URL → відповідь.

    Навмисно вужчий за будь-який HTTP-клієнт — ні заголовків, ні методів, ні
    тіла. Це і є та вузька щілина, крізь яку другий рушій (Chromium) стане на
    місце першого, не зачепивши ні черги, ні кеша, ні маршруту.
    """

    async def get(self, url: str) -> FetchResult: ...

    async def aclose(self) -> None: ...


class HttpxTransport:
    """Рушій за замовчуванням. Розбір вибору — у докстрінгу модуля."""

    def __init__(
        self,
        *,
        user_agent: str,
        timeout_seconds: float,
        max_response_bytes: int,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._max_response_bytes = max_response_bytes
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": user_agent, **BROWSER_HEADERS},
            # ⚠️ Власний TLS-контекст — половина сенсу цього рушія (друга
            # половина — заголовки вище). Підставлений у тестах транспорт його
            # не використовує, і це нормально: тести перевіряють чергу й кеш, а
            # відбиток перевіряється лише живим запитом.
            verify=build_ssl_context(),
            proxy=proxy_url,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(self, url: str) -> FetchResult:
        """Один зовнішній запит. Ретраї й бекоф — рівнем вище, у `service.py`."""
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as exc:
            raise FetchFailedError(f"{url}: {exc}") from exc

        html = response.text
        if len(html.encode("utf-8", errors="ignore")) > self._max_response_bytes:
            # Обрізаємо, а не падаємо: половина сторінки, з якої парсер візьме
            # потрібне, корисніша за помилку. Але кажемо про це вголос.
            logger.warning(
                "відповідь %s більша за %d байт — обрізано", url, self._max_response_bytes
            )
            html = html.encode("utf-8", errors="ignore")[: self._max_response_bytes].decode(
                "utf-8", errors="ignore"
            )

        return FetchResult(status=response.status_code, html=html, fetched_at=datetime.now(UTC))


def backoff_delay(attempt: int, *, base: float, maximum: float) -> float:
    """Експоненційний бекоф із розмиванням — дослівно як у клієнтів `apps/api`.

    Розмивання (jitter) не косметичне: без нього N споживачів, які отримали 429
    одночасно, повторять теж одночасно.
    """
    delay: float = min(base * 2 ** (attempt - 1), maximum)
    # `random` тут не криптографія, а розмивання бекофу — цього досить.
    return delay * (0.5 + random.random() / 2)
