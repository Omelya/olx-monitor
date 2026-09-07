"""Навантаження на сервіс одним знімком: походи, здоров'я, слоти до OLX, черга.

Те, що власник просив бачити на адмінському екрані: «навантаження на сервіс,
залишок лімітів до OLX, активні перевірки та що в очікуванні». Тут — тільки
збір; сам маршрут і його схема живуть у `app/api/routes/admin_overview.py`.

🔴 **Добової квоти до OLX у сервісі немає, і цей модуль її не вигадує.** Ні
лічильника «стільки запитів на добу дозволено», ні договору з таким числом не
існує: усе, що обмежує наші походи, — це семафор одночасності
(`OlxRequestSlot`, `settings.olx_max_concurrent_requests`) і власна реакція на
відмови (`FilterBackoff` після серії невдач, 403 від WAF). Тому «залишок
лімітів» тут чесно розкладено на три різні речі, кожна зі своїм змістом:

* **вільні слоти зараз** — скільки паралельних запитів ще можна почати цю мить;
* **`blocked` за вікно** — скільки разів OLX нас зарізав, тобто наскільки ми
  вже надокучили;
* **фільтри на бекофі** — скільки джерел навантаження сервіс сам пригальмував.

Показувати замість цього вигадану шкалу «залишилося N із M за добу» було б
гірше, ніж не показувати нічого: адміністратор ухвалював би рішення про
навантаження за числом, якого не існує.

**Чому два джерела й чому одне з них має право мовчати.** Постійна частина
знімка — `poll_runs` у Postgres, миттєва — ключі в Redis. Redis тут не другий
екземпляр тих самих даних, а єдине місце, де взагалі є «прямо зараз»: локи,
слоти й бекоф не лишають слідів у БД. Ціна — те, що знімок збирається з двох
систем, які падають незалежно, і саме тому кожна Redis-частина повертається
`None` замість числа, а не валить увесь виклик (див. `_safe`). Причина пряма:
цей екран дивляться **саме тоді, коли щось зламалося**, і «Redis лежить, ось
що вдалося зібрати з бази» — це відповідь, а 500 — ні.

🔴 **Redis тут сканувати не можна.** Це той самий Redis, через який іде все
опитування, і `KEYS` на ньому блокує сервер цілком: дашборд моніторингу, який
кладе прод, гірший за відсутній дашборд. Тому лічильники ключів рахуються
`MGET`-ом по **відомому** переліку — рівно як `FilterBackoff.paused()`: слотів
рівно `olx_max_concurrent_requests`, а фільтри спершу вибираються з БД, і в
Redis іде запит по їхніх id. `SCAN` не знадобився ніде.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import ColumnClause, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.locks import (
    FILTER_BACKOFF_PREFIX,
    FILTER_LOCK_PREFIX,
    OLX_SLOT_PREFIX,
)
from app.models import Filter, ListingWatch, PollRun, User, WatchStatus
from app.services.poll_health import PollHealth, PollHealthStore
from app.services.telemetry import PollStats, percentile, poll_stats, share

logger = logging.getLogger(__name__)

#: Той самий множник, що й у `select_due_filter_ids` (`app/services/polling.py`),
#: і взятий він звідти буквально: обидві вибірки мусять давати той самий момент
#: «пора», інакше дашборд показуватиме чергу, якої воркер не бачить.
_ONE_SECOND: ColumnClause[object] = literal_column("interval '1 second'")

#: Дефолтне вікно знімка. Доба — бо саме на добі видно і нічний спад
#: навантаження, і ранковий пік: коротше вікно показувало б фазу, а не картину.
DEFAULT_WINDOW_HOURS = 24
#: Стеля вікна. Ширше не має сенсу двічі: сліди походів живуть
#: `POLL_RUN_RETENTION_DAYS` днів (тобто за межею вікна їх просто немає), а
#: запит по `poll_runs` за місяць — це вже не дашборд, а звіт
#: (`scripts/telemetry_report.py`).
MAX_WINDOW_HOURS = 7 * 24
MIN_WINDOW_HOURS = 1


async def _safe[T](what: str, call: Callable[[], Awaitable[T]]) -> T | None:
    """Виконати читання з Redis, обернувши недоступність у `None`.

    Обгортка, а не `try` на кожному виклику, рівно щоб різниця між «нуль» і
    «не знаємо» була однаковою в усіх чотирьох Redis-частинах знімка. `None`
    доходить до схеми відповіді як `null` і читається в UI як брак даних —
    зокрема тому жодне з цих полів не має права дефолтитися нулем: «нуль
    активних перевірок» і «Redis не відповів» — протилежні висновки.
    """
    try:
        return await call()
    except RedisError:
        logger.warning("Redis недоступний — %s у знімку буде порожнім", what, exc_info=True)
        return None


@dataclass(frozen=True, slots=True)
class PollingOverview:
    """Походи по фільтрах за вікно: скільки, чим скінчилися, що коштували."""

    #: Рядків у `poll_runs` за вікно — разом із проходами, яких не було.
    total: int
    #: Розподіл по всіх п'яти статусах `PollRunStatus`.
    ok: int
    failed: int
    skipped: int
    locked: int
    busy: int
    #: Скільки з `skipped` — це бекоф після серії невдач, а не зниклий фільтр.
    #:
    #: ⚠️ Підмножина `skipped`, а не шостий статус. `skipped` ширший, ніж
    #: здається: ним позначається і «фільтр вимкнули або видалили між вибіркою
    #: й задачею», і «фільтр пригальмований бекофом», а розрізняє їх колонка
    #: `poll_runs.backoff`. Для дашборда це різниця між «нікому не треба» і
    #: «сервіс сам себе стримує», тож у знімку вони розведені.
    skipped_backoff: int
    #: Частка успішних до **всіх** рядків. `None` — у вікні не було жодного
    #: походу: це діра, а не нульова успішність (означення те саме, що в
    #: `app/services/telemetry.py` і в сторожі — третього тут не заводиться).
    success_rate: float | None
    #: HTTP-запитів до OLX за вікно, разом із повтореними.
    requests: int
    #: Скільки разів OLX відмовив 403-ю. Головне число «наскільки ми надокучили».
    blocked: int
    #: Скільки запитів довелося повторювати після 5xx/429/мережевого збою.
    retries: int
    #: p50/p95 `duration_ms` у **мілісекундах**, як у самій колонці. `None` —
    #: не було жодного походу, тобто нема чого впорядковувати.
    duration_p50_ms: int | None
    duration_p95_ms: int | None


@dataclass(frozen=True, slots=True)
class OlxOverview:
    """Скільки одночасних запитів до OLX дозволено й скільки з них іде зараз.

    Це і є весь «ліміт до OLX», який існує в сервісі, — стеля одночасності, а
    не добова квота (див. докстрінг модуля).
    """

    #: Скільки слотів усього — `settings.olx_max_concurrent_requests`. Читається
    #: з конфіга, а не з Redis: ключ слота існує лише поки слот зайнятий.
    slots_total: int
    #: Скільки зайнято прямо зараз. `None` — Redis не відповів.
    slots_busy: int | None
    #: Скільки лишилося. `None` з тієї ж причини.
    slots_free: int | None
    #: Скільки фільтрів опитується просто зараз — утримуваних `filter_lock`.
    #: Це «активні перевірки» з формулювання власника.
    active_polls: int | None
    #: Скільки фільтрів сервіс пригальмував після серії невдач.
    filters_backed_off: int | None


@dataclass(frozen=True, slots=True)
class QueueOverview:
    """Що чекає на опитування просто зараз.

    🔴 **Числа тут рахуються тими самими умовами, що й вибірка воркера**
    (`select_due_filter_ids`, `select_due_watches`), і повторені вони навмисно:
    ті функції повертають `limit` рядків, а дашбордові потрібна кількість без
    стелі. Розходження умов зробило б екран, що показує чергу, якої немає, —
    тому за збігом стежить окремий тест
    (`tests/test_admin_overview.py::test_due_filters_match_the_worker_selection`).
    """

    #: Фільтрів, яким пора прямо зараз.
    filters_due: int
    #: Активних фільтрів живих користувачів усього — знаменник до `filters_due`.
    filters_active: int
    #: Стежень за окремими оголошеннями, яким пора.
    watches_due: int


@dataclass(frozen=True, slots=True)
class AdminOverview:
    """Повний знімок навантаження — рівно те, що віддає `GET /admin/overview`."""

    #: Межі вікна, за яке пораховано `polling`. Віддаються назовні, щоб UI не
    #: перераховував їх із годин самотужки й не розійшовся з нами на межі доби.
    window_hours: int
    window_start: datetime
    window_end: datetime
    polling: PollingOverview
    #: Вердикт сторожа. `None` — його ще (чи вже) немає: свіжий стенд, де
    #: перевірка не встигла відпрацювати, або недоступний Redis. Це **не**
    #: помилка й не «все погано».
    health: PollHealth | None
    #: Чи вердикт протух — тобто чи сторож іще живий. `None` разом із `health`.
    health_stale: bool | None
    olx: OlxOverview
    queue: QueueOverview


def _percentiles_ms(durations: Sequence[int]) -> tuple[int | None, int | None]:
    """p50 і p95 тривалості походу за тим самим правилом, що й у телеметрії.

    p95, а не p90/p99 з `Percentiles`: дашборд відповідає на питання «чи
    повільно **зараз**», і для нього p95 — усталений компроміс між типовим
    випадком і хвостом. Саме означення перцентиля береться з
    `app/services/telemetry.percentile` (найближчий ранг, завжди справді
    спостережене значення) — другого в проєкті не заводиться.
    """
    if not durations:
        return None, None
    ordered = sorted(durations)
    return int(percentile(ordered, 0.50)), int(percentile(ordered, 0.95))


async def _poll_durations(session: AsyncSession, *, since: datetime) -> list[int]:
    """Тривалості походів за вікно — для перцентилів.

    Беруться **всі** рядки вікна, а не лише успішні: похід, що впав на третій
    сторінці, витратив реальний час і реальні запити, і ховати його з розподілу
    означало б показувати затримку кращою, ніж вона є.

    Тягнемо один стовпчик у Python, як і решта перцентилів проєкту: означення
    рангу лишається одне на весь код і перевіряється на папері, а обсяг
    обмежений вікном (стеля — тиждень) і строком зберігання слідів.
    """
    return list(
        await session.scalars(select(PollRun.duration_ms).where(PollRun.started_at >= since))
    )


def _polling_overview(stats: PollStats, durations: Sequence[int]) -> PollingOverview:
    """Перекласти `poll_stats` у групу `polling`, нічого не перераховуючи заново."""
    p50, p95 = _percentiles_ms(durations)
    return PollingOverview(
        total=stats.total,
        ok=stats.ok,
        failed=stats.failed,
        skipped=stats.skipped,
        locked=stats.locked,
        busy=stats.busy,
        skipped_backoff=stats.backoff,
        success_rate=share(stats.ok, stats.total),
        requests=stats.requests,
        blocked=stats.blocked,
        retries=stats.retries,
        duration_p50_ms=p50,
        duration_p95_ms=p95,
    )


async def _count_held(redis: Redis, keys: Sequence[str]) -> int:
    """Скільки з переданих ключів існує зараз — одним `MGET`.

    Той самий прийом, що у `FilterBackoff.paused()`: перелік ключів відомий
    наперед, тож сканування не потрібне взагалі. `MGET` по порожньому переліку
    в redis-py — помилка, тому нуль відсікається до запиту.
    """
    if not keys:
        return 0
    values = await redis.mget(list(keys))
    return sum(1 for value in values if value is not None)


async def _olx_overview(redis: Redis, *, filter_ids: Sequence[int]) -> OlxOverview:
    """Слоти, активні перевірки й бекоф — усе, чим обмежені наші походи в OLX.

    `filter_ids` — це **активні** фільтри з БД, і саме вони визначають, по яких
    ключах узагалі питати Redis. Наслідок, який варто знати: лок або бекоф
    щойно вимкненого фільтра в ці числа не потрапить. Це правильна поведінка
    для дашборда навантаження — він показує те, що сервіс робитиме далі, — і
    водночас ціна відмови від `SCAN`.

    Три читання йдуть окремо навмисно: недоступний Redis має гасити всі три
    однаково, а от кожне з них по-своєму нічого не варте — тому обгортка `_safe`
    одна на весь виклик у `collect_overview`, а тут припущень про збої немає.
    """
    slots_total = max(int(settings.olx_max_concurrent_requests), 1)
    slots_busy = await _count_held(
        redis, [f"{OLX_SLOT_PREFIX}{index}" for index in range(slots_total)]
    )
    active_polls = await _count_held(
        redis, [f"{FILTER_LOCK_PREFIX}{filter_id}" for filter_id in filter_ids]
    )
    backed_off = await _count_held(
        redis, [f"{FILTER_BACKOFF_PREFIX}{filter_id}" for filter_id in filter_ids]
    )
    return OlxOverview(
        slots_total=slots_total,
        slots_busy=slots_busy,
        slots_free=max(slots_total - slots_busy, 0),
        active_polls=active_polls,
        filters_backed_off=backed_off,
    )


async def _active_filter_ids(session: AsyncSession) -> list[int]:
    """Увімкнені фільтри живих користувачів — знаменник черги й ключі до Redis.

    Умови на користувача ті самі, що у `select_due_filter_ids`, і без «пора вже»:
    це саме той перелік, з якого черга колись набереться. Фільтр видаленого
    акаунта сюди не входить — воркер його не візьме ніколи, тож у знімку
    навантаження він був би мертвою вагою.
    """
    return list(
        await session.scalars(
            select(Filter.id)
            .join(User, User.id == Filter.user_id)
            .where(
                Filter.is_active.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
        )
    )


async def _count_due_filters(session: AsyncSession) -> int:
    """Скільки фільтрів дозріло — умови буквально ті самі, що в `select_due_filter_ids`.

    🔴 Повторення, а не виклик тієї функції: вона віддає рядки з `LIMIT`, тобто
    відповідає на «кого брати в цю пачку», а дашборду треба «скільки їх усього
    чекає» — з обмеженою пачкою це число завжди впиралося б у стелю й брехало
    б рівно тоді, коли черга справді велика. Ціна повтору — ризик мовчазного
    розходження умов, і саме проти нього стоїть тест, що ганяє обидві функції
    на одних даних.
    """
    due_at = Filter.last_checked_at + _ONE_SECOND * Filter.check_interval_seconds
    return int(
        await session.scalar(
            select(func.count())
            .select_from(Filter)
            .join(User, User.id == Filter.user_id)
            .where(
                Filter.is_active.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                or_(Filter.last_checked_at.is_(None), due_at <= func.now()),
            )
        )
        or 0
    )


async def _count_due_watches(session: AsyncSession) -> int:
    """Скільки стежень дозріло.

    ⚠️ Умови тут **свідомо простіші**, ніж у `select_due_watches`: сходинки
    відстрочки для знятих оголошень (`WATCH_GRACE_STEPS`) не відтворюються.
    Причина в тому, що повторення того `CASE` тут коштувало б двадцяти рядків
    SQL, які розійшлися б із оригіналом при першій же зміні графіка, а дає
    воно уточнення лише по `gone`-стеженнях — тих, чиє оголошення вже зняте.
    Тому знімок бере власний період стеження й для них теж, а це означає, що
    число тут — **верхня оцінка**: `gone` у відстрочці може вважатися дозрілим
    трохи раніше, ніж його справді візьме воркер. Для дашборда навантаження
    завищена черга чесніша за занижену, і саме так це підписано в схемі.
    """
    due_at = ListingWatch.last_checked_at + _ONE_SECOND * ListingWatch.check_interval_seconds
    return int(
        await session.scalar(
            select(func.count())
            .select_from(ListingWatch)
            .join(User, User.id == ListingWatch.user_id)
            .where(
                ListingWatch.is_active.is_(True),
                ListingWatch.status != WatchStatus.DELETED,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                or_(
                    ListingWatch.last_checked_at.is_(None),
                    due_at <= func.now(),
                ),
            )
        )
        or 0
    )


async def collect_overview(
    session: AsyncSession,
    redis: Redis,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: datetime | None = None,
) -> AdminOverview:
    """Зібрати весь знімок навантаження: Postgres обов'язково, Redis — як вийде.

    Порядок частин відповідає їхній ціні відмови. Спершу Postgres: без нього
    відповіді немає взагалі, бо саме там уся історія походів і вся черга — і
    якщо база лежить, 500 тут чесний. Далі Redis, і кожне його читання
    загорнуте в `_safe`: воно віддає `None` замість числа й не заважає віддати
    решту. Різниця не косметична — знімок збирають рівно тоді, коли щось уже
    зламалося, і половина картини тоді коштує незрівнянно більше за акуратну
    п'ятисоту.

    `now` — тільки для тестів: вікно має бути відтворюваним, а не залежати від
    того, коли саме прогін дійшов до цього рядка.
    """
    window_hours = max(min(int(window_hours), MAX_WINDOW_HOURS), MIN_WINDOW_HOURS)
    window_end = now or datetime.now(UTC)
    window_start = window_end - timedelta(hours=window_hours)

    stats = await poll_stats(session, since=window_start)
    durations = await _poll_durations(session, since=window_start)
    filter_ids = await _active_filter_ids(session)
    queue = QueueOverview(
        filters_due=await _count_due_filters(session),
        filters_active=len(filter_ids),
        watches_due=await _count_due_watches(session),
    )

    health = await _safe("вердикт сторожа", PollHealthStore(redis).read)
    olx = await _safe("слоти й локи", lambda: _olx_overview(redis, filter_ids=filter_ids))
    if olx is None:
        # Стеля одночасності відома з конфіга й без Redis — її і показуємо, а
        # все, що можна дізнатися лише з ключів, лишається `null`. Підставити
        # сюди нулі означало б сказати «слоти вільні, ніхто нічого не робить»,
        # тобто збрехати рівно в той бік, який заспокоює.
        olx = OlxOverview(
            slots_total=max(int(settings.olx_max_concurrent_requests), 1),
            slots_busy=None,
            slots_free=None,
            active_polls=None,
            filters_backed_off=None,
        )

    return AdminOverview(
        window_hours=window_hours,
        window_start=window_start,
        window_end=window_end,
        polling=_polling_overview(stats, durations),
        health=health,
        health_stale=None if health is None else health.is_stale(window_end),
        olx=olx,
        queue=queue,
    )
