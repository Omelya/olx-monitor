"""Каркас тарифів: полиця в користувача і числа, які з неї випливають.

🔴 **Головне, що тут перевіряється, — що для наявних не змінилося нічого.**
Крок 1 (задача 773) переніс два числа з глобального рівня на рівень
користувача; крок 2 (ця редакція файлу) їх **застосував** — у ліміті
активних фільтрів і в порозі періодичності. У базі вже лежать чужі акаунти, і
жоден із них не просив змінити свої ліміти, тому найдорожчий тест файлу не
той, що перевіряє нову полицю, а той, що перевіряє стару: розділ 5,
`test_paid_user_still_gets_twenty_filters_and_three_minutes` — двадцять
фільтрів і 180 с крізь HTTP, рівно як до місії.

Помилка тут була б найтихішою з можливих: усе зелене, міграція проїхала, а
людина з сімнадцятьма фільтрами наступного ранку бачить три.

⚠️ Розділ 4 стоїть на місці `test_free_plan_does_not_yet_change_any_behaviour`
— тесту, який крок 1 написав так, щоб той **навмисно почервонів** на кроці 2.
Він пінив межу «поняття є, застосування немає»; замінений на протилежний за
змістом, а не видалений.
"""

from __future__ import annotations

import logging

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.user import DEFAULT_PLAN, PLANS, Plan
from app.schemas.user import UserPlan
from app.services import plans as plans_module
from app.services.plans import (
    FREE_MAX_ACTIVE_FILTERS,
    FREE_MAX_ACTIVE_WATCHES,
    FREE_MIN_CHECK_INTERVAL_SECONDS,
    FREE_WEBHOOK_ALLOWED,
    PLAN_LIMITS,
    PlanLimits,
)
from tests.conftest import auth_headers, create_user_with_tokens, error_code, filter_payload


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


@pytest.fixture
def forget_warned_plans(monkeypatch: pytest.MonkeyPatch) -> None:
    """Забути, про які полиці вже кричали в лог.

    ⚠️ Обов'язкова, а не косметична: множина `_warned_plans` — **модульний**
    стан, спільний на весь прогін. Без скидання порядок тестів вирішував би,
    гучним буде перший рядок чи тихим, і тест «перший раз гучно» падав би
    залежно від того, хто зачепив ту саму назву раніше. Той самий прийом, що
    `fresh_warning` у `tests/test_delivery_composition.py`.
    """
    monkeypatch.setattr(plans_module, "_warned_plans", set())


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

    Найважливіший **структурний** тест файлу. Він пінить не значення, а
    **зв'язок**: ліміти верхньої полиці читаються з `settings`, тому глобальний
    конфіг лишається стелею, яку проєкт вважає безпечною для OLX. Копія чисел у
    `plans.py` розійшлася б із конфігом при першій же зміні стелі — мовчки, і
    в бік частіших походів в OLX.

    ⚠️ Назву лишено як є, попри те, що «сьогоднішні» ліміти вже не ті, що були
    в кроці 1 (тоді 20/50/180, тепер 10/20/180). Це навмисно: тест ніколи й не
    пінив конкретні числа — він пінить тотожність полиці й стелі, і саме тому
    зміна сітки не змусила його переписувати. «Сьогоднішні» тут означає «які б
    вони не були сьогодні», і властивість від зміни чисел не постраждала.
    """
    limits = PlanLimits.resolve(Plan.PAID)

    assert limits == PlanLimits(
        max_active_filters=settings.max_active_filters_per_user,
        max_active_watches=settings.max_active_watches_per_user,
        min_check_interval_seconds=settings.min_check_interval_seconds,
        # Четверта вісь свідомо **не** читається з `settings`: три числа вище —
        # стеля експлуатації, яку адміністратор має право крутити, а
        # доступність каналу — продуктова межа полиці. Рядок у `.env`, яким
        # можна віддати вебхук безкоштовно, був би тихою зміною тарифу.
        webhook_allowed=True,
    )


def test_paid_min_check_interval_is_still_180_seconds() -> None:
    """🔴 Сітку переглянули, але вісь швидкості не чіпали — 180 с лишилися 180 с.

    Це найтихіша з можливих помилок задачі 793: три числа з чотирьох поїхали
    вниз, і зсунути четверте «щоб було послідовно» коштувало б нічого — а
    коштувало б продукту всім. Підстава не смакова, а вимірювана: телеметрія за
    7 днів показала, що внутрішні доданки наскрізної затримки мізерні
    (планувальник ~10 с, похід і розбір 0.3 с, черга доставки ~10.6 с,
    відправка 0.7 с — разом ~21 с), а решта — очікування свого слота (p50 5 хв).
    Періодичність **і є** швидкістю; опустивши її, платну полицю зрівняли б із
    безкоштовною, лишивши по ній саму лише кількість.

    180 с — ще й межа безпеки для чужого API (`docs/olx-api/README.md`, §10:
    інтервал 3–5 хв), тож рух у другий бік — учащення — тим більше не «зміна
    тарифу», а зміна домовленості з OLX.
    """
    assert settings.min_check_interval_seconds == 180
    assert PlanLimits.resolve(Plan.PAID).min_check_interval_seconds == 180


def test_paid_plan_follows_the_ceiling_when_it_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    """Опустили стелю в конфігу — верхня полиця поїхала за нею.

    Друга половина попереднього тесту: рівність могла б виконуватись і в
    коду, який просто повторив числа. Тут стеля зсувається, і полиця
    зобов'язана зсунутись разом з нею.
    """
    monkeypatch.setattr(settings, "max_active_filters_per_user", 7)
    monkeypatch.setattr(settings, "max_active_watches_per_user", 11)
    monkeypatch.setattr(settings, "min_check_interval_seconds", 900)

    limits = PlanLimits.resolve(Plan.PAID)

    assert limits.max_active_filters == 7
    assert limits.max_active_watches == 11
    assert limits.min_check_interval_seconds == 900


def test_free_plan_is_three_filters_three_watches_and_six_hours() -> None:
    """Безкоштовна полиця — власні числа, не похідні від конфіга.

    Числа названі тут літералами навмисно, а не лише через константи: інакше
    тест звівся б до `X == X` і зелено пережив би будь-яку правку. Сітку задав
    власник продукту (`docs/roadmap.md`, §7.9 п. 36), тож зміна кожної цифри
    має бути рішенням, а не наслідком рефакторингу.
    """
    limits = PlanLimits.resolve(Plan.FREE)

    assert limits == PlanLimits(
        max_active_filters=FREE_MAX_ACTIVE_FILTERS,
        max_active_watches=FREE_MAX_ACTIVE_WATCHES,
        min_check_interval_seconds=FREE_MIN_CHECK_INTERVAL_SECONDS,
        webhook_allowed=FREE_WEBHOOK_ALLOWED,
    )
    assert limits.max_active_filters == 3
    assert limits.max_active_watches == 3
    assert limits.min_check_interval_seconds == 6 * 60 * 60
    assert limits.webhook_allowed is False


def test_paid_plan_is_ten_filters_twenty_watches_and_three_minutes() -> None:
    """Платна полиця — теж літерали, і теж не лише через константи.

    Пара до попереднього. `test_paid_plan_is_exactly_todays_global_limits`
    пінить саму лише **тотожність** полиці й стелі — а ця властивість чудово
    виконується й тоді, коли стелю в конфігу хтось поставив у 500. Тут пінимо
    комірки сітки, ухвалені власником продукту.
    """
    limits = PlanLimits.resolve(Plan.PAID)

    assert limits.max_active_filters == 10
    assert limits.max_active_watches == 20
    assert limits.min_check_interval_seconds == 180
    assert limits.webhook_allowed is True


def test_free_plan_ignores_the_global_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Стеля рухається — безкоштовна полиця стоїть.

    Полиці різні саме тим, що нижня не є функцією від конфіга: інакше
    послаблення стелі роздавало б безкоштовним користувачам більше, ніж
    продукт вирішив віддавати.
    """
    monkeypatch.setattr(settings, "max_active_filters_per_user", 100)
    monkeypatch.setattr(settings, "max_active_watches_per_user", 200)
    monkeypatch.setattr(settings, "min_check_interval_seconds", 5)

    limits = PlanLimits.resolve(Plan.FREE)

    assert limits.max_active_filters == FREE_MAX_ACTIVE_FILTERS
    assert limits.max_active_watches == FREE_MAX_ACTIVE_WATCHES
    assert limits.min_check_interval_seconds == FREE_MIN_CHECK_INTERVAL_SECONDS
    assert limits.webhook_allowed is FREE_WEBHOOK_ALLOWED


def test_free_is_slower_and_smaller_than_paid() -> None:
    """Полиці справді різні по всіх чотирьох осях — і в той бік, у який задумано."""
    free = PlanLimits.resolve(Plan.FREE)
    paid = PlanLimits.resolve(Plan.PAID)

    assert free.max_active_filters < paid.max_active_filters
    assert free.max_active_watches < paid.max_active_watches
    assert free.min_check_interval_seconds > paid.min_check_interval_seconds
    assert free.webhook_allowed is False
    assert paid.webhook_allowed is True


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


def test_unknown_plan_leaves_a_trace(
    forget_warned_plans: None, caplog: pytest.LogCaptureFixture
) -> None:
    """🔴 Fail-open — так, але не мовчки.

    Борг №33 був не в самому рішенні віддати платні ліміти (воно свідоме й
    обґрунтоване в докстрінгу `resolve()`), а в тому, що випадок не лишав
    **жодного** сліду: одруківка `paid_` виглядала б як нормальна робота й не
    була б помічена ніколи. Тут пінимо саме слід — і те, що назва полиці в
    ньому названа, бо без неї рядок не веде до `UPDATE`, яким це лікується.
    """
    with caplog.at_level(logging.WARNING, logger=plans_module.logger.name):
        limits = PlanLimits.resolve("paid_")

    assert limits == PlanLimits.resolve(Plan.PAID), "поведінка не змінилася: ліміти платні"
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "paid_" in caplog.text


def test_known_plans_leave_no_trace(
    forget_warned_plans: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Тиша за нормальної роботи — половина цінності сигналу.

    Рядок, який пишеться й тоді, коли все гаразд, не є сигналом. Перевіряємо
    обидві відомі полиці, і на рівні `DEBUG`: попередження не має ховатися
    просто тому, що рівень лога вищий.
    """
    with caplog.at_level(logging.DEBUG, logger=plans_module.logger.name):
        for plan in PLANS:
            PlanLimits.resolve(plan)
            PlanLimits.resolve(plan.value)

    assert caplog.records == []


def test_unknown_plan_shouts_once_then_whispers(
    forget_warned_plans: None, caplog: pytest.LogCaptureFixture
) -> None:
    """🔴 Одна зіпсована полиця — один гучний рядок, а не тисячі однакових.

    `resolve()` кличеться на **кожну** перевірку ліміту й на кожен `GET /me`,
    тож рядок на виклик поховав би решту лога під собою — і сигнал, який
    засмічує лог, вимикають разом з логом. Далі подія не зникає зовсім, а
    йде в `debug`: на ввімкненому `DEBUG` має бути видно, що стан **ще діє**,
    а не «колись був».
    """
    with caplog.at_level(logging.DEBUG, logger=plans_module.logger.name):
        PlanLimits.resolve("paid_")
        first = [record.levelno for record in caplog.records]
        caplog.clear()
        PlanLimits.resolve("paid_")
        PlanLimits.resolve("paid_")
        rest = [record.levelno for record in caplog.records]

    assert first == [logging.WARNING]
    assert rest == [logging.DEBUG, logging.DEBUG]


def test_each_typo_gets_its_own_shout(
    forget_warned_plans: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Друга одруківка не ховається за першою.

    Саме тому глушник — множина назв, а не один прапорець: `paid_` і `pald` —
    це дві різні поламані правки БД, і мовчання про другу означало б, що її
    полагодять лише випадково.
    """
    with caplog.at_level(logging.WARNING, logger=plans_module.logger.name):
        PlanLimits.resolve("paid_")
        PlanLimits.resolve("pald")

    assert [record.levelno for record in caplog.records] == [logging.WARNING] * 2
    assert "pald" in caplog.text


# ═══ 3. Полиця в базі: наявні користувачі нічого не втрачають ═════════


async def test_existing_user_keeps_exactly_the_limits_they_had(
    db_session: AsyncSession,
) -> None:
    """🔴 Найдорожчий тест файлу: перевіряє не нову фічу, а те, що стару не зачепили.

    `db_session` приходить із бази, прогнаної міграціями до head, тобто рядок,
    вставлений тут без згадки про тариф, — це рівно те, що станеться з наявним
    користувачем у мить деплою. Він має опинитися на **платній** полиці — тій,
    що ширша, — а не на безкоштовній: дефолт колонки і є вимогою сумісності.

    ⚠️ Числа тут — сьогоднішні (10/20/180 після §7.9 п. 36), і вони вже не ті,
    що діяли до появи колонки. Це не поламана обіцянка: перегляд сітки свідомо
    опустив стелю, і те, що людина при цьому нічого не **втрачає**, пінить не
    цей тест, а розділ 7.
    """
    plan = await db_session.scalar(
        text("INSERT INTO users (email, password_hash) VALUES (:email, 'x') RETURNING plan"),
        {"email": "plan-legacy@example.com"},
    )

    assert plan == Plan.PAID.value, "наявний користувач має прокинутись на платній полиці"

    limits = PlanLimits.resolve(plan)
    assert limits.max_active_filters == settings.max_active_filters_per_user == 10
    assert limits.max_active_watches == settings.max_active_watches_per_user == 20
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


# ═══ 4. Ліміти застосовуються ════════════════════════════════════════


async def test_free_plan_stops_at_the_fourth_filter(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Протилежність тому, що пінив крок 1: полиця тепер справді обмежує.

    Цей тест стоїть на місці `test_free_plan_does_not_yet_change_any_behaviour`,
    який навмисно фіксував межу попередньої задачі («поняття є, застосування
    немає») і мусив почервоніти рівно тут. Замінений, а не видалений: межа
    нікуди не поділася, вона просто переїхала на крок уперед.

    Три створюються, четвертий — `409`. Число в тексті помилки — теж
    перевірка: воно має бути числом **цієї** полиці, а не глобальним.
    """
    tokens = await create_user_with_tokens(client, "plan-cap@example.com")
    await set_plan(db_session, "plan-cap@example.com", Plan.FREE)
    headers = auth_headers(tokens["access_token"])

    created = [
        await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(
                f"Полиця {n}", check_interval_seconds=FREE_MIN_CHECK_INTERVAL_SECONDS
            ),
        )
        for n in range(FREE_MAX_ACTIVE_FILTERS + 1)
    ]

    assert [response.status_code for response in created] == [201] * FREE_MAX_ACTIVE_FILTERS + [409]
    assert error_code(created[-1]) == "active_filter_limit_reached"
    assert str(FREE_MAX_ACTIVE_FILTERS) in created[-1].json()["error"]["message"]
    assert str(settings.max_active_filters_per_user) not in created[-1].json()["error"]["message"]


async def test_free_plan_refuses_the_paid_interval(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Пів години — законні 180+ секунд за схемою, але не за полицею.

    1800 обрано навмисно: воно проходить `ge=` у `CheckInterval`
    (`app/schemas/filter.py`), тобто ловить його саме сервісна перевірка, а не
    Pydantic. Якби поріг полиці десь загубився, тест став би зеленим —
    значення нижче 180 такої властивості не має.
    """
    tokens = await create_user_with_tokens(client, "plan-slow@example.com")
    await set_plan(db_session, "plan-slow@example.com", Plan.FREE)

    response = await client.post(
        "/filters",
        headers=auth_headers(tokens["access_token"]),
        json=filter_payload(check_interval_seconds=1800),
    )

    assert response.status_code == 422, response.text
    assert error_code(response) == "validation_error"
    body = response.json()["error"]
    assert [detail["field"] for detail in body["details"]] == ["check_interval_seconds"]
    assert str(FREE_MIN_CHECK_INTERVAL_SECONDS) in body["message"]


async def test_free_plan_accepts_its_own_interval(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Година — рівно поріг безкоштовної полиці, і він має прийматися."""
    tokens = await create_user_with_tokens(client, "plan-hour@example.com")
    await set_plan(db_session, "plan-hour@example.com", Plan.FREE)

    response = await client.post(
        "/filters",
        headers=auth_headers(tokens["access_token"]),
        json=filter_payload(check_interval_seconds=FREE_MIN_CHECK_INTERVAL_SECONDS),
    )

    assert response.status_code == 201, response.text
    assert response.json()["check_interval_seconds"] == FREE_MIN_CHECK_INTERVAL_SECONDS


async def test_free_plan_cannot_speed_up_an_existing_filter(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Полицю не обходять редагуванням: `PUT` перевіряє поріг так само.

    Фільтр заводиться, поки людина на платній полиці, з платним інтервалом —
    і саме тому тест має сенс: після переїзду на `free` спроба лишити той
    самий інтервал має впертися, а не проїхати «бо поле не змінилося».
    """
    tokens = await create_user_with_tokens(client, "plan-downgrade@example.com")
    headers = auth_headers(tokens["access_token"])
    filter_id = (
        await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(check_interval_seconds=settings.min_check_interval_seconds),
        )
    ).json()["id"]

    await set_plan(db_session, "plan-downgrade@example.com", Plan.FREE)

    response = await client.put(
        f"/filters/{filter_id}",
        headers=headers,
        json=filter_payload(check_interval_seconds=settings.min_check_interval_seconds),
    )

    assert response.status_code == 422, response.text
    assert error_code(response) == "validation_error"


async def test_free_plan_cannot_switch_on_a_fourth_filter(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Ліміт кількості тримає й другий шлях мутації — `PATCH …/active`.

    Вимкнені фільтри в ліміт не входять (`count_active`), тож четвертий
    створюється вимкненим без заперечень — а от увімкнути його вже нікуди.
    """
    tokens = await create_user_with_tokens(client, "plan-toggle@example.com")
    await set_plan(db_session, "plan-toggle@example.com", Plan.FREE)
    headers = auth_headers(tokens["access_token"])
    payload = {"check_interval_seconds": FREE_MIN_CHECK_INTERVAL_SECONDS}

    for n in range(FREE_MAX_ACTIVE_FILTERS):
        assert (
            await client.post(
                "/filters", headers=headers, json=filter_payload(f"Активний {n}", **payload)
            )
        ).status_code == 201
    spare = await client.post(
        "/filters", headers=headers, json=filter_payload("Запасний", is_active=False, **payload)
    )
    assert spare.status_code == 201, "вимкнений у ліміт не впирається"

    toggled = await client.patch(
        f"/filters/{spare.json()['id']}/active", json={"is_active": True}, headers=headers
    )

    assert toggled.status_code == 409
    assert error_code(toggled) == "active_filter_limit_reached"


# ═══ 5. Наявні (платні) не втратили нічого ═══════════════════════════


async def test_paid_user_gets_the_whole_paid_shelf_over_http(
    client: AsyncClient,
) -> None:
    """🔴 Полиця **застосована**, і застосована саме та — крізь HTTP, а не в числах.

    `PlanLimits.resolve()` довів би те саме на рівні значень; тут перевіряється
    поведінка: десять активних фільтрів створюються, одинадцятий упирається, а
    інтервал 180 с приймається. Дефолт колонки — `paid`, тож новий акаунт тут
    не відрізняється від наявного (це пінить
    `test_existing_user_keeps_exactly_the_limits_they_had`).

    ⚠️ Тест перейменований із `…_still_gets_twenty_filters_and_three_minutes`:
    двадцяти більше немає, стеля опущена власником продукту до десяти
    (§7.9 п. 36). Слово «still» у назві після цього брехало б — а вартість
    тесту й так була не в ньому, а в тому, що ліміт справді діє крізь HTTP,
    обома шляхами (створення й `PATCH …/active`).
    """
    tokens = await create_user_with_tokens(client, "plan-intact@example.com")
    headers = auth_headers(tokens["access_token"])
    interval = settings.min_check_interval_seconds

    created = [
        await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(f"Наявний {n}", check_interval_seconds=interval),
        )
        for n in range(settings.max_active_filters_per_user)
    ]

    assert [response.status_code for response in created] == [201] * 10
    assert {response.json()["check_interval_seconds"] for response in created} == {180}

    over = await client.post("/filters", headers=headers, json=filter_payload("Одинадцятий"))
    assert over.status_code == 409, "стеля платної полиці діє й на ній самій"
    assert error_code(over) == "active_filter_limit_reached"
    assert "10" in over.json()["error"]["message"], "у тексті — число цієї полиці"


# ═══ 6. Правда про свою полицю — у профілі ═══════════════════════════


@pytest.mark.parametrize(
    ("plan", "expected_filters", "expected_watches", "expected_interval"),
    [
        (
            Plan.PAID,
            settings.max_active_filters_per_user,
            settings.max_active_watches_per_user,
            settings.min_check_interval_seconds,
        ),
        (
            Plan.FREE,
            FREE_MAX_ACTIVE_FILTERS,
            FREE_MAX_ACTIVE_WATCHES,
            FREE_MIN_CHECK_INTERVAL_SECONDS,
        ),
    ],
)
async def test_profile_tells_the_truth_about_your_own_shelf(
    client: AsyncClient,
    db_session: AsyncSession,
    plan: Plan,
    expected_filters: int,
    expected_watches: int,
    expected_interval: int,
) -> None:
    """`GET /me` віддає числа **цієї** людини, а не глобальні.

    Це єдине місце, де людина дізнається свої ліміти **до** того, як упреться
    в них помилкою: опис в OpenAPI один на всіх і мусить описувати обидві
    полиці, бо не знає, хто його читає.
    """
    email = f"plan-profile-{plan.value}@example.com"
    tokens = await create_user_with_tokens(client, email)
    await set_plan(db_session, email, plan)

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["plan"] == plan.value
    assert body["max_active_filters"] == expected_filters
    assert body["max_active_watches"] == expected_watches
    assert body["min_check_interval_seconds"] == expected_interval
    # Четверта вісь тут же, а не окремим тестом: профіль — єдине місце, де
    # людина дізнається межу полиці **до** відмови, і читається вона так само,
    # як три числа поруч.
    assert body["webhook_allowed"] is (plan is Plan.PAID)


async def test_profile_limits_follow_the_ceiling_when_it_moves(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Платна полиця в профілі — не копія чисел, а те саме число, що в конфігу.

    Пара до `test_paid_plan_follows_the_ceiling_when_it_moves`, тільки крізь
    HTTP: якби `UserRead` десь захардкодив числа полиці, тест став би червоним.
    """
    tokens = await create_user_with_tokens(client, "plan-ceiling@example.com")
    monkeypatch.setattr(settings, "max_active_filters_per_user", 7)
    monkeypatch.setattr(settings, "max_active_watches_per_user", 11)
    monkeypatch.setattr(settings, "min_check_interval_seconds", 42)

    body = (await client.get("/me", headers=auth_headers(tokens["access_token"]))).json()

    assert (body["max_active_filters"], body["min_check_interval_seconds"]) == (7, 42)
    assert body["max_active_watches"] == 11


# ═══ 7. Сітку опустили — наявні нічого не втратили ═══════════════════


async def test_user_over_the_new_cap_keeps_everything_they_had(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Найдорожчий тест задачі 793: межа діє вперед, а не заднім числом.

    Сітку §7.9 п. 36 опустили (`paid` з 20 фільтрів на 10), і в базі вже лежать
    люди, у яких активних більше за нову стелю. Вони **не мають втратити
    нічого**: усе наявне лишається на місці, читається й продовжує
    перевірятися — межа стосується лише **створення й увімкнення**.

    Помилка тут була б найтихішою з можливих. Ні коду, ні тесту, який щось
    вимикає, у задачі немає — цей тест якраз і пінить їхню відсутність: якби
    хтось колись додав міграцію «привести наявних до нової стелі», він упав би
    рівно на `len(before) == 15`.

    ⚠️ П'ятнадцять фільтрів заводиться під **піднятою** стелею — це і є
    «до зміни сітки», відтворене єдиним доступним способом: історії в тесті
    немає, є лише поточний конфіг. `monkeypatch` тут спрацьовує, бо
    `_limits_for()` кличе `PlanLimits.resolve()` на кожну мутацію; словник
    `PLAN_LIMITS` він **не** зрушив би — той обчислений на імпорті.
    """
    tokens = await create_user_with_tokens(client, "plan-over-cap@example.com")
    headers = auth_headers(tokens["access_token"])

    monkeypatch.setattr(settings, "max_active_filters_per_user", 15)
    for n in range(15):
        assert (
            await client.post("/filters", headers=headers, json=filter_payload(f"Старий {n}"))
        ).status_code == 201
    monkeypatch.setattr(settings, "max_active_filters_per_user", 10)

    listed = await client.get("/filters", headers=headers)

    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert len(body) == 15, "нова стеля не має нічого забирати в наявних"
    assert all(item["is_active"] for item in body), "і не має нічого вимикати"


async def test_user_over_the_new_cap_still_cannot_create_a_new_one(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Друга половина попереднього: наявне лишилось, але зростати вже нікуди.

    Без цього тесту «нічого не втратили» можна було б задовольнити й тим, що
    ліміт узагалі перестав діяти для тих, хто вже над ним. Межа має тримати
    саме створення — і текст відмови має називати **нову** стелю, а не ту, під
    якою ці п'ятнадцять колись завелися.
    """
    tokens = await create_user_with_tokens(client, "plan-over-cap-grow@example.com")
    headers = auth_headers(tokens["access_token"])

    monkeypatch.setattr(settings, "max_active_filters_per_user", 15)
    for n in range(15):
        await client.post("/filters", headers=headers, json=filter_payload(f"Старий {n}"))
    monkeypatch.setattr(settings, "max_active_filters_per_user", 10)

    response = await client.post("/filters", headers=headers, json=filter_payload("Шістнадцятий"))

    assert response.status_code == 409, response.text
    assert error_code(response) == "active_filter_limit_reached"
    assert "10" in response.json()["error"]["message"]
    assert "15" not in response.json()["error"]["message"]


async def test_downgraded_user_keeps_a_filter_faster_than_their_new_shelf(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Переїзд на `free` не переписує інтервал уже наявного фільтра.

    Та сама властивість на другій осі: людина завела фільтр на 180 с, поки
    сиділа на платній полиці, і опинилася на безкоштовній з порогом 6 год.
    Фільтр лишається читним і зі своїм інтервалом — його ніхто не «підтягує»
    до нової межі й не вимикає. Впертися вона має лише в спробу **зберегти**
    його заново, і це вже пінить
    `test_free_plan_cannot_speed_up_an_existing_filter`.
    """
    tokens = await create_user_with_tokens(client, "plan-fast-legacy@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await client.post(
        "/filters",
        headers=headers,
        json=filter_payload(check_interval_seconds=settings.min_check_interval_seconds),
    )
    assert created.status_code == 201, created.text

    await set_plan(db_session, "plan-fast-legacy@example.com", Plan.FREE)

    listed = (await client.get("/filters", headers=headers)).json()

    assert len(listed) == 1
    assert listed[0]["check_interval_seconds"] == settings.min_check_interval_seconds
    assert listed[0]["is_active"] is True
