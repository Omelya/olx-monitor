"""Кеш відповідей: єдине, чим тримається критерій 5 місії М100.

Критерій звучить так: «повторний показ того самого VIN не породжує **жодного**
нового запиту до bidfax». Досі він виконувався вакуумно — запитів не було
взагалі, бо не було чим ходити. З появою цього сервісу він стає справжнім, і
виконує його рівно цей модуль. Тому кеш тут не прискорювач, як довідники в
`apps/api`, а **частина контракту**: промах кеша — це похід у чужий продакшн.

──────────────────────────────── строки життя ────────────────────────────────

Числа не вигадані — §2.6 `docs/roadmap.md` називає їх прямо:

* **назавжди** там, де вміст незмінний: історія проданого лоту не міняється,
  і перечитувати її через тиждень немає жодного сенсу. Це дефолт
  (`cache_ttl_seconds = 0`).
* **30 діб** на ненайдене (404/410) — negative cache. Цифра з тіла задачі
  #925. Сенс той самий: VIN, якого в базі аукціону немає, не з'явиться там від
  того, що ми спитаємо вдруге завтра.

Споживачеві, якому потрібна свіжість, дано `max_age` **на запиті** — а не
глобальний дефолт «протухає за годину». Вибір саме такий, бо дефолт «на всяк
випадок протухає» тихо повертає нас у світ, де кожен показ сторінки — це запит
назовні, і критерій 5 знову стає вакуумним.

──────────────────────────── що НЕ кешується ─────────────────────────────────

Тільки те, що має шанс відповісти інакше:

* **5xx і 429** — це «зараз не можу», а не відповідь. Закешувати їх означало б
  запам'ятати збій на 30 діб.
* **403** — окремий випадок і найважливіший. Це «нас упізнали», тобто стан
  **нашої** сторони (IP, відбиток, проксі), а не властивість URL. Закешований
  403 пережив би заміну проксі й брехав би далі. Ходити по 403 у циклі теж не
  можна — але від цього захищає rate limit, а не кеш.

──────────────────────────────── fail-open ───────────────────────────────────

На `RedisError` кеш деградує й віддає «промах» — домашнє правило репозиторію
(`app/services/dictionaries.py`, `app/core/rate_limit.py`). Тут воно доречне,
на відміну від rate limit: промах означає похід назовні, але похід цей однаково
пройде крізь чергу домену, тобто на частоту звернень до чужого сайту недоступний
Redis не впливає.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

#: Простір імен ключів. Сусіди в тій самій базі Redis — `dict:v1:` (довідники
#: OLX), `rl:` (частота входу), `fetcher:v1:gate:` (черга домену), черги Celery.
KEY_PREFIX = "fetcher:v1:page:"

#: Статуси, які кешуються як «нема такого» — з окремим, коротшим строком.
NEGATIVE_STATUSES = frozenset({404, 410})


@dataclass(frozen=True, slots=True)
class CachedPage:
    """Відповідь, збережена в кеші."""

    status: int
    html: str
    fetched_at: datetime

    @property
    def age_seconds(self) -> float:
        """Скільки секунд минуло з моменту походу назовні."""
        return (datetime.now(UTC) - self.fetched_at).total_seconds()


def cache_key(url: str) -> str:
    """Ключ Redis для URL.

    Публічний навмисно — на ці ключі дивляться і тести, і людина з `redis-cli`
    (та сама причина, що в `DictionaryService.cache_key`).

    URL хешується, а не кладеться в ключ як є: він буває довгим, містить
    параметри запиту й може містити не-ASCII, а ключ має лишатись коротким і
    придатним для набору руками. sha256 обрізаний до 32 символів — колізія на
    128 бітах тут неможлива практично.
    """
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
    return f"{KEY_PREFIX}{digest}"


class ResponseCache:
    """Кеш відповідей у Redis.

    Клієнт — у конструктор, як у `DictionaryService`: саме це робить кеш
    тестованим на `fakeredis`.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        ttl_seconds: int,
        negative_ttl_seconds: int,
    ) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._negative_ttl = negative_ttl_seconds

    async def get(self, url: str, *, max_age_seconds: float | None = None) -> CachedPage | None:
        """Прочитати відповідь. `None` — промаху або зіпсованого запису.

        `max_age_seconds` — свіжість, яку просить **конкретний** споживач:
        запис, старіший за неї, вважається промахом, хоча фізично в Redis
        лишається. Так само влаштована двоярусна свіжість довідників у
        `apps/api` (фізичний TTL окремо від логічної свіжості).
        """
        try:
            raw = await self._redis.get(cache_key(url))
        except RedisError:
            logger.warning("Redis недоступний — читаю кеш як промах", exc_info=True)
            return None

        if isinstance(raw, bytes):
            # 🔴 Гучно, а не мовчки. Клієнт створюється з `decode_responses=True`
            # (`fetcher/deps.py`), але конструктор приймає будь-який `Redis`, і
            # байтовий режим дав би тут **вічний промах без жодного рядка в
            # логах** — тобто кожен показ ішов би назовні. Це рівно та поломка,
            # проти якої цей модуль існує (критерій 5 М100), і помітити її по
            # метриках майже неможливо: сервіс виглядає здоровим.
            raise TypeError(
                "ResponseCache потребує Redis з decode_responses=True — "
                "інакше кеш мовчки не влучає ніколи"
            )
        if not isinstance(raw, str):
            return None

        try:
            document = json.loads(raw)
            page = CachedPage(
                status=int(document["status"]),
                html=str(document["html"]),
                fetched_at=datetime.fromisoformat(document["fetched_at"]),
            )
        except (ValueError, KeyError, TypeError):
            logger.warning("запис кешу зіпсований — ігнорую (%s)", url)
            return None

        if max_age_seconds is not None and page.age_seconds > max_age_seconds:
            return None
        return page

    async def set(self, url: str, page: CachedPage) -> None:
        """Зберегти відповідь. Те, що кешувати не можна, мовчки пропускається."""
        ttl = self._ttl_for(page.status)
        if ttl is None:
            return

        document = {
            "status": page.status,
            "html": page.html,
            "fetched_at": page.fetched_at.isoformat(),
        }
        try:
            payload = json.dumps(document, ensure_ascii=False)
            # `ttl=0` — це «назавжди»: `SET` без `ex`, а не `SET ... EX 0`
            # (останній Redis узагалі не приймає). `setex` тут не годиться ще й
            # тому, що redis-py позначив його deprecated на користь `set(ex=)`.
            await self._redis.set(cache_key(url), payload, ex=ttl or None)
        except RedisError:
            logger.warning("Redis недоступний — відповідь не закешована (%s)", url, exc_info=True)

    def _ttl_for(self, status: int) -> int | None:
        """Строк життя за статусом. `None` — не кешувати взагалі.

        Розбір кожного випадку — у докстрінгу модуля.
        """
        if status in NEGATIVE_STATUSES:
            return self._negative_ttl
        if 200 <= status < 300:
            return self._ttl
        return None
