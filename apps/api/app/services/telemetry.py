"""Читання слідів опитування: наскрізна затримка, success-rate, порожні проходи.

Друга половина місії М0 (`docs/roadmap.md`, розділ 3): попередня завела
таблицю `poll_runs`, ця перетворює її на три числа, заради яких усе й
затівалося. Тут — тільки збір даних; друк і аргументи командного рядка живуть
у `scripts/telemetry_report.py`, бо звіт запускає людина, а не воркер.

Четверте, що звідси береться, — не число, а **форма**: `poll_trend` розкладає
ту саму частку успішних по відрізках часу. Одне число за вікно не відрізняє
рівних 90% щодня від шести здорових днів плюс одного мертвого, а лікуються ці
два випадки по-різному. На ту саму частку — вже без людини — дивиться сторож
(`app/services/poll_health.py`), і означення success-rate у нього звідси, а не
своє: два різні числа під однією назвою розійшлися б у перший же тиждень.

**Чому перцентилі рахуються в Python, а не `percentile_cont` у SQL.** Одне
означення перцентиля в одному місці, яке можна перевірити на папері
(`tests/test_telemetry.py`), — дорожче за економію на передачі рядків. Обсяг
обмежений `--days`: сліди й так живуть лише `POLL_RUN_RETENTION_DAYS`, а
доставок за тиждень на порядки менше, ніж проходів.

**Чому «nearest-rank», а не інтерполяція.** Повертається завжди справді
спостережена затримка, а не середнє між двома сусідніми. Для обіцянки
користувачеві («половина сповіщень приходить швидше за X») це чесніше:
інтерпольоване X не траплялося жодного разу.

⚠️ **Лаг індексації OLX тут не вимірюється.** Між публікацією оголошення і
появою його в API OLX минає час, якого ми не бачимо ніяк: наш перший дотик до
оголошення — це вже похід, що його знайшов. Тому в розкладі затримки цей
доданок — **залишок** від виміряних, і підписаний саме так. Сплутати залишок з
виміром тут дорожче, ніж не показати його взагалі: якщо переважає саме він,
жодна обіцянка швидше за нього неможлива фізично, і це зовсім інший висновок,
ніж «завеликий інтервал» чи «повільна доставка».
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Float,
    SQLColumnExpression,
    cast,
    func,
    select,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ChannelType,
    DeliveryStatus,
    Listing,
    Notification,
    NotificationDelivery,
    NotificationType,
    PollRun,
    PollRunStatus,
)

#: Які перцентилі показує звіт. Рівно ті, що просить роадмап (розділ 3.1, п. 1):
#: p50 — типовий випадок, p90 — те, що бачить незадоволена десята частина,
#: p99 — хвіст, на який скаржаться найголосніше.
SHARES: Final = (0.50, 0.90, 0.99)


def percentile(ordered: Sequence[float], share: float) -> float:
    """`share`-й перцентиль відсортованої вибірки за правилом найближчого рангу.

    Ранг — `ceil(share * n)`, нумерація з одиниці: p50 з чотирьох значень — це
    друге за зростанням, p99 з десяти — десяте. Значення завжди зі
    спостережених.

    Викликач гарантує, що `ordered` не порожній і відсортований — сортувати
    всередині означало б робити це втричі на кожну вибірку.
    """
    rank = math.ceil(share * len(ordered))
    return ordered[max(rank, 1) - 1]


@dataclass(frozen=True, slots=True)
class Percentiles:
    """p50/p90/p99 однієї вибірки в секундах — і скільки її було."""

    count: int
    p50: float
    p90: float
    p99: float

    @classmethod
    def of(cls, values: Iterable[float]) -> Percentiles | None:
        """`None` — вибірка порожня. Не нулі: «немає даних» ≠ «нуль секунд»."""
        ordered = sorted(values)
        if not ordered:
            return None
        p50, p90, p99 = (percentile(ordered, share) for share in SHARES)
        return cls(count=len(ordered), p50=p50, p90=p90, p99=p99)

    def as_dict(self) -> dict[str, float | int]:
        return {"count": self.count, "p50": self.p50, "p90": self.p90, "p99": self.p99}


@dataclass(frozen=True, slots=True)
class LatencyRow:
    """Одна доставлена подія, розкладена на доданки. Скрізь — секунди.

    `pass_duration`, `scheduler_lag` і `interval` — `None`, коли похід, який
    знайшов оголошення, не знайшовся в `poll_runs`: телеметрію могло не
    записатися (`app/services/poll_runs.py` свідомо ковтає збої), її могло
    прибрати за строком зберігання, або це найперший похід фільтра у вікні —
    тоді немає з чим порівняти ритм. Такий рядок бере участь у наскрізній
    затримці й не бере — у розкладі.
    """

    channel: ChannelType | None
    #: `published_at → sent_at`: єдине число, яке §13.2 дозволяє продавати.
    end_to_end: float
    #: Подія створена → доставку взяли в роботу (тік `deliver_pending_notifications`).
    delivery_queue: float
    #: Доставку взяли → канал підтвердив відправку.
    channel_send: float
    #: `poll_runs.duration_ms` того походу: OLX, розбір, запис, створення події.
    pass_duration: float | None
    #: Наскільки похід запізнився проти власного періоду фільтра.
    scheduler_lag: float | None
    #: Період фільтра на момент походу — стеля «очікування свого слота».
    interval: float | None

    @property
    def measured(self) -> float | None:
        """Сума доданків, які справді виміряні. `None` — похід не знайшовся."""
        if self.pass_duration is None or self.scheduler_lag is None:
            return None
        return self.pass_duration + self.scheduler_lag + self.delivery_queue + self.channel_send

    @property
    def residual(self) -> float | None:
        """Залишок: лаг індексації OLX **плюс** очікування свого слота.

        Не вимір, а віднімання. Від'ємний залишок (оголошення опублікували вже
        під час нашого походу, годинники розійшлися) обрізається нулем: у звіті
        від'ємна складова затримки — це шум, який читається як помилка.
        """
        measured = self.measured
        if measured is None:
            return None
        return max(self.end_to_end - measured, 0.0)

    @property
    def olx_indexing_floor(self) -> float | None:
        """Нижня межа лага індексації OLX: залишок мінус увесь можливий інтервал.

        Очікування свого слота — це 0…`interval`, точніше ми не знаємо. Тож
        якщо залишок більший за інтервал, різниця не пояснюється нічим, крім
        OLX: ось стільки часу оголошення точно не було видно в їхньому API.
        """
        residual = self.residual
        if residual is None or self.interval is None:
            return None
        return max(residual - self.interval, 0.0)


@dataclass(frozen=True, slots=True)
class PollStats:
    """Підсумок по `poll_runs` за вікно: чим закінчувалися походи і що коштували."""

    #: Рядків усього — разом із проходами, яких не було.
    total: int
    ok: int
    failed: int
    skipped: int
    locked: int
    busy: int
    #: Пропуски через бекоф після серії невдач (`FilterBackoff`). Підмножина `skipped`.
    backoff: int
    #: Тихі перші проходи: збіги записані, сповіщення не створювались.
    seeding: int

    #: HTTP-запитів до OLX, разом із тими, після яких пішов ретрай.
    requests: int
    #: Скільки з них WAF зарізав 403-ю (`OlxBlockedError`).
    blocked: int
    #: Скільки разів запит повторювався після 5xx/429/мережевого збою.
    retries: int
    #: Проходів, у яких трапилася хоч одна 403.
    passes_blocked: int
    #: Проходів, у яких трапився хоч один ретрай.
    passes_retried: int

    #: Знаменник порожніх проходів: успішні, без тихих перших.
    counted: int
    #: З них не принесли жодного невідомого оголошення і жодної зміни.
    without_listings: int
    #: З них не дали жодного нового збігу для свого фільтра.
    without_matches: int
    #: З них не породили жодного сповіщення.
    without_notifications: int


def share(part: int, whole: int) -> float | None:
    """Частка від нуля до одиниці. `None` — знаменник порожній, частки немає."""
    if whole <= 0:
        return None
    return part / whole


def _seconds(expression: SQLColumnExpression[Any]) -> ColumnElement[float]:
    """Різниця двох міток часу в секундах — те, з чого рахуються перцентилі.

    ⚠️ `cast` тут не косметичний. `EXTRACT` у Postgres 14+ повертає `numeric`, а
    SQLAlchemy типізує його як ціле — без явного приведення десяті частки
    секунди залежали б від того, чи вирішить драйвер їх обрізати. Для доданка
    «сам похід і розбір», який часто менший за секунду, це вся точність.
    """
    return cast(func.extract("epoch", expression), Float)


async def latency_rows(
    session: AsyncSession, *, since: datetime, filter_id: int | None = None
) -> list[LatencyRow]:
    """Доставлені події за вікном, кожна — з розкладом затримки на доданки.

    Беруться тільки `new_listing`: у події «ціна впала» відлік від
    `published_at` міряв би вік оголошення, а не нашу швидкість, і зіпсував би
    перцентилі на порядки.

    Похід шукається двома бічними приєднаннями по індексу
    `ix_poll_runs_filter_id_started_at`: останній успішний прохід фільтра, що
    почався не пізніше за подію, і той, що був перед ним. ⚠️ Це збіг за часом,
    а не посилання: якщо телеметрія того походу не записалася, подія
    припишеться попередньому — і розклад для неї буде завеликий. Ціна відомої
    похибки замість колонки `poll_run_id` у `notifications`, яку довелося б
    заповнювати всередині транзакції опитування.
    """
    run = (
        select(
            PollRun.started_at.label("started_at"),
            PollRun.duration_ms.label("duration_ms"),
            PollRun.interval_seconds.label("interval_seconds"),
        )
        .where(
            PollRun.filter_id == Notification.filter_id,
            PollRun.status == PollRunStatus.OK,
            PollRun.started_at <= Notification.created_at,
        )
        .order_by(PollRun.started_at.desc())
        .limit(1)
        .lateral("run")
    )
    previous = (
        select(PollRun.started_at.label("started_at"))
        .where(
            PollRun.filter_id == Notification.filter_id,
            PollRun.status == PollRunStatus.OK,
            PollRun.started_at < run.c.started_at,
        )
        .order_by(PollRun.started_at.desc())
        .limit(1)
        .lateral("previous")
    )

    statement = (
        select(
            NotificationDelivery.channel_type.label("channel"),
            _seconds(NotificationDelivery.sent_at - Listing.published_at).label("end_to_end"),
            _seconds(NotificationDelivery.created_at - Notification.created_at).label(
                "delivery_queue"
            ),
            _seconds(NotificationDelivery.sent_at - NotificationDelivery.created_at).label(
                "channel_send"
            ),
            run.c.duration_ms,
            run.c.interval_seconds,
            _seconds(run.c.started_at - previous.c.started_at).label("pass_gap"),
        )
        .select_from(NotificationDelivery)
        .join(Notification, Notification.id == NotificationDelivery.notification_id)
        .join(Listing, Listing.id == Notification.listing_id)
        .outerjoin(run, true())
        .outerjoin(previous, true())
        .where(
            NotificationDelivery.status == DeliveryStatus.SENT,
            NotificationDelivery.sent_at.is_not(None),
            NotificationDelivery.sent_at >= since,
            Listing.published_at.is_not(None),
            Notification.type == NotificationType.NEW_LISTING,
            Notification.filter_id.is_not(None),
        )
    )
    if filter_id is not None:
        statement = statement.where(Notification.filter_id == filter_id)

    rows: list[LatencyRow] = []
    for row in await session.execute(statement):
        # Нуль тут означає «не знаємо»: у рядків про проходи, яких не було,
        # інтервал так і лишається дефолтним, і ділити на нього ритм не можна.
        interval = float(row.interval_seconds) if row.interval_seconds else None
        gap = float(row.pass_gap) if row.pass_gap is not None else None
        rows.append(
            LatencyRow(
                channel=row.channel,
                end_to_end=float(row.end_to_end),
                delivery_queue=float(row.delivery_queue),
                channel_send=float(row.channel_send),
                pass_duration=None if row.duration_ms is None else row.duration_ms / 1000,
                # Запізнення проти власного ритму: скільки цей похід стояв
                # понад період фільтра. Сюди чесно лягає все, що його
                # затримало, — тік планувальника, розкид старту, повтори через
                # брак слота, бекоф після невдач.
                scheduler_lag=(
                    None if gap is None or interval is None else max(gap - interval, 0.0)
                ),
                interval=interval,
            )
        )
    return rows


async def poll_stats(
    session: AsyncSession, *, since: datetime, filter_id: int | None = None
) -> PollStats:
    """Успішність походів і частка порожніх проходів — одним запитом по `poll_runs`.

    Знаменник частки невдач — **усі** рядки, разом із проходами, яких не було
    (лок, брак слота, бекоф). Рахувати лише ті, що дійшли до OLX, означало б
    міряти успішність там, де її й так видно, і мовчати про фільтр, який
    півдня стояв на бекофі.

    Знаменник порожніх проходів, навпаки, вужчий: успішні, без тихих перших.
    Прохід, якого не було, нічого не міг знайти, а сівба навмисно не створює
    сповіщень — обоє в цій частці означали б економію, якої не існує.
    """
    productive = (PollRun.status == PollRunStatus.OK, PollRun.seeding.is_(False))

    def counted(*conditions: ColumnElement[bool]) -> ColumnElement[int]:
        return func.count().filter(*conditions)

    def total(column: SQLColumnExpression[int]) -> ColumnElement[int]:
        return func.coalesce(func.sum(column), 0)

    statement = select(
        func.count().label("total"),
        counted(PollRun.status == PollRunStatus.OK).label("ok"),
        counted(PollRun.status == PollRunStatus.FAILED).label("failed"),
        counted(PollRun.status == PollRunStatus.SKIPPED).label("skipped"),
        counted(PollRun.status == PollRunStatus.LOCKED).label("locked"),
        counted(PollRun.status == PollRunStatus.BUSY).label("busy"),
        counted(PollRun.backoff.is_(True)).label("backoff"),
        counted(PollRun.seeding.is_(True)).label("seeding"),
        total(PollRun.requests).label("requests"),
        total(PollRun.blocked).label("blocked"),
        total(PollRun.retries).label("retries"),
        counted(PollRun.blocked > 0).label("passes_blocked"),
        counted(PollRun.retries > 0).label("passes_retried"),
        counted(*productive).label("counted"),
        counted(*productive, PollRun.listings_created == 0, PollRun.listings_changed == 0).label(
            "without_listings"
        ),
        counted(*productive, PollRun.matches == 0).label("without_matches"),
        counted(*productive, PollRun.notifications == 0).label("without_notifications"),
    ).where(PollRun.started_at >= since)
    if filter_id is not None:
        statement = statement.where(PollRun.filter_id == filter_id)

    row = (await session.execute(statement)).one()
    return PollStats(
        total=row.total,
        ok=row.ok,
        failed=row.failed,
        skipped=row.skipped,
        locked=row.locked,
        busy=row.busy,
        backoff=row.backoff,
        seeding=row.seeding,
        requests=row.requests,
        blocked=row.blocked,
        retries=row.retries,
        passes_blocked=row.passes_blocked,
        passes_retried=row.passes_retried,
        counted=row.counted,
        without_listings=row.without_listings,
        without_matches=row.without_matches,
        without_notifications=row.without_notifications,
    )


#: Крок графіка частки успішних. Ширшого за добу немає навмисно: сліди живуть
#: `POLL_RUN_RETENTION_DAYS` днів, і тижневий стовпчик дав би з місяця чотири
#: точки — це вже не форма, а те саме одне число збоку.
TrendBucket = Literal["hour", "day"]

#: Скільки часу займає один стовпчик кожного кроку.
_BUCKET_STEP: Final[dict[str, timedelta]] = {
    "hour": timedelta(hours=1),
    "day": timedelta(days=1),
}

#: До цієї ширини вікна графік малюється по годинах. За дві доби денний крок —
#: це дві точки, а падіння видно з форми, а не з двох чисел.
HOURLY_WINDOW_LIMIT: Final = timedelta(days=2)


def pick_bucket(window: timedelta) -> TrendBucket:
    """Крок графіка за шириною вікна: коротке вікно — по годинах, решта — по днях."""
    return "hour" if window <= HOURLY_WINDOW_LIMIT else "day"


@dataclass(frozen=True, slots=True)
class TrendPoint:
    """Один стовпчик графіка: відрізок часу і чим скінчилися походи в ньому."""

    #: Початок відрізка, завжди в UTC і вирівняний по кроку.
    start: datetime
    #: Проходів усього — знаменник той самий, що й у `PollStats`.
    total: int
    ok: int
    failed: int
    #: Проходів, у яких трапилася хоч одна 403. Не частина частки успішних, а
    #: підказка, звідки падіння: WAF чи щось інше.
    passes_blocked: int

    @property
    def success_rate(self) -> float | None:
        """`None` — у відрізку не було жодного походу; це діра, а не нуль."""
        return share(self.ok, self.total)


def _truncate(moment: datetime, bucket: TrendBucket) -> datetime:
    """Початок стовпчика, у який потрапляє мить. Рахуємо в UTC, як і Postgres."""
    aligned = moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return aligned if bucket == "hour" else aligned.replace(hour=0)


async def poll_trend(
    session: AsyncSession,
    *,
    since: datetime,
    bucket: TrendBucket,
    until: datetime | None = None,
    filter_id: int | None = None,
) -> list[TrendPoint]:
    """Частка успішних походів **у розрізі часу** — те, чого не показує одне число.

    Одне число за тиждень мовчить про те, коли саме почалося падіння і чи воно
    ще триває: 90% за тиждень — це і рівні 90% щодня, і шість здорових днів
    плюс один, у якому не вдалося нічого. Лікуються ці два випадки по-різному.

    ⚠️ **Відрізки без жодного походу повертаються порожніми, а не пропускаються.**
    Це найважливіше в усій функції: повна зупинка опитування не лишає в
    `poll_runs` жодного рядка, тобто на графіку «тільки те, що знайшлося»
    виглядала б як відсутність проблеми. Діра в ряді має бути видима дірою.

    Групування робить Postgres (`date_trunc` із явним UTC, щоб крок не залежав
    від часового поясу з'єднання): за 30 днів це десятки тисяч рядків, і
    тягнути їх у Python заради `Counter` немає сенсу.
    """
    until = until or datetime.now(UTC)
    bucket_start = func.date_trunc(
        bucket, PollRun.started_at, "UTC", type_=DateTime(timezone=True)
    ).label("bucket")

    statement = (
        select(
            bucket_start,
            func.count().label("total"),
            func.count().filter(PollRun.status == PollRunStatus.OK).label("ok"),
            func.count().filter(PollRun.status == PollRunStatus.FAILED).label("failed"),
            func.count().filter(PollRun.blocked > 0).label("passes_blocked"),
        )
        .where(PollRun.started_at >= since, PollRun.started_at <= until)
        .group_by(bucket_start)
        .order_by(bucket_start)
    )
    if filter_id is not None:
        statement = statement.where(PollRun.filter_id == filter_id)

    measured = {
        row.bucket.astimezone(UTC): TrendPoint(
            start=row.bucket.astimezone(UTC),
            total=row.total,
            ok=row.ok,
            failed=row.failed,
            passes_blocked=row.passes_blocked,
        )
        for row in await session.execute(statement)
    }

    step = _BUCKET_STEP[bucket]
    points: list[TrendPoint] = []
    start, last = _truncate(since, bucket), _truncate(until, bucket)
    while start <= last:
        points.append(
            measured.get(start)
            or TrendPoint(start=start, total=0, ok=0, failed=0, passes_blocked=0)
        )
        start += step
    return points


def by_channel(rows: Iterable[LatencyRow]) -> dict[ChannelType, Percentiles]:
    """Наскрізна затримка окремо по каналах — так її просить розділ 3.1, п. 1.

    Разом каналів не показуємо навмисно: пошта тримає темп 5 с на адресу, а
    Telegram відповідає одразу, тож спільна медіана описувала б неіснуючий
    середній канал.
    """
    buckets: dict[ChannelType, list[float]] = {}
    for row in rows:
        if row.channel is None:
            # `channel_type IS NULL` — це «надсилати не було куди»; такий рядок
            # не буває `sent`, але звіт не має падати, якщо колись стане.
            continue
        buckets.setdefault(row.channel, []).append(row.end_to_end)
    return {
        channel: percentiles
        for channel, values in sorted(buckets.items())
        if (percentiles := Percentiles.of(values)) is not None
    }


def breakdown(rows: Iterable[LatencyRow]) -> dict[str, Percentiles]:
    """Розклад затримки на доданки: кожен — окремою вибіркою.

    Складати перцентилі не можна (p90 суми ≠ сума p90), тому це не стовпчик,
    що дає в підсумку наскрізну затримку, а п'ять розподілів поруч. Питання, на
    яке відповідає таблиця, — «який доданок великий», а не «скільки разом».

    Ключі — рядки, а не enum: це підписи в звіті й у `--json`, і кожен з них
    точно каже, вимір це чи залишок.
    """
    materialised = list(rows)
    samples: dict[str, list[float]] = {
        "scheduler_lag": [],
        "pass_duration": [],
        "delivery_queue": [],
        "channel_send": [],
        "slot_wait_ceiling": [],
        "residual": [],
        "olx_indexing_floor": [],
    }
    for row in materialised:
        samples["delivery_queue"].append(row.delivery_queue)
        samples["channel_send"].append(row.channel_send)
        if row.scheduler_lag is not None:
            samples["scheduler_lag"].append(row.scheduler_lag)
        if row.pass_duration is not None:
            samples["pass_duration"].append(row.pass_duration)
        if row.interval is not None:
            samples["slot_wait_ceiling"].append(row.interval)
        if (residual := row.residual) is not None:
            samples["residual"].append(residual)
        if (floor := row.olx_indexing_floor) is not None:
            samples["olx_indexing_floor"].append(floor)
    return {
        name: percentiles
        for name, values in samples.items()
        if (percentiles := Percentiles.of(values)) is not None
    }
