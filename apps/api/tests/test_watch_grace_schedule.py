"""Графік перевірок у двотижневій відстрочці — на папері, без бази й без OLX.

Тут перевіряється рівно одне твердження, заради якого відстрочку взагалі можна
було подовжити з доби до двох тижнів: **крок росте, тому ціна в запитах не
росте разом із тривалістю**. Наївне подовження зі старим погодинним кроком дало
б 335 запитів на одне зняте оголошення замість 23 — а частка успішних походів в
OLX і є та метрика, заради якої існував увесь М0 (`docs/roadmap.md`, розділ 0,
факт 4: WAF — «наш рів і наша ж міна»).

Файл окремий від `test_watch_checks.py` навмисно: усе тутешнє — чисті функції
від двох `timedelta`, тестові бази й фейкового OLX їм не треба. Прохід, який
цими числами користується, лишається там.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import REMOVED_GRACE_PERIOD, WatchStatus
from app.services.watches import (
    WATCH_GRACE_CHECK_INTERVAL,
    WATCH_GRACE_STEPS,
    WatchTarget,
    grace_check_interval,
    grace_request_count,
    grace_step,
)

#: Скільки коштувала б двотижнева відстрочка, якби крок лишили погодинним.
#: Перевірка на самій межі відстрочки вже не відбувається — на ній стеження
#: закривається без запиту, — тож позначок рівно `14 * 24 - 1`.
NAIVE_HOURLY_REQUESTS = 14 * 24 - 1

#: Скільки коштувала стара добова відстрочка з тим самим погодинним кроком. Це
#: не «приблизно 24», як казав старий коментар, а точна кількість позначок між
#: зняттям і закриттям.
OLD_DAILY_REQUESTS = 24 - 1

#: Крок, який людина обирає найчастіше (дефолт `DEFAULT_CHECK_INTERVAL_SECONDS`).
HOUR = timedelta(hours=1)


def test_grace_period_is_two_weeks() -> None:
    """Сама відстрочка — два тижні, і це те, що обіцяно людині в трьох каналах."""
    assert REMOVED_GRACE_PERIOD.days == 14
    assert not REMOVED_GRACE_PERIOD.seconds


def test_steps_are_ordered_from_oldest_to_youngest() -> None:
    """Сходинки читаються згори вниз, тож поріг має спадати, а крок — рідшати.

    Перелік із переплутаним порядком не впав би, а тихо віддавав би не той крок:
    перший поріг, який пройшов, і виграє.
    """
    thresholds = [threshold for threshold, _ in WATCH_GRACE_STEPS]
    steps = [step for _, step in WATCH_GRACE_STEPS]
    assert thresholds == sorted(thresholds, reverse=True)
    assert steps == sorted(steps, reverse=True)
    # Остання сходинка має покривати нуль — інакше «щойно зняли» провалилося б
    # повз увесь перелік.
    assert thresholds[-1] == timedelta(0)
    assert steps[-1] == WATCH_GRACE_CHECK_INTERVAL


def test_step_grows_on_the_known_points() -> None:
    """Відомі точки сходинок: перша доба — година, тиждень — 6 год, далі — доба.

    Перевіряються **обидва боки кожної межі**: помилка на межі (`>` замість
    `>=`) — рівно та, що не видно на око.
    """
    assert grace_step(timedelta(0)) == timedelta(hours=1)
    assert grace_step(timedelta(hours=23, minutes=59)) == timedelta(hours=1)
    assert grace_step(timedelta(days=1)) == timedelta(hours=6)
    assert grace_step(timedelta(days=6, hours=23)) == timedelta(hours=6)
    assert grace_step(timedelta(days=7)) == timedelta(days=1)
    assert grace_step(timedelta(days=13, hours=23)) == timedelta(days=1)


def test_negative_elapsed_falls_back_to_the_most_frequent_step() -> None:
    """Годинники розійшлися → найчастіший крок, а не найрідший.

    Помилка тут коштує зайвий запит; протилежна — прогавлене відновлення.
    """
    assert grace_step(timedelta(hours=-3)) == WATCH_GRACE_CHECK_INTERVAL


def test_first_day_is_exactly_what_it_was_before() -> None:
    """Найважливіша обіцянка задачі: у першу добу не змінилося нічого.

    Оголошення, зняте «на паузу» і повернене того ж дня, — найчастіший випадок,
    і він має помічатися так само швидко, як до подовження відстрочки.
    """
    assert grace_request_count(timedelta(days=1), HOUR) == OLD_DAILY_REQUESTS == 23


def test_chosen_period_stays_the_lower_bound() -> None:
    """Період людини — нижня межа кроку, і у відстрочці теж.

    Той, хто поставив добу, не має почати отримувати погодинні перевірки лише
    тому, що оголошення зняли: рідший період він обрав свідомо.
    """
    day = timedelta(days=1)
    assert grace_check_interval(day, timedelta(0)) == day
    assert grace_check_interval(day, timedelta(days=3)) == day
    assert grace_check_interval(day, timedelta(days=10)) == day

    # 🔴 Зворотний бік того самого правила, і він свідомий: період, частіший за
    # сходинку, у відстрочці до неї сповільнюється. До подовження відстрочки
    # півгодинний період лишався півгодинним — тепер він стає годиною в першу
    # добу й добою на другому тижні.
    half = timedelta(minutes=30)
    assert grace_check_interval(half, timedelta(0)) == timedelta(hours=1)
    assert grace_check_interval(half, timedelta(days=10)) == timedelta(days=1)


def test_default_argument_behaves_like_the_start_of_the_grace() -> None:
    """Без `elapsed` — сходинка першої доби, тобто «щойно зняли»."""
    assert grace_check_interval(timedelta(days=1)) == timedelta(days=1)
    assert grace_check_interval(timedelta(minutes=30)) == WATCH_GRACE_CHECK_INTERVAL
    assert grace_check_interval(timedelta(hours=1)) == WATCH_GRACE_CHECK_INTERVAL


def test_full_grace_costs_54_requests_instead_of_335() -> None:
    """🔴 Головне число задачі: **54 запити** за повні два тижні.

    Не «приблизно менше» і не «на око»: подовження відстрочки в 14 разів
    виправдане саме тим, що ціна в запитах виросла з 23 до 54 (× 2.3), а не до
    335 (× 14.6).

    Рахується для дефолтного погодинного періоду — того, з яким живе більшість
    стежень (`DEFAULT_CHECK_INTERVAL_SECONDS`).
    """
    assert grace_request_count(REMOVED_GRACE_PERIOD, HOUR) == 54
    assert NAIVE_HOURLY_REQUESTS == 335
    assert OLD_DAILY_REQUESTS == 23


def test_the_54_requests_split_into_the_three_steps() -> None:
    """Звідки беруться 54: 23 за першу добу + 24 за решту тижня + 7 за другий.

    Розкладка тут не прикраса: якщо колись зміниться одна сходинка, впаде саме
    той доданок, який змінили, — а не загальна сума без пояснення.
    """
    first_day = grace_request_count(timedelta(days=1), HOUR)
    first_week = grace_request_count(timedelta(days=7), HOUR)
    full = grace_request_count(REMOVED_GRACE_PERIOD, HOUR)

    assert first_day == 23
    assert first_week - first_day == 24
    assert full - first_week == 7
    assert full == 54


def test_a_daily_period_costs_only_the_two_weeks_of_days() -> None:
    """Добовий період — 13 запитів за всю відстрочку, бо він і є нижня межа."""
    assert grace_request_count(REMOVED_GRACE_PERIOD, timedelta(days=1)) == 13


def test_a_period_more_frequent_than_the_step_costs_no_more_than_the_step() -> None:
    """🔴 Ціна відстрочки має стелю, і найчастіший пресет її не пробиває.

    Це і є те, чого не давав старий `min`: людина з півгодинним періодом більше
    не коштує вдвічі дорожче за людину з погодинним — сходинка однакова для
    обох. Саме через це двотижнева відстрочка взагалі стала можливою.
    """
    hourly = grace_request_count(REMOVED_GRACE_PERIOD, HOUR)
    assert grace_request_count(REMOVED_GRACE_PERIOD, timedelta(minutes=30)) == hourly
    assert grace_request_count(REMOVED_GRACE_PERIOD, timedelta(minutes=15)) == hourly
    assert hourly < NAIVE_HOURLY_REQUESTS


# ─────────────────────── сходинки на самому стеженні ───────────────────────


def _target(
    status: WatchStatus, removed_at: datetime | None, *, chosen: timedelta = HOUR
) -> WatchTarget:
    """Стеження рівно з тими полями, від яких залежить крок, — решта байдужа."""
    return WatchTarget(
        watch_id=1,
        user_id=1,
        listing_id=1,
        olx_id=1,
        status=status,
        removed_at=removed_at,
        check_interval_seconds=int(chosen.total_seconds()),
        notify_price=True,
        notify_content=True,
        notify_removed=True,
    )


def test_target_outside_the_grace_keeps_the_chosen_period() -> None:
    """В `active` сходинки не діють узагалі — крок рівно той, що обрала людина."""
    now = datetime(2026, 9, 1, tzinfo=UTC)
    target = _target(WatchStatus.ACTIVE, None, chosen=timedelta(minutes=15))

    assert target.grace_elapsed(now) == timedelta(0)
    assert target.check_interval_at(now) == timedelta(minutes=15)


def test_target_in_the_grace_follows_the_age_of_the_removal() -> None:
    """🔴 Те, чим користується `_pause()`: крок стеження росте разом із зняттям.

    Без цього пауза оголошення (спільна з трекінгом) назавжди лишалася б
    годинною, і на другому тижні відстрочки вона розходилася б із тим, коли
    стеження справді повертається у вибірку.
    """
    now = datetime(2026, 9, 15, tzinfo=UTC)
    for age, step in (
        (timedelta(hours=2), timedelta(hours=1)),
        (timedelta(days=3), timedelta(hours=6)),
        (timedelta(days=10), timedelta(days=1)),
    ):
        target = _target(WatchStatus.GONE, now - age)
        assert target.grace_elapsed(now) == age
        assert target.check_interval_at(now) == step


def test_target_in_the_grace_without_a_removal_mark_is_not_slowed_down() -> None:
    """`gone` без `removed_at` не буває — але вигадувати вік зняття не можна.

    Такому стеженню дістається крок першої сходинки, тобто воно просто
    перевіряється далі, а не завмирає до кінця відстрочки.
    """
    now = datetime(2026, 9, 1, tzinfo=UTC)
    target = _target(WatchStatus.GONE, None)

    assert target.grace_elapsed(now) == timedelta(0)
    assert target.check_interval_at(now) == WATCH_GRACE_CHECK_INTERVAL
