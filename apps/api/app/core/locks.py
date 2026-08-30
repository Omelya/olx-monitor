"""Координація воркерів через Redis.

Чотири механізми, побудовані на одному примітиві — ключ із TTL:

* **Лок на фільтр** (`filter_lock`). Опитування одного фільтра не має йти
  двічі одночасно: друга задача тихо виходить, а не дублює запити в OLX.
* **Слоти запитів** (`OlxRequestSlot`). Глобальна межа одночасних запитів до
  OLX на весь воркер. Пауза ввічливості в `OlxClient` тримається лише в межах
  одного екземпляра, а процесів у прифоркового пулу Celery стільки, скільки
  ядер, — тобто без спільного лічильника частота множиться на їх кількість.
* **Бекоф фільтра** (`FilterBackoff`). Фільтр, який падає раз за разом
  (зникла категорія, бан по IP), не має ходити в OLX із тією ж частотою.
* **Пауза перевірки оголошення** (`ListingCheckCooldown`). Трекінг стану
  витрачає по запиту на кожне оголошення, тож перевірене не має повертатися у
  вибірку наступного ж проходу.

Чому слоти, а не `INCR`/`DECR`. Якщо процес помре між збільшенням і
зменшенням лічильника, той назавжди лишиться завищеним — і воркер перестане
ходити в OLX узагалі. Кожен слот тут окремий ключ із TTL, тож смерть власника
коштує щонайбільше TTL.

Чому не `redis.asyncio.lock.Lock` з redis-py: він знімає лок Lua-скриптом, а в
тестах Redis підмінений на `fakeredis`, де Lua працює лише з додатковою
залежністю. Те саме тут робить оптимістична транзакція на `WATCH`.

Помилка Redis ніколи не валить виклик: у найгіршому випадку лок не взято
(робота не почалася) або не знято (помре за TTL). Виняток — `paused()`, який
при недоступному Redis відповідає «нікого не пригальмовано»: пропустити цикл
опитування гірше, ніж зайвий раз сходити в OLX.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Sequence
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

#: Redis у проєкті один на все (брокер Celery, denylist токенів, ці локи),
#: тому простір імен розділяємо явними префіксами.
FILTER_LOCK_PREFIX: Final = "olx:lock:filter:"
OLX_SLOT_PREFIX: Final = "olx:slot:"
FILTER_FAILURES_PREFIX: Final = "olx:failures:filter:"
FILTER_BACKOFF_PREFIX: Final = "olx:backoff:filter:"
LISTING_CHECKED_PREFIX: Final = "olx:checked:listing:"
#: Мітка «про цей бекоф уже є рядок у `poll_runs`». Не лок: її ніхто не знімає,
#: вона має дожити до кінця свого вікна (`app/tasks/polling.py`).
POLL_RUN_BACKOFF_PREFIX: Final = "olx:pollrun:backoff:filter:"

#: Скільки лічильник невдач живе без нових невдач. Доба: якщо фільтр цілу добу
#: не падав, попередню серію можна забути.
_FAILURES_TTL_SECONDS: Final = 24 * 60 * 60
#: Стеля показника в `2**n`, щоб множник не пішов у нескінченність (і в `inf`
#: при переведенні у float) на фільтрі, який падає тижнями.
_MAX_BACKOFF_POWER: Final = 16


class RedisLock:
    """Взаємне виключення на одному ключі.

    `SET key <токен> NX EX ttl` атомарний, а знімається лок лише власником:
    прострочений лок, який уже перехопив хтось інший, не буде знято чужими
    руками.
    """

    def __init__(self, redis: Redis, key: str, *, ttl_seconds: int) -> None:
        self._redis = redis
        self._key = key
        self._ttl = max(int(ttl_seconds), 1)
        self._token: str | None = None

    @property
    def key(self) -> str:
        return self._key

    @property
    def held(self) -> bool:
        return self._token is not None

    async def acquire(self) -> bool:
        """Спробувати взяти лок. `False` — його вже хтось тримає."""
        token = secrets.token_hex(8)
        try:
            acquired = await self._redis.set(self._key, token, nx=True, ex=self._ttl)
        except RedisError:
            logger.warning("Redis недоступний — лок %s не взято", self._key, exc_info=True)
            return False
        if not acquired:
            return False
        self._token = token
        return True

    async def release(self) -> None:
        """Зняти лок, якщо він досі наш. Ідемпотентно."""
        token, self._token = self._token, None
        if token is None:
            return
        try:
            # `Any` навмисно: у типах redis-py транзакційні методи конвеєра
            # (`multi`, `unwatch`) лишилися неанотованими.
            pipeline: Any = self._redis.pipeline()
            async with pipeline as pipe:
                # WATCH + перевірка + DELETE в MULTI: між читанням і видаленням
                # ключ не може змінитися непоміченим.
                await pipe.watch(self._key)
                if _as_text(await pipe.get(self._key)) != token:
                    await pipe.unwatch()
                    logger.warning("Лок %s уже не наш — не чіпаю", self._key)
                    return
                pipe.multi()
                pipe.delete(self._key)
                await pipe.execute()
        except RedisError:
            # Не біда: лок помре сам за TTL, і найгірше, що станеться, —
            # фільтр пропустить один цикл опитування.
            logger.warning("Не вдалося зняти лок %s", self._key, exc_info=True)


def filter_lock(redis: Redis, filter_id: int, *, ttl_seconds: int) -> RedisLock:
    """Лок на опитування конкретного фільтра."""
    return RedisLock(redis, f"{FILTER_LOCK_PREFIX}{filter_id}", ttl_seconds=ttl_seconds)


class OlxRequestSlot:
    """Один із N дозволів «прямо зараз можна йти в OLX».

    Не черга, а стеля: якщо всі слоти зайняті, `acquire()` одразу повертає
    `False`, і задача сама вирішує, чекати їй чи спробувати пізніше. Блокувати
    процес воркера очікуванням не можна — він потрібен іншим задачам.
    """

    def __init__(self, redis: Redis, *, slots: int, ttl_seconds: int) -> None:
        self._redis = redis
        self._slots = max(int(slots), 1)
        self._ttl = ttl_seconds
        self._lock: RedisLock | None = None

    @property
    def held(self) -> bool:
        return self._lock is not None

    async def acquire(self) -> bool:
        """Зайняти вільний слот. `False` — усі зайняті."""
        for index in range(self._slots):
            lock = RedisLock(self._redis, f"{OLX_SLOT_PREFIX}{index}", ttl_seconds=self._ttl)
            if await lock.acquire():
                self._lock = lock
                return True
        return False

    async def release(self) -> None:
        lock, self._lock = self._lock, None
        if lock is not None:
            await lock.release()


class FilterBackoff:
    """Пауза, яка росте після кожної невдалої спроби опитати фільтр.

    Живе в Redis, а не в БД: це швидкоплинний стан, який має зникати сам.
    Затирання його (перезапуск Redis) нічого не ламає — фільтр просто спробує
    сходити в OLX ще раз і, якщо знову впаде, пригальмує наново.
    """

    def __init__(self, redis: Redis, *, max_delay_seconds: int) -> None:
        self._redis = redis
        self._max_delay = float(max(max_delay_seconds, 1))

    async def paused(self, filter_ids: Sequence[int]) -> set[int]:
        """Ті з переданих фільтрів, які зараз пригальмовані після невдач."""
        if not filter_ids:
            return set()
        keys = [f"{FILTER_BACKOFF_PREFIX}{filter_id}" for filter_id in filter_ids]
        try:
            values = await self._redis.mget(keys)
        except RedisError:
            logger.warning("Redis недоступний — бекоф не врахований", exc_info=True)
            return set()
        return {
            filter_id
            for filter_id, value in zip(filter_ids, values, strict=True)
            if value is not None
        }

    async def register_failure(self, filter_id: int, *, base_delay_seconds: float) -> float:
        """Записати невдачу й повернути тривалість паузи в секундах.

        Пауза — `base × 2^(n-1)`, де `n` — довжина поточної серії невдач, але
        не більша за стелю. Базою є власний інтервал фільтра, тож перша невдача
        нічого не змінює, а десята відкладає фільтр надовго.
        """
        failures_key = f"{FILTER_FAILURES_PREFIX}{filter_id}"
        try:
            failures = int(await self._redis.incr(failures_key))
            await self._redis.expire(failures_key, _FAILURES_TTL_SECONDS)
            power = min(max(failures - 1, 0), _MAX_BACKOFF_POWER)
            delay = min(base_delay_seconds * 2.0**power, self._max_delay)
            await self._redis.setex(
                f"{FILTER_BACKOFF_PREFIX}{filter_id}", max(int(delay), 1), str(failures)
            )
        except RedisError:
            logger.warning("Не вдалося записати бекоф фільтра %s", filter_id, exc_info=True)
            return 0.0
        logger.info(
            "Фільтр %s: невдача №%s поспіль — наступна спроба не раніше ніж через %.0f с",
            filter_id,
            failures,
            delay,
        )
        return delay

    async def reset(self, filter_id: int) -> None:
        """Забути серію невдач після успішного опитування."""
        try:
            await self._redis.delete(
                f"{FILTER_FAILURES_PREFIX}{filter_id}", f"{FILTER_BACKOFF_PREFIX}{filter_id}"
            )
        except RedisError:
            logger.warning("Не вдалося скинути бекоф фільтра %s", filter_id, exc_info=True)


class ListingCheckCooldown:
    """Пам'ять «це оголошення вже перевіряли» з TTL завдовжки в його крок перевірки.

    Потрібна рівно заради 404. Перевірка з результатом 200 зсуває
    `listings.last_seen_at`, 410 переводить оголошення в `removed` і прибирає
    його з вибірки назавжди, а 404 не лишає в базі жодної часової мітки — тобто
    без окремої пам'яті такі оголошення (і ті, на яких запит упав) забирали б
    бюджет кожного проходу знову й знову, витісняючи всі інші.

    Живе в Redis, а не в БД, з тієї ж причини, що й `FilterBackoff`: це
    швидкоплинний стан планування, а не дані. Redis недоступний — вважаємо, що
    не перевіряли нікого: зайва перевірка коштує одного запиту з бюджету
    проходу, і це дешевше за прохід, який нічого не зробив.
    """

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def due(self, listing_ids: Sequence[int]) -> list[int]:
        """Ті з переданих, які зараз не на паузі, — у тому самому порядку."""
        if not listing_ids:
            return []
        keys = [f"{LISTING_CHECKED_PREFIX}{listing_id}" for listing_id in listing_ids]
        try:
            values = await self._redis.mget(keys)
        except RedisError:
            logger.warning("Redis недоступний — паузи перевірок не враховані", exc_info=True)
            return list(listing_ids)
        return [
            listing_id
            for listing_id, value in zip(listing_ids, values, strict=True)
            if value is None
        ]

    async def mark(self, listing_id: int, *, seconds: float) -> None:
        """Не брати це оголошення на перевірку найближчі `seconds` секунд."""
        try:
            await self._redis.setex(
                f"{LISTING_CHECKED_PREFIX}{listing_id}", max(int(seconds), 1), "1"
            )
        except RedisError:
            logger.warning(
                "Не вдалося відкласти наступну перевірку оголошення %s", listing_id, exc_info=True
            )


def _as_text(value: object) -> str | None:
    """Значення з Redis у рядок незалежно від `decode_responses` клієнта."""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value if isinstance(value, str) else None
