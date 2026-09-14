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
import re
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

#: 🔴 Заголовок заглушки — **єдина самодостатня** ознака перевірки Cloudflare.
#: Решта ознак (`__cf_chl`, `cdn-cgi/challenge-platform`) зустрічаються й на
#: цілком успішних сторінках за тим самим проксі, тому вирішувати по них
#: наодинці не можна; розбір — у `_looks_like_challenge`. Значення дослівні:
#: англійське — з тіла, знятого 13.09.2026 (`<title>Just a moment...</title>`),
#: українське — з тієї ж заглушки на локалі `uk` (§2.5.8 п. 5).
_CHALLENGE_TITLES: Final = (
    "just a moment",
    "трохи зачекайте",
    "один момент",
    "attention required",
    "checking your browser",
)

#: `<title>` документа. `re.S`, бо заголовок живої сторінки bidfax буває
#: переноситься рядком, і `.` мусить його перетнути.
_TITLE_RE: Final = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.S)

#: Ознаки-**підказки**: самі по собі нічого не доводять, бо трапляються і на
#: живій сторінці, але разом із коротким тілом без розмітки лоту складаються в
#: заглушку. `chl_page` — це шлях саме інтерстиціалу
#: (`/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1`); пасивний
#: маячок `/cdn-cgi/challenge-platform/scripts/jsd/main.js` висить на **будь-**
#: **якій** сторінці за Cloudflare і сюди навмисно не входить.
_CHALLENGE_HINTS: Final = (
    "__cf_chl",
    "orchestrate/chl_page",
    "enable javascript and cookies",
    "_cf_chl_opt",
)

#: URL-кодований `?__cf_chl_tk=` у зворотному посиланні. 🔴 Це ознака **не**
#: заглушки, а звичайного `ref=`-параметра на успішній сторінці, тому перед
#: пошуком підказок такі входження викреслюються з тіла. Саме на них
#: `_looks_like_challenge` до 13.09.2026 давала хибний позитив.
_ENCODED_CHL_RE: Final = re.compile(r"%3f__cf_chl[a-z_]*%3d", re.IGNORECASE)

#: Скільки початку тіла дивимось на ознаки перевірки. Заглушка важить ~6 КБ, і
#: найдальша її ознака лежала на 5686 — звичні 4 КБ її б не побачили. Читати ж
#: увесь документ не варто: сторінка лоту важить сотні кілобайт, і кожен зайвий
#: кілобайт — це шанс зустріти технічний рядок у чужому контексті.
_CHALLENGE_SCAN_LIMIT: Final = 16_384

#: Ознака того, що це **сторінка**, а не заглушка: `<meta name="description">`
#: із VIN. На живій сторінці лоту опис завжди починається словами про конкретне
#: авто й містить його VIN («… vin: 5YJSA1E25GF130731 був проданий на аукціоні
#: IAAI …», вимір #936, позиція 480); заглушка Cloudflare несе рівно п'ять
#: `<meta>` — `Content-Type`, `X-UA-Compatible`, `robots`, `viewport`, CSP — і
#: опису серед них немає й бути не може, бо їй нічого описувати.
_LOT_DESCRIPTION_RE: Final = re.compile(
    r"<meta[^>]+name=[\"']description[\"'][^>]*>", re.IGNORECASE
)

#: VIN у заголовку або в описі сторінки лоту: `… vin: 5YJSA1E25GF130731`.
#: Набір знаків — ISO 3779 (без `I`, `O`, `Q`), як і всюди в проєкті.
_LOT_VIN_RE: Final = re.compile(r"vin:?\s*[A-HJ-NPR-Za-hj-npr-z0-9]{17}", re.IGNORECASE)

#: 🔴 Нижня межа розміру, з якої тіло взагалі може бути сторінкою лоту. Заглушка
#: 13.09.2026 важила 5 986 Б, жива сторінка того ж лоту — 201 767 Б; порядок між
#: ними такий, що точне число неважливе, і взяте воно **з великим запасом униз**
#: — щоб урізана або частково завантажена сторінка лоту не поїхала в
#: «блокування». Само по собі це число нічого не вирішує: воно лише вимикає
#: підказки там, де тіло очевидно завелике для 6-кілобайтного інтерстиціалу.
_LIVE_PAGE_MIN_BYTES: Final = 32_768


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
        # (`challenge-real-403.html`, `not-a-lot.html` — окремі фікстури), але
        # скаже «це не сторінка лоту», а справжній діагноз — «нас не пустили».
        # 🔴 Зворотний бік цієї перевірки не менш важливий: див.
        # `_looks_like_challenge` — гола наявність `__cf_chl` у тілі ознакою
        # блокування **не є** (вимір #936).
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

    🔴 **Голої наявності рядка тут замало — це вимір #936, а не обережність.**
    Перша версія цієї функції шукала в тілі `__cf_chl` чи
    `cdn-cgi/challenge-platform` і на цьому зупинялась. 13.09.2026 патчений
    браузер зняв шість **успішних** відповідей bidfax (`200`, справжня
    розмітка) — і обидва ці рядки знайшлися на двох із них:

    * `__cf_chl` — усередині **URL-кодованого зворотного посилання**
      (`…%3F__cf_chl_tk%3D…`): це параметр `ref=` у рекламному коді, слід того,
      що колись челендж був пройдений, а не челендж зараз;
    * `cdn-cgi/challenge-platform` — у звичайному `<script>` Cloudflare
      (`/scripts/jsd/main.js`), який висить на **будь-якій** сторінці за їхнім
      проксі, хоч би вона й віддалась миттєво.

    Тобто стара перевірка почала б відкидати справжні лоти як «блокування»
    рівно тоді, коли рушій нарешті запрацює, — і діагноз у логах був би
    брехливий: «нас не пустили» там, де сторінку віддали повністю. Тест
    ``test_a_success_page_with_an_encoded_cf_chl_link_is_not_a_challenge``
    стереже саме цей випадок.

    Тому ознака — **сукупність**, і рішення ухвалюється у три кроки:

    1. `<title>` заглушки («Just a moment…», «Трохи зачекайте…») — ознака
       самодостатня: у живої сторінки в заголовку стоїть конкретне авто
       («Історія автомобіля Tesla Model S … vin: …»), і сплутати їх нічим;
    2. інакше шукаємо **ознаки сторінки**: `<meta name="description">` із VIN
       або VIN у `<title>`. Є хоч одна разом із тілом, більшим за
       `_LIVE_PAGE_MIN_BYTES`, — це сторінка, і підказки на кшталт `__cf_chl`
       її вироку не змінюють;
    3. інакше дивимось підказки — але **без** URL-кодованих входжень
       (`%3F__cf_chl_tk%3D`) і без пасивного маячка `jsd/main.js`.

    ⚠️ **У який бік функція помиляється свідомо.** Пропустити заглушку як
    сторінку гірше, ніж відкинути сторінку: у першому випадку парсер запише в
    базу сміття або мовчазні `None`, і людина побачить порожній лот замість
    слів «нас не пустили». Тому останнє слово — за обережністю: **коротке тіло
    без ознак лоту вважається блокуванням**, навіть якщо жодної підказки в ньому
    немає. Ціна цієї асиметрії — гучна помилка на урізаній відповіді; вона
    дешевша за тиху на зіпсованих даних.
    """
    head = html[:_CHALLENGE_SCAN_LIMIT]
    lowered = head.lower()

    title = _TITLE_RE.search(head)
    title_text = title.group(1).strip().lower() if title else ""
    if any(marker in title_text for marker in _CHALLENGE_TITLES):
        return True

    looks_like_a_page = bool(_LOT_VIN_RE.search(title_text)) or bool(
        _LOT_DESCRIPTION_RE.search(head) and _LOT_VIN_RE.search(head)
    )
    if looks_like_a_page and len(html) >= _LIVE_PAGE_MIN_BYTES:
        return False

    # Викреслюємо кодовані посилання, щоб `__cf_chl` у них не рахувався за
    # підказку (крок 3 докстрінга) — саме ця підміна й відрізняє нову
    # перевірку від старої.
    scanned = _ENCODED_CHL_RE.sub("", lowered)
    if any(hint in scanned for hint in _CHALLENGE_HINTS):
        return True

    # Обережний бік: ні ознак сторінки, ні розміру сторінки — не пускаємо.
    # ⚠️ Мале тіло з ознаками лоту сюди теж доходить (крок 2 вимагає ще й
    # розміру) — і проходить: `<meta name="description">` із VIN у заглушки
    # взятися нізвідки, тож це радше урізана сторінка, ніж інтерстиціал.
    # 🔴 Синтетичні фікстури парсера на 1–2 КБ під це здебільшого **не**
    # підпадають (опису з VIN у них немає) і тут вважалися б блокуванням — це
    # не біда: через клієнт вони не проходять, їх читає `parse_lot_page`.
    return not looks_like_a_page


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
