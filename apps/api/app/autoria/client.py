"""HTTP-клієнт до стрічки AUTO.RIA — друга реалізація `OlxSearcher`.

Крок 6 роадмапу §2.5.2. Точка підключення вже існувала: `FilterPoller` приймає
не `OlxClient`, а Protocol `OlxSearcher` (`app/services/polling.py`) — будь-що
з `iter_search(...) -> AsyncIterator[SearchPage]` і властивістю `stats`.
Реєструвати нічого не треба, `AutoRiaClient` відповідає йому структурно.

**Чому власний пакет, а не `app/olx/`.** Це інше джерело: інший протокол
(HTML замість JSON), інший часовий пояс, інша крихкість. Покласти його всередину
`app/olx/` означало б зробити ім'я того пакета неправдою.

**Чому `SearchPage` і `Offer` — чужі, з `app/olx/models.py`.** Це не недогляд і
не лінь. `SearchPage` — це **словник контракту `OlxSearcher`**, а не тип OLX:
його читає `FilterPoller`, його розкладає `ListingStore`, на ньому стоїть уся
подальша механіка новизни. Завести другу, «свою» сторінку означало б або
конвертувати її в чужу перед віддачею (той самий тип, тільки двома шарами
глибше), або переписувати `FilterPoller` під два типи. Ціна цього рішення
названа чесно: кілька полів `Offer` для AUTO.RIA завжди порожні
(`category_id`, гео-id, `business`), і це видно в `app/autoria/parsing.py`.

──────────────────────────── ввічливість ────────────────────────────

Пауза між запитами обов'язкова — це чужий продакшн, і жодного дозволу на
навантаження в нас немає. Механіка взята з `OlxClient` дослівно: мінімальний
інтервал на рівні екземпляра (один клієнт = одна черга), ретраї з
експоненційним бекофом на 5xx/429/мережевих збоях і **жодних ретраїв на решті
4xx** — повторювати «ти неправильно склав запит» немає сенсу.

⚠️ **403 не обходиться — тут, у клієнті.** Ні підміни User-Agent, ні
headless-браузера, ні проксі, ні логіну (§12.1 `docs/competitors.md`; обидві
розвідки трималися того самого правила). 403 піднімає `AutoRiaBlockedError` і на
цьому зупиняється.

Ця норма **звужена, а не скасована** (13.09.2026, §2.6 `docs/roadmap.md`).
Власник продукту ухвалив запустити М12 — окремий сервіс обходу антибот-перевірки
зі своїм рантаймом, своїм rate limit і своєю політикою. Межа проведена свідомо і
проходить саме тут: **обхід живе в тому сервісі, а не в клієнті джерела.** Сенс
межі — «один шов»: проксі, ключі й політика частоти мають бути в одному місці,
де їх видно й де можливий аудит; клієнт, який заведе собі власний обхід, цей шов
розриває.

Тому: якщо колись знадобиться читати AUTO.RIA крізь захист — правильна правка
не «додати сюди ретрай з іншим User-Agent», а **перевести клієнт на
`POST /fetch` сервісу М12** (це пункт 4 «Готово, коли» в §2.6). Поки цього
переведення немає, поведінка на 403 лишається без змін, і повертати її «назад у
403» після появи сервісу — не потрібно: обходу тут не було й не буде.

──────────────────────────── чого клієнт не робить ────────────────────────────

**Не мапить `FilterParams` у параметри AUTO.RIA.** `params` приймається заради
контракту, і з нього використовується лише `query` — як текстовий пошук. Решта
полів `FilterParams` — це діалект OLX (`category_id`, `filter_enum_*`,
`region_id` з таксономії OLX), і перекласти їх у діалект AUTO.RIA не можна
вгадуванням: своя розвідка параметрів стрічки не робилась, а перевірка
показала, що **невідомі параметри стрічка мовчки ігнорує** — тобто помилка тут
не впала б, а віддала б не ту вибірку. Це названий залишок кроку 6, і робити
його треба з виміром, а не з голови.

**Не ходить на сторінку оголошення.** Дати там немає взагалі (§2.5, вимір
#774), тобто збагачення деталями не дало б головного, заради чого воно
робиться, а коштувало б N запитів на прохід.

**Не віддає фото** — порожній список, свідомо. Причина й ціна — у докстрінгу
`app/autoria/parsing.py`.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Mapping
from types import TracebackType
from typing import Any, Final, Self

import httpx

from app.autoria.errors import (
    AutoRiaBlockedError,
    AutoRiaHTTPError,
    AutoRiaRateLimitError,
    AutoRiaServerError,
    AutoRiaTransportError,
)
from app.autoria.parsing import parse_feed
from app.core.config import settings
from app.olx import MAX_LIMIT, OlxRequestStats, SearchPage, ShouldContinue
from app.olx.models import Offer
from app.schemas.filter import FilterParams

logger = logging.getLogger(__name__)

#: Шлях «класичного» шаблону стрічки. Саме він, а не `/uk/search/`: у нового
#: React-шаблону точного часу публікації немає (§2.5.2).
FEED_PATH: Final = "/uk/car/used/"

#: Скільки карток просимо на сторінці. Стрічка приймає `size`, але **не** будь-
#: який: перевірено, що `size=20` віддає 20, а `size=10` — ті самі 20. Тобто
#: параметр діє «до найближчої підтриманої сходинки», і покладатися на точне
#: число не можна — беремо як побажання, а не як контракт.
FEED_PAGE_SIZE: Final = 20

#: Стеля сторінок за прохід — та сама, що в OLX-клієнта. Причина спільна: не
#: дати предикату, який завжди каже «далі», вичерпати всю стрічку.
DEFAULT_MAX_PAGES: Final = 5


class AutoRiaClient:
    """Асинхронний клієнт до стрічки AUTO.RIA.

    Один екземпляр = одна черга ввічливості. Використовувати як контекстний
    менеджер:

    ```python
    async with AutoRiaClient() as autoria:
        async for page in autoria.iter_search(params, should_continue=lambda _: False):
            for offer in page.offers:
                print(offer.title, offer.created_time)
    ```
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        min_request_interval: float | None = None,
        max_retries: int | None = None,
        user_agent: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._min_request_interval = (
            settings.autoria_min_request_interval_seconds
            if min_request_interval is None
            else min_request_interval
        )
        self._max_retries = settings.olx_max_retries if max_retries is None else max_retries
        self._backoff_base = settings.olx_retry_backoff_seconds
        self._backoff_max = settings.olx_retry_backoff_max_seconds
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._requests = 0
        self._blocked = 0
        self._retries = 0

        self._client = httpx.AsyncClient(
            base_url=base_url or settings.autoria_base_url,
            timeout=httpx.Timeout(
                settings.olx_timeout_seconds if timeout is None else timeout,
                connect=5.0,
            ),
            follow_redirects=True,
            headers={
                # ⚠️ Власний UA, не підміна під браузер. Обидві розвідки ходили
                # саме так і отримали 200; підміняти його в цьому клієнті
                # заборонено (§12.1) — браузерний відбиток, якщо він колись
                # знадобиться, живе в сервісі М12 (§2.6), а не тут.
                "User-Agent": user_agent or settings.autoria_user_agent,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "uk-UA,uk;q=0.9",
            },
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

    @property
    def stats(self) -> OlxRequestStats:
        """Зріз лічильників за весь вік екземпляра — половина контракту.

        Тип чужий (`OlxRequestStats`) з тієї ж причини, що й `SearchPage`: його
        читає `FilterPoller` і кладе в `poll_runs`, тобто це словник контракту,
        а не тип OLX. Заводити ідентичний власний означало б конвертувати його
        перед кожною віддачею.
        """
        return OlxRequestStats(
            requests=self._requests, blocked=self._blocked, retries=self._retries
        )

    async def search(self, params: FilterParams, *, page: int = 1) -> SearchPage:
        """Одна сторінка стрічки.

        `page` — 1-based, як у самій стрічки (`?page=2`). У `SearchPage.offset`
        лягає перерахунок у зміщення, щоб телеметрія читалася так само, як для
        OLX.
        """
        html = await self._get_text(FEED_PATH, _query(params, page=page))
        offers, has_next = parse_feed(html)
        return _as_page(offers, has_next=has_next, page=page)

    async def iter_search(
        self,
        params: FilterParams,
        *,
        should_continue: ShouldContinue,
        limit: int = MAX_LIMIT,
        offset: int = 0,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> AsyncIterator[SearchPage]:
        """Читати сторінки, доки `should_continue(page)` каже «далі».

        Сигнатура — контракт `OlxSearcher`, тож `limit` і `offset` тут є, але
        значать інше, ніж у OLX: стрічка не приймає ані довільного розміру
        сторінки, ані зміщення в елементах — тільки номер сторінки. Тому
        `limit` ігнорується (розмір диктує сама стрічка), а `offset`
        переводиться в номер першої сторінки. Мовчки, а не помилкою: викликач —
        це `FilterPoller`, спільний для обох джерел, і падати на тому, що він
        передав звичні для OLX числа, було б безглуздо.
        """
        first_page = offset // FEED_PAGE_SIZE + 1
        for number in range(max_pages):
            page = await self.search(params, page=first_page + number)
            yield page
            if not page.has_next or not await _should_continue(should_continue, page):
                return

    # ────────────────────────────── транспорт ──────────────────────────────

    async def _get_text(self, path: str, query: Mapping[str, Any]) -> str:
        """GET із паузою ввічливості, ретраями й розрізненням 403.

        Форма повторює `OlxClient._get_json` навмисно: два клієнти до чужих
        продакшенів мають поводитись однаково, інакше ввічливість одного нічого
        не варта.
        """
        attempt = 0
        while True:
            await self._wait_turn()
            try:
                self._requests += 1
                response = await self._client.get(path, params=dict(query))
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise AutoRiaTransportError(f"AUTO.RIA не відповів: {exc}") from exc
                attempt += 1
                self._retries += 1
                await self._sleep_backoff(attempt)
                continue

            error = self._classify(response)
            if error is None:
                return response.text
            # Повторюємо рівно те, що має шанс відповісти інакше: 5xx і 429.
            # 403 не повторюємо тут (нас упізнали, і повтор тим самим клієнтом
            # дасть той самий 403); обхід — не справа клієнта, він винесений
            # у сервіс М12 (§2.6 docs/roadmap.md). Решту 4xx — бо повторювати
            # «ти неправильно склав запит» безглуздо.
            retryable = isinstance(error, (AutoRiaServerError, AutoRiaRateLimitError))
            if not retryable or attempt >= self._max_retries:
                raise error
            attempt += 1
            self._retries += 1
            await self._sleep_backoff(attempt)

    def _classify(self, response: httpx.Response) -> AutoRiaHTTPError | None:
        """Відповідь → виняток або `None`, якщо все гаразд."""
        status = response.status_code
        if status < 400:
            return None
        if status == 403:
            self._blocked += 1
            # Гучно й окремо: це не «щось пішло не так», а «нас упізнали».
            logger.error(
                "AUTO.RIA відповів 403 — імовірно WAF. Клієнт обхід не робить: "
                "обхід винесений у сервіс М12 (§2.6 docs/roadmap.md, §12.1 docs/competitors.md)"
            )
            return AutoRiaBlockedError(status, "AUTO.RIA відповів 403 (WAF)")
        if status == 429:
            return AutoRiaRateLimitError(status, "AUTO.RIA відповів 429 — забагато запитів")
        if status >= 500:
            return AutoRiaServerError(status, f"AUTO.RIA відповів {status}")
        return AutoRiaHTTPError(status, f"AUTO.RIA відповів {status}")

    async def _wait_turn(self) -> None:
        """Мінімальна пауза між запитами — на рівні екземпляра, під локом.

        Лок навмисно: без нього два паралельні `iter_search` того самого
        клієнта дали б подвійну частоту, тобто рівно те, від чого пауза
        захищає.
        """
        async with self._lock:
            if self._min_request_interval <= 0:
                self._last_request_at = asyncio.get_running_loop().time()
                return
            loop = asyncio.get_running_loop()
            if self._last_request_at is not None:
                elapsed = loop.time() - self._last_request_at
                if elapsed < self._min_request_interval:
                    await asyncio.sleep(self._min_request_interval - elapsed)
            self._last_request_at = loop.time()

    async def _sleep_backoff(self, attempt: int) -> None:
        delay = min(self._backoff_base * 2 ** (attempt - 1), self._backoff_max)
        # Джитер: random тут не криптографія, а розведення воркерів у часі —
        # так само, як в `OlxClient._backoff_delay`.
        await asyncio.sleep(delay * (0.5 + random.random() / 2))


def _query(params: FilterParams, *, page: int) -> dict[str, Any]:
    """`FilterParams` → параметри стрічки.

    Свідомо майже порожній: див. «чого клієнт не робить» у докстрінгу модуля.
    Береться лише текстовий запит — єдине поле, чиє значення однакове в обох
    діалектах.
    """
    query: dict[str, Any] = {"page": page, "size": FEED_PAGE_SIZE}
    if params.query:
        query["q"] = params.query
    return query


def _as_page(offers: list[Offer], *, has_next: bool, page: int) -> SearchPage:
    """Розібрані оголошення → `SearchPage`.

    ⚠️ **`promoted` завжди порожній, і всі картки йдуть в органіку.** Промо на
    AUTO.RIA у стрічці є (слоти нових авто, `data-advertisement-type="NewAuto"`),
    але, на відміну від OLX, вони **несуть той самий час публікації** й нічим
    не відрізняються з боку відсічки свіжості. Відкидати їх означало б викидати
    справжні оголошення; окремий список під них завели б, якби `FilterPoller`
    їх читав, — він не читає.
    """
    return SearchPage(
        offers=tuple(offers),
        has_next=has_next,
        limit=FEED_PAGE_SIZE,
        offset=(page - 1) * FEED_PAGE_SIZE,
    )


async def _should_continue(predicate: ShouldContinue, page: SearchPage) -> bool:
    """Предикат може бути і синхронним, і асинхронним — як у `OlxClient`."""
    verdict = predicate(page)
    if isinstance(verdict, bool):
        return verdict
    return await verdict
