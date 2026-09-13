"""Транспорт до сторінки лоту `bidfax.info` — **через сервіс M12, не назовні**.

Задача 3 хвилі М100. До неї пакет `app/bidfax/` складався з чистого розбору й
помилок, а HTML у нього приносила людина файлом; єдине, чого бракувало, —
цього шва.

🔴 Головне про форму цього модуля
─────────────────────────────────
`BidfaxClient` **не ходить на bidfax.** Він ходить у свій же стек — на
`POST /fetch` сервісу `fetcher` (М12, §2.6 `docs/roadmap.md`), і вже той іде
назовні. Це не деталь реалізації, а та сама межа, яку §2.6 називає «одним
швом»: проксі, ключі, браузерний відбиток і політика частоти живуть в одному
місці, де їх видно й де можливий аудит. Клієнт джерела, який заводить собі
власний обхід, цей шов розриває — тому тут немає ні підміни User-Agent, ні
TLS-контексту, ні Playwright, ні проксі, і додавати їх сюди не можна.

Той самий висновок уже записаний у сусіда: докстрінг `app/autoria/client.py`
каже, що правильна правка на 403 — не «ретрай з іншим UA», а **перевести
клієнт на `POST /fetch`**. Цей модуль — перша реалізація саме такого переводу.

⚠️ Тут немає власної паузи ввічливості — і це навмисно
─────────────────────────────────────────────────────
`OlxClient` і `AutoRiaClient` тримають мінімальний інтервал на рівні
екземпляра (`_wait_turn`). Копіювати це сюди було б **помилкою**: черга М12
ключується **доменом, а не клієнтом**, і сервіс один на всіх споживачів
(`apps/fetcher/fetcher/config.py`). Друга черга поверх першої нічого б не
уповільнила (сервіс однаково притримає запит) і лише сховала б справжню
затримку від телеметрії.

Натомість клієнт мусить зробити дві речі, без яких серверна черга ламається:

1. 🔴 **таймаут більший за очікування в черзі.** Сервіс тримає запит до
   `FETCHER_MAX_QUEUE_WAIT_SECONDS` (60 с) і лише потім віддає 429; плюс до
   20 с на сам зовнішній запит. Клієнтський таймаут у звичні 15–30 с рвав би
   рівно ту чергу, заради якої сервіс заведений, і показував би ввічливе
   очікування як збій транспорту. Дефолт — 90 с (`api_fetcher_timeout_seconds`);
2. **читати `Retry-After` на 429**, а не вигадувати власний бекоф: сервіс уже
   порахував, коли буде вільний слот.

🔴 Статус сайту живе в тілі, а не в коді відповіді
──────────────────────────────────────────────────
`POST /fetch` віддає `200` навіть тоді, коли bidfax відповів `403`: статус
цілі лежить у полі `status`, «щоб споживач бачив те, що бачили ми»
(`apps/fetcher/fetcher/main.py`). Тому перевірка `response.raise_for_status()`
тут **нічого не значить** — розрізняти успіх і блокування треба по тілу. Це
найімовірніша перша помилка при читанні цього коду, тож вона розібрана окремо
в `_classify_site_status`.

🔴 `source_url` не збирається з частин
──────────────────────────────────────
`FetchResponse` **не має поля з кінцевою адресою** після редиректів — контракт
навмисно вузький. Тому адреса, яку клієнт віддає разом із HTML, — це рівно та,
яку йому дали на вхід (або canonical/og:url із самої сторінки, це вже справа
`parse_lot_page`). Догадатися про неї не можна: §2.5.8 п. 3 зберігає живий
провал цієї ідеї — `bid.cars` на запит із VIN віддав 200, VIN мовчки викинув і
показав чужий каталог, тобто інтерфейс збрехав би беззвучно.

⚠️ Фото — ні
────────────
Клієнт віддає рядок HTML і нічого більше: ні `<img>`, ні їхніх адрес він не
дивиться. Рішення про фото ухвалене в інший бік (`app/models/auction_lot.py`),
і транспорт його не переглядає.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Final, Self

import httpx

from app.bidfax.errors import (
    BidfaxBlockedError,
    BidfaxFetcherError,
    BidfaxRateLimitError,
    BidfaxTransportError,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

#: Єдиний змістовний маршрут сервісу М12.
FETCH_PATH: Final = "/fetch"

#: Заголовок другого рубежу доступу. Перший — те, що порт сервісу назовні не
#: публікується взагалі (`docker-compose.yml`).
TOKEN_HEADER: Final = "X-Fetcher-Token"

#: Ознаки перевірки Cloudflare в тілі відповіді. Потрібні **не** щоб її
#: обходити, а щоб назвати причину точно: «нас зупинила JS-перевірка» — це
#: інший діагноз, ніж «сайт заборонив доступ», і людині, яка читає лог, різниця
#: коштує години. Вимір 13.09.2026: `bidfax.info` віддає саме це — і на сторінку
#: лоту, і на `/robots.txt`.
_CHALLENGE_MARKERS: Final = (
    "cdn-cgi/challenge-platform",
    "__cf_chl",
    "just a moment",
    "enable javascript and cookies",
)

#: Скільки початку тіла дивимось на ознаки перевірки. Вимір 13.09.2026: сама
#: заглушка важить ~6 КБ, найдальша ознака лежала на 4938 — тобто звичні 4 КБ
#: її б не побачили. Розбір числа — у `_looks_like_challenge`.
_CHALLENGE_SCAN_LIMIT: Final = 16_384


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """Сторінка так, як її побачив сервіс М12.

    `frozen=True` з тієї ж причини, що й у `AuctionLotData`: це свідчення про
    один похід у мережу, а не робочий буфер.

    ⚠️ `url` — це адреса, яку **попросили**, а не та, на якій ми опинилися:
    контракт `POST /fetch` кінцевої адреси не віддає. Домислювати її з тіла
    клієнт не пробує — цим займається `parse_lot_page`, читаючи canonical.
    """

    #: Адреса, яку просили прочитати.
    url: str
    #: Тіло відповіді цільового сайту як текст.
    html: str
    #: HTTP-статус **цільового сайту** (не сервісу М12).
    status: int
    #: Коли сторінку прочитали назовні. Для відповіді з кеша — час того походу.
    fetched_at: datetime
    #: `True` — відповідь із кеша, зовнішнього запиту не було. На цьому стоїть
    #: критерій 5 М100: повторний показ того самого VIN не породжує запиту.
    cached: bool
    #: Скільки запит простояв у черзі домену. Нуль — черга була вільна.
    waited_seconds: float = 0.0


class BidfaxClient:
    """Читач сторінок bidfax крізь сервіс М12.

    ```python
    async with BidfaxClient() as bidfax:
        page = await bidfax.fetch_lot(url)
        lot = parse_lot_page(page.html, source_url=page.url)
    ```

    Один екземпляр — це одне з'єднання до **свого** сервісу, а не черга
    ввічливості: чергу тримає сервіс, і вона спільна (див. докстрінг модуля).
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        auth_token: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        token = settings.fetcher_auth_token if auth_token is None else auth_token
        headers = {"Accept": "application/json"}
        if token:
            # Порожній токен — штатний стан стека, де сервіс живе лише в мережі
            # `backend`. Тоді заголовка немає взагалі, а не порожній рядок:
            # `require_token` порівнює значення, і порожній заголовок при
            # заданому секреті дав би 401 із незрозумілим приводом.
            headers[TOKEN_HEADER] = token

        self._client = httpx.AsyncClient(
            base_url=base_url or settings.fetcher_base_url,
            # 🔴 Таймаут навмисно великий — це очікування у **черзі домену**, а
            # не повільна мережа. Менший рвав би чергу; див. докстрінг модуля.
            timeout=httpx.Timeout(
                settings.api_fetcher_timeout_seconds if timeout is None else timeout,
                connect=5.0,
            ),
            headers=headers,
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

    async def fetch_lot(
        self,
        url: str,
        *,
        max_age_seconds: float | None = None,
        force: bool = False,
    ) -> FetchedPage:
        """Прочитати сторінку лоту й віддати її HTML.

        `max_age_seconds=None` (дефолт) — свідомо: історія проданого лоту не
        міняється, і саме на вічному кеші стоїть критерій 5 М100. Просити
        свіжість треба явно, а не глобальним дефолтом.

        Кидає `BidfaxBlockedError`, якщо сайт нас не пустив (403/503 або
        JS-перевірка в тілі), `BidfaxRateLimitError` — якщо черга М12 довша за
        дозволене очікування, `BidfaxTransportError` — якщо не відповів сам
        сервіс.

        🔴 Клієнт **не повторює** запит після блокування. Повтор тим самим
        шляхом дасть той самий результат, а спроба «пройти інакше» — це вже
        обхід, і його місце в сервісі М12, а не тут.
        """
        payload: dict[str, Any] = {"url": url, "force": force}
        if max_age_seconds is not None:
            payload["max_age_seconds"] = max_age_seconds

        body = await self._post(payload)
        page = FetchedPage(
            url=url,
            html=body.get("html", ""),
            status=int(body["status"]),
            fetched_at=_as_datetime(body.get("fetched_at")),
            cached=bool(body.get("cached", False)),
            waited_seconds=float(body.get("waited_seconds", 0.0)),
        )
        self._classify_site_status(page)
        return page

    # ────────────────────────────── транспорт ──────────────────────────────

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        """`POST /fetch` і розбір **відповіді сервісу** (не сайту).

        Ретраїв тут немає навмисно. Кожен випадок, на який вони бувають
        корисні, сервіс уже відпрацював у себе: 5xx і 429 цілі він повторює
        сам (`RETRYABLE_STATUSES`), а власні 429 віддає з `Retry-After` — тобто
        з числом, яке ми все одно не вгадали б краще. Повторювати ж 400/401
        безглуздо: вони про наш запит, а не про мережу.
        """
        try:
            response = await self._client.post(FETCH_PATH, json=payload)
        except httpx.HTTPError as exc:
            raise BidfaxTransportError(f"Сервіс M12 не відповів: {exc}") from exc

        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            # 🔴 Це **наш власний** rate limit, а не відмова bidfax: черга до
            # домену довша за дозволене очікування. Плутати ці два випадки не
            # можна — перший лікується терпінням, другий не лікується взагалі.
            raise BidfaxRateLimitError(
                f"Черга сервісу M12 до домену переповнена: {_detail(response)}",
                retry_after=_retry_after(response),
            )
        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise BidfaxFetcherError(
                f"Сервіс M12 відповів {response.status_code}: {_detail(response)}",
                status=response.status_code,
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise BidfaxTransportError(
                f"Сервіс M12 відповів не-JSON ({response.status_code})"
            ) from exc
        if not isinstance(body, dict) or "status" not in body:
            raise BidfaxTransportError("Відповідь сервісу M12 не схожа на FetchResponse")
        return body

    def _classify_site_status(self, page: FetchedPage) -> None:
        """Статус **сайту** з тіла відповіді → виняток або нічого.

        🔴 Окремим кроком від `_post`, бо це принципово інша річ. `POST /fetch`
        віддає `200` і тоді, коли bidfax відповів `403`: статус цілі лежить у
        полі `status`, щоб споживач бачив те, що бачили ми
        (`apps/fetcher/fetcher/main.py`). Тобто «запит удався» і «сторінку
        прочитали» — два різні факти, і клієнт, який перевірив лише перший,
        передав би парсеру заглушку Cloudflare як сторінку лоту.
        """
        if page.status in (httpx.codes.FORBIDDEN, httpx.codes.SERVICE_UNAVAILABLE):
            logger.warning(
                "bidfax відповів %s на %s — сервіс M12 не пройшов захист. "
                "Обхід, якщо він колись зʼявиться, живе в М12, а не тут (§2.6)",
                page.status,
                page.url,
            )
            raise BidfaxBlockedError(
                f"bidfax відповів {page.status} через сервіс M12 — сторінку не віддали",
                status=page.status,
                url=page.url,
            )
        if page.status >= httpx.codes.BAD_REQUEST:
            raise BidfaxFetcherError(
                f"bidfax відповів {page.status} на {page.url}", status=page.status
            )

        # ⚠️ 200 ще не означає «сторінка». Перевірка Cloudflare приходить із
        # цілком успішним кодом, і саме така відповідь — «Трохи зачекайте…» —
        # уже траплялася на правильній адресі лоту (§2.5.8 п. 5). Пустити її
        # далі означало б віддати парсеру заглушку: він її зупинить
        # (`not-a-lot.html` — окрема фікстура), але скаже «це не сторінка
        # лоту», а справжній діагноз — «нас не пустили».
        if _looks_like_challenge(page.html):
            logger.warning(
                "bidfax віддав %s, але в тілі JS-перевірка Cloudflare (%s)", page.status, page.url
            )
            raise BidfaxBlockedError(
                "bidfax віддав сторінку перевірки Cloudflare замість лоту: потрібне виконання "
                "JavaScript, чого сервіс M12 не робить",
                status=page.status,
                url=page.url,
            )


def _looks_like_challenge(html: str) -> bool:
    """Чи це заглушка антибота, а не сторінка.

    Ознаки беруться з тіла, бо коду відповіді для цього мало: перевірка
    приходить і з 403, і з 200. Перелік навмисно короткий і про **Cloudflare** —
    вгадувати інші захисти наосліп немає на чому, живого прикладу не було.

    ⚠️ Вікно — не весь документ, але й не «початок»: заглушка Cloudflare
    важить ~6 КБ, і в живому тілі 13.09.2026 ознаки лежали на позиціях 47,
    2268, 2712 і **4938**. Тобто звичне `[:4096]` пропустило б
    `cdn-cgi/challenge-platform` — на тій сторінці врятували б інші три, але
    покладатися на це не можна. Читати ж увесь документ теж не варто: сторінка
    лоту важить сотні кілобайт, і слово «lot» у ній трапиться де завгодно.
    Стеля взята з запасом до розміру самої заглушки.
    """
    lowered = html[:_CHALLENGE_SCAN_LIMIT].lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


def _detail(response: httpx.Response) -> str:
    """Текст помилки FastAPI (`{"detail": ...}`) або сире тіло."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])
    return response.text[:200]


def _retry_after(response: httpx.Response) -> float | None:
    """`Retry-After` у секундах, якщо сервіс його назвав.

    Своє число замість цього не вигадується: сервіс порахував, коли буде
    вільний слот у черзі домену, і краще за нього цього не знає ніхто.
    """
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        # Заголовок дозволяє й дату у форматі HTTP. Розбирати її тут не
        # будемо — М12 шле секунди; невідоме значення чесніше віддати як
        # «не знаю», ніж як 0.
        return None


def _as_datetime(raw: Any) -> datetime:
    """`fetched_at` із JSON → `datetime`.

    Сервіс шле ISO-рядок; терпимо ставимось і до вже готового `datetime`
    (так простіше підставляти в тестах) і не падаємо на відсутньому полі —
    час походу не є причиною відкинути прочитану сторінку.
    """
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            logger.warning("Сервіс M12 прислав fetched_at, який не розбирається: %r", raw)
    return datetime.now(tz=UTC)
