#!/usr/bin/env python
"""Показати, що насправді коштує наше опитування: затримка, успішність, порожні проходи.

```bash
docker compose exec api python scripts/telemetry_report.py                # 7 днів
docker compose exec api python scripts/telemetry_report.py --days 30
docker compose exec api python scripts/telemetry_report.py --days 1       # графік по годинах
docker compose exec api python scripts/telemetry_report.py --bucket day   # крок примусово
docker compose exec api python scripts/telemetry_report.py --filter-id 42
docker compose exec api python scripts/telemetry_report.py --json | jq .
```

Запускається **людиною** — це друга половина місії М0 (`docs/roadmap.md`,
розділ 3). Ендпоінта тут немає навмисно: адмінської ролі в `users` не існує, і
заводити її заради звіту — рішення, яке не варто ухвалювати мимохідь. `/metrics`,
Prometheus і Grafana в цій місії теж свідомо не робимо.

Чотири частини:

1. **Наскрізна затримка** `published_at → доставлено`, p50/p90/p99, окремо по
   каналах. Це те єдине число, яке §13.2 дозволяє продавати.
2. **Розклад цієї затримки на доданки** — без нього медіана нічого не пояснює:
   завеликий інтервал, повільна доставка й лаг самого OLX лікуються трьома
   різними способами, а в одній медіані невідрізненні.
3. **Success-rate походів в OLX** — 403, ретраї, бекоф, брак слота. Падіння
   частки успішних має бути видно раніше за першу скаргу.
4. **Частка порожніх проходів** — верхня межа економії від Chrome-розширення
   (роадмап, розділ 5); без неї М11 неможливо оцінити на окупність.

І дві частини, які відповідають на «коли саме почалося» замість «скільки
загалом»:

5. **Тренд частки успішних** — та сама частка по днях (а за коротким вікном по
   годинах) стовпчиками. Одне число за тиждень не відрізняє «рівно 90% щодня»
   від «шість здорових днів і один мертвий», а лікуються вони по-різному.
   Це і є «графік частки 200-х» з роадмапу 3.2 — без Prometheus і Grafana,
   причини — роадмап 7.4.
6. **Вердикт сторожа** — те саме, що бачить `GET /health` і що сторож поклав у
   Redis сам, без людини (`app/services/poll_health.py`). Звіт його показує,
   але не залежить від нього.

Порожня база — не помилка: звіт друкує «немає даних» і виходить із нулем.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Скрипт запускають як файл (`python scripts/...`), а не як модуль пакета,
# тому корінь застосунку треба додати в шлях самому.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.db import session_factory
from app.core.redis import close_redis, redis_client
from app.services.poll_health import PollHealth, PollHealthState, PollHealthStore
from app.services.telemetry import (
    LatencyRow,
    Percentiles,
    PollStats,
    TrendBucket,
    TrendPoint,
    breakdown,
    by_channel,
    latency_rows,
    pick_bucket,
    poll_stats,
    poll_trend,
    share,
)

#: За скільки днів звітувати, якщо не сказано інакше.
DEFAULT_DAYS = 7

#: Підписи доданків затримки. Порядок — хронологічний: від публікації до
#: доставки. Друге значення каже головне — вимір це чи ні.
BREAKDOWN_LABELS: dict[str, tuple[str, str]] = {
    "olx_indexing_floor": ("лаг індексації OLX (нижня межа)", "залишок"),
    "residual": ("залишок: індексація OLX + очікування слота", "залишок"),
    "slot_wait_ceiling": ("очікування свого слота (0…період)", "стеля"),
    "scheduler_lag": ("черга планувальника (запізнення проти періоду)", "вимір"),
    "pass_duration": ("сам похід і розбір", "вимір"),
    "delivery_queue": ("черга доставки", "вимір"),
    "channel_send": ("відправка в канал", "вимір"),
}

#: Ширина колонки підписів. Найдовший — «черга планувальника (запізнення проти
#: періоду)  [вимір]»; від нього і рахується, щоб обидві таблиці звіту стояли
#: в одну сітку.
_LABEL_WIDTH = 56

#: Довжина стовпчика в таблиці тренду. 24 клітинки — це ~4% на клітинку:
#: дрібніше нічого не додає, ширше не влазить у 100 колонок разом із підписом.
_BAR_WIDTH = 24

#: Рівні спарклайна від найнижчого до повного. Порожній відрізок не малюється
#: жодним із них — для нього є `_SPARK_GAP`.
_SPARKS = "▁▂▃▄▅▆▇█"

#: Відрізок, у якому не було жодного походу. ⚠️ Це не нуль і не «майже нуль»:
#: дірка означає, що опитування не працювало взагалі, і сплутати її з низькою
#: часткою не можна — причини різні.
_SPARK_GAP = "·"

#: Скільки стовпчиків звіт друкує таблицею. Довший ряд лишається в спарклайні
#: й у `--json` цілком, а скільки рядків не показано — звіт каже вголос.
_MAX_TREND_ROWS = 72


def _duration(seconds: float) -> str:
    """Секунди в те, що читається очима: до хвилини — з десятими."""
    if seconds < 60:
        return f"{seconds:.1f} с"
    minutes, rest = divmod(round(seconds), 60)
    if minutes < 60:
        return f"{minutes} хв {rest:02d} с"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} год {minutes:02d} хв"


def _percent(part: int, whole: int) -> str:
    value = share(part, whole)
    return "    —" if value is None else f"{value * 100:5.1f}%"


def _print_percentiles(label: str, percentiles: Percentiles | None) -> None:
    if percentiles is None:
        print(f"  {label:<{_LABEL_WIDTH}} немає даних")
        return
    print(
        f"  {label:<{_LABEL_WIDTH}}"
        f" p50 {_duration(percentiles.p50):>11}"
        f" p90 {_duration(percentiles.p90):>11}"
        f" p99 {_duration(percentiles.p99):>11}"
        f"  n={percentiles.count}"
    )


def _print_counter(label: str, part: int, whole: int) -> None:
    print(f"  {label:<{_LABEL_WIDTH}} {_percent(part, whole)}  ({part} з {whole})")


def print_latency(rows: list[LatencyRow]) -> None:
    print("\n── Наскрізна затримка `published_at → доставлено` ──────────")
    print("   (від публікації продавцем, а не від нашого запиту — роадмап 3.2)")
    channels = by_channel(rows)
    if not channels:
        print("  немає жодної доставленої події з відомим часом публікації")
        return
    for channel, percentiles in channels.items():
        _print_percentiles(str(channel.value), percentiles)


def print_breakdown(rows: list[LatencyRow]) -> None:
    print("\n── Розклад затримки на складові ────────────────────────────")
    print("   (перцентилі не складаються: це п'ять розподілів поруч, а не стовпчик)")
    matched = sum(1 for row in rows if row.measured is not None)
    parts = breakdown(rows)
    if not parts:
        print("  немає даних")
        return
    for name, (label, kind) in BREAKDOWN_LABELS.items():
        _print_percentiles(f"{label}  [{kind}]", parts.get(name))
    print(f"\n  подій із знайденим походом: {matched} з {len(rows)}")
    print("  ⚠️ лаг індексації OLX **не вимірюється**: між публікацією і появою")
    print("     оголошення в API OLX ми не бачимо нічого. Те, що показано, — це")
    print("     різниця між наскрізною затримкою і сумою виміряних доданків.")


def print_success_rate(stats: PollStats) -> None:
    print("\n── Success-rate походів в OLX ──────────────────────────────")
    if not stats.total:
        print("  немає жодного сліду проходу за це вікно")
        return
    print(f"  проходів усього (разом із тими, яких не було):  {stats.total}")
    _print_counter("успішних", stats.ok, stats.total)
    _print_counter("провалених (OLX не відповів як треба)", stats.failed, stats.total)
    _print_counter("пропущених (фільтр зник/вимкнений/бекоф)", stats.skipped, stats.total)
    _print_counter("не почалися: попередній ще тривав", stats.locked, stats.total)
    _print_counter("не почалися: немає вільного слота", stats.busy, stats.total)
    _print_counter("не почалися: бекоф після невдач", stats.backoff, stats.total)
    _print_counter("тихих перших проходів (сівба)", stats.seeding, stats.total)

    print(f"\n  HTTP-запитів до OLX:                            {stats.requests}")
    _print_counter("з них зарізано 403-ю (WAF)", stats.blocked, stats.requests)
    _print_counter("з них — повтори після 5xx/429/мережі", stats.retries, stats.requests)
    _print_counter("проходів, де траплялася 403", stats.passes_blocked, stats.ok + stats.failed)
    _print_counter("проходів, де траплявся ретрай", stats.passes_retried, stats.ok + stats.failed)


def sparkline(points: list[TrendPoint]) -> str:
    """Форма ряду одним рядком: вісім рівнів заповнення плюс «·» для дірок.

    Шкала прибита до 0…100%, а не розтягнута по мінімуму й максимуму вибірки:
    інакше рівний здоровий тиждень із розкидом 98…99% малювався б драматичною
    пилкою від найнижчого рівня до найвищого.
    """
    marks = []
    for point in points:
        rate = point.success_rate
        if rate is None:
            marks.append(_SPARK_GAP)
            continue
        marks.append(_SPARKS[min(int(rate * len(_SPARKS)), len(_SPARKS) - 1)])
    return "".join(marks)


def bar(rate: float) -> str:
    """Стовпчик частки. Округлення вниз: повний — тільки рівно 100%."""
    filled = min(int(rate * _BAR_WIDTH), _BAR_WIDTH)
    return "█" * filled + "░" * (_BAR_WIDTH - filled)


def print_trend(points: list[TrendPoint], bucket: TrendBucket) -> None:
    """Той самий success-rate у розрізі часу — «графік» з роадмапу 3.2.

    Стовпчиками, а не однією цифрою, бо падіння — це форма: одне число за
    тиждень однакове і в рівних 90% щодня, і в шести здорових днях плюс одному
    мертвому. Перше лікується стелею паралельності, друге — розбором того, що
    сталося в той день.
    """
    step = "годинах" if bucket == "hour" else "днях"
    print(f"\n── Частка успішних походів по {step} ────────────────────────")
    if not points:
        print("  немає жодного відрізка у вікні")
        return

    print(f"  форма: {sparkline(points)}")
    print(
        f"         (кожен знак — {'година' if bucket == 'hour' else 'доба'}; "
        f"«{_SPARK_GAP}» — жодного походу)"
    )

    hidden = max(len(points) - _MAX_TREND_ROWS, 0)
    if hidden:
        print(
            f"  ⚠️ таблицею показано останні {_MAX_TREND_ROWS} з {len(points)} відрізків "
            f"(решта {hidden} — у спарклайні вище і в `--json`)"
        )

    threshold = settings.poll_health_min_success_rate
    enough = settings.poll_health_min_samples
    stamp = "%m-%d %H:00" if bucket == "hour" else "%Y-%m-%d"
    for point in points[-_MAX_TREND_ROWS:]:
        label = f"{point.start:{stamp}}"
        rate = point.success_rate
        if rate is None:
            print(f"  {label:<14} {'─' * _BAR_WIDTH}  жодного походу")
            continue
        blocked = f"  403 у {point.passes_blocked}" if point.passes_blocked else ""
        # ⚠️ ставиться за тим самим правилом, за яким сторож вирішує кричати —
        # включно з вимогою до вибірки. Інакше годинний графік рябів би
        # позначками на відрізках із трьох проходів, на які сторож і не гляне,
        # і людина звикла б їх не помічати саме там, де вони щось означають.
        alarm = "  ⚠️" if rate < threshold and point.total >= enough else ""
        print(f"  {label:<14} {bar(rate)} {rate * 100:5.1f}%  n={point.total}{blocked}{alarm}")
    print(f"\n  ⚠️ — нижче за поріг сторожа ({threshold * 100:.0f}%) на вибірці від {enough}")


def print_watchdog(health: PollHealth | None, error: str | None, *, now: datetime) -> None:
    """Що про це саме число думає сторож — той, хто дивиться, коли ніхто не дивиться."""
    print("\n── Сторож частки успішних ──────────────────────────────────")
    print(
        f"   (поріг {settings.poll_health_min_success_rate * 100:.0f}%, одужання від "
        f"{settings.poll_health_recovery_success_rate * 100:.0f}%, вікно "
        f"{settings.poll_health_window_minutes} хв, мінімум "
        f"{settings.poll_health_min_samples} проходів,\n"
        f"    перемикання після {settings.poll_health_consecutive_windows} однакових вікон)"
    )
    if error is not None:
        print(f"  стан недоступний: {error}")
        print("  (сам звіт від цього не залежить — усі числа вище рахуються з БД)")
        return
    if health is None:
        print("  стану ще немає: сторож жодного разу не відпрацював.")
        print("  Перевір, що beat живий: docker compose logs beat | grep check-poll-success-rate")
        return

    verdicts = {
        PollHealthState.OK: "✅ здоровий",
        PollHealthState.DEGRADED: "🔴 ПАДІННЯ",
        PollHealthState.UNKNOWN: "⚪ ще не визначився",
    }
    rate = "—" if health.success_rate is None else f"{health.success_rate * 100:.1f}%"
    print(
        f"  стан:            {verdicts[health.state]}  (з {health.changed_at:%Y-%m-%d %H:%M} UTC)"
    )
    print(f"  останнє вікно:   {rate}  ({health.ok} з {health.total}), вердикт «{health.verdict}»")
    print(f"  перевірено:      {health.checked_at:%Y-%m-%d %H:%M} UTC")
    if health.is_stale(now):
        print("  ⚠️ вердикт протух: сторож давно не оновлював стан. Живий beat?")
    if health.state is PollHealthState.DEGRADED:
        print("\n  Що робити: подивитися на 403 у таблиці вище й у блоці success-rate.")
        print("  Якщо їх багато — це WAF, і лікується не тут (роадмап, розділ 0, факт 4);")
        print("  якщо мало — дивитись на `failed` і текст помилки в `poll_runs`.")


def print_empty_passes(stats: PollStats) -> None:
    print("\n── Проходи, які не дали нічого ─────────────────────────────")
    print("   (верхня межа економії від Chrome-розширення — роадмап, розділ 5)")
    if not stats.counted:
        print("  немає жодного успішного проходу за це вікно")
        return
    print(f"  успішних проходів без сівби:                    {stats.counted}")
    _print_counter(
        "без жодного нового чи зміненого оголошення", stats.without_listings, stats.counted
    )
    _print_counter("без жодного нового збігу для фільтра", stats.without_matches, stats.counted)
    _print_counter("без жодного сповіщення", stats.without_notifications, stats.counted)


def print_limits() -> None:
    print("\n── Дві межі, які ця місія закріплює (роадмап 3.2) ──────────")
    print(
        "  1. Не обіцяємо секунди. WAF робить таку обіцянку нечесною; найшвидша\n"
        f"     дозволена в нас періодичність — {settings.min_check_interval_seconds} с,\n"
        "     і за мірками ринку (Distill, Visualping, Wachete — 5 хв за $35–50)\n"
        "     це вже дуже добре."
    )
    print(
        "  2. Міряємо від публікації, а не від свого запиту. Користувача цікавить,\n"
        "     наскільки він пізніше за продавця, а не наскільки ми швидкі всередині."
    )


def as_json(
    *,
    days: int,
    since: datetime,
    filter_id: int | None,
    rows: list[LatencyRow],
    stats: PollStats,
    trend: list[TrendPoint],
    bucket: TrendBucket,
    health: PollHealth | None,
) -> dict[str, Any]:
    """Той самий звіт машинам. Секунди — числами, частки — від нуля до одиниці."""

    def percentiles(value: Percentiles | None) -> dict[str, float | int] | None:
        return None if value is None else value.as_dict()

    parts = breakdown(rows)
    return {
        "window": {
            "days": days,
            "since": since.isoformat(),
            "filter_id": filter_id,
            "poll_run_retention_days": settings.poll_run_retention_days,
        },
        "end_to_end_seconds": {
            channel.value: percentiles(value) for channel, value in by_channel(rows).items()
        },
        "breakdown_seconds": {name: percentiles(parts.get(name)) for name in BREAKDOWN_LABELS},
        "deliveries": {
            "total": len(rows),
            "with_matched_poll_run": sum(1 for row in rows if row.measured is not None),
        },
        "polls": {
            "total": stats.total,
            "ok": stats.ok,
            "failed": stats.failed,
            "skipped": stats.skipped,
            "locked": stats.locked,
            "busy": stats.busy,
            "backoff": stats.backoff,
            "seeding": stats.seeding,
            "success_rate": share(stats.ok, stats.total),
            "requests": stats.requests,
            "blocked": stats.blocked,
            "retries": stats.retries,
            "blocked_rate": share(stats.blocked, stats.requests),
            "retry_rate": share(stats.retries, stats.requests),
        },
        "empty_passes": {
            "counted": stats.counted,
            "without_listings": stats.without_listings,
            "without_matches": stats.without_matches,
            "without_notifications": stats.without_notifications,
            "without_listings_rate": share(stats.without_listings, stats.counted),
            "without_notifications_rate": share(stats.without_notifications, stats.counted),
        },
        # Ряд віддається цілком, без обрізання до `_MAX_TREND_ROWS`: обрізає
        # тільки друк, бо в термінал не влазить, а в jq влазить усе.
        "trend": {
            "bucket": bucket,
            "points": [
                {
                    "start": point.start.isoformat(),
                    "total": point.total,
                    "ok": point.ok,
                    "failed": point.failed,
                    "passes_blocked": point.passes_blocked,
                    "success_rate": point.success_rate,
                }
                for point in trend
            ],
        },
        "watchdog": {
            "thresholds": {
                "min_success_rate": settings.poll_health_min_success_rate,
                "recovery_success_rate": settings.poll_health_recovery_success_rate,
                "min_samples": settings.poll_health_min_samples,
                "window_minutes": settings.poll_health_window_minutes,
                "consecutive_windows": settings.poll_health_consecutive_windows,
            },
            "state": None if health is None else health.as_dict(),
        },
    }


async def read_watchdog() -> tuple[PollHealth | None, str | None]:
    """Вердикт сторожа з Redis — і причина, якщо прочитати не вийшло.

    Звіт рахується з БД і без Redis повний: недоступний сторож — це рядок
    «стан недоступний», а не падіння скрипта.
    """
    try:
        return await PollHealthStore(redis_client).read(), None
    except Exception as error:  # звіт не має падати через довідкове поле
        return None, f"{type(error).__name__}: {error}"
    finally:
        await close_redis()


async def main(arguments: argparse.Namespace) -> int:
    days: int = arguments.days
    filter_id: int | None = arguments.filter_id
    now = datetime.now(UTC)
    window = timedelta(days=days)
    since = now - window
    bucket: TrendBucket = (
        pick_bucket(window) if arguments.bucket == "auto" else arguments.bucket  # type: ignore[assignment]
    )

    async with session_factory() as session:
        rows = await latency_rows(session, since=since, filter_id=filter_id)
        stats = await poll_stats(session, since=since, filter_id=filter_id)
        trend = await poll_trend(
            session, since=since, until=now, bucket=bucket, filter_id=filter_id
        )
    health, watchdog_error = await read_watchdog()

    if arguments.json:
        print(
            json.dumps(
                as_json(
                    days=days,
                    since=since,
                    filter_id=filter_id,
                    rows=rows,
                    stats=stats,
                    trend=trend,
                    bucket=bucket,
                    health=health,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print("\n── Вікно ───────────────────────────────────────────────────")
    print(f"  за {days} дн., від {since:%Y-%m-%d %H:%M} UTC")
    print(f"  фільтр: {filter_id if filter_id is not None else 'усі'}")
    if days > settings.poll_run_retention_days:
        # Інакше вікно виглядало б ширшим, ніж дані в ньому: старі сліди
        # прибирає щоденна задача, і частка невдач за них уже не рахується.
        print(
            f"  ⚠️ сліди проходів живуть {settings.poll_run_retention_days} дн. "
            "— все, що старше, вже прибрано"
        )

    print_latency(rows)
    print_breakdown(rows)
    print_success_rate(stats)
    print_trend(trend, bucket)
    print_watchdog(health, watchdog_error, now=now)
    print_empty_passes(stats)
    print_limits()
    print()
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS, help=f"за скільки днів (дефолт {DEFAULT_DAYS})"
    )
    parser.add_argument("--filter-id", type=int, default=None, help="тільки цей фільтр")
    parser.add_argument(
        "--bucket",
        choices=("auto", "hour", "day"),
        default="auto",
        help="крок графіка частки успішних (auto: до 2 днів — по годинах, далі по днях)",
    )
    parser.add_argument("--json", action="store_true", help="той самий звіт машинам")
    arguments = parser.parse_args()
    if arguments.days <= 0:
        parser.error("--days має бути додатним: вікно завширшки нуль днів нічого не показує")
    return arguments


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
