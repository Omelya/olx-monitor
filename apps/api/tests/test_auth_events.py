"""Журнал подій автентифікації: `auth_events`, сервіс і його підключення до `/auth/*`.

🔴 **Найдорожчий тест файлу — `test_a_broken_event_write_does_not_break_login`
(розділ 4).** Він доводить рішення, заради якого модуль написаний саме так, і
воно **протилежне** до `admin_audit_log`: збій запису події НЕ валить логін.
Той журнал пишеться в ту саму транзакцію, що й дія, бо там вимога «дії без
сліду не буває»; тут вимога зворотна — краще дірка у вимірах, ніж вхід, який
лягає разом із таблицею антифроду. Зробити «як у сусідів» виглядає охайніше, і
червоним після такої правки стане рівно цей тест.

Другий за ціною — `test_a_failed_login_on_an_unknown_email_is_recorded`
(розділ 2). Він тримає одразу дві половини сенсу таблиці: подія на
**неіснуючий** email записується взагалі (без цього перебору пошт не видно) і
записується з `user_id IS NULL` та збереженою введеною адресою.

⚠️ Поруч із ними — `test_the_refusal_stays_uninformative`: відповідь на
невірний email і на невірний пароль мусить лишитися **байт у байт** однаковою.
Журнал бачить різницю між цими випадками, клієнт — ні, і запис події не має
права цього змінити.

Адресу клієнта задає ASGI-транспорт (`DEFAULT_CLIENT_IP` у `tests/conftest.py`):
`client_ip()` свідомо не розбирає `X-Forwarded-For`, тож підмінити IP
заголовком не можна — і це саме те, що перевіряє
`test_x_forwarded_for_does_not_fake_the_ip`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.rate_limit import get_rate_limiter
from app.core.token_store import get_token_denylist
from app.main import app
from app.models import AuthEvent, AuthEventType, User
from app.models.auth_event import USER_AGENT_MAX_LENGTH
from app.services.auth_events import (
    count_events,
    events_for_user,
    events_from_ip,
    purge_old_auth_events,
    record_auth_event,
)
from tests.conftest import (
    DEFAULT_CLIENT_IP,
    DEFAULT_PASSWORD,
    create_user_with_tokens,
    register_user,
)
from tests.test_mfa import code_for_step, current_step, enable_mfa

# ─────────────────────────────── хелпери ───────────────────────────────


async def events(session: AsyncSession) -> list[AuthEvent]:
    """Усі події, найстаріші згори — читання повз сервіс.

    ⚠️ `expire_all()` перед вибіркою — з тієї ж причини, що й в `audit_rows`
    (`tests/test_admin_audit.py`): тест ділить сесію із застосунком, і без
    скидання identity map ми читали б об'єкти з пам'яті сесії, а не рядки з бази.
    """
    session.expire_all()
    return list((await session.scalars(select(AuthEvent).order_by(AuthEvent.id))).all())


async def types_recorded(session: AsyncSession) -> list[AuthEventType]:
    return [event.event_type for event in await events(session)]


async def get_user(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None, f"користувача {email} немає в базі"
    return user


async def break_auth_events_inserts(session: AsyncSession) -> None:
    """Зробити будь-яку вставку в `auth_events` неможливою — «журнал зламався».

    Тригером у самій базі, а не підміною сесії чи сервісу, і це принципово:
    підміна довела б лише те, що обгортка ловить те, що ми самі й кинули, а
    тригер відтворює справжній збій — той, що приходить із боку СУБД
    (переповнений диск, битий індекс, відкликані права) і летить із глибини
    драйвера, а не з нашого коду.

    Живе рівно до кінця тесту: усе відкочується разом із транзакцією фікстури.
    """
    await session.execute(
        text(
            "CREATE FUNCTION pg_temp.auth_events_are_broken() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'журнал недоступний'; END; $$ LANGUAGE plpgsql"
        )
    )
    await session.execute(
        text(
            "CREATE TRIGGER auth_events_are_broken BEFORE INSERT ON auth_events "
            "FOR EACH ROW EXECUTE FUNCTION pg_temp.auth_events_are_broken()"
        )
    )
    await session.commit()


async def backdate(session: AsyncSession, event_id: int, *, days: int) -> None:
    """Зсунути подію в минуле — «це сталося `days` днів тому».

    Прямим `UPDATE`, бо `created_at` проставляє `server_default=now()`: інакше
    вік рядка задати нічим. Той самий прийом, що в
    `tests/test_admin_audit.py::test_purge_removes_only_rows_older_than_retention`.
    """
    await session.execute(
        text("UPDATE auth_events SET created_at = :moment WHERE id = :id"),
        {"moment": datetime.now(UTC) - timedelta(days=days), "id": event_id},
    )
    await session.commit()


# ══════════════════════ 1. Кожен тип події справді пишеться ══════════════════════


async def test_registration_is_recorded(client: AsyncClient, db_session: AsyncSession) -> None:
    """Реєстрація лишає подію `register` — головний сигнал мультиакаунтингу."""
    await register_user(client, "newcomer@example.com")

    (event,) = await events(db_session)
    assert event.event_type is AuthEventType.REGISTER
    assert event.email == "newcomer@example.com"
    assert event.user_id == (await get_user(db_session, "newcomer@example.com")).id


async def test_a_successful_login_is_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await create_user_with_tokens(client, "regular@example.com")

    assert await types_recorded(db_session) == [
        AuthEventType.REGISTER,
        AuthEventType.LOGIN_SUCCESS,
    ]
    login = (await events(db_session))[-1]
    assert login.user_id == (await get_user(db_session, "regular@example.com")).id
    assert login.email == "regular@example.com"


async def test_a_restore_is_recorded(client: AsyncClient, db_session: AsyncSession) -> None:
    """Відновлення видаленого акаунта — власний тип події, а не `login_success`."""
    tokens = await create_user_with_tokens(client, "returning@example.com")
    deleted = await client.request(
        "DELETE",
        "/me",
        json={"current_password": DEFAULT_PASSWORD},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert deleted.status_code == 200, deleted.text

    restored = await client.post(
        "/auth/restore", json={"email": "returning@example.com", "password": DEFAULT_PASSWORD}
    )
    assert restored.status_code == 200, restored.text

    assert (await types_recorded(db_session))[-1] is AuthEventType.RESTORE


async def test_both_steps_of_a_two_factor_login_are_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Перший крок входу з 2FA успіхом **не** вважається.

    Вдалий пароль при увімкненому другому факторі — це рівно те становище, у
    якому опиняється зловмисник із витоку паролів, і `login_success` тут
    означав би, що журнал рахує його успішним входом. Успіх пише лише другий
    крок — та сама межа, що й у скиданні лічильника спроб
    (`app/api/routes/auth.py`, коментар у гілці 2FA).
    """
    tokens = await create_user_with_tokens(client, "twofactor@example.com")
    secret, _codes = await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login", json={"email": "twofactor@example.com", "password": DEFAULT_PASSWORD}
    )
    assert first.json()["mfa_required"] is True
    # Після першого кроку в журналі не додалося нічого нового.
    assert await types_recorded(db_session) == [
        AuthEventType.REGISTER,
        AuthEventType.LOGIN_SUCCESS,
    ]

    second = await client.post(
        "/auth/login/mfa",
        json={
            "mfa_token": first.json()["mfa_token"],
            "code": code_for_step(secret, current_step() + 1),
        },
    )
    assert second.status_code == 200, second.text
    assert (await types_recorded(db_session))[-1] is AuthEventType.MFA_SUCCESS


async def test_a_wrong_second_factor_code_is_recorded_separately(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Невірний код — `mfa_failed`, а не `login_failed`.

    Сюди доходить лише той, хто вже пред'явив правильний пароль: це підбір
    **другого** фактора, тобто інша загроза й інша вага в скорингу.
    """
    tokens = await create_user_with_tokens(client, "guessing@example.com")
    await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login", json={"email": "guessing@example.com", "password": DEFAULT_PASSWORD}
    )
    refused = await client.post(
        "/auth/login/mfa", json={"mfa_token": first.json()["mfa_token"], "code": "000000"}
    )
    assert refused.status_code == 401, refused.text

    last = (await events(db_session))[-1]
    assert last.event_type is AuthEventType.MFA_FAILED
    assert last.user_id == (await get_user(db_session, "guessing@example.com")).id


async def test_hitting_the_rate_limit_is_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """429 теж подія — і без неї «ддосять» не видно ніде.

    До перевірки пароля такий запит не доходить узагалі, тож іншого сліду від
    нього не лишається: ні рядка в журналі, ні запису про вхід.
    """
    for _ in range(settings.login_rate_limit_per_ip + 1):
        response = await client.post(
            "/auth/login", json={"email": "flood@example.com", "password": "whatever"}
        )
    assert response.status_code == 429, response.text

    recorded = await types_recorded(db_session)
    assert AuthEventType.RATE_LIMITED in recorded
    last = (await events(db_session))[-1]
    assert last.event_type is AuthEventType.RATE_LIMITED
    assert last.email == "flood@example.com"
    assert last.user_id is None


# ══════════════════ 2. Невдалий вхід — головне джерело сигналу ══════════════════


async def test_a_failed_login_on_an_unknown_email_is_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Рядок є, `user_id` порожній, введена адреса збережена.

    Це половина сенсу таблиці. Якби подія на неіснуючий email не писалася (або
    `user_id` був обов'язковим), із журналу випало б рівно те, заради чого його
    читають, — перебір пошт, — а лишилося б те, що й так відоме з `users`.
    """
    refused = await client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": DEFAULT_PASSWORD}
    )
    assert refused.status_code == 401, refused.text

    (event,) = await events(db_session)
    assert event.event_type is AuthEventType.LOGIN_FAILED
    assert event.user_id is None, "неіснуючому email нема чого приписувати акаунт"
    assert event.email == "nobody@example.com"


async def test_a_wrong_password_on_a_real_account_is_recorded_the_same_way(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Той самий тип події й той самий порожній `user_id`.

    ⚠️ `user_id` не проставляється навіть тоді, коли акаунт існує, і це не
    недогляд: щоб його дізнатися, маршрут мусив би сходити в `users` **до**
    перевірки пароля, і цей запит перетворив би логін на оракула «чи є такий
    акаунт» рівно тим часом відповіді, заради вирівнювання якого
    `_verify_credentials()` хешує фіктивний пароль.
    """
    await register_user(client, "victim@example.com")
    refused = await client.post(
        "/auth/login", json={"email": "victim@example.com", "password": "not-the-password"}
    )
    assert refused.status_code == 401, refused.text

    last = (await events(db_session))[-1]
    assert last.event_type is AuthEventType.LOGIN_FAILED
    assert last.user_id is None
    assert last.email == "victim@example.com"


async def test_the_refusal_stays_uninformative(client: AsyncClient) -> None:
    """⚠️ Відмова на невірний email і на невірний пароль — байт у байт однакова.

    Це властивість маршруту, задокументована в його описі й укрита
    `tests/test_auth.py`; журнал бачить різницю між цими випадками, клієнт — ні,
    і поява запису події не має права цього змінити. Тест повторює перевірку
    тут навмисно: ламає її саме правка **цього** файлу.
    """
    await register_user(client, "known@example.com")

    unknown = await client.post(
        "/auth/login", json={"email": "unknown@example.com", "password": DEFAULT_PASSWORD}
    )
    wrong_password = await client.post(
        "/auth/login", json={"email": "known@example.com", "password": "nope"}
    )

    assert unknown.status_code == wrong_password.status_code == 401
    assert unknown.json() == wrong_password.json()


async def test_a_failed_restore_is_recorded_as_a_failed_login(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Перевірка тут та сама, поверхня перебору та сама — тип події теж."""
    refused = await client.post(
        "/auth/restore", json={"email": "ghost@example.com", "password": DEFAULT_PASSWORD}
    )
    assert refused.status_code == 401, refused.text

    (event,) = await events(db_session)
    assert event.event_type is AuthEventType.LOGIN_FAILED
    assert event.email == "ghost@example.com"


# ═══════════════════════════ 3. IP і user-agent ═══════════════════════════


async def test_the_ip_and_user_agent_are_recorded_as_they_arrived(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/auth/login",
        json={"email": "someone@example.com", "password": DEFAULT_PASSWORD},
        headers={"User-Agent": "Mozilla/5.0 (probe)"},
    )

    (event,) = await events(db_session)
    assert event.ip == DEFAULT_CLIENT_IP
    assert event.user_agent == "Mozilla/5.0 (probe)"


async def test_a_missing_user_agent_is_null_not_a_placeholder(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Порожній заголовок — це `NULL`, а не `"unknown"` і не `""`.

    Підставляти вигадку означало б записати в колонку те, чого не було; а `""`
    і відсутній заголовок — це один факт у двох представленнях, які розійшлися б
    у першому ж `GROUP BY`.
    """
    await client.post(
        "/auth/login",
        json={"email": "quiet@example.com", "password": DEFAULT_PASSWORD},
        headers={"User-Agent": "   "},
    )

    (event,) = await events(db_session)
    assert event.user_agent is None


async def test_a_huge_user_agent_is_trimmed_instead_of_breaking_the_request(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Кілобайтний UA обрізається, а не валить запит.

    Це чужий ввід із заголовка, і його довжину визначає не браузер, а той, хто
    надсилає запит. Якби стелю стерегла БД, подія від найцікавішого нам клієнта
    просто зникала б разом із винятком — тобто рівно тоді, коли вона потрібна.
    """
    monstrous = "U" * 5_000
    refused = await client.post(
        "/auth/login",
        json={"email": "loud@example.com", "password": DEFAULT_PASSWORD},
        headers={"User-Agent": monstrous},
    )
    assert refused.status_code == 401, "запит мусить дійти до звичайної відмови"

    (event,) = await events(db_session)
    assert event.user_agent is not None
    assert len(event.user_agent) == USER_AGENT_MAX_LENGTH
    assert event.user_agent == monstrous[:USER_AGENT_MAX_LENGTH]


async def test_x_forwarded_for_does_not_fake_the_ip(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⚠️ Заголовок від клієнта адресу не підміняє — межа `client_ip()` ціла.

    Якби `X-Forwarded-For` тут читався, весь антифрод обходився б одним рядком
    у запиті: кожна подія приходила б із вигаданої адреси, і щільність за IP —
    єдине, що ця таблиця вміє, — перестала б означати будь-що.
    """
    await client.post(
        "/auth/login",
        json={"email": "spoofer@example.com", "password": DEFAULT_PASSWORD},
        headers={"X-Forwarded-For": "198.51.100.77"},
    )

    (event,) = await events(db_session)
    assert event.ip == DEFAULT_CLIENT_IP


async def test_events_from_two_addresses_are_told_apart(db_session: AsyncSession) -> None:
    """Різні адреси — різні рядки; саме на цьому й тримається весь детект."""
    other_ip = "198.51.100.5"
    app.dependency_overrides[get_session] = lambda: db_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, client=(other_ip, 12345)),
            base_url="http://testserver",
        ) as elsewhere:
            await elsewhere.post(
                "/auth/login", json={"email": "roamer@example.com", "password": DEFAULT_PASSWORD}
            )
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_token_denylist, None)
        app.dependency_overrides.pop(get_rate_limiter, None)

    (event,) = await events(db_session)
    assert event.ip == other_ip


# ════════════ 4. 🔴 Збій запису події НЕ ламає вхід (головне рішення) ════════════


async def test_a_broken_event_write_does_not_break_login(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 ГОЛОВНИЙ ТЕСТ ФАЙЛУ. Вставка події падає — логін усе одно проходить.

    Це рішення, протилежне до `admin_audit_log`: там збій запису журналу валить
    саму дію, бо незапротокольованої адміністративної дії існувати не повинно.
    Тут навпаки — журнал антифроду, який лягає разом із логіном, перетворює
    захист від відмови в обслуговуванні на саму відмову в обслуговуванні.

    ⚠️ **Ламається сама вставка, а не сервіс цілком, і не «якийсь виклик по
    дорозі».** Так перевіряються обидві половини рішення одразу: fail-open
    стоїть **усередині** `record_auth_event()` (а не тримається на тому, що
    маршрут обгорнув виклик `try`), і збій локалізований savepoint-ом — після
    нього маршрут іде далі по **живій** сесії й спокійно читає `user.id` у
    `issue_tokens()`. Без savepoint цей тест червоний: `rollback()` прострочив
    би об'єкт користувача, і ліниве довантаження впало б уже в видачі токенів.
    """
    await register_user(client, "resilient@example.com")
    await break_auth_events_inserts(db_session)

    response = await client.post(
        "/auth/login", json={"email": "resilient@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 200, response.text
    assert response.json()["mfa_required"] is False
    assert response.json()["access_token"], "токени видані, попри мертвий журнал"


async def test_a_broken_event_write_does_not_break_registration(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Те саме для реєстрації — другої точки, де подія пишеться після дії.

    Реєстрація дорожча за логін: акаунт уже створений і закомічений власною
    транзакцією `auth.register()`. Якби подія валила маршрут тут, людина
    отримала б 500 на вже створений акаунт і не змогла б зареєструватися вдруге
    (адреса зайнята) — найгірший із можливих наслідків збою телеметрії.
    """
    await break_auth_events_inserts(db_session)

    response = await client.post(
        "/auth/register", json={"email": "undeterred@example.com", "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 201, response.text


async def test_record_auth_event_swallows_the_failure_and_reports_it(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сервіс повертає `False`, а не кидає: fail-open живе саме тут.

    Викликач має право знати, що запису не сталося (наприклад, щоб порахувати
    це в метриках), і не має бути зобов'язаним це обробляти.
    """

    class FakeRequest:
        client = None
        headers: ClassVar[dict[str, str]] = {}

    async def exploding_commit(self: AsyncSession) -> None:
        raise OperationalError("statement", {}, Exception("з'єднання померло"))

    monkeypatch.setattr(AsyncSession, "commit", exploding_commit)
    written = await record_auth_event(
        db_session,
        FakeRequest(),  # type: ignore[arg-type]
        AuthEventType.LOGIN_FAILED,
        email="whoever@example.com",
    )
    assert written is False


async def test_an_unknown_client_is_recorded_as_the_placeholder(db_session: AsyncSession) -> None:
    """⚠️ Ось чому `ip` — це `String`, а не `INET`.

    `client_ip()` віддає плейсхолдер `"unknown"` там, де `request.client`
    порожній, і в колонку типу `INET` такий рядок не влізе: подія з невідомим
    джерелом перетворилася б на **втрачену** подію.
    """

    class ClientlessRequest:
        client = None
        headers: ClassVar[dict[str, str]] = {}

    written = await record_auth_event(
        db_session,
        ClientlessRequest(),  # type: ignore[arg-type]
        AuthEventType.LOGIN_FAILED,
        email="socket@example.com",
    )
    assert written is True

    (event,) = await events(db_session)
    assert event.ip == "unknown"


# ═══════════════════════ 5. Рядок переживає акаунт ═══════════════════════


async def test_deleting_a_user_nulls_the_link_instead_of_the_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`ON DELETE SET NULL`: подія лишається, зв'язок обнуляється.

    `CASCADE` означав би, що зловмисник стирає власні сліди, видаливши акаунт, —
    тобто рівно в тому випадку, заради якого журнал і заводили. Рядок після
    цього лишається корисним: IP, user-agent, час і введений email на місці.
    """
    await create_user_with_tokens(client, "shortlived@example.com")
    user = await get_user(db_session, "shortlived@example.com")

    await db_session.execute(delete(User).where(User.id == user.id))
    await db_session.commit()

    rows = await events(db_session)
    assert len(rows) == 2, "події зникли разом з акаунтом — це CASCADE, а не SET NULL"
    assert all(event.user_id is None for event in rows)
    assert {event.email for event in rows} == {"shortlived@example.com"}
    assert all(event.ip == DEFAULT_CLIENT_IP for event in rows)


# ═══════════════════ 6. Читальні хелпери (для скорингу) ═══════════════════


async def test_events_from_ip_returns_only_the_window(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Вікно відрізає старе, порядок — від найдавнішого до найсвіжішого."""
    await create_user_with_tokens(client, "windowed@example.com")
    rows = await events(db_session)
    await backdate(db_session, rows[0].id, days=10)

    recent = await events_from_ip(db_session, DEFAULT_CLIENT_IP, window=timedelta(days=1))
    assert [event.event_type for event in recent] == [AuthEventType.LOGIN_SUCCESS]

    everything = await events_from_ip(db_session, DEFAULT_CLIENT_IP, window=timedelta(days=30))
    assert [event.event_type for event in everything] == [
        AuthEventType.REGISTER,
        AuthEventType.LOGIN_SUCCESS,
    ]


async def test_events_from_ip_can_narrow_to_one_type(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Саме та форма, якою скоринг рахуватиме реєстрації з однієї адреси."""
    await create_user_with_tokens(client, "counted@example.com")

    registrations = await events_from_ip(
        db_session,
        DEFAULT_CLIENT_IP,
        window=timedelta(days=1),
        event_type=AuthEventType.REGISTER,
    )
    assert len(registrations) == 1


async def test_events_for_user_skips_rows_without_an_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Подія на неіснуючий email жодному акаунту не належить — і не має.

    Шукають її за адресою (`events_from_ip`), а не за користувачем.
    """
    await create_user_with_tokens(client, "owner@example.com")
    await client.post("/auth/login", json={"email": "nobody@example.com", "password": "nope"})

    user = await get_user(db_session, "owner@example.com")
    mine = await events_for_user(db_session, user.id, window=timedelta(days=1))
    assert [event.event_type for event in mine] == [
        AuthEventType.REGISTER,
        AuthEventType.LOGIN_SUCCESS,
    ]


async def test_count_events_counts_by_type_and_optionally_by_ip(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Обидва сценарії власника — це один виклик із різними аргументами."""
    await register_user(client, "one@example.com")
    await register_user(client, "two@example.com")

    everywhere = await count_events(
        db_session, event_type=AuthEventType.REGISTER, window=timedelta(days=1)
    )
    from_here = await count_events(
        db_session,
        event_type=AuthEventType.REGISTER,
        window=timedelta(days=1),
        ip=DEFAULT_CLIENT_IP,
    )
    from_elsewhere = await count_events(
        db_session,
        event_type=AuthEventType.REGISTER,
        window=timedelta(days=1),
        ip="198.51.100.99",
    )

    assert everywhere == from_here == 2
    assert from_elsewhere == 0


# ═════════════════════════ 7. Прибирання (90 днів) ═════════════════════════


async def test_purge_removes_only_rows_older_than_retention(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await create_user_with_tokens(client, "aging@example.com")
    stale, fresh = await events(db_session)
    await backdate(db_session, stale.id, days=100)

    purged = await purge_old_auth_events(db_session, retention_days=90)

    assert purged == 1
    remaining = await events(db_session)
    assert [event.id for event in remaining] == [fresh.id]


async def test_purge_keeps_a_row_that_is_exactly_within_retention(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Межа включна з боку живих: 89 днів — це ще не «старше за 90»."""
    await register_user(client, "borderline@example.com")
    (event,) = await events(db_session)
    await backdate(db_session, event.id, days=89)

    assert await purge_old_auth_events(db_session, retention_days=90) == 0
    assert len(await events(db_session)) == 1


async def test_purge_skips_nonpositive_retention(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⚠️ Нуль у конфізі — це майже напевно помилка, а не «стерти все».

    Те саме рішення, що в `purge_poll_runs()` і `purge_admin_audit_log()`:
    протлумачити збій налаштування як команду знести журнал антифроду цілком —
    найдорожча з можливих інтерпретацій.
    """
    await register_user(client, "safe@example.com")
    (event,) = await events(db_session)
    await backdate(db_session, event.id, days=1000)

    assert await purge_old_auth_events(db_session, retention_days=0) == 0
    assert await purge_old_auth_events(db_session, retention_days=-5) == 0
    assert len(await events(db_session)) == 1


async def test_the_default_retention_is_ninety_days() -> None:
    """🔴 90, а не 365 як у журналі адмінських дій, — і це рішення власника.

    Тут лежать сирі IP користувачів, тобто персональні дані людей, які нічого
    не зробили; коротший строк є платою за рішення зберігати їх не хешем.
    """
    assert settings.auth_event_retention_days == 90
