"""HTTP-клієнт до внутрішнього JSON API OLX.

Рівень доступу до даних і нічого більше: ані Celery, ані БД тут немає — цим
модулем користуються наступні задачі як бібліотекою.

Що зафіксовано розвідкою (`docs/olx-api/README.md`) і чому це в коді саме так:

**HTTP/1.1 примусово (§2.1).** CloudFront віддає 403 на HTTP/2-фінгерпринт
клієнта — і на API, і навіть на головну сторінку. `http2=False` передається
явно, хоча це й дефолт httpx: дефолти змінюються, а 403 у продакшні дорогий.
Це закріплено тестом `tests/olx/test_client.py::test_client_forces_http1`.

⚠️ **Самого `http2=False` НЕ достатньо.** Живою перевіркою (13.08.2026) з'ясувалося,
що httpx отримує 403 навіть із вимкненим HTTP/2: WAF реагує на ALPN-розширення
в TLS ClientHello, яке httpcore виставляє на кожному з'єднанні, і окремо — на
`User-Agent: python-httpx/...`. Тому клієнт ходить із контекстом із
`app/olx/tls.py` (без ALPN) і з реалістичним UA. Подробиці й таблиця замірів —
у докстрінгу `app/olx/tls.py`; без обох умов клієнт не працює взагалі.

**Ввічливість (§2.4, §10).** Реальний ліміт невідомий: виміряно лише, що 10
запитів поспіль (~4 req/s) проходять. Тому мінімальна пауза між запитами
(2 с за замовчуванням), таймаути, ретраї з експоненційним бекофом на 5xx,
429 і мережевих збоях — і **жодних ретраїв на решті 4xx**: повторювати
відповідь «ти неправильно склав запит» немає сенсу.

**403 — окремий гучний виняток (`OlxBlockedError`).** Це не «щось пішло не
так», а сигнал, що нас ріже WAF. Логується `logger.error` з окремим текстом,
щоб його було видно серед звичайних помилок.

**Три стани оголошення (§7).** `GET /offers/{id}/`: 200 — активне, 410 — було
і зникло, 404 — id не резолвиться. Клієнт розрізняє їх і винятками
(`get_offer`), і типом результату (`check_offer`).

**Довідники (§4).** `fetch_regions` / `fetch_cities` / `fetch_districts` —
гео-API, `fetch_categories` — розбір HTML сторінки пошуку (окремого JSON
немає), `fetch_category_filters` — опис фільтрів однієї категорії
(`return_filters=true`). Пастки цих джерел і спосіб їх обійти — у докстрінгах
`app/olx/dictionaries.py` і `app/olx/category_filters.py`; кешування й
fallback — у `app/services/dictionaries.py`, тут їх немає навмисно.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Final, Self

import httpx

from app.core.config import settings
from app.olx.category_filters import OlxCategoryFilter, parse_category_filters
from app.olx.dictionaries import (
    CATEGORIES_PAGE_PATH,
    CITIES_MAX_PAGE_SIZE,
    CITIES_PAGE_SIZE,
    CITIES_PATH,
    DISTRICTS_PATH,
    REGIONS_PATH,
    OlxCategory,
    OlxCity,
    OlxDistrict,
    OlxRegion,
    data_items,
    parse_categories,
    parse_cities,
    parse_districts,
    parse_regions,
)
from app.olx.errors import (
    OfferGoneError,
    OfferNotFoundError,
    OlxBadRequestError,
    OlxBlockedError,
    OlxHTTPError,
    OlxParseError,
    OlxRateLimitError,
    OlxServerError,
    OlxTransportError,
)
from app.olx.models import Offer, OfferCheck, OfferLiveness, SearchPage
from app.olx.params import build_search_params
from app.olx.tls import build_ssl_context
from app.schemas.filter import FilterParams

logger = logging.getLogger(__name__)

#: Максимум, який приймає `limit`: 100 дає 400 (§3.3).
MAX_LIMIT: Final = 50
#: `offset` жорстко обмежений 0..1000; більше — 400 (§3.3). Тобто глибше за
#: ~1050 оголошень одним набором фільтрів дійти неможливо в принципі.
MAX_OFFSET: Final = 1000
#: Скільки сторінок максимум читає `iter_search` за один прохід. 5 × 50 = 250
#: оголошень: із запасом перекриває найшвидшу категорію (§6.4), але не дає
#: предикату, який завжди каже «далі», вичерпати всю стелю пагінації.
DEFAULT_MAX_PAGES: Final = 5

_OFFERS_PATH: Final = "/api/v1/offers/"
#: Картка одного оголошення — **v2**, не v1. З 05.11.2026 CloudFront WAF ріже
#: `/api/v1/offers/{id}/` з IP сервера 403-ю (HTML, `X-Cache: Error from
#: cloudfront` — до бекенда OLX запит не доходить), тоді як пошук на v1 і
#: картка на v2 з того самого клієнта й IP відповідають. Статуси й тіло на v2
#: ті самі (§7, §8): 200 `{"data": {...}}`, 410 `[]`, 404 `{"error": ...}`.
_OFFER_DETAIL_PATH: Final = "/api/v2/offers/{offer_id}/"

#: Предикат пагінації. Асинхронний навмисно: наступна задача вирішуватиме
#: «чи дочитувати» за станом у БД (§6.4), а це `await`. Синхронна функція
#: теж приймається — див. `_should_continue`.
ShouldContinue = Callable[[SearchPage], bool | Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class OlxRequestStats:
    """Скільки разів клієнт сходив у OLX і чим це закінчилося.

    Лічильники живуть на екземплярі й лише **накопичуються** — клієнт нічого
    не агрегує й нікуди не звітує. Підсумок знімає з нього викликач
    (`app/services/polling.py`), і саме тому це зріз, а не потік: два зрізи
    навколо проходу дають рівно те, що витратив цей прохід, навіть якщо той
    самий клієнт послужить іще комусь.

    ⚠️ На поведінку клієнта — запити, ретраї, паузи — вони не впливають ніяк.
    """

    #: HTTP-запитів надіслано, включно з тими, після яких пішов ретрай.
    requests: int = 0
    #: Скільки з них WAF зарізав 403-ю (`OlxBlockedError`).
    blocked: int = 0
    #: Скільки разів запит повторювався після 5xx/429/мережевого збою.
    retries: int = 0

    def since(self, earlier: OlxRequestStats) -> OlxRequestStats:
        """Різниця з попереднім зрізом — «скільки набігло відтоді»."""
        return OlxRequestStats(
            requests=self.requests - earlier.requests,
            blocked=self.blocked - earlier.blocked,
            retries=self.retries - earlier.retries,
        )


class OlxClient:
    """Асинхронний клієнт до OLX.

    Один екземпляр = одна «черга ввічливості»: пауза між запитами тримається
    на рівні клієнта, тож два паралельні виклики не перетворяться на подвійну
    частоту. Використовувати як контекстний менеджер:

    ```python
    async with OlxClient() as olx:
        page = await olx.search(params, limit=50)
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
            settings.olx_min_request_interval_seconds
            if min_request_interval is None
            else min_request_interval
        )
        self._max_retries = settings.olx_max_retries if max_retries is None else max_retries
        self._backoff_base = settings.olx_retry_backoff_seconds
        self._backoff_max = settings.olx_retry_backoff_max_seconds
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        # Лічильники походів. На поведінку не впливають — їх читає викликач,
        # щоб записати підсумок проходу (`app/models/poll_run.py`).
        self._requests = 0
        self._blocked = 0
        self._retries = 0

        self._client = httpx.AsyncClient(
            base_url=base_url or settings.olx_base_url,
            # ⚠️ HTTP/2 = 403 від CloudFront (розвідка, §2.1). Значення
            # передається явно, хоча воно й збігається з дефолтом httpx:
            # дефолт може змінитися з версією, а ціна помилки — повна відмова
            # сервісу. Не міняти, не перевіривши наживо.
            http2=False,
            # ⚠️ І цього мало: httpcore однаково виставляє ALPN, а WAF ріже
            # запит уже за ним. Контекст без ALPN — див. app/olx/tls.py.
            verify=build_ssl_context(),
            timeout=httpx.Timeout(
                settings.olx_timeout_seconds if timeout is None else timeout,
                # Окремо коротший connect: якщо TCP не встановлюється за 5 с,
                # чекати ще 10 немає сенсу — краще піти на ретрай.
                connect=5.0,
            ),
            follow_redirects=True,
            headers={
                "User-Agent": user_agent or settings.olx_user_agent,
                "Accept": "application/json",
                # Мова відповіді все одно не керується (§2.3) — заголовок тут
                # лише для реалістичності запиту.
                "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
            },
            transport=transport,
        )

    # ────────────────────────────── життєвий цикл ──────────────────────────────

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
        """Зріз лічильників за весь вік цього екземпляра."""
        return OlxRequestStats(
            requests=self._requests, blocked=self._blocked, retries=self._retries
        )

    # ──────────────────────────────── пошук ────────────────────────────────

    async def search(
        self,
        params: FilterParams,
        *,
        limit: int = MAX_LIMIT,
        offset: int = 0,
        return_filters: bool = False,
    ) -> SearchPage:
        """Одна сторінка видачі за фільтром користувача.

        Повертає органіку й промо роздільно: `limit` стосується лише органічної
        видачі, промо додаються понад нього (§3.4).
        """
        _check_paging(limit=limit, offset=offset)
        query = build_search_params(
            params, limit=limit, offset=offset, return_filters=return_filters
        )
        payload = await self._get_json(_OFFERS_PATH, query)
        if not isinstance(payload, Mapping):
            raise OlxParseError(f"Пошук повернув {type(payload).__name__}, очікувався об'єкт")
        return SearchPage.from_api(payload, limit=limit, offset=offset)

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

        Точка входу для логіки «дочитувати, поки найстаріший id невідомий»
        (§6.4) — самої логіки тут немає навмисно: вона потребує БД і належить
        наступній задачі. Тут — лише механіка з двома стелями:

        * `max_pages` — скільки сторінок максимум прочитати за прохід;
        * `MAX_OFFSET` (1000) — жорстке обмеження самого OLX.

        Пагінація зупиняється також тоді, коли в `links` немає `next` або
        сторінка порожня — інакше предикат «завжди далі» дочитував би вже
        порожню видачу, доки не впреться в стелю.
        """
        if max_pages < 1:
            raise ValueError(f"max_pages має бути ≥ 1, отримано {max_pages}")
        _check_paging(limit=limit, offset=offset)

        current = offset
        for page_number in range(max_pages):
            page = await self.search(params, limit=limit, offset=current)
            yield page

            if not page.offers and not page.promoted:
                logger.debug("Сторінка offset=%s порожня — зупиняюся", current)
                return
            if not page.has_next:
                logger.debug("У відповіді немає links.next — кінець видачі (offset=%s)", current)
                return
            if not await _should_continue(should_continue, page):
                return

            current += limit
            if current > MAX_OFFSET:
                logger.info(
                    "Досягнуто стелю offset=%s після %s сторінок — глибше OLX не пускає",
                    MAX_OFFSET,
                    page_number + 1,
                )
                return

    # ───────────────────────────── одне оголошення ─────────────────────────────

    async def get_offer(self, offer_id: int) -> Offer:
        """Оголошення за id.

        Кидає `OfferGoneError` (410 — було і зникло) або `OfferNotFoundError`
        (404 — id не резолвиться). Це різні події, і хвиля 3 реагуватиме на них
        по-різному, тому вони й не злиті в один виняток.
        """
        payload = await self._get_json(
            _OFFER_DETAIL_PATH.format(offer_id=offer_id), None, offer_id=offer_id
        )
        if not isinstance(payload, Mapping):
            # ⚠️ Саме тут ловиться пастка 410-ї відповіді, якщо OLX колись
            # почне віддавати `[]` зі статусом 200: тіло — список, не об'єкт.
            raise OlxParseError(
                f"Оголошення {offer_id}: очікувався об'єкт, прийшов {type(payload).__name__}"
            )
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise OlxParseError(f"Оголошення {offer_id}: у відповіді немає об'єкта `data`")
        return Offer.from_api(data)

    async def check_offer(self, offer_id: int) -> OfferCheck:
        """Стан оголошення як значення, а не як виняток.

        Зручно для трекінгу: «активне / зникло / невідоме» — це три звичайні
        результати опитування, а не три помилки.
        """
        try:
            offer = await self.get_offer(offer_id)
        except OfferGoneError:
            return OfferCheck(offer_id=offer_id, liveness=OfferLiveness.GONE)
        except OfferNotFoundError:
            return OfferCheck(offer_id=offer_id, liveness=OfferLiveness.UNKNOWN)
        return OfferCheck(offer_id=offer_id, liveness=OfferLiveness.ACTIVE, offer=offer)

    # ───────────────────────────────── довідники ─────────────────────────────────

    async def fetch_regions(self) -> tuple[OlxRegion, ...]:
        """25 областей України (§4.1). Пагінації тут немає — список повний."""
        payload = await self._get_json(REGIONS_PATH, None)
        return parse_regions(data_items(payload, what="області"))

    async def fetch_cities(self, region_id: int) -> tuple[OlxCity, ...]:
        """Усі міста області — саме **всі**, а не перші 30 (§4.1).

        ⚠️ Без явного `limit` OLX віддає 30 записів, і обрізаний довідник
        виглядає цілком робочим: користувач просто не знаходить свого міста.
        `offset` при цьому не працює (перевірено наживо — див. докстрінг
        `app/olx/dictionaries.py`), тому догортати сторінками неможливо.

        Єдина робоча схема: один запит із великим `limit`, а ознака обрізання —
        рівно повна сторінка (`len(data) == limit`). У цьому випадку `limit`
        подвоюється й запит повторюється.
        """
        if region_id < 1:
            raise ValueError(f"region_id має бути додатним, отримано {region_id}")

        path = CITIES_PATH.format(region_id=region_id)
        limit = CITIES_PAGE_SIZE
        while True:
            payload = await self._get_json(path, {"limit": str(limit)})
            items = data_items(payload, what=f"міста області {region_id}")
            if len(items) < limit:
                return parse_cities(items)
            if limit >= CITIES_MAX_PAGE_SIZE:
                logger.error(
                    "Міста області %s: досягнуто стелю limit=%s, а сторінка все ще повна — "
                    "довідник може бути обрізаним",
                    region_id,
                    limit,
                )
                return parse_cities(items)
            logger.info(
                "Міста області %s: limit=%s вичерпано повністю — повторюю з limit=%s",
                region_id,
                limit,
                limit * 2,
            )
            limit *= 2

    async def fetch_districts(self, city_id: int) -> tuple[OlxDistrict, ...]:
        """Райони міста (§4.1). Є лише у 13 міст — решта віддає порожній список."""
        if city_id < 1:
            raise ValueError(f"city_id має бути додатним, отримано {city_id}")
        payload = await self._get_json(DISTRICTS_PATH.format(city_id=city_id), None)
        return parse_districts(data_items(payload, what=f"райони міста {city_id}"))

    async def fetch_category_filters(self, category_id: int) -> tuple[OlxCategoryFilter, ...]:
        """Опис фільтрів однієї категорії (§4.3): площа, пробіг, об'єм двигуна тощо.

        Один дешевий запит: `limit=1` — оголошення тут не потрібні, потрібна
        лише `metadata.filters`. Порожній кортеж — **нормальна відповідь**: у
        частини категорій фільтрів немає взагалі (§4.3.6).

        ⚠️ Питати треба **кожен вузол окремо**. Набір фільтрів накопичується
        вниз по дереву (батько ⊆ дитина), але значення в сестринських
        категоріях різні: у BMW 32 моделі, у Ford — 68 (§4.3.6). Тобто взяти
        опис батька «за всіх дітей» означає показати чужі значення.

        Неіснуючий `category_id` дає `OlxBadRequestError` — це єдиний параметр,
        який OLX валідує строго (§3.2).
        """
        if category_id < 1:
            raise ValueError(f"category_id має бути додатним, отримано {category_id}")
        query = build_search_params(
            FilterParams(category_id=category_id), limit=1, return_filters=True
        )
        payload = await self._get_json(_OFFERS_PATH, query)
        return parse_category_filters(payload, category_id=category_id)

    async def fetch_categories(self) -> tuple[OlxCategory, ...]:
        """Повне дерево категорій з HTML сторінки пошуку (§4.2).

        Окремого JSON-ендпоінта в OLX немає, а сторінка важить ~3.3 МБ — тобто
        це на два порядки дорожче за звичайний запит. Викликати рідко: кеш і
        снімок-fallback — у `app/services/dictionaries.py`.
        """
        html = await self._get_text(
            CATEGORIES_PAGE_PATH,
            None,
            # Сторінку віддають як HTML, і дефолтний `Accept: application/json`
            # тут щонайменше нечесний, а щонайбільше — привід для WAF.
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        return parse_categories(html)

    # ───────────────────────────────── транспорт ─────────────────────────────────

    async def _get_json(
        self, path: str, query: dict[str, str] | None, *, offer_id: int | None = None
    ) -> Any:
        response = await self._request("GET", path, query, offer_id=offer_id)
        try:
            return response.json()
        except ValueError as exc:
            raise OlxParseError(
                f"Відповідь {path} — не JSON (перші символи: {response.text[:120]!r})"
            ) from exc

    async def _get_text(
        self, path: str, query: dict[str, str] | None, *, headers: dict[str, str] | None = None
    ) -> str:
        """Сира відповідь текстом — для сторінок, з яких ми вишкрібаємо JSON."""
        response = await self._request("GET", path, query, headers=headers)
        return response.text

    async def _request(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None,
        *,
        offer_id: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Запит із паузою, ретраями й перекладом статусів у винятки.

        `offer_id` — лише контекст для повідомлень 404/410: транспорт сам по
        собі не знає, оголошення якого id він щойно не знайшов.
        """
        last_error: Exception | None = None

        for attempt in range(self._max_retries + 1):
            await self._throttle()
            self._requests += 1
            try:
                response = await self._client.request(method, path, params=query, headers=headers)
            except httpx.HTTPError as exc:
                # Мережа: таймаут, обрив, DNS. Єдиний випадок, коли відповіді
                # немає взагалі, — ретраїмо як тимчасовий збій.
                last_error = exc
                if attempt >= self._max_retries:
                    raise OlxTransportError(
                        f"{method} {path}: мережа не відповіла після "
                        f"{attempt + 1} спроб ({type(exc).__name__}: {exc})"
                    ) from exc
                self._retries += 1
                await self._backoff(attempt, reason=type(exc).__name__)
                continue

            if response.is_success:
                return response

            status = response.status_code
            if status == httpx.codes.FORBIDDEN:
                self._blocked += 1
                # Гучно й окремо: це не «помилка запиту», а те, що нас ріже WAF.
                logger.error(
                    "OLX заблокував запит: 403 на %s %s. Перевір HTTP/1.1, частоту "
                    "запитів і IP (docs/olx-api/README.md, §2.1)",
                    method,
                    response.request.url,
                )
                raise OlxBlockedError(response)

            if not _is_retryable(status) or attempt >= self._max_retries:
                raise _http_error(response, offer_id)

            logger.warning(
                "OLX відповів %s на %s %s — спроба %s з %s",
                status,
                method,
                path,
                attempt + 1,
                self._max_retries + 1,
            )
            self._retries += 1
            await self._backoff(attempt, reason=str(status), retry_after=_retry_after(response))

        # Недосяжно: цикл або повертає відповідь, або кидає на останній спробі.
        raise OlxTransportError(f"{method} {path}: запит не виконано ({last_error})")

    async def _throttle(self) -> None:
        """Витримати мінімальну паузу між запитами цього клієнта.

        Лок утримується й на час сну навмисно: інакше десять корутин
        одночасно вирішили б, що чекати вже не треба, і пішли б в OLX разом.
        """
        if self._min_request_interval <= 0:
            return
        async with self._lock:
            if self._last_request_at is not None:
                elapsed = asyncio.get_running_loop().time() - self._last_request_at
                remaining = self._min_request_interval - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._last_request_at = asyncio.get_running_loop().time()

    async def _backoff(
        self, attempt: int, *, reason: str, retry_after: float | None = None
    ) -> None:
        delay = retry_after if retry_after is not None else self._backoff_delay(attempt)
        logger.info("Повтор запиту через %.1f с (причина: %s)", delay, reason)
        await asyncio.sleep(delay)

    def _backoff_delay(self, attempt: int) -> float:
        """Експоненційний бекоф із джитером: 1 → 2 → 4 с, кожен ×[0.5, 1.0].

        Джитер розводить у часі воркери, які впали в один і той самий 503.
        Діапазони сусідніх спроб не перетинаються, тож затримка все одно росте.
        """
        window = min(self._backoff_base * 2.0**attempt, self._backoff_max)
        # random тут не криптографія, а розведення воркерів у часі.
        return window * (0.5 + random.random() / 2)


def _is_retryable(status: int) -> bool:
    """Чи має сенс повторювати запит.

    5xx і 429 — так (проблема тимчасова). Решта 4xx — ні: OLX каже, що запит
    складений неправильно, і повтор дасть рівно те саме. 403 сюди не доходить —
    його обробляє окрема гілка вище.
    """
    return status == httpx.codes.TOO_MANY_REQUESTS or status >= httpx.codes.INTERNAL_SERVER_ERROR


def _http_error(response: httpx.Response, offer_id: int | None = None) -> OlxHTTPError:
    """Статус → відповідний виняток.

    404 і 410 не звалені в купу навмисно: 410 означає «оголошення точно було»,
    404 — «невідомо, чи існувало» (§7).
    """
    status = response.status_code
    if status == httpx.codes.GONE:
        return OfferGoneError(response, offer_id)
    if status == httpx.codes.NOT_FOUND:
        return OfferNotFoundError(response, offer_id)
    if status == httpx.codes.BAD_REQUEST:
        return OlxBadRequestError(response)
    if status == httpx.codes.TOO_MANY_REQUESTS:
        return OlxRateLimitError(response)
    if status >= httpx.codes.INTERNAL_SERVER_ERROR:
        return OlxServerError(response)
    return OlxHTTPError(response)


def _retry_after(response: httpx.Response) -> float | None:
    """`Retry-After` у секундах, якщо він є.

    Розвідка такого заголовка в OLX не бачила (§2.4), але якщо він з'явиться —
    сервер знає краще за наш бекоф.
    """
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        # Формат «HTTP-date» ми не розбираємо: він рідкісний, а помилитися в
        # часових поясах тут дорожче, ніж просто піти на власний бекоф.
        return None


async def _should_continue(predicate: ShouldContinue, page: SearchPage) -> bool:
    """Викликати предикат, який може бути і синхронним, і асинхронним."""
    decision = predicate(page)
    if isinstance(decision, Awaitable):
        return bool(await decision)
    return bool(decision)


def _check_paging(*, limit: int, offset: int) -> None:
    """Перевірити межі до запиту, а не після 400 від OLX.

    Не «на всяк випадок»: обидві межі жорсткі (§3.3), і зловити помилку тут
    дешевше, ніж витратити на неї запит до чужого сервера.
    """
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit має бути в межах 1..{MAX_LIMIT}, отримано {limit}")
    if not 0 <= offset <= MAX_OFFSET:
        raise ValueError(f"offset має бути в межах 0..{MAX_OFFSET}, отримано {offset}")
