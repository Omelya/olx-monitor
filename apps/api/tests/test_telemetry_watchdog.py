"""Тренд частки успішних і сторож, який дивиться на неї замість людини.

Окремий файл від `tests/test_telemetry.py` навмисно: там доводиться арифметика
звіту (перцентилі, залишок, знаменники), тут — поведінка в часі. Спільного між
ними рівно одне означення success-rate, і воно перевіряється в обох.

Що тут доводиться:

- **діра в ряді лишається дірою**: відрізок без жодного походу повертається
  порожнім, а не пропускається. Повна зупинка опитування не лишає в `poll_runs`
  нічого, і на графіку «тільки те, що знайшлося» вона виглядала б як здоров'я;
- **сторож спрацьовує на змодельованому падінні** — і саме тоді, коли падіння
  триває друге вікно поспіль, а не з першого невдалого тіку;
- **сторож мовчить на здоровому потоці й на замалій вибірці**: три проходи, з
  яких один провалився, — це не падіння, це три проходи;
- **сторож не миготить**: частка, що стрибає навколо порога, не перемикає стан
  жодного разу — між порогами лежить мертва зона, яка не доводить нічого;
- **вердикт переживає рестарт воркера**: він лежить у Redis, а не в пам'яті
  прифоркового процесу, і новий екземпляр сторожа читає те саме;
- **падіння в OLX не робить наш API нездоровим**: `GET /health` показує
  вердикт, але код відповіді від нього не залежить — інакше 403 від чужого
  сервісу перезапускала б наш контейнер.

⚠️ Часові мітки скрізь виставлені явно — з тієї ж причини, що й у сусідньому
файлі: тест живе в одній транзакції, і `now()` у Postgres дав би всім рядкам
той самий момент.
"""

from __future__ import annotations

import importlib.util
import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from fakeredis.aioredis import FakeRedis
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import get_redis
from app.main import app
from app.models import PollRun, PollRunStatus
from app.services import poll_health as poll_health_module
from app.services.poll_health import (
    POLL_HEALTH_KEY,
    PollHealth,
    PollHealthState,
    PollHealthStore,
    WindowVerdict,
    classify,
    decide,
    evaluate_poll_health,
)
from app.services.telemetry import PollStats, TrendPoint, pick_bucket, poll_trend
from app.telegram.errors import TelegramNotConfiguredError, TelegramPermanentError
from tests.delivery_helpers import make_filter, make_user
from tests.telegram_fakes import FakeTransport

#: Момент, від якого рахуються всі вікна нижче. Рівна година — щоб межі
#: годинних і денних відрізків збігалися з очікуваннями, виписаними в тестах.
NOW = datetime(2026, 8, 31, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пороги сторожа на час тесту — дрібніші за дефолтні, щоб не сіяти сотні рядків.

    Значення підібрані так, щоб кожна межа перевірялася окремо: 4 проходи
    мінімум, тривога під 80%, одужання від 90%, перемикання після двох вікон.
    """
    monkeypatch.setattr(settings, "poll_health_min_samples", 4)
    monkeypatch.setattr(settings, "poll_health_min_success_rate", 0.80)
    monkeypatch.setattr(settings, "poll_health_recovery_success_rate", 0.90)
    monkeypatch.setattr(settings, "poll_health_consecutive_windows", 2)
    monkeypatch.setattr(settings, "poll_health_window_minutes", 60)
    monkeypatch.setattr(settings, "poll_health_check_interval_seconds", 300)


# ──────────────────────── одне вікно саме по собі ────────────────────────


def test_a_sample_too_small_is_not_a_verdict_at_all() -> None:
    """Три проходи, з яких один провалився, — це 67% і жодного висновку."""
    verdict, rate = classify(ok=2, total=3)

    assert verdict is WindowVerdict.TOO_SMALL
    assert rate == pytest.approx(2 / 3)


def test_an_empty_window_is_too_small_and_has_no_rate() -> None:
    """Жодного сліду — частки немає; це не нульова успішність."""
    assert classify(ok=0, total=0) == (WindowVerdict.TOO_SMALL, None)


def test_the_thresholds_carve_out_three_zones() -> None:
    """Під 0.80 — погано, від 0.90 — добре, між ними — мертва зона."""
    assert classify(ok=7, total=10)[0] is WindowVerdict.BAD  # 70%
    assert classify(ok=8, total=10)[0] is WindowVerdict.NEUTRAL  # рівно поріг — ще не тривога
    assert classify(ok=85, total=100)[0] is WindowVerdict.NEUTRAL
    assert classify(ok=9, total=10)[0] is WindowVerdict.GOOD  # рівно поріг одужання
    assert classify(ok=10, total=10)[0] is WindowVerdict.GOOD


# ─────────────────────────── серії вікон і стан ───────────────────────────


def _decide(previous: PollHealth | None, *, ok: int, total: int, minute: int = 0) -> PollHealth:
    return decide(previous, ok=ok, total=total, now=NOW + timedelta(minutes=minute))


def test_one_bad_window_is_not_enough_to_raise_the_alarm() -> None:
    """Один невдалий тік планувальника — ще не падіння продукту."""
    health = _decide(None, ok=1, total=10)

    assert health.verdict is WindowVerdict.BAD
    assert health.state is PollHealthState.UNKNOWN
    assert health.consecutive_bad == 1


def test_two_bad_windows_in_a_row_do_raise_it() -> None:
    """Друге таке саме вікно — це вже те, що триває."""
    first = _decide(None, ok=1, total=10)
    second = _decide(first, ok=2, total=10, minute=5)

    assert second.state is PollHealthState.DEGRADED
    assert second.consecutive_bad == 2
    assert second.changed_at == NOW + timedelta(minutes=5)


def test_a_healthy_stream_settles_into_ok_and_stays_there() -> None:
    """Два добрих вікна — стан `ok`, і `changed_at` більше не рухається."""
    first = _decide(None, ok=10, total=10)
    second = _decide(first, ok=10, total=10, minute=5)
    third = _decide(second, ok=19, total=20, minute=10)

    assert first.state is PollHealthState.UNKNOWN
    assert second.state is PollHealthState.OK
    assert third.state is PollHealthState.OK
    assert third.changed_at == second.changed_at, "стан не мінявся — мітка не має рухатися"


def test_flapping_around_the_threshold_never_switches_the_state() -> None:
    """Частка, що стрибає через поріг, не вмикає тривогу жодного разу.

    Саме заради цього порогів два: вікно 85% лежить у мертвій зоні, обнуляє
    серію поганих і не додає до серії добрих. Десять стрибків — нуль перемикань.
    """
    health = _decide(None, ok=10, total=10)
    health = _decide(health, ok=10, total=10, minute=5)
    assert health.state is PollHealthState.OK

    for step in range(10):
        health = _decide(health, ok=7, total=10, minute=10 + step * 10)  # 70% — погано
        assert health.state is PollHealthState.OK, "одне погане вікно не перемикає"
        health = _decide(health, ok=85, total=100, minute=15 + step * 10)  # 85% — мертва зона
        assert health.consecutive_bad == 0, "мертва зона обнуляє серію поганих"
        assert health.consecutive_good == 0, "і не зараховується до добрих"

    assert health.state is PollHealthState.OK


def test_a_quiet_window_neither_arms_nor_disarms_the_watchdog() -> None:
    """Замала вибірка не рухає серій: тиша — не доказ і не спростування.

    Інакше нічний простій «вилікував» би падіння, якого ніхто не чинив, а
    вранці тривога почалася б з нуля.
    """
    health = _decide(None, ok=1, total=10)
    assert health.consecutive_bad == 1

    quiet = _decide(health, ok=1, total=2, minute=5)
    assert quiet.verdict is WindowVerdict.TOO_SMALL
    assert quiet.state is PollHealthState.UNKNOWN
    assert quiet.consecutive_bad == 1, "серія збереглася, а не скинулась"

    alarm = _decide(quiet, ok=1, total=10, minute=10)
    assert alarm.state is PollHealthState.DEGRADED


def test_recovery_needs_the_upper_threshold_and_a_streak_of_its_own() -> None:
    """З тривоги не виходять одним вікном на 85%: гістерезис працює в обидва боки."""
    health = _decide(None, ok=1, total=10)
    health = _decide(health, ok=1, total=10, minute=5)
    assert health.state is PollHealthState.DEGRADED
    raised_at = health.changed_at

    health = _decide(health, ok=85, total=100, minute=10)  # мертва зона
    assert health.state is PollHealthState.DEGRADED
    assert health.changed_at == raised_at

    health = _decide(health, ok=10, total=10, minute=15)
    assert health.state is PollHealthState.DEGRADED, "одного доброго вікна замало"

    health = _decide(health, ok=10, total=10, minute=20)
    assert health.state is PollHealthState.OK
    assert health.changed_at == NOW + timedelta(minutes=20)


def test_a_stale_verdict_admits_that_it_is_stale() -> None:
    """Сторож, який давно не оновлював стан, не має вдавати, що знає поточний."""
    health = _decide(None, ok=10, total=10)

    assert not health.is_stale(NOW + timedelta(minutes=10))
    assert health.is_stale(NOW + timedelta(minutes=20))  # 3 × 300 с = 15 хв


# ───────────────────────── стан переживає рестарт ─────────────────────────


async def test_the_verdict_survives_a_worker_restart(redis: FakeRedis) -> None:
    """Новий екземпляр сторожа читає те саме — стан не в пам'яті процесу."""
    health = _decide(_decide(None, ok=1, total=10), ok=1, total=10, minute=5)
    await PollHealthStore(redis).write(health)

    # Той самий Redis, інший об'єкт — рівно те, що станеться після рестарту.
    restored = await PollHealthStore(redis).read()

    assert restored == health
    assert await redis.ttl(POLL_HEALTH_KEY) > 0, "запис має протухати сам, а не жити вічно"


async def test_no_record_yet_reads_as_no_state(redis: FakeRedis) -> None:
    assert await PollHealthStore(redis).read() is None


async def test_a_record_we_cannot_parse_reads_as_no_state(redis: FakeRedis) -> None:
    """Старий чи побитий JSON не має ні валити задачу, ні перетворювати health на 500."""
    await redis.set(POLL_HEALTH_KEY, json.dumps({"state": "молодець"}))

    assert await PollHealthStore(redis).read() is None


# ────────────────────── сторож над справжніми слідами ──────────────────────


async def add_runs(
    session: AsyncSession,
    *,
    at: datetime,
    ok: int = 0,
    failed: int = 0,
    filter_id: int | None = None,
    blocked: int = 0,
) -> None:
    """Насипати слідів проходів в одну мить. Секунди розводяться, щоб не збігтися."""
    statuses = [PollRunStatus.OK] * ok + [PollRunStatus.FAILED] * failed
    for index, status in enumerate(statuses):
        started_at = at + timedelta(seconds=index)
        session.add(
            PollRun(
                filter_id=filter_id,
                status=status,
                started_at=started_at,
                finished_at=started_at + timedelta(milliseconds=500),
                duration_ms=500,
                blocked=blocked if status is PollRunStatus.FAILED else 0,
            )
        )
    await session.commit()


async def test_a_modelled_outage_trips_the_watchdog(
    db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Дві перевірки поспіль на потоці, де OLX не відповідає, — і тривога є."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9, blocked=9)

    first = await evaluate_poll_health(db_session, store, now=NOW)
    assert first.state is PollHealthState.UNKNOWN, "з першого вікна не кричимо"
    assert first.success_rate == pytest.approx(0.1)

    second = await evaluate_poll_health(db_session, store, now=NOW + timedelta(minutes=5))

    assert second.state is PollHealthState.DEGRADED
    assert second.total == 10
    # Головне в цьому тесті: вердикт лежить не в пам'яті задачі, а в Redis, і
    # його бачить будь-хто інший — `GET /health`, звіт, наступний тік сторожа.
    assert await store.read() == second


async def test_a_healthy_stream_keeps_the_watchdog_quiet(
    db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Здоровий потік — жодної тривоги, скільки б разів сторож не подивився."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=19, failed=1)

    health = None
    for step in range(5):
        health = await evaluate_poll_health(
            db_session, store, now=NOW + timedelta(minutes=5 * step)
        )
        assert health.state is not PollHealthState.DEGRADED

    assert health is not None
    assert health.state is PollHealthState.OK


async def test_a_sample_too_small_keeps_the_watchdog_quiet(
    db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Три проходи, і всі провалилися, — сторож мовчить. Це не вибірка."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=10), failed=3)

    for step in range(5):
        health = await evaluate_poll_health(
            db_session, store, now=NOW + timedelta(minutes=5 * step)
        )
        assert health.verdict is WindowVerdict.TOO_SMALL
        assert health.state is PollHealthState.UNKNOWN


async def test_failures_older_than_the_window_do_not_count(
    db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Вчорашня аварія не має тримати тривогу ввімкненою сьогодні."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(days=1), failed=50)
    await add_runs(db_session, at=NOW - timedelta(minutes=10), ok=10)

    health = await evaluate_poll_health(db_session, store, now=NOW)

    assert health.total == 10, "вікно — година, а не доба"
    assert health.success_rate == 1.0


# ──────────────────────────── тренд: форма в часі ────────────────────────────


def test_the_bucket_follows_the_width_of_the_window() -> None:
    """Коротке вікно малюється по годинах: за дві доби денний крок — дві точки."""
    assert pick_bucket(timedelta(days=1)) == "hour"
    assert pick_bucket(timedelta(days=2)) == "hour"
    assert pick_bucket(timedelta(days=7)) == "day"


async def test_the_trend_shows_where_the_drop_started(db_session: AsyncSession) -> None:
    """Одне число за три дні мовчить про те, що впав рівно один із них."""
    for day, (ok, failed) in enumerate([(10, 0), (10, 0), (1, 9)]):
        await add_runs(db_session, at=NOW - timedelta(days=2 - day, hours=2), ok=ok, failed=failed)

    points = await poll_trend(
        db_session, since=NOW - timedelta(days=2, hours=3), until=NOW, bucket="day"
    )

    rates = [point.success_rate for point in points]
    assert rates == [1.0, 1.0, pytest.approx(0.1)]
    assert [point.start.hour for point in points] == [0, 0, 0], "денний крок — з півночі UTC"
    assert points[-1].failed == 9


async def test_a_window_without_any_run_is_a_hole_not_a_zero(
    db_session: AsyncSession,
) -> None:
    """Найважливіше в тренді: повна зупинка опитування має бути видна.

    Слідів вона не лишає взагалі, тож ряд «тільки те, що знайшлося» показав би
    два здорових дні поспіль і жодної проблеми між ними.
    """
    await add_runs(db_session, at=NOW - timedelta(days=2, hours=2), ok=10)
    await add_runs(db_session, at=NOW - timedelta(hours=2), ok=10)

    points = await poll_trend(
        db_session, since=NOW - timedelta(days=2, hours=3), until=NOW, bucket="day"
    )

    assert len(points) == 3
    assert points[1].total == 0
    assert points[1].success_rate is None, "діра — не нульова успішність"


async def test_the_hourly_bucket_splits_one_day_into_hours(db_session: AsyncSession) -> None:
    await add_runs(db_session, at=NOW - timedelta(hours=2, minutes=30), ok=5)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), failed=5)

    points = await poll_trend(db_session, since=NOW - timedelta(hours=3), until=NOW, bucket="hour")

    assert [point.total for point in points] == [5, 0, 5, 0]
    assert [point.success_rate for point in points] == [1.0, None, 0.0, None]
    assert points[0].start == NOW - timedelta(hours=3)


async def test_the_trend_can_be_narrowed_to_a_single_filter(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "trend@example.com")
    mine = await make_filter(db_session, user, name="мій")
    other = await make_filter(db_session, user, name="чужий")
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=5, filter_id=mine.id)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), failed=5, filter_id=other.id)

    points = await poll_trend(
        db_session, since=NOW - timedelta(hours=1), until=NOW, bucket="hour", filter_id=mine.id
    )

    assert sum(point.total for point in points) == 5
    assert points[0].success_rate == 1.0


async def test_passes_with_a_403_are_visible_in_the_trend(db_session: AsyncSession) -> None:
    """Стовпчик має підказувати не лише «впало», а й «схоже, це WAF»."""
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=2, failed=8, blocked=3)

    points = await poll_trend(db_session, since=NOW - timedelta(hours=1), until=NOW, bucket="hour")

    assert points[0].passes_blocked == 8


# ─────────────────────── друк звіту: він теж має жити ───────────────────────
#
# `scripts/telemetry_report.py` досі не імпортував жоден тест (роадмап, розділ
# 7.5, п. 3): покритий був лише сервіс під ним. Скрипт запускають як файл, тому
# й тягнемо його як файл — інакше довелося б робити з `scripts/` пакет.


def _load_report() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "telemetry_report.py"
    spec = importlib.util.spec_from_file_location("telemetry_report", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = _load_report()


def _point(hour: int, *, total: int, ok: int, blocked: int = 0) -> TrendPoint:
    return TrendPoint(
        start=NOW + timedelta(hours=hour),
        total=total,
        ok=ok,
        failed=total - ok,
        passes_blocked=blocked,
    )


def test_the_sparkline_keeps_holes_distinct_from_failure() -> None:
    """«·» і найнижчий рівень — різні знаки, бо це різні речі."""
    line = report.sparkline(
        [_point(0, total=10, ok=10), _point(1, total=0, ok=0), _point(2, total=10, ok=0)]
    )

    assert line == "█·▁"


def test_the_sparkline_is_pinned_to_the_full_scale() -> None:
    """Шкала 0…100%, а не мінімум-максимум вибірки: рівний тиждень має бути рівним."""
    line = report.sparkline([_point(index, total=100, ok=98 + index % 2) for index in range(4)])

    assert set(line) == {"█"}


def test_the_bar_is_full_only_at_a_hundred_percent() -> None:
    """Округлення вниз: 99% не має виглядати як бездоганні 100%."""
    assert report.bar(1.0).count("░") == 0
    assert report.bar(0.99).count("░") == 1
    assert report.bar(0.5) == "█" * 12 + "░" * 12
    assert report.bar(0.0).count("█") == 0


def test_the_printed_trend_marks_what_is_below_the_threshold(
    capsys: pytest.CaptureFixture[str],
) -> None:
    report.print_trend(
        [_point(0, total=10, ok=10), _point(1, total=0, ok=0), _point(2, total=10, ok=5)],
        "hour",
    )

    printed = capsys.readouterr().out
    assert "жодного походу" in printed, "діра має бути підписана словами, а не нулем"
    row = next(line for line in printed.splitlines() if "50.0%" in line)
    assert row.endswith("⚠️"), "позначку треба ставити на самому рядку, а не лише в легенді"
    assert not next(line for line in printed.splitlines() if "100.0%" in line).endswith("⚠️")


def test_the_printed_trend_stays_quiet_on_a_sample_the_watchdog_would_ignore(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Годинний графік не має рябіти позначками там, куди сторож і не гляне.

    Мінімум вибірки в тесті — 4 проходи; відрізок із трьох провалених дає 0%,
    але це три проходи, а не падіння. Дві поверхні одного числа мають
    вирішувати за одним правилом, інакше людина звикне позначку не помічати.
    """
    report.print_trend([_point(0, total=3, ok=0)], "hour")

    row = next(line for line in capsys.readouterr().out.splitlines() if "0.0%" in line)
    assert not row.endswith("⚠️")


def test_the_report_prints_the_watchdog_verdict(capsys: pytest.CaptureFixture[str]) -> None:
    health = _decide(_decide(None, ok=1, total=10), ok=1, total=10, minute=5)

    report.print_watchdog(health, None, now=NOW + timedelta(minutes=5))

    printed = capsys.readouterr().out
    assert "ПАДІННЯ" in printed
    assert "Що робити" in printed


def test_the_report_survives_a_watchdog_it_cannot_reach(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Звіт рахується з БД: недоступний Redis — це рядок, а не падіння скрипта."""
    report.print_watchdog(None, "ConnectionError: redis не відповідає", now=NOW)

    assert "стан недоступний" in capsys.readouterr().out


def test_the_json_report_carries_the_whole_trend() -> None:
    """У `--json` ряд іде цілком: обрізає тільки друк, бо в термінал не влазить."""
    points = [_point(index, total=10, ok=10) for index in range(200)]

    payload = report.as_json(
        days=7,
        since=NOW,
        filter_id=None,
        rows=[],
        stats=PollStats(**{field.name: 0 for field in fields(PollStats)}),
        trend=points,
        bucket="day",
        health=None,
    )

    assert len(payload["trend"]["points"]) == 200
    assert payload["trend"]["bucket"] == "day"
    assert payload["watchdog"]["state"] is None
    assert payload["watchdog"]["thresholds"]["min_success_rate"] == 0.80


# ──────────────── падіння в OLX ≠ нездоровий API (`GET /health`) ────────────────


@pytest.fixture
def reachable_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    """БД і Redis відповідають — щоб у відповіді лишилося саме те, що доводиться.

    Ці два тести — про `polling`: вердикт сторожа має лежати ПОРУЧ із
    `components` і не впливати на код відповіді. Справжня доступність БД і
    Redis до цього твердження не належить: без заглушок обидва пробники
    впали б, `GET /health` віддав би 503 — і тест «полагодили» б умови стенду,
    а не поведінка ендпоінта. У джобі `test-api` Redis і зовсім не піднімають.

    Патчиться простір імен маршруту, а не `app.core.*`: `health.py` тягне
    обидві функції через `from … import`, тож імена там уже прив'язані.
    """

    async def ok(_: object = None) -> None:
        return None

    monkeypatch.setattr("app.api.routes.health.check_database", ok)
    monkeypatch.setattr("app.api.routes.health.check_redis", ok)


async def test_a_degraded_watchdog_never_makes_the_api_unhealthy(
    client: AsyncClient, redis: FakeRedis, reachable_dependencies: None
) -> None:
    """🔴 Головний запобіжник: 403 від чужого сервісу не перезапускає наш контейнер.

    Якби вердикт сторожа потрапив у `components`, `GET /health` віддав би 503,
    docker healthcheck визнав би контейнер мертвим — і з попередження вийшла б
    аварія. Тому поле окреме, і саме це тут і перевіряється.
    """
    # Мітки свідомо древні: `stale` рахується від справжнього годинника, і
    # тест не має залежати від того, о котрій його запустили.
    old = datetime(2020, 1, 1, tzinfo=UTC)
    degraded = decide(
        decide(None, ok=1, total=10, now=old), ok=1, total=10, now=old + timedelta(minutes=5)
    )
    await PollHealthStore(redis).write(degraded)
    app.dependency_overrides[get_redis] = lambda: redis

    response = await client.get("/health")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["polling"]["state"] == "degraded"
    assert body["polling"]["success_rate"] == pytest.approx(0.1)
    assert body["polling"]["stale"] is True  # вердикт зі стенду, а не свіжий


async def test_health_says_nothing_about_polling_until_the_watchdog_runs(
    client: AsyncClient, redis: FakeRedis, reachable_dependencies: None
) -> None:
    """Порожній стан — це `null`, а не вигаданий «ok»."""
    app.dependency_overrides[get_redis] = lambda: redis

    response = await client.get("/health")

    assert response.status_code == 200, response.text
    assert response.json()["polling"] is None


# ────────────── сторож будить адміна в Telegram (розділ 7.18, 5В) ──────────────
#
# До цієї ланки третя умова критерію 3.2 («падіння частки 200-х видно раніше,
# ніж перша скарга») трималася на припущенні, що хтось опитує `GET /health`.
# О третій ночі не опитує ніхто, тому сторож тепер сам пише адміну — і рівно на
# переході, тією самою логікою `became`, що вже вирішує, кричати чи нагадувати.


class _FakeAdminTransport(FakeTransport):
    """`FakeTransport`, який ще й уміє бути асинхронним контекстом.

    `_open_admin_transport()` віддає саме контекст (`async with`), бо в бою це
    `open_transport()` з живою сесією aiogram, яку треба закрити. Тест
    підставляє цей клас і додатково перевіряє, що сесію закрили.
    """

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        super().__init__(*errors, always=always)
        self.closed = False

    async def __aenter__(self) -> _FakeAdminTransport:
        return self

    async def __aexit__(self, *_: object) -> None:
        self.closed = True


@pytest.fixture
def admin_telegram(monkeypatch: pytest.MonkeyPatch) -> _FakeAdminTransport:
    """Адміна налаштовано, транспорт підроблений — надсилання можна порахувати."""
    transport = _FakeAdminTransport(always=None)
    monkeypatch.setattr(settings, "telegram_admin_chat_id", 424242)
    monkeypatch.setattr(poll_health_module, "_open_admin_transport", lambda: transport)
    return transport


async def _drive_to_degraded(
    session: AsyncSession, store: PollHealthStore, *, windows: int = 2
) -> PollHealth:
    """Прогнати сторож по потоку, де OLX не відповідає, `windows` вікон поспіль."""
    health = None
    for step in range(windows):
        health = await evaluate_poll_health(session, store, now=NOW + timedelta(minutes=5 * step))
    assert health is not None
    return health


async def test_without_an_admin_chat_id_the_watchdog_stays_exactly_as_it_was(
    db_session: AsyncSession, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Порожня змінна — штатний стан: вердикт є, у Telegram не пішло нічого.

    Це головна гарантія сумісності: секрет у репозиторій не потрапляє, і стенд
    без `TELEGRAM_ADMIN_CHAT_ID` поводиться рівно так, як до цієї ланки. Якби
    транспорт усе-таки відкрили, `_boom` завалила б перевірку.
    """

    def _boom() -> None:
        raise AssertionError("без chat_id адміна транспорт не має навіть відкриватися")

    monkeypatch.setattr(settings, "telegram_admin_chat_id", None)
    monkeypatch.setattr(poll_health_module, "_open_admin_transport", _boom)
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)

    health = await _drive_to_degraded(db_session, store)

    assert health.state is PollHealthState.DEGRADED
    assert await store.read() == health


async def test_the_switch_into_degraded_sends_the_admin_exactly_one_message(
    db_session: AsyncSession, redis: FakeRedis, admin_telegram: _FakeAdminTransport
) -> None:
    """Перехід `ok → degraded` — одне повідомлення, і в ньому є з чого почати."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)

    health = await _drive_to_degraded(db_session, store)

    assert health.state is PollHealthState.DEGRADED
    assert len(admin_telegram.sent) == 1, "перше вікно ще не вердикт — шле лише перехід"
    message = admin_telegram.sent[0]
    assert message.chat_id == 424242
    assert message.photo is None, "службова довідка — це текст, а не оголошення"
    # Довідка мусить відповідати на «наскільки погано» і «що робити далі», щоб
    # адмін не мусив спершу йти в логи по ті самі числа.
    assert "10.0%" in message.text
    assert "1 з 10" in message.text
    assert "60 хв" in message.text
    assert "80%" in message.text
    assert "telemetry_report.py --days 1" in message.text
    assert admin_telegram.closed, "сесію транспорту треба закрити навіть на успіху"


async def test_a_second_degraded_window_in_a_row_sends_nothing(
    db_session: AsyncSession, redis: FakeRedis, admin_telegram: _FakeAdminTransport
) -> None:
    """Причина та сама, через яку в лозі один ERROR, а далі WARNING.

    За добу простою тіків сторожа — 288. Стільки ж повідомлень у чаті означало
    б, що адмін вимкне сповіщення від бота раніше, ніж полагодить причину.
    """
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)

    await _drive_to_degraded(db_session, store, windows=5)

    assert len(admin_telegram.sent) == 1


async def test_coming_back_to_ok_is_worth_a_message_too(
    db_session: AsyncSession, redis: FakeRedis, admin_telegram: _FakeAdminTransport
) -> None:
    """Якщо шлемо про поломку — мусимо слати й про одужання.

    Без цього рядка після тривоги не дізнатися, чи ще горить, інакше як пішовши
    дивитися самому — тобто рівно та проблема, яку ця ланка й знімає.
    """
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)
    await _drive_to_degraded(db_session, store)
    assert len(admin_telegram.sent) == 1

    # Аварія закінчилася: свіже вікно повне успішних походів. Гістерезис вимагає
    # двох добрих вікон поспіль, тому перевірок теж дві.
    await add_runs(db_session, at=NOW + timedelta(minutes=61), ok=20)
    recovered = None
    for step in range(2):
        recovered = await evaluate_poll_health(
            db_session, store, now=NOW + timedelta(minutes=70 + 5 * step)
        )

    assert recovered is not None
    assert recovered.state is PollHealthState.OK
    assert len(admin_telegram.sent) == 2, "перехід назад — теж рівно одне повідомлення"
    assert "відновилися" in admin_telegram.sent[1].text


async def test_a_first_ever_ok_verdict_does_not_bother_the_admin(
    db_session: AsyncSession, redis: FakeRedis, admin_telegram: _FakeAdminTransport
) -> None:
    """Свіжий стенд, який одразу здоровий, — не новина: нікому ще не боліло."""
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=20)

    for step in range(4):
        health = await evaluate_poll_health(
            db_session, store, now=NOW + timedelta(minutes=5 * step)
        )
        assert health.state is not PollHealthState.DEGRADED

    assert admin_telegram.sent == []


async def test_a_broken_telegram_does_not_break_the_watchdog(
    db_session: AsyncSession,
    redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """🔴 Недоступний Telegram не має права загубити вердикт.

    Той самий запобіжник, що й у тесті про `GET /health`: сторож, який падає
    через канал сповіщення, гірший за сторожа без каналу — бо забирає з собою
    ще й запис у Redis, на який дивляться `/health` і звіт.
    """
    transport = _FakeAdminTransport(always=TelegramPermanentError("chat not found"))
    monkeypatch.setattr(settings, "telegram_admin_chat_id", 424242)
    monkeypatch.setattr(poll_health_module, "_open_admin_transport", lambda: transport)
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)

    with caplog.at_level("ERROR"):
        health = await _drive_to_degraded(db_session, store)

    assert health.state is PollHealthState.DEGRADED
    assert await store.read() == health, "вердикт записаний, хоч сповіщення й не дійшло"
    assert transport.closed, "сесію треба закрити й після помилки"
    assert any("сповістити адміна" in record.message for record in caplog.records)


async def test_the_admin_is_told_when_the_notification_itself_is_the_news(
    db_session: AsyncSession, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Навіть якщо сам `open_transport` кинув (немає токена) — сторож живий.

    Реальний випадок: `TELEGRAM_ADMIN_CHAT_ID` задали, а `TELEGRAM_BOT_TOKEN` —
    ні. `open_transport()` кидає ще до першої відправки, і ловити це треба там
    само, де й помилку самої відправки.
    """

    def _no_token() -> None:
        raise TelegramNotConfiguredError

    monkeypatch.setattr(settings, "telegram_admin_chat_id", 424242)
    monkeypatch.setattr(poll_health_module, "_open_admin_transport", _no_token)
    store = PollHealthStore(redis)
    await add_runs(db_session, at=NOW - timedelta(minutes=30), ok=1, failed=9)

    health = await _drive_to_degraded(db_session, store)

    assert health.state is PollHealthState.DEGRADED
    assert await store.read() == health
