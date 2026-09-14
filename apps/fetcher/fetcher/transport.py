"""Рушії: чим саме сервіс читає сторінку — легким клієнтом і коли браузером.

🔴 Це той докстрінг, якого вимагає «Готово, коли» задач #934 і #940: назвати
обрані рушії і обґрунтувати вибір **числами, з боку пам'яті**.

════════════════ рушій за замовчуванням: httpx + browser-подібний TLS ════════

Легкий шлях лишається дефолтним. Головний критерій — пам'ять, і ось числа, на
які спиралося рішення:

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

⚠️ Він **не** стверджує, що `httpx` пробиває `bidfax.info`. Заміри вище — про
CloudFront перед OLX, а не про захист bidfax. Це було написано як застереження,
поки вимір не зробили.

🔴 **Вимір зроблений, і прогноз справдився: `httpx` `bidfax.info` не пробиває**
(13.09.2026, задачі #935 і #936). Це більше не гіпотеза — ось числа:

* #935: `POST /fetch` на чотирьох адресах `bidfax.info` (головна, дві сторінки
  лотів, `/robots.txt`) → `403` на всіх чотирьох, у тілі `«Just a moment...»`,
  `cdn-cgi/challenge-platform`, `__cf_chl`, «Enable JavaScript and cookies».
  Контрольний `example.com` у той самий момент — `200` і справжня сторінка,
  тобто справа не в черзі, не в кеші й не в TLS;
* #936: **патчений Chromium** (разовий контейнер FlareSolverr) **із того самого
  датацентрового IP** → `200` на всіх тих самих адресах, ~12 с на запит.

Змінився рівно один чинник — чи виконується JavaScript. Тобто це саме той клас
захисту, що названий тут нижче як реальний ризик: JS-челендж, де сторінки без
виконаного скрипта просто не існує, і браузерного ClientHello для неї
**недостатньо за побудовою**.

Рецепт нижче виконаний задачею #940 — **другий рушій доданий**, а цей не
переписаний.

════════════════ другий рушій: обрано FlareSolverr як сервіс ═════════════════

🔴 Вибір зроблено **за виміром**, а не наперед. §2.6 назвала першим кроком цієї
хвилі два числа — розмір образу і RSS під навантаженням, — бо **OOM на 8-ГБ
вузлі — ризик № 1**. Числа зняті 13.09.2026 (#940), вузол 8.2 ГБ:

| Величина | Значення | Сорт |
|---|---|---|
| образ `ghcr.io/flaresolverr/flaresolverr` | **778 МБ** | **вимір** (`docker image ls`) |
| RSS ідлом (Chromium не піднятий) | **39 МБ** | **вимір** (`docker stats`) |
| RSS пік під час запиту | **619–643 МБ** | **вимір** |
| RSS після запиту (браузер знято) | **62 МБ** | **вимір** |
| RSS із відкритою сесією, ідлом | **571 МБ** | **вимір** |
| образ `mcr.microsoft.com/playwright` | **2.6 ГБ** | **вимір** (для порівняння) |

Порівняння з попередніми **оцінками** §2.6: «+~800 МБ образ» справдилося майже
точно (778 МБ), а «+150–400 МБ на вкладку» виявилося **заниженим удвічі** —
насправді пік 619–643 МБ. Оцінка помилилася в небезпечний бік, і саме тому її
вимагали перевірити до, а не після.

**Чому сервіс, а не власний Chromium в `apps/fetcher`** — три причини, і
головна не про мегабайти:

1. 🔴 **Власний Playwright цю ціль не пробиває.** Це не припущення: §2.5.8 п. 5
   зафіксувала `403` «Трохи зачекайте…» від Playwright за готовою адресою лоту.
   `200` дав саме **патчений** Chromium (undetected-chromedriver усередині
   FlareSolverr). Тобто «зібрати своє» означало б не спакувати браузер, а
   **відтворити патчі проти детекту** — і супроводжувати їх далі;
2. **пам'ять ізольована.** 643 МБ піку живуть у чужому контейнері з власним
   лімітом. Усередині `apps/fetcher` той самий пік ліг би на сервіс, який
   мусить лишатися живим і відповідати на `/health`;
3. **образ не росте.** Прямий припис §2.6 («окремою стадією збірки, щоб 800 МБ
   не лягли на всіх») виконано в найсильнішій формі: образ `fetcher` лишається
   295 МБ **без жодного байта Chromium**. Окрема стадія тут просто не потрібна.

Ціна вибору названа чесно: **чужа залежність і ще один сервіс у стеку**. Вона
прийнятна, бо сервіс вмикається лише там, де без нього немає доступу взагалі,
і вимкнений за замовчуванням (`FETCHER_ENGINE=httpx`).

🔴 **~12 с на запит** (вимір #936, підтверджений #940: 12.0 / 12.0 / 11.3 с).
Легкий рушій відповідає за частки секунди, тож важкий **не може стати шляхом за
замовчуванням** — він придатний рівно там, де відповідь кешується назавжди
(історія проданого лоту саме така). Звідси й окремий таймаут: спільні з `httpx`
20 с лишали б запас 8 с — розбір у `flaresolverr_timeout_seconds`.

**Сесія: виграш виміряний і десятикратний.** 12.0 с на першому запиті сесії
проти **1.26 с** на другому, з `«Challenge not detected!»` — `cf_clearance`
переноситься, челендж платиться раз на сесію. Ціна — ті самі 571 МБ **резидентно**,
поки сесія жива, тож дефолт `False` (розбір у `flaresolverr_session`).

⚠️ Межі виміру. Він **лише про `bidfax.info`**: 4 запити, один прогін, один
день. Що віддадуть патченому браузеру `www.olx.ua` чи `stat.vin` — не міряли, і
§2.5.9 цим не закрита. Стійкість у часі — нуль виміряних днів: Cloudflare може
підняти складність челенджу без попередження.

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


class FlareSolverrTransport:
    """Другий рушій: патчений Chromium за HTTP-API. Розбір вибору — нижче.

    ⚠️ Форма запиту навмисно не «як у httpx»: назовні ходить **не цей процес**,
    а чужий сервіс. Тому ні власного TLS-контексту, ні `BROWSER_HEADERS` тут
    немає — їх задає браузер, і нав'язати йому свої означало б зіпсувати рівно
    той фінгерпринт, заради якого його й підняли.

    🔴 Чергу домену й ретраї цей рушій **не** робить сам — вони лишаються в
    `service.py`, спільні для обох рушіїв. Саме тому він реалізує той самий
    вузький `Transport`, а не ширший інтерфейс: «обійти rate limit» не можна
    зміною рушія.
    """

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        max_response_bytes: int,
        use_session: bool = False,
        session_name: str = "fetcher",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._use_session = use_session
        self._session_name = session_name
        #: Чи створена сесія на тому боці. Створюємо ліниво — при першому
        #: запиті, а не на старті: сесія коштує 571 МБ резидентно, і платити за
        #: неї до першого запиту немає за що.
        self._session_ready = False
        #: Чи вже пробували її створити. Окремий прапорець від
        #: `_session_ready` навмисно: невдала спроба теж не повторюється, але
        #: сесію при цьому НЕ можна ні підставляти в запит, ні знищувати.
        self._session_attempted = False
        #: ⚠️ Таймаут клієнта більший за `maxTimeout` самого FlareSolverr:
        #: внутрішній ліміт має спрацювати раніше й повернути осмислену
        #: помилку, а не обірваний сокет. 30 с — запас на старт браузера.
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds + 30.0, connect=10.0),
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

    async def _command(self, payload: dict[str, object]) -> dict[str, object]:
        """Один виклик `POST /v1`. Усе спілкування з рушієм іде через нього."""
        try:
            response = await self._client.post("/v1", json=payload)
        except httpx.HTTPError as exc:
            raise FetchFailedError(f"flaresolverr недоступний: {exc}") from exc

        if response.status_code >= 500:
            # Сам рушій зламався — це «відповіді немає», а не відповідь сайту.
            raise FetchFailedError(
                f"flaresolverr віддав {response.status_code} на {payload.get('cmd')!r}"
            )
        try:
            body: dict[str, object] = response.json()
        except ValueError as exc:
            raise FetchFailedError(f"flaresolverr віддав не JSON: {exc}") from exc
        return body

    async def _ensure_session(self) -> None:
        """Підняти сесію один раз. Помилка створення — не привід падати.

        ⚠️ `sessions.create` на вже наявному імені FlareSolverr вважає помилкою.
        Нам це не привід зривати запит: сесія — оптимізація, а не умова роботи,
        тож при невдачі йдемо без неї (заплатимо 12 с замість 1.3 с).
        """
        if not self._use_session or self._session_attempted:
            return
        # Другий раз не пробуємо в обох випадках: або вона є, або її створення
        # не працює, і довбати його на кожному запиті сенсу немає.
        self._session_attempted = True
        body = await self._command({"cmd": "sessions.create", "session": self._session_name})
        if body.get("status") == "ok":
            self._session_ready = True
            logger.info("flaresolverr: сесія %s піднята", self._session_name)
        else:
            logger.warning(
                "flaresolverr: сесію %s підняти не вдалося (%s) — йдемо без неї",
                self._session_name,
                body.get("message"),
            )

    async def get(self, url: str) -> FetchResult:
        """Один зовнішній запит чужим браузером. Ретраї й бекоф — у `service.py`."""
        await self._ensure_session()

        payload: dict[str, object] = {
            "cmd": "request.get",
            "url": url,
            # `maxTimeout` у мілісекундах — одиниця чужого API, не наша.
            "maxTimeout": int(self._timeout_seconds * 1000),
        }
        if self._use_session and self._session_ready:
            payload["session"] = self._session_name

        body = await self._command(payload)

        solution = body.get("solution")
        if not isinstance(solution, dict):
            # Челендж не пройдено, сторінка не відкрилася, сесія померла —
            # усе це сюди. Відповіді немає, тож це `FetchFailedError`, і
            # `service.py` має право повторити.
            raise FetchFailedError(f"{url}: flaresolverr без solution ({body.get('message')})")

        status_value = solution.get("status")
        status_code = int(status_value) if isinstance(status_value, int | str) else 0
        html = solution.get("response")
        html = html if isinstance(html, str) else ""

        if len(html.encode("utf-8", errors="ignore")) > self._max_response_bytes:
            logger.warning(
                "відповідь %s більша за %d байт — обрізано", url, self._max_response_bytes
            )
            html = html.encode("utf-8", errors="ignore")[: self._max_response_bytes].decode(
                "utf-8", errors="ignore"
            )

        logger.debug("flaresolverr: %s → %d (%s)", url, status_code, body.get("message"))
        return FetchResult(status=status_code, html=html, fetched_at=datetime.now(UTC))

    async def aclose(self) -> None:
        """Зняти сесію (а з нею й Chromium) і закрити клієнт.

        🔴 Знищення сесії тут не косметика: поки вона жива, на тому боці стоїть
        браузер на 571 МБ. Помилку знищення ковтаємо — сервіс уже зупиняється,
        і падіння в `lifespan` лишило б незакритим ще й HTTP-клієнт.
        """
        if self._use_session and self._session_ready:
            try:
                await self._command(
                    {"cmd": "sessions.destroy", "session": self._session_name}
                )
            except FetchFailedError as exc:
                logger.warning("flaresolverr: сесію %s не знято: %s", self._session_name, exc)
            finally:
                self._session_ready = False
        await self._client.aclose()


def backoff_delay(attempt: int, *, base: float, maximum: float) -> float:
    """Експоненційний бекоф із розмиванням — дослівно як у клієнтів `apps/api`.

    Розмивання (jitter) не косметичне: без нього N споживачів, які отримали 429
    одночасно, повторять теж одночасно.
    """
    delay: float = min(base * 2 ** (attempt - 1), maximum)
    # `random` тут не криптографія, а розмивання бекофу — цього досить.
    return delay * (0.5 + random.random() / 2)
