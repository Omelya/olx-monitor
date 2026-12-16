"""HTTP-клієнт до пошуку AUTO.RIA — друга реалізація `OlxSearcher`.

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

──────────────────────────── що клієнт робить з фільтром ────────────────────────────

🔴 **З 16.12.2026 фільтр передається джерелу — бо джерело тепер його приймає.**
Попередня версія ходила в «класичну» стрічку `/uk/car/used/`, яка (вимір #980,
32 запити) не приймала жодного параметра, і відсів жив лише в
`app/autoria/matching.py`. 14.12.2026 стрічку перевели на новий шаблон без
точного часу публікації, і перевага, заради якої її обирали, зникла. Пошук
`/uk/search/` натомість звужується за маркою, моделлю, роком, ціною в USD,
пробігом і розмитненням — виміряно на Audi A3 (`build_query`).

Ланцюжок за прохід такий:

1. марка й модель фільтра OLX → id каталогу AUTO.RIA (`app/autoria/catalog.py`;
   один запит на пару на процес, далі кеш);
2. `GET /uk/search/?…&order=7&page=N` — сортування «за датою оновлення,
   спершу нові», інакше перша сторінка впорядкована за промо;
3. розбір стану `__PINIA__` (`app/autoria/parsing.py`);
4. локальний відсів (`app/autoria/matching.py`) — **страховка, а не основний
   фільтр**: перевіряє марку/модель за посиланням картки і те, чого пошук не
   приймає (ціна не в USD, текст запиту).

⚠️ **Невідома марка чи модель — відмова, а не пошук ширше**
(`AutoRiaUnmappableError`). Пошук без звуження — це рівно та скарга, з якої
почалась задача: «на Audi A3 приходять зовсім інші записи».

**Не ходить на сторінку оголошення.** Дати там немає взагалі, тобто збагачення
деталями коштувало б N запитів на прохід і не дало б головного.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Mapping
from types import TracebackType
from typing import Any, Final, Self

import httpx

from app.autoria.catalog import CatalogIds, resolve, target_for
from app.autoria.errors import (
    AutoRiaBlockedError,
    AutoRiaHTTPError,
    AutoRiaRateLimitError,
    AutoRiaServerError,
    AutoRiaTransportError,
)
from app.autoria.matching import (
    MILEAGE_FILTER_KEY,
    YEAR_FILTER_KEY,
    apply_filter,
    catalog_matches,
)
from app.autoria.parsing import parse_search
from app.core.config import settings
from app.olx import MAX_LIMIT, OlxRequestStats, SearchPage, ShouldContinue
from app.olx.models import Offer
from app.schemas.filter import FilterParams

logger = logging.getLogger(__name__)

#: Сторінка пошуку. З 14.12.2026 «класична» стрічка `/uk/car/used/` віддає новий
#: шаблон без точного часу публікації, тож перевага, заради якої її обирали,
#: зникла, — а пошук, на відміну від неї, **приймає фільтри** (виміряно
#: 16.12.2026: марка, модель, рік, ціна в USD, пробіг, розмитнення). Див.
#: `docs/autoria-redesign-2026-12.md`.
SEARCH_PATH: Final = "/uk/search/"

#: Карток на сторінці (`limit`). Нумерація сторінок — **з нуля** (`page=0`).
PAGE_SIZE: Final = 20

#: Сортування «за датою оновлення, спершу нові» — без нього перша сторінка
#: впорядкована за промо-рангом («ТОП 128 … ТОП 72»), і логіка догортання
#: `FilterPoller` («зупинитись, коли пішли знайомі») не працює.
ORDER_BY_UPDATED: Final = 7

#: Код валюти в `price[0]`: 1 — USD (виміряно). Інші коди не виміряні, тож для
#: фільтрів у гривні чи євро межа ціни застосовується лише локально (`matching.py`).
PRICE_CURRENCY_CODES: Final = {"USD": 1}

#: Префікс блока марки в запиті: `all[0].any[0].brand=6`.
_BRAND_BLOCK: Final = "all[0].any[0]"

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
        self._cards_seen = 0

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

    @property
    def cards_seen(self) -> int:
        """Скільки карток стрічка віддала за вік екземпляра — **до** відсіву.

        🔴 Заради однієї відповіді: «джерело зламалось» чи «працює, але нічого
        не збіглось». Ззовні вони й досі нерозрізненні — підсумковий рядок
        проходу (`app/tasks/polling.py`, `_run_second_source`) показує лише те,
        що лишилось **після** відсіву, тобто нуль в обох випадках. Пара
        «карток у стрічці=60, оголошень=0» читається однозначно, а
        «карток у стрічці=0» — це вже розмова про 403 чи розмітку.

        Поза контрактом `OlxSearcher` навмисно: `OlxRequestStats` їде в
        `poll_runs`, а там немає ані колонки джерела, ані цього поняття — у
        OLX відсіву на нашому боці немає взагалі. Тому це властивість
        **клієнта AUTO.RIA**, яку читає той, хто його створив.
        """
        return self._cards_seen

    async def search(self, params: FilterParams, *, page: int = 0) -> SearchPage:
        """Одна сторінка пошуку, звужена фільтром і на боці джерела, і на нашому.

        `page` — **з нуля**, як у самого пошуку (`?page=0`). У `SearchPage.offset`
        лягає перерахунок у зміщення, щоб телеметрія читалася так само, як для
        OLX.

        ⚠️ `has_next` береться з **самого пошуку** (`totalPage`), а не з того, чи
        щось лишилося після локального відсіву: «на наступній сторінці є
        картки» і «серед них є підхожі» — різні твердження.
        """
        catalog = await resolve(target_for(params), self._fetch_catalog)
        html = await self._get_text(SEARCH_PATH, build_query(params, catalog, page=page))
        offers, total_pages = parse_search(html)
        self._cards_seen += len(offers)
        if offers and not any(catalog_matches(offer, catalog) for offer in offers):
            # Пошук уже звужений id-шниками, тож «жодна картка не та марка» —
            # це або зміна формату посилань, або чужий id у каталозі. Обидва
            # випадки мовчки з'їли б усі сповіщення — кажемо вголос.
            logger.warning(
                "AUTO.RIA віддав %s карток, і жодна не відповідає марці/моделі фільтра — "
                "перевірте формат посилань і каталог (%s)",
                len(offers),
                catalog,
            )
        return _as_page(
            apply_filter(offers, params, catalog=catalog),
            has_next=page + 1 < total_pages,
            page=page,
        )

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
        first_page = offset // PAGE_SIZE
        for number in range(max_pages):
            page = await self.search(params, page=first_page + number)
            yield page
            if not page.has_next or not await _should_continue(should_continue, page):
                return

    # ────────────────────────────── транспорт ──────────────────────────────

    async def _fetch_catalog(self, path: str) -> tuple[str, str]:
        """Сторінка каталогу для `app/autoria/catalog.py`: текст і кінцевий шлях."""
        response = await self._get(path, {})
        return response.text, response.url.path

    async def _get_text(self, path: str, query: Mapping[str, Any]) -> str:
        return (await self._get(path, query)).text

    async def _get(self, path: str, query: Mapping[str, Any]) -> httpx.Response:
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
                return response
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


def build_query(params: FilterParams, catalog: CatalogIds, *, page: int) -> dict[str, Any]:
    """Параметри `/uk/search/` з фільтра — лише ті, що виміряно діють.

    Виміряно 16.12.2026 на `brand=6&model=46` (Audi A3): `year[0]`, `mileage[1]`,
    `price[0]=1&price[2]`, `customs_cleared=1` звузили 181 картку до 32, і кожна
    з 32 відповідала всім умовам. Решта межі — симетричні половини тих самих
    масивів зі стану форми (`year: [від, до]`, `mileage: [від, до]`,
    `price: [валюта, від, до]`).

    📌 **Що не передається:** регіон (синтаксис і id областей AUTO.RIA не
    виміряні), ціна не в USD, стан авто. Те, що вміє `matching.py`, він
    застосовує після розбору — пошук тут лише звужує, а не вирішує.
    """
    extra = params.model_extra or {}
    query: dict[str, Any] = {
        "search_type": 1,
        "category": 1,
        "abroad": 0,
        "order": ORDER_BY_UPDATED,
        "page": page,
        "limit": PAGE_SIZE,
    }
    if catalog.brand is not None:
        query[f"{_BRAND_BLOCK}.brand"] = catalog.brand.brand_id
        for index, model in enumerate(catalog.models):
            query[f"{_BRAND_BLOCK}.any[{index}].model"] = model.model_id
        # Рік живе всередині блока марки; без марки його не передаємо.
        for index, suffix in enumerate((":from", ":to")):
            year = _as_int(extra.get(f"{YEAR_FILTER_KEY}{suffix}"))
            if year:
                query[f"{_BRAND_BLOCK}.year[{index}]"] = year
    for index, suffix in enumerate((":from", ":to")):
        mileage = _as_int(extra.get(f"{MILEAGE_FILTER_KEY}{suffix}"))
        if mileage:
            query[f"mileage[{index}]"] = mileage
    code = PRICE_CURRENCY_CODES.get(str(params.currency).upper()) if params.currency else None
    low, high = _as_int(params.price_from), _as_int(params.price_to)
    if code is not None and (low or high):
        query["price[0]"] = code
        if low:
            query["price[1]"] = low
        if high:
            query["price[2]"] = high
    customs = extra.get("filter_enum_cleared_customs")
    if customs == ["yes"] or customs == "yes":
        query["customs_cleared"] = 1
    return query


def _as_int(value: Any) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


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
        limit=PAGE_SIZE,
        offset=page * PAGE_SIZE,
    )


async def _should_continue(predicate: ShouldContinue, page: SearchPage) -> bool:
    """Предикат може бути і синхронним, і асинхронним — як у `OlxClient`."""
    verdict = predicate(page)
    if isinstance(verdict, bool):
        return verdict
    return await verdict
