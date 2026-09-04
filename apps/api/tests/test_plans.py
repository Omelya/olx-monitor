"""Каркас тарифів: полиця в користувача і числа, які з неї випливають.

🔴 **Головне, що тут перевіряється, — що не змінилося нічого.** М9 крок 1 не
додає підсистеми: він переносить два наявних числа з глобального рівня на
рівень користувача, і поки місця, де ці числа читаються, ще не переведені,
продукт зобов'язаний поводитися біт у біт як досі. У базі вже лежать чужі
акаунти, і жоден із них не просив змінити свої ліміти — тому найдорожчий тест
файлу не той, що перевіряє нову полицю, а той, що перевіряє стару
(`test_paid_plan_is_exactly_todays_global_limits` і
`test_existing_user_keeps_exactly_the_limits_they_had`).

Друга половина файлу — про те, що дефолт справді `paid`, а не `free`. Помилка
тут була б найтихішою з можливих: усе зелене, міграція проїхала, а людина з
сімнадцятьма фільтрами наступного ранку бачить три.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.user import DEFAULT_PLAN, PLANS, Plan
from app.schemas.user import UserPlan
from app.services.plans import (
    FREE_MAX_ACTIVE_FILTERS,
    FREE_MIN_CHECK_INTERVAL_SECONDS,
    PLAN_LIMITS,
    PlanLimits,
)
from tests.conftest import auth_headers, create_user_with_tokens, filter_payload


async def set_plan(session: AsyncSession, email: str, plan: Plan) -> None:
    """Переставити полицю повз HTTP — «адміністратор зробив `UPDATE` руками».

    Це єдиний спосіб змінити тариф у кроці 1: ендпоінта немає й не має бути,
    поки немає оплати.

    ⚠️ `expire_all()` наприкінці — не косметика. Тест ділить одну сесію із
    застосунком (фікстура `client` підміняє `get_session`), тож користувач,
    прочитаний під час реєстрації, лишається в identity map сесії, і
    наступний `/me` віддав би стару полицю з пам'яті, не сходивши в базу.
    Без цього рядка тест перевіряв би не продукт, а кеш SQLAlchemy.
    """
    await session.execute(
        text("UPDATE users SET plan = :plan WHERE email = :email"),
        {"plan": plan.value, "email": email},
    )
    await session.commit()
    session.expire_all()


# ═══ 1. Словник полиць ═══════════════════════════════════════════════


def test_plan_literal_matches_model() -> None:
    """`Literal` у схемі — копія `Plan`, і копія має лишатися копією.

    Розгорнути enum усередину `Literal` не можна, тож дублювання неминуче.
    Тест ловить момент, коли до моделі додали третю полицю, а до схеми — ні:
    без нього нова полиця просто не пройшла б серіалізацію, і виглядало б це
    як «бекенд не знає власного тарифу».
    """
    assert set(UserPlan.__args__) == {plan.value for plan in PLANS}  # type: ignore[attr-defined]


def test_every_plan_has_limits() -> None:
    """🔴 У кожної полиці зі словника є числа — інакше полиця не полиця.

    Саме тому `PLAN_LIMITS` — словник за повним типом `Plan`, а не список:
    перевірка «кожен елемент належить типу» мовчки пропустила б полицю, якій
    забули дати ліміти, і та поводилася б як платна, ніде про це не сказавши.
    """
    assert set(PLAN_LIMITS) == set(PLANS)


def test_default_plan_is_the_paid_shelf() -> None:
    """🔴 Дефолт — платна полиця, бо вона тотожна тому, що в людей уже є.

    Якщо цей тест колись почервоніє через зміну дефолта на `free`, це не
    «оновіть очікування»: це означає, що міграція забирає ліміти в наявних
    користувачів.
    """
    assert DEFAULT_PLAN is Plan.PAID


# ═══ 2. Числа полиць ═════════════════════════════════════════════════


def test_paid_plan_is_exactly_todays_global_limits() -> None:
    """🔴 Платна полиця — це буквально глобальні числа, а не їх копія.

    Найважливіший тест файлу. Він пінить не значення (20 і 180), а **зв'язок**:
    ліміти верхньої полиці читаються з `settings`, тому глобальний конфіг
    лишається стелею, яку проєкт вважає безпечною для OLX. Копія чисел у
    `plans.py` розійшлася б із конфігом при першій же зміні стелі — мовчки, і
    в бік частіших походів в OLX.
    """
    limits = PlanLimits.resolve(Plan.PAID)

    assert limits == PlanLimits(
        max_active_filters=settings.max_active_filters_per_user,
        min_check_interval_seconds=settings.min_check_interval_seconds,
    )


def test_paid_plan_follows_the_ceiling_when_it_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    """Опустили стелю в конфігу — верхня полиця поїхала за нею.

    Друга половина попереднього тесту: рівність могла б виконуватись і в
    коду, який просто повторив числа. Тут стеля зсувається, і полиця
    зобов'язана зсунутись разом з нею.
    """
    monkeypatch.setattr(settings, "max_active_filters_per_user", 7)
    monkeypatch.setattr(settings, "min_check_interval_seconds", 900)

    limits = PlanLimits.resolve(Plan.PAID)

    assert limits.max_active_filters == 7
    assert limits.min_check_interval_seconds == 900


def test_free_plan_is_three_filters_and_an_hour() -> None:
    """Безкоштовна полиця — власні числа, не похідні від конфіга."""
    limits = PlanLimits.resolve(Plan.FREE)

    assert limits == PlanLimits(
        max_active_filters=FREE_MAX_ACTIVE_FILTERS,
        min_check_interval_seconds=FREE_MIN_CHECK_INTERVAL_SECONDS,
    )
    assert limits.max_active_filters == 3
    assert limits.min_check_interval_seconds == 3600


def test_free_plan_ignores_the_global_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Стеля рухається — безкоштовна полиця стоїть.

    Полиці різні саме тим, що нижня не є функцією від конфіга: інакше
    послаблення стелі роздавало б безкоштовним користувачам більше, ніж
    продукт вирішив віддавати.
    """
    monkeypatch.setattr(settings, "max_active_filters_per_user", 100)
    monkeypatch.setattr(settings, "min_check_interval_seconds", 5)

    limits = PlanLimits.resolve(Plan.FREE)

    assert limits.max_active_filters == FREE_MAX_ACTIVE_FILTERS
    assert limits.min_check_interval_seconds == FREE_MIN_CHECK_INTERVAL_SECONDS


def test_free_is_slower_and_smaller_than_paid() -> None:
    """Полиці справді різні по обох осях — і в той бік, у який задумано."""
    free = PlanLimits.resolve(Plan.FREE)
    paid = PlanLimits.resolve(Plan.PAID)

    assert free.max_active_filters < paid.max_active_filters
    assert free.min_check_interval_seconds > paid.min_check_interval_seconds


def test_unknown_plan_falls_back_to_paid() -> None:
    """Чуже значення в колонці лишає людину з тим, що в неї було.

    Потрапити сюди можна лише правкою БД руками, і fail-open тут свідомий:
    одруківка адміністратора не має відбирати фільтри. Див. докстрінг
    `PlanLimits.resolve`.
    """
    assert PlanLimits.resolve("paid_") == PlanLimits.resolve(Plan.PAID)


def test_resolve_accepts_the_raw_column_value() -> None:
    """Колонка типізована як `str`, тож `resolve()` має розуміти рядок."""
    assert PlanLimits.resolve("free") == PlanLimits.resolve(Plan.FREE)


# ═══ 3. Полиця в базі: наявні користувачі нічого не втрачають ═════════


async def test_existing_user_keeps_exactly_the_limits_they_had(
    db_session: AsyncSession,
) -> None:
    """🔴 Найдорожчий тест файлу: перевіряє не нову фічу, а те, що стару не зачепили.

    `db_session` приходить із бази, прогнаної міграціями до head, тобто рядок,
    вставлений тут без згадки про тариф, — це рівно те, що станеться з наявним
    користувачем у мить деплою. Він має опинитися на платній полиці, а її
    числа — збігтися з тими, що діяли до появи колонки: 20 і 180.
    """
    plan = await db_session.scalar(
        text("INSERT INTO users (email, password_hash) VALUES (:email, 'x') RETURNING plan"),
        {"email": "plan-legacy@example.com"},
    )

    assert plan == Plan.PAID.value, "наявний користувач має прокинутись на платній полиці"

    limits = PlanLimits.resolve(plan)
    assert limits.max_active_filters == settings.max_active_filters_per_user == 20
    assert limits.min_check_interval_seconds == settings.min_check_interval_seconds == 180


async def test_registered_user_starts_on_the_paid_shelf(client: AsyncClient) -> None:
    """Новий акаунт заводиться так само, як заводився: без урізаних лімітів."""
    tokens = await create_user_with_tokens(client, "plan-new@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200, response.text
    assert response.json()["plan"] == DEFAULT_PLAN.value


async def test_plan_is_set_by_hand_and_reads_back(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Поки оплати немає, полиця виставляється `UPDATE`-ом — і це видно назовні.

    Заразом пінить, що полиця саме **на користувача**: другий акаунт лишається
    там, де був.
    """
    downgraded = await create_user_with_tokens(client, "plan-free@example.com")
    untouched = await create_user_with_tokens(client, "plan-stays@example.com")

    await set_plan(db_session, "plan-free@example.com", Plan.FREE)

    changed = await client.get("/me", headers=auth_headers(downgraded["access_token"]))
    other = await client.get("/me", headers=auth_headers(untouched["access_token"]))

    assert changed.json()["plan"] == Plan.FREE.value
    assert other.json()["plan"] == Plan.PAID.value


# ═══ 4. Ліміти ще ніде не застосовуються ═════════════════════════════


async def test_free_plan_does_not_yet_change_any_behaviour(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Крок 1 заводить поняття тарифу й **не** застосовує його.

    Користувач на безкоштовній полиці досі створює четвертий фільтр і досі
    ставить інтервал 180 с — попри те, що полиця дозволяє 3 і 3600. Це не
    недоробка, а межа задачі: застосування полиць у місцях читання чисел —
    наступний крок, і саме цей тест почервоніє, коли його зроблять. Тоді його
    треба буде замінити на протилежний за змістом, а не видалити тихо.
    """
    tokens = await create_user_with_tokens(client, "plan-noop@example.com")
    await set_plan(db_session, "plan-noop@example.com", Plan.FREE)
    headers = auth_headers(tokens["access_token"])

    created = [
        await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(
                f"Полиця {n}",
                check_interval_seconds=settings.min_check_interval_seconds,
            ),
        )
        for n in range(FREE_MAX_ACTIVE_FILTERS + 1)
    ]

    assert [response.status_code for response in created] == [201] * (
        FREE_MAX_ACTIVE_FILTERS + 1
    ), "ліміти полиці ще не застосовуються — це наступна задача"
    assert created[-1].json()["check_interval_seconds"] == settings.min_check_interval_seconds
