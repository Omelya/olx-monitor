"""Rate limit на домен — жорсткий, спільний для всіх споживачів сервісу.

🔴 Це головна частина цього сервісу. Не «оптимізація», не «добра практика» —
умова, за якої сервісу взагалі дозволено існувати: він ходить у чужий продакшн,
і жодного дозволу на навантаження в нас немає.

──────────────────────────── форма взята, не вигадана ────────────────────────

Механіка ввічливості в цьому репозиторії написана вже двічі — `app/olx/client.py`
і `app/autoria/client.py`, дослівно однаково:

* мінімальний інтервал між запитами;
* експоненційний бекоф на 5xx / 429 / мережевих збоях;
* **жодних ретраїв на решті 4xx** — повторювати «ти неправильно склав запит»
  немає сенсу.

Третьої форми тут немає: узята та сама. Змінений рівно **ключ** — не екземпляр
клієнта, а **домен**. Причина в тому, що ключ «екземпляр» тут не рахується
взагалі: сервіс один на всіх споживачів, і два різні клієнти, які просять той
самий домен, мають ставати в **одну** чергу, а не в дві.

──────────────────────────── чому Redis, а не asyncio.Lock ────────────────────

`asyncio.Lock` з полем `_last_request_at` (як у клієнтах `apps/api`) тримає
інтервал у межах **одного процесу**. Цього досить клієнту, який живе всередині
одного воркера, і недосить сервісу: §2.6 прямо передбачає йому **власні
репліки** («інший масштаб», причина 2). Дві репліки з локальним локом дають
подвійну частоту — тобто рівно те, від чого інтервал захищає.

Тому черга живе в Redis, спільному для стека (§2.6: «Redis у стеку вже є —
використовуй його, не заводь нового сховища»), і резервування слота робиться
**однією атомарною операцією** — Lua-скриптом. Не `GET` + `SET`: між ними дві
репліки прочитали б однакове «вільно» і пішли б назовні разом.

──────────────────────────── fail-CLOSED, і це навмисно ───────────────────────

⚠️ Домашнє правило цього репозиторію для Redis — **fail-open**: кеш довідників
(`app/services/dictionaries.py`) і лічильники частоти (`app/core/rate_limit.py`)
на `RedisError` деградують і пропускають запит далі, бо Redis там — прискорювач,
а не джерело правди.

**Тут це правило не діє, і порушення свідоме.** Fail-open на цьому локі означав
би «Redis мигнув → ходимо в чужий сайт без обмеження частоти» — тобто збій
нашої інфраструктури перетворювався б на сплеск трафіку до того, хто в ньому не
винен. Тому на `RedisError` черга не зникає, а **опускається на процес-локальний
запобіжник** із тим самим інтервалом: гарантія слабшає з «спільна на репліки» до
«своя на репліку», але нулем не стає ніколи.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

#: Простір імен ключів у спільному Redis. `v1` — щоб зміну формату можна було
#: викотити номером, а не міграцією; `gate` відрізняє чергу від кеша відповідей.
#: Сусіди в тій самій базі: `dict:v1:` (довідники), `rl:` (частота входу),
#: черги Celery.
KEY_PREFIX = "fetcher:v1:gate:"

#: Lua: зарезервувати найближчий вільний слот для домену й повернути його.
#:
#: Уся суть у тому, що читання «коли звільниться» і запис «я зайняв наступний»
#: відбуваються **в одній атомарній операції**. Скрипт зберігає не «час
#: останнього запиту», а «час, до якого домен зайнятий», і кожен виклик
#: посуває цю позначку на інтервал уперед — тобто N одночасних викликів
#: отримають N різних, рівномірно розставлених слотів, а не однаковий «зараз».
#:
#: KEYS[1] — ключ домену. ARGV[1] — зараз (мс), ARGV[2] — інтервал (мс).
#: Повертає, скільки мілісекунд викликачеві треба зачекати (0 — можна одразу).
_RESERVE_SLOT_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local interval = tonumber(ARGV[2])

local busy_until = tonumber(redis.call('GET', key))
local slot
if busy_until == nil or busy_until < now then
  slot = now
else
  slot = busy_until
end

local next_free = slot + interval
-- 🔴 Строк життя ключа рахується від `next_free`, а НЕ від інтервалу.
-- Це не дрібниця: з `PX = interval * 2` ключ протухав би раніше, ніж настане
-- вже виданий слот, щойно в черзі назбирається більше двох запитів (при
-- інтервалі 3 с — уже на третьому). Наступний викликач не побачив би ключа,
-- узяв би слот «зараз» і пішов назовні, поки попередній ще чекає свого, —
-- тобто саме те порушення частоти, проти якого вся ця механіка й написана.
-- Запас у секунду — на розбіжність годинників між репліками.
redis.call('SET', key, next_free, 'PX', next_free - now + 1000)
return slot - now
"""


#: Lua: відсунути найближчий слот домену не раніше ніж на `now + penalty`.
#:
#: ⚠️ Окремий скрипт, а не `_RESERVE_SLOT_LUA` з іншим аргументом, — і різниця
#: змістовна. Резервування **стакається** (`max(busy, now) + interval`): кожен
#: викликач бере свій слот у хвіст черги, і це правильно. Покарання ж має бути
#: **підлогою** (`max(busy, now + penalty)`): «сайт просить не тиснути хвилину»
#: означає хвилину від зараз, а не хвилину поверх наявної черги. Зі стеком
#: покарання при глибокій черзі відсувало б домен на десятки хвилин — тобто
#: один 429 міг би зупинити читання домену набагато довше, ніж просив сайт.
#:
#: Строк життя ключа рахується від нової позначки — з тієї ж причини, що й у
#: резервуванні: інакше покарання протухло б раніше, ніж закінчилось.
#:
#: KEYS[1] — ключ домену. ARGV[1] — зараз (мс), ARGV[2] — покарання (мс).
_PENALIZE_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local penalty = tonumber(ARGV[2])

local busy_until = tonumber(redis.call('GET', key))
local floor = now + penalty
if busy_until == nil or busy_until < floor then
  busy_until = floor
end

redis.call('SET', key, busy_until, 'PX', busy_until - now + 1000)
return busy_until - now
"""


@dataclass(frozen=True, slots=True)
class Reservation:
    """Скільки чекати до свого слота і за яким ключем його видали."""

    #: Секунди очікування. `0.0` — черга вільна, можна йти одразу.
    wait_seconds: float
    #: Домен, на якому стоїть черга. Потрібен у логах і в `429`-відповіді.
    host: str
    #: Чи видано слот процес-локальним запобіжником замість Redis.
    degraded: bool = False


class QueueTimeoutError(Exception):
    """Слот дістався б пізніше, ніж споживач готовий чекати.

    Не помилка цільового сайту, а наслідок нашого власного обмеження: черга до
    домену довша за `max_queue_wait_seconds`. Маршрут перетворює це на `429` з
    `Retry-After` — тобто чесне «спробуй пізніше», а не мовчазний похід назовні.
    """

    def __init__(self, host: str, wait_seconds: float) -> None:
        self.host = host
        self.wait_seconds = wait_seconds
        super().__init__(
            f"черга до {host}: слот через {wait_seconds:.1f} с — довше за дозволене очікування"
        )


class DomainRateLimiter:
    """Черга «не частіше ніж раз на N секунд» на кожен домен.

    Клієнт передається в конструктор, а не імпортується модулем, — та сама
    форма, що в `DictionaryService` і `RateLimiter` з `apps/api`: саме вона
    робить клас тестованим на `fakeredis` без жодного зовнішнього сервісу.

    Годинник теж ін'єктується — з тієї ж причини, що в `app/core/rate_limit.py`:
    тест на інтервали не має тривати стільки ж, скільки самі інтервали.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        min_interval_seconds: float,
        max_wait_seconds: float,
    ) -> None:
        self._redis = redis
        self._min_interval = max(min_interval_seconds, 0.0)
        self._max_wait = max_wait_seconds
        #: Запобіжник на випадок недоступного Redis: та сама позначка «домен
        #: зайнятий до», але в пам'яті процесу. Під локом на домен — без нього
        #: два одночасні корутини прочитали б однакове «вільно».
        self._local_busy_until: dict[str, float] = defaultdict(float)
        self._local_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def reserve(self, host: str) -> Reservation:
        """Зайняти найближчий слот для домену. Не чекає — лише каже, скільки чекати.

        Розділення «зарезервувати» і «дочекатися» навмисне: слот займається
        атомарно й одразу, а спить викликач уже поза будь-яким локом. Інакше
        черга до одного домену блокувала б черги до всіх інших.
        """
        if self._min_interval <= 0:
            return Reservation(wait_seconds=0.0, host=host)

        try:
            wait_ms = await self._redis.eval(
                _RESERVE_SLOT_LUA,
                1,
                f"{KEY_PREFIX}{host}",
                int(time.time() * 1000),
                int(self._min_interval * 1000),
            )
            reservation = Reservation(wait_seconds=max(float(wait_ms), 0.0) / 1000.0, host=host)
        except RedisError:
            # Свідомий fail-CLOSED — розбір у докстрінгу модуля.
            logger.warning(
                "Redis недоступний — черга до %s опускається на процес-локальний "
                "запобіжник. Інтервал зберігається, але лише в межах цієї репліки",
                host,
                exc_info=True,
            )
            reservation = await self._reserve_locally(host)

        if reservation.wait_seconds > self._max_wait:
            raise QueueTimeoutError(host, reservation.wait_seconds)
        return reservation

    async def _reserve_locally(self, host: str) -> Reservation:
        """Те саме резервування, але в пам'яті процесу."""
        async with self._local_locks[host]:
            now = time.monotonic()
            slot = max(self._local_busy_until[host], now)
            self._local_busy_until[host] = slot + self._min_interval
            return Reservation(wait_seconds=slot - now, host=host, degraded=True)

    async def wait(self, host: str) -> Reservation:
        """Зарезервувати слот і доспати до нього."""
        reservation = await self.reserve(host)
        if reservation.wait_seconds > 0:
            logger.debug("черга до %s: чекаю %.2f с", host, reservation.wait_seconds)
            await asyncio.sleep(reservation.wait_seconds)
        return reservation

    async def penalize(self, host: str, seconds: float) -> None:
        """Відсунути найближчий слот домену вперед — після 429 або 5xx.

        Бекоф у цьому сервісі не може бути просто `asyncio.sleep` у місці
        ретраю, як у клієнтів `apps/api`: там пауза стосується одного клієнта,
        а тут «сайт просить не тиснути» стосується **всіх** споживачів. Тому
        покарання пишеться туди ж, де черга, — і наступний запит будь-якого
        споживача до цього домену стає вже за ним.
        """
        if seconds <= 0:
            return
        try:
            await self._redis.eval(
                _PENALIZE_LUA,
                1,
                f"{KEY_PREFIX}{host}",
                int(time.time() * 1000),
                int(seconds * 1000),
            )
        except RedisError:
            logger.warning("не вдалося записати бекоф для %s у Redis", host, exc_info=True)
            async with self._local_locks[host]:
                self._local_busy_until[host] = max(
                    self._local_busy_until[host], time.monotonic() + seconds
                )
