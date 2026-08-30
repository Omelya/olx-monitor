#!/usr/bin/env python
"""Показати, що насправді коштує наше опитування: затримка, успішність, порожні проходи.

```bash
docker compose exec api python scripts/telemetry_report.py                # 7 днів
docker compose exec api python scripts/telemetry_report.py --days 30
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
from app.services.telemetry import (
    LatencyRow,
    Percentiles,
    PollStats,
    breakdown,
    by_channel,
    latency_rows,
    poll_stats,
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
    *, days: int, since: datetime, filter_id: int | None, rows: list[LatencyRow], stats: PollStats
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
    }


async def main(arguments: argparse.Namespace) -> int:
    days: int = arguments.days
    filter_id: int | None = arguments.filter_id
    since = datetime.now(UTC) - timedelta(days=days)

    async with session_factory() as session:
        rows = await latency_rows(session, since=since, filter_id=filter_id)
        stats = await poll_stats(session, since=since, filter_id=filter_id)

    if arguments.json:
        print(
            json.dumps(
                as_json(days=days, since=since, filter_id=filter_id, rows=rows, stats=stats),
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
    parser.add_argument("--json", action="store_true", help="той самий звіт машинам")
    arguments = parser.parse_args()
    if arguments.days <= 0:
        parser.error("--days має бути додатним: вікно завширшки нуль днів нічого не показує")
    return arguments


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
