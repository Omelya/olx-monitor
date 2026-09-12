"""Антифрод: доступ, чотири сигнали, кластери, приватність і вартість запиту.

П'ять груп тверджень, і кожна закриває свій клас помилки.

**Доступ.** Хто проходить у перелік підозрюваних і чи однакові відмови. Те
саме правило, що в `test_admin_users.py`: різниця у відповідях розповідає
сторонньому про його власний рівень доступу.

🔴 **Сигнали — і ЗАВЖДИ з від'ємним прикладом.** На кожен сигнал тут два
тести: що він ловить те, що мусить, і що чесний користувач у перелік **не
потрапляє**. Друге важливіше за перше. Хибне спрацювання цього інструмента
коштує людині акаунта, і жоден із чотирьох сигналів не має однозначного
тлумачення: спільний IP — це NAT, гуртожиток і сім'я, сплеск відмов — це
зламаний клієнт або взагалі **жертва** чужого перебору. Тест, який перевіряє
лише спрацювання, зелений і на детекторі, що позначає всіх.

**Хибні спрацювання нормалізації.** Окремий тест на те, що dot-trick НЕ діє
на домені, де його не існує. Це головна пастка модуля: `i.van@company.com` і
`ivan@company.com` — дві різні людини, і зведення їх в один «кластер»
виглядало б переконливо саме тому, що є вигадкою.

**Стійкість.** Порожня таблиця й невалідні адреси дають відповідь, а не
падіння. Адмінський екран не має права падати через форму запису телеметрії.

**Вартість.** `auth_events` — найбільша таблиця сервісу, тож кількість
запитів перевіряється лічильником: маршрут із підзапитом на рядок віддав би
ті самі числа, тобто твердженням про результат N+1 не ловиться.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import AuthEvent, AuthEventType, Filter, User
from app.models.user import Role
from app.services.antifraud import (
    SIGNAL_ABUSE_BURST,
    SIGNAL_EMAIL_ALIAS,
    SIGNAL_REGISTRATION_BURST,
    SIGNAL_SHARED_IP,
    build_clusters,
    normalized_email,
    score_suspicious,
    subnet_key,
)
from tests.conftest import (
    QueryCounter,
    auth_headers,
    count_queries,
    create_user_with_tokens,
    error_code,
)
from tests.test_admin_access import set_role
from tests.test_admin_users import add_users, make_actor

#: Точка відліку. Усі події засіваються відносно неї, і вона ж передається в
#: `score_suspicious(now=...)`: інакше «за добу» залежало б від годинника
#: машини, і тест на межі вікна був би флаком.
#:
#: 🔴 **Прив'язана до реального годинника, а не до календарної дати.** Раніше
#: тут стояв літерал `datetime(2026, 9, 7, 12, 0)` — день, коли файл написали.
#: Сигнали антифроду міряють **вікно в минуле** (дефолт — доба), тож такий
#: анкер старіє: через добу після коміту засіяні події опиняються за межею
#: вікна. Тестам, які кличуть `score_suspicious(now=NOW)`, було байдуже — вони
#: рухали межу разом з анкером і лишалися зеленими. Але **маршрут**
#: `GET /admin/suspicious` параметра `now` не має й не повинен мати: він
#: рахує від справжнього «зараз». Тому два тести, які ходять через HTTP
#: (`test_suspicious_payload_never_leaks_secrets_or_content` і
#: `test_every_row_carries_its_reasons`), були зеленими рівно добу й потім
#: назавжди червоніли на порожньому `items` — це виглядало як баг антифроду,
#: хоча код скорингу коректний.
#:
#: Обрізання до цілої години лишає анкер сталим у межах прогону (сусідні
#: виклики не розходяться на мілісекунди), а `- 1 година` тримає всі події,
#: засіяні з дефолтним `ago`, строго в минулому — навіть якщо годинник
#: контейнера трохи попереду годинника бази.
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


async def seed_events(
    session: AsyncSession,
    *,
    ip: str,
    event_type: AuthEventType,
    count: int = 1,
    user: User | None = None,
    email: str | None = None,
    ago: timedelta = timedelta(minutes=5),
) -> None:
    """Насипати подій прямо в таблицю — повз HTTP і повз `record_auth_event`.

    Через маршрути `/auth/*` тут не можна з двох причин, і обидві принципові.
    По-перше, реєстрація обмежена п'ятьма спробами з адреси на годину, а цей
    тест сіє десятки подій з однієї адреси — саме в цьому й сенс сигналу.
    По-друге, `client_ip()` у тестовому клієнті завжди віддає той самий рядок,
    тобто **різних адрес через HTTP не буває взагалі**, а весь модуль
    побудований на різниці між ними.
    """
    session.add_all(
        [
            AuthEvent(
                event_type=event_type,
                user_id=None if user is None else user.id,
                email=email if email is not None else (None if user is None else user.email),
                ip=ip,
                user_agent="pytest",
                created_at=NOW - ago,
            )
            for _ in range(count)
        ]
    )
    await session.commit()


async def suspicious_ids(session: AsyncSession, **kwargs: object) -> list[int]:
    """Ідентифікатори акаунтів у переліку, у порядку скорингу."""
    page = await score_suspicious(session, now=NOW, **kwargs)  # type: ignore[arg-type]
    return [item.user.id for item in page.items]


def selects(counter: QueryCounter) -> int:
    """Скільки **справжніх** запитів зробив код — без `SAVEPOINT`/`RELEASE`.

    🔴 Лічильник з `conftest.py` рахує геть усі оператори, і в його докстрінгу
    сказано, що стала домішка `SAVEPOINT` скорочується при порівнянні двох
    цифр. Тут вона **не стала**: обидва блоки `with` міряють той самий код, але
    транзакційна обв'язка навколо них різна (перший іде одразу після `commit()`
    від засівання, другий — ні), тож у сирі цифри домішується зайвий
    `SAVEPOINT`, який до вартості скорингу стосунку не має.

    Фільтр тут, а не в `conftest.py`, навмисно: сусідні тести покладаються на
    поточну поведінку лічильника, і міняти спільний хелпер заради одного файлу —
    це полагодити своє й непомітно зрушити чуже.
    """
    return sum(
        1 for statement in counter.statements if statement.lstrip().upper().startswith("SELECT")
    )


async def signal_codes(session: AsyncSession, user_id: int) -> set[str]:
    """Коди сигналів, що спрацювали для одного акаунта."""
    page = await score_suspicious(session, now=NOW, limit=100)
    for item in page.items:
        if item.user.id == user_id:
            return {hit.code for hit in item.signals}
    return set()


# ──────────────────────────────── доступ ──────────────────────────────────


async def test_moderator_and_superadmin_both_see_the_list(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Обидві адмінські ролі проходять: це читання метрик, а не дія."""
    for email, role in (
        ("sus-mod@example.com", Role.MODERATOR),
        ("sus-super@example.com", Role.SUPERADMIN),
    ):
        tokens = await make_actor(client, db_session, email, role)
        response = await client.get(
            "/admin/suspicious", headers=auth_headers(tokens["access_token"])
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []


async def test_plain_user_is_refused(client: AsyncClient, db_session: AsyncSession) -> None:
    """Звичайному користувачеві — `403 admin_required`, і нічого більше."""
    tokens = await create_user_with_tokens(client, "sus-plain@example.com")
    response = await client.get("/admin/suspicious", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_required"


async def test_admin_without_mfa_is_refused(client: AsyncClient, db_session: AsyncSession) -> None:
    """🔴 Адмін без другого фактора не проходить — гейт усередині `ModeratorUser`.

    Окремим тестом, хоч жодного рядка про 2FA в маршруті немає: саме тому й
    потрібен — він стереже те, що маршрут отримує **у спадок**, а не те, що в
    ньому написано. Прибрати `ModeratorUser` із сигнатури можна не помітивши,
    і без цього тесту наслідок був би тихим.
    """
    tokens = await create_user_with_tokens(client, "sus-nomfa@example.com")
    await set_role(db_session, "sus-nomfa@example.com", Role.MODERATOR, with_mfa=False)
    response = await client.get("/admin/suspicious", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_mfa_required"


async def test_anonymous_is_refused(client: AsyncClient) -> None:
    response = await client.get("/admin/suspicious")
    assert response.status_code == 401, response.text


# ─────────────── А. Спільний IP / підмережа (+ від'ємний) ─────────────────


async def test_shared_subnet_is_detected(db_session: AsyncSession) -> None:
    """Три акаунти з однієї /24 — сигнал є, і в поясненні названа сама підмережа."""
    users = await add_users(db_session, "ip-a@corp.test", "ip-b@corp.test", "ip-c@corp.test")
    for index, user in enumerate(users):
        # Різні адреси в межах однієї /24 — саме той випадок, заради якого IP і
        # зберігається сирим: рівність адрес тут не спрацювала б.
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 7}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    assert {item.user.id for item in page.items} == {user.id for user in users}

    hit = next(hit for hit in page.items[0].signals if hit.code == SIGNAL_SHARED_IP)
    assert hit.evidence["subnet"] == "203.0.113.0/24"
    assert hit.evidence["accounts"] == 3
    # 🔴 Пояснення мусить нести й межу сигналу, а не лише цифру: адмін, який
    # не побачить слова «гуртожиток», забанить гуртожиток.
    assert "203.0.113.0/24" in hit.detail
    assert "гуртожиток" in hit.detail


async def test_two_accounts_from_one_ip_are_not_suspicious(db_session: AsyncSession) -> None:
    """🔴 Від'ємний приклад: двоє з одного IP — це типова сім'я, а не фрод.

    Найважливіший тест групи. Поріг у два перетворив би перелік на список
    подружжів, і саме тому він дорівнює трьом.
    """
    users = await add_users(db_session, "family-1@corp.test", "family-2@corp.test")
    for user in users:
        await seed_events(
            db_session, ip="198.51.100.10", event_type=AuthEventType.LOGIN_SUCCESS, user=user
        )

    assert await suspicious_ids(db_session) == []


async def test_accounts_from_different_subnets_are_not_suspicious(
    db_session: AsyncSession,
) -> None:
    """Троє з трьох різних мереж — жодного зв'язку, жодного сигналу."""
    users = await add_users(db_session, "far-1@corp.test", "far-2@corp.test", "far-3@corp.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.{index + 1}.5",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    assert await suspicious_ids(db_session) == []


# ─────────────── Б. Нормалізація пошти (+ від'ємний) ─────────────────────


async def test_plus_alias_accounts_are_clustered(db_session: AsyncSession) -> None:
    """`+alias` зводиться до однієї скриньки — найсильніший сигнал переліку."""
    users = await add_users(db_session, "ivan+shop@gmail.com", "ivan+work@gmail.com")
    for user in users:
        await seed_events(
            db_session, ip="192.0.2.1", event_type=AuthEventType.LOGIN_SUCCESS, user=user
        )

    assert SIGNAL_EMAIL_ALIAS in await signal_codes(db_session, users[0].id)


async def test_dot_trick_works_on_gmail(db_session: AsyncSession) -> None:
    """`i.van@gmail.com` і `ivan@gmail.com` — одна скринька, бо це Gmail."""
    users = await add_users(db_session, "i.van@gmail.com", "ivan@gmail.com")
    for user in users:
        await seed_events(
            db_session, ip="192.0.2.2", event_type=AuthEventType.LOGIN_SUCCESS, user=user
        )

    hits = await signal_codes(db_session, users[0].id)
    assert SIGNAL_EMAIL_ALIAS in hits


async def test_dot_trick_does_not_fire_on_a_domain_where_it_does_not_apply(
    db_session: AsyncSession,
) -> None:
    """🔴 ГОЛОВНИЙ ТЕСТ ПРОТИ ХИБНИХ СПРАЦЮВАНЬ.

    На власному домені крапка в локальній частині **значуща**: `i.van@` та
    `ivan@` — дві різні скриньки двох різних людей (RFC 5321 віддає тлумачення
    локальної частини приймаючому серверу). Якби нормалізація знімала крапки
    скрізь, сюди потрапили б однофамільці на корпоративній пошті — і виглядало
    б це переконливо, бо збіг справжній, а висновок вигаданий.

    Адреси навмисно з різних мереж: інакше тест міг би стати зеленим від того,
    що не спрацював сигнал спільного IP, а не від того, що не спрацювала
    нормалізація.
    """
    users = await add_users(db_session, "i.van@company.test", "ivan@company.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.{index + 20}.9",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    assert await suspicious_ids(db_session) == [], "крапки згорнуто на домені, де dot-trick не діє"


def test_normalized_email_rules() -> None:
    """Правила нормалізації точково — щоб межа була закріплена, а не мовчазна."""
    assert normalized_email("i.van+shop@gmail.com") == "ivan@gmail.com"
    assert normalized_email("IVAN@GoogleMail.com") == "ivan@googlemail.com"
    # 🔴 Крапки на чужому домені лишаються на місці.
    assert normalized_email("i.van@company.test") == "i.van@company.test"
    # `+alias` знімається ширше — його підтримує майже будь-який сервер.
    assert normalized_email("i.van+1@company.test") == "i.van@company.test"
    # Сміття не має ні згортатися, ні валити виклик.
    assert normalized_email("не-пошта") is None
    assert normalized_email("") is None
    assert normalized_email(None) is None
    assert normalized_email("+only@gmail.com") is None


# ─────────────── В. Сплеск реєстрацій (+ від'ємний) ──────────────────────


async def test_registration_burst_is_detected(db_session: AsyncSession) -> None:
    """Три реєстрації з однієї підмережі за вікно — сигнал є з цифрою в поясненні."""
    users = await add_users(
        db_session, "burst-1@corp.test", "burst-2@corp.test", "burst-3@corp.test"
    )
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 40}",
            event_type=AuthEventType.REGISTER,
            user=user,
        )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    hit = next(hit for hit in page.items[0].signals if hit.code == SIGNAL_REGISTRATION_BURST)
    assert hit.evidence["registrations"] == 3
    assert "3 реєстрацій" in hit.detail


async def test_a_single_honest_registration_is_not_a_burst(db_session: AsyncSession) -> None:
    """Від'ємний приклад: одна реєстрація — це просто новий користувач."""
    (user,) = await add_users(db_session, "honest-newcomer@corp.test")
    await seed_events(db_session, ip="198.51.100.77", event_type=AuthEventType.REGISTER, user=user)

    assert await suspicious_ids(db_session) == []


# ─────────────── Г. Сплеск відмов / 429 (+ від'ємний) ────────────────────


async def test_rate_limited_burst_is_detected(db_session: AsyncSession) -> None:
    """🔴 Сплеск 429 — це і є «спроби ддосити», і джерело саме `rate_limited`.

    Тип події перевірено кодом, а не припущенням: `RATE_LIMITED` пишеться в
    `app/api/routes/auth.py` (обгортка `_guard`) на кожне спрацювання ліміту.
    """
    (user,) = await add_users(db_session, "ddos-source@corp.test")
    await seed_events(
        db_session,
        ip="203.0.113.200",
        event_type=AuthEventType.RATE_LIMITED,
        user=user,
        count=settings.antifraud_abuse_burst,
    )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    hit = next(hit for hit in page.items[0].signals if hit.code == SIGNAL_ABUSE_BURST)
    assert hit.evidence["failures"] == settings.antifraud_abuse_burst
    # Межа сигналу названа: сплеск може бути спрямований НА акаунт, а не від нього.
    assert "жертва" in hit.detail.lower()


async def test_failed_logins_also_count_as_abuse(db_session: AsyncSession) -> None:
    """`login_failed` іде в той самий сигнал: перебір до спрацювання ліміту."""
    (user,) = await add_users(db_session, "bruteforced@corp.test")
    await seed_events(
        db_session,
        ip="203.0.113.201",
        event_type=AuthEventType.LOGIN_FAILED,
        user=user,
        count=settings.antifraud_abuse_burst,
    )

    assert SIGNAL_ABUSE_BURST in await signal_codes(db_session, user.id)


async def test_a_few_failed_logins_are_not_abuse(db_session: AsyncSession) -> None:
    """Від'ємний приклад: людина, яка тричі забула пароль, — не атака."""
    (user,) = await add_users(db_session, "forgetful@corp.test")
    await seed_events(
        db_session,
        ip="198.51.100.55",
        event_type=AuthEventType.LOGIN_FAILED,
        user=user,
        count=3,
    )

    assert await suspicious_ids(db_session) == []


async def test_abuse_signal_is_counted_once_per_account(db_session: AsyncSession) -> None:
    """🔴 Сплеск відмов додає вагу РАЗ, навіть якщо гучних адрес кілька.

    Сценарій тут — не зловмисник, а **сторонній свідок**. Двоє шумних акаунтів
    влаштували сплеск кожен зі своєї адреси; третій просто заходив із обох
    (NAT провайдера, офіс, кав'ярня) і має по одному невдалому входу на кожній.

    Порахувавши сигнал за кожною адресою окремо, скоринг ставив би цьому
    сторонньому **подвійну** вагу — тобто рівно вдвічі вищий скор, ніж у тих,
    хто справді створив сплеск. Це не просто зайве число: воно піднімає
    найслабше свідчення на вершину переліку, куди адміністратор дивиться
    першим. Явище одне — «з цих адрес ломляться», — і вага за нього одна.
    """
    victim, noisy_one, noisy_two = await add_users(
        db_session, "bystander@corp.test", "noisy-1@corp.test", "noisy-2@corp.test"
    )
    # ⚠️ Адреси навмисно з РІЗНИХ /24: у межах однієї вони злилися б в один
    # рядок згортки, і тест був би зеленим, нічого не перевіряючи.
    addresses = ("198.51.100.150", "192.0.2.150")
    for user, ip in zip((noisy_one, noisy_two), addresses, strict=True):
        await seed_events(
            db_session,
            ip=ip,
            event_type=AuthEventType.RATE_LIMITED,
            user=user,
            count=settings.antifraud_abuse_burst,
        )
    for ip in addresses:
        await seed_events(db_session, ip=ip, event_type=AuthEventType.LOGIN_FAILED, user=victim)

    page = await score_suspicious(db_session, now=NOW, limit=100)
    rows = {item.user.id: item for item in page.items}

    bystander = rows[victim.id]
    abuse_hits = [hit for hit in bystander.signals if hit.code == SIGNAL_ABUSE_BURST]
    assert len(abuse_hits) == 1, f"сигнал порахований {len(abuse_hits)} разів: {abuse_hits}"

    # І головне твердження: сторонній НЕ обганяє тих, хто справді шумів.
    assert bystander.score <= rows[noisy_one.id].score, "сторонній свідок обігнав джерело сплеску"


# ─────────────────────── стійкість і межі вікна ──────────────────────────


async def test_empty_event_table_gives_an_empty_page(db_session: AsyncSession) -> None:
    """🔴 Порожня таблиця — порожній перелік, а не падіння.

    Ваги тут **сумуються**, а не усереднюються, тож нульового знаменника в
    модулі немає в принципі. Тест закріплює саме це: перша ж спроба замінити
    суму на «частку від середнього по вікну» впаде тут, на новому сервісі.
    """
    page = await score_suspicious(db_session, now=NOW)
    assert page.items == []
    assert page.total == 0
    assert page.has_more is False


async def test_unknown_and_invalid_ips_never_break_or_signal(db_session: AsyncSession) -> None:
    """⚠️ Плейсхолдер `unknown` і сміття від проксі: ні сигналу, ні винятку.

    Три акаунти з `unknown` — це формально «одна адреса», і наївний розбір дав
    би тут кластер із трьох. Але «всі, кого не видно» — не мережа, і сигнал з
    цього робити не можна.
    """
    users = await add_users(db_session, "unk-1@corp.test", "unk-2@corp.test", "unk-3@corp.test")
    for user in users:
        await seed_events(
            db_session, ip="unknown", event_type=AuthEventType.LOGIN_SUCCESS, user=user
        )
    # І окремо — рядок, який просто не є адресою.
    (garbage_user,) = await add_users(db_session, "garbage-ip@corp.test")
    await seed_events(
        db_session, ip="not-an-ip", event_type=AuthEventType.LOGIN_SUCCESS, user=garbage_user
    )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    assert page.items == []


def test_subnet_key_rules() -> None:
    """Розбір адрес точково — включно з тим, що НЕ адреса."""
    assert subnet_key("203.0.113.7") == "203.0.113.0/24"
    # IPv6 згортається в /64 — один сегмент одного клієнта (RFC 4291).
    assert subnet_key("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64"
    assert subnet_key("unknown") is None
    assert subnet_key("not-an-ip") is None
    assert subnet_key("") is None
    assert subnet_key(None) is None


async def test_events_older_than_the_window_are_ignored(db_session: AsyncSession) -> None:
    """Події за межею вікна не рахуються — інакше сигнал «сплеск» не був би сплеском."""
    users = await add_users(db_session, "old-1@corp.test", "old-2@corp.test", "old-3@corp.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 60}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
            ago=timedelta(hours=30),  # за межею доби
        )

    assert await suspicious_ids(db_session, window_hours=24) == []
    # А ширшим вікном ті самі події видно — отже, справа саме у вікні, а не в
    # тому, що сигнал не спрацював би взагалі.
    assert len(await suspicious_ids(db_session, window_hours=48, limit=100)) == 3


async def test_window_is_capped_and_reported_back(db_session: AsyncSession) -> None:
    """Вікно підрізається стелею, і відповідь несе **фактичне** число."""
    page = await score_suspicious(db_session, now=NOW, window_hours=100_000)
    assert page.window_hours == settings.antifraud_max_window_hours


# ─────────────────────────────── кластери ─────────────────────────────────


async def test_cluster_collects_accounts_sharing_a_key(db_session: AsyncSession) -> None:
    """Кластер — це акаунти зі спільним ключем, і він симетричний."""
    users = await add_users(db_session, "cl-1@corp.test", "cl-2@corp.test", "cl-3@corp.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 80}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    expected = {user.id for user in users}
    for item in page.items:
        assert set(item.cluster) == expected
        assert item.cluster_size == 3


async def test_cluster_is_capped_but_reports_its_real_size(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Розмір кластера обмежений, але `cluster_size` каже правду.

    Підмережа провайдера може містити тисячі акаунтів; вивалити їх усі —
    означає віддати мегабайти там, де потрібні приклади й масштаб. Але
    обрізаний перелік **без** повного числа збрехав би: адміністратор побачив
    би трьох замість тисячі й вирішив, що це дрібниця.
    """
    monkeypatch.setattr(settings, "antifraud_max_cluster_size", 2)
    users = await add_users(
        db_session, "cap-1@corp.test", "cap-2@corp.test", "cap-3@corp.test", "cap-4@corp.test"
    )
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 100}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    for item in page.items:
        assert len(item.cluster) == 2, "кластер не обрізано"
        assert item.cluster_size == 4, "повний розмір кластера загублено"


def test_clusters_are_direct_links_only() -> None:
    """Транзитивного замикання немає — і це закріплено, а не випадково.

    Ланцюжок A—B (мережа 1) і B—C (мережа 2) дає два кластери, а не один із
    трьох. Тест стереже саме межу: перша ж спроба «покращити» це до обходу
    зв'язного компонента злила б на спільних підмережах пів бази в один
    «кластер» (розбір — у докстрінгу `build_clusters`).
    """
    clusters = build_clusters(
        subnet_accounts={"net-1": {1, 2}, "net-2": {2, 3}},
        email_groups={},
        min_shared_ip=2,
        min_email_alias=2,
    )
    assert clusters[1] == {1, 2}
    assert clusters[3] == {2, 3}
    # B бачить обидві свої групи, але A і C між собою не пов'язані.
    assert clusters[2] == {1, 2, 3}
    assert 3 not in clusters[1]


# ─────────────────────────── сортування й сторінки ────────────────────────


async def test_higher_score_comes_first(db_session: AsyncSession) -> None:
    """Сортування за вагою сигналу: найгучніше згори.

    Слабкий сигнал (спільний IP) не має обганяти сильний (спільна скринька) —
    інакше адміністратор починав би розбір із NAT провайдера.
    """
    weak = await add_users(db_session, "weak-1@corp.test", "weak-2@corp.test", "weak-3@corp.test")
    for index, user in enumerate(weak):
        await seed_events(
            db_session,
            ip=f"198.51.100.{index + 1}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )
    strong = await add_users(db_session, "petro+a@gmail.com", "petro+b@gmail.com")
    for index, user in enumerate(strong):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 150}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    page = await score_suspicious(db_session, now=NOW, limit=100)
    top = {item.user.id for item in page.items[:2]}
    assert top == {user.id for user in strong}
    assert page.items[0].score > page.items[-1].score


async def test_paging_does_not_lose_or_repeat_rows(db_session: AsyncSession) -> None:
    """Сторінки не перетинаються: скор у багатьох рядків однаковий, тому потрібен
    сталий другий ключ сортування."""
    users = await add_users(db_session, *(f"page-{index}@corp.test" for index in range(6)))
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 170}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    first = await suspicious_ids(db_session, limit=3, offset=0)
    second = await suspicious_ids(db_session, limit=3, offset=3)
    assert len(first) == len(second) == 3
    assert set(first).isdisjoint(second)
    assert set(first) | set(second) == {user.id for user in users}


# ──────────────────────────── вартість запиту ─────────────────────────────


async def test_query_count_does_not_depend_on_page_size_or_events(
    db_session: AsyncSession,
) -> None:
    """🔴 Кількість SQL-запитів стала — не залежить ні від сторінки, ні від подій.

    Головна вимога до модуля: `auth_events` росте з кожним логіном, тобто це
    найбільша таблиця сервісу. Маршрут із підзапитом на рядок віддав би ті самі
    числа, тож твердженням про результат N+1 не ловиться — ловиться лише
    лічильником.
    """
    users = await add_users(db_session, *(f"cost-{index}@corp.test" for index in range(8)))
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 190}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
            count=5,
        )

    with count_queries(db_session) as small:
        await score_suspicious(db_session, now=NOW, limit=1)
    with count_queries(db_session) as large:
        await score_suspicious(db_session, now=NOW, limit=100)
    assert selects(small) == selects(large), "кількість запитів залежить від розміру сторінки"

    # А тепер удесятеро більше подій у тому самому вікні — і та сама ціна.
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 190}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
            count=50,
        )
    with count_queries(db_session) as noisy:
        await score_suspicious(db_session, now=NOW, limit=100)
    assert selects(noisy) == selects(large), "кількість запитів залежить від кількості подій"

    # І абсолютне число — щоб тест ловив не лише «стало однаково», а й «стало
    # однаково погано»: рівність двох великих цифр теж була б зеленою.
    assert selects(large) == 3, f"скоринг зробив {selects(large)} запитів замість трьох"


async def test_route_query_count_is_flat(client: AsyncClient, db_session: AsyncSession) -> None:
    """Те саме через HTTP: гейти й серіалізація не додають запиту на рядок."""
    tokens = await make_actor(client, db_session, "cost-admin@example.com", Role.MODERATOR)
    headers = auth_headers(tokens["access_token"])
    users = await add_users(db_session, *(f"http-cost-{index}@corp.test" for index in range(6)))
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 210}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    # ⚠️ Прогрівальний запит — і без нього тест був би неправдою. Тест ділить
    # сесію із застосунком, тож ПЕРШИЙ запит додатково вантажить у identity map
    # самого адміністратора (гейт `ModeratorUser`), а другий бере його вже з
    # пам'яті сесії. Ця різниця в один `SELECT` не має стосунку ні до розміру
    # сторінки, ні до скорингу, але лягла б рівно в те місце, яке тест міряє.
    assert (await client.get("/admin/suspicious", headers=headers)).status_code == 200

    with count_queries(db_session) as small:
        assert (
            await client.get("/admin/suspicious", headers=headers, params={"limit": 1})
        ).status_code == 200
    with count_queries(db_session) as large:
        assert (
            await client.get("/admin/suspicious", headers=headers, params={"limit": 100})
        ).status_code == 200
    assert selects(small) == selects(large)


# ─────────────────────────────── приватність ──────────────────────────────


async def test_suspicious_payload_never_leaks_secrets_or_content(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Ні секретів, ні вмісту чужих даних — та сама перевірка, що в хвилі 3.

    Шукається **в тексті серіалізованої відповіді**, а не в переліку полів
    схеми: перелік звіряє вже вирішене, а пошук по тексту ловить і поле,
    додане завтра, і вкладений `model_dump()` моделі.

    ⚠️ IP при цьому в переліку дозволених: без адреси пояснення не має сенсу,
    і це єдиний виняток — саме заради нього власник і дозволив зберігати IP.
    """
    tokens = await make_actor(client, db_session, "sus-leak-admin@example.com", Role.MODERATOR)
    users = await add_users(db_session, "leak-a@corp.test", "leak-b@corp.test", "leak-c@corp.test")
    secret_name = "НАЙТАЄМНІШИЙ-ФІЛЬТР"
    db_session.add(
        Filter(
            user_id=users[0].id,
            name=secret_name,
            params={"query": "СЕКРЕТНИЙ-ЗАПИТ"},
            check_interval_seconds=300,
        )
    )
    await db_session.commit()
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 230}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    response = await client.get(
        "/admin/suspicious", headers=auth_headers(tokens["access_token"]), params={"limit": 100}
    )
    assert response.status_code == 200, response.text
    payload = response.text
    assert response.json()["items"], "тест нічого не перевіряє на порожньому переліку"

    forbidden = (
        # Секрети акаунта.
        "password_hash",
        "email_verify_token",
        "secret_encrypted",
        "code_hash",
        "recovery_code",
        "totp",
        # Вміст чужих даних: назви фільтрів і пошукові запити.
        secret_name,
        "СЕКРЕТНИЙ-ЗАПИТ",
        "params",
    )
    for needle in forbidden:
        assert needle not in payload, f"у відповіді знайдено {needle!r}: {payload[:400]}"

    # ⚠️ А IP — навпаки, мусить бути: без нього пояснення порожнє.
    assert "203.0.113." in payload


async def test_every_row_carries_its_reasons(client: AsyncClient, db_session: AsyncSession) -> None:
    """🔴 Пряма вимога: кожен рядок пояснює, ЧОМУ він тут.

    Не «є поле `signals`», а: перелік непорожній, у ньому є код, вага й цифри,
    з яких зроблено висновок. Голий скор адміністратор не може спростувати, а
    саме його незгода замінює тут автоматичні санкції, яких у сервісі немає.
    """
    tokens = await make_actor(client, db_session, "sus-why-admin@example.com", Role.MODERATOR)
    users = await add_users(db_session, "why-1@corp.test", "why-2@corp.test", "why-3@corp.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 250}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )

    response = await client.get(
        "/admin/suspicious", headers=auth_headers(tokens["access_token"]), params={"limit": 100}
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items

    for item in items:
        assert item["signals"], f"рядок без підстав: {item}"
        assert item["score"] == sum(hit["weight"] for hit in item["signals"])
        for hit in item["signals"]:
            assert hit["code"] in {
                SIGNAL_SHARED_IP,
                SIGNAL_EMAIL_ALIAS,
                SIGNAL_REGISTRATION_BURST,
                SIGNAL_ABUSE_BURST,
            }
            assert hit["detail"].strip(), "пояснення порожнє"
            assert hit["evidence"], "немає цифр, з яких зроблено висновок"


async def test_deleted_account_does_not_break_the_page(db_session: AsyncSession) -> None:
    """Подія переживає акаунт (`ON DELETE SET NULL`) — і перелік це витримує."""
    users = await add_users(db_session, "gone-1@corp.test", "gone-2@corp.test", "gone-3@corp.test")
    for index, user in enumerate(users):
        await seed_events(
            db_session,
            ip=f"203.0.113.{index + 20}",
            event_type=AuthEventType.LOGIN_SUCCESS,
            user=user,
        )
    await db_session.delete(users[0])
    await db_session.commit()

    page = await score_suspicious(db_session, now=NOW, limit=100)
    remaining = {user.id for user in users[1:]}
    assert {item.user.id for item in page.items} <= remaining
    # І подія справді пережила акаунт — саме заради цього FK і не CASCADE.
    orphans = await db_session.scalars(select(AuthEvent).where(AuthEvent.user_id.is_(None)))
    assert list(orphans), "подія зникла разом з акаунтом"
