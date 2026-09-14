"""Спільна обв'язка тестів: справжня БД, справжній застосунок, фальшивий Redis.

Три рішення, які варто пояснити.

**БД справжня, окрема, піднята міграцією.** SQLite тут не годиться: схема
тримається на JSONB, нативних enum і `GENERATED AS IDENTITY`. Тестова база —
окрема (`..._test`), і схему в ній розгортає та сама Alembic-міграція, що й на
проді, — тож розходження моделей з міграцією ловиться тестами, а не на деплої.

**Ізоляція тестів — відкатом транзакції, а не `TRUNCATE`.** Кожен тест працює
всередині транзакції, яка в кінці відкочується. Сервіси всередині роблять
`commit()`, тому сесія прив'язана до з'єднання в режимі
`join_transaction_mode="create_savepoint"`: їхній `commit()` фіксує SAVEPOINT,
а зовнішня транзакція лишається відкритою й відкочується цілком.

**Redis фальшивий.** У Redis із HTTP-шару ходять denylist токенів і лічильники
обмеження частоти; `fakeredis` дає ту саму семантику (включно з TTL і sorted
sets) без зовнішнього сервісу. Інстанс свій на кожен тест — інакше вичерпаний
у одному тесті ліміт входу ламав би наступні.

**Пошта й push вимкнені за замовчуванням.** У dev-стеку `SMTP_HOST=mailpit`, і
той самий env бачить `pytest` усередині контейнера — тобто без цього
запобіжника тести розсилали б справжні листи в Mailpit і засмічували доказову
базу живого прогону. З VAPID-ключами все ще гостріше: справжня пара в `.env`
означала б справжні запити в Google і Mozilla з кожного прогону. Тест, якому
канал потрібен, підставляє фальшивий транспорт через `get_mail_transport` /
`get_webpush_transport` (див. `tests/mail_fakes.py`, `tests/webpush_fakes.py`).

🔴 **Асинхронний плагін тут рівно один — `pytest-asyncio`.** Пакет `anyio`
приїжджає транзитивно (httpx, starlette) і разом із собою тягне власний
pytest-плагін, тож `@pytest.mark.anyio` у цьому сюїті «працює» — але означає
другого власника тих самих async-тестів і фікстур. Це ламається так:
`db_engine` нижче має **session** scope, а `anyio_backend` із того плагіна —
**module**, і тест, позначений маркером, просить сесійну фікстуру з модульним
запитом → `ScopeMismatch: You tried to access the module scoped fixture
anyio_backend with a session scoped request object`. Оскільки цикл подій тут
сесійний (`asyncio_default_test_loop_scope`), одна така помилка лишає
з'єднання посеред операції, і далі сипляться сотні `another operation is in
progress` — тобто падає ввесь прогін, а не три файли.

Маркер стояв у `test_admin_users.py`, `test_admin_content.py` і
`test_antifraud.py`; його знято — усе їде на `asyncio_mode = "auto"`, як і
решта 76 файлів. Не повертай його: сторож у
`tests/test_async_plugin_ownership.py` впаде. Якщо колись справді знадобиться
anyio-бекенд, спершу перевизнач `anyio_backend` сесійною фікстурою тут.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from alembic import command
from alembic.config import Config
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import Connection, event, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.api.deps import get_mail_transport, get_webhook_transport, get_webpush_transport
from app.core import rate_limit as rate_limit_rules
from app.core.config import settings
from app.core.db import CONNECT_ARGS, get_session
from app.core.rate_limit import RateLimiter, RateLimitRule, get_rate_limiter
from app.core.redis import get_redis
from app.core.token_store import TokenDenylist, get_token_denylist
from app.main import app
from app.models import User
from app.webpush import generate_keys, public_key
from tests.mail_fakes import FakeMailTransport
from tests.webhook_fakes import FakeWebhookTransport
from tests.webpush_fakes import FakeWebPushTransport

API_ROOT = Path(__file__).resolve().parent.parent

#: Адреса, з якої «приходять» запити тестового клієнта. Задана явно, бо від неї
#: залежить вимір обмеження частоти за IP: тест про різні адреси піднімає свій
#: клієнт з іншим значенням.
DEFAULT_CLIENT_IP = "203.0.113.10"

#: Окрема база під тести. Перевизначається через TEST_DATABASE_URL — саме так
#: її задає `make test` і CI. Дефолт — `<основна база>_test` на тому ж сервері.
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL") or f"{settings.database_url}_test"


def _maintenance_url(database_url: str) -> tuple[str, str]:
    """Розкласти DSN на «URL службової бази `postgres`» і «ім'я нашої бази».

    Створити базу, підключившись до неї ж, неможливо — потрібна будь-яка інша.
    """
    parts = urlsplit(database_url)
    database = parts.path.lstrip("/")
    return urlunsplit(parts._replace(path="/postgres")), database


async def _ensure_database_exists() -> None:
    maintenance_url, database = _maintenance_url(TEST_DATABASE_URL)
    engine = create_async_engine(maintenance_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": database}
            )
            if not exists:
                # Ім'я бази підставляємо в DDL текстом — параметри тут
                # неможливі; значення береться з нашого ж конфіга, не з вводу.
                await connection.execute(text(f'CREATE DATABASE "{database}"'))
    finally:
        await engine.dispose()


def _upgrade_to_head(connection: Connection) -> None:
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "alembic"))
    # Готове з'єднання замість власного engine — див. `alembic/env.py`.
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Engine до тестової бази зі схемою, розгорнутою міграціями."""
    await _ensure_database_exists()
    # `connect_args` — той самий набір, що й у движка застосунку (`app/core/db.py`):
    # тести ходять у базу своїм з'єднанням, і без цього прогін на машині, де
    # сервер віддає не UTC, перевіряв би не той пояс, у якому працює прод.
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=None, connect_args=CONNECT_ARGS)
    async with engine.begin() as connection:
        await connection.run_sync(_upgrade_to_head)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Сесія в транзакції, яку в кінці тесту відкочують."""
    async with db_engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
            autoflush=False,
        )
        try:
            yield session
        finally:
            await session.close()
            if transaction.is_active:
                await transaction.rollback()


#: Стеля лічильників обмеження частоти на час тестів.
#:
#: Тести вичерпують ліміт циклом і беруть його довжину з конфіга, щоб не
#: правити ті самі числа у двох місцях (`ACCOUNT_LIMIT` у
#: `tests/test_rate_limit.py`, `limit` у `test_restore_is_rate_limited`).
#: Ціна — `for _ in range(settings.…)`, довжиною якого керує оточення. А
#: `docker-compose.e2e.yml` піднімає рівно ці змінні до 100000, і достатньо,
#: щоб вони долетіли до `make test` (спільний `.env`, експорт у шелі,
#: успадкований env у CI): `test_restore_is_rate_limited` починає слати сто
#: тисяч запитів поспіль. Формально це не зависання, але виглядає точно як
#: воно — ~9 мс на запит, тобто чверть години на одному тесті.
#:
#: 60 — це рівно найбільший бойовий дефолт (`WATCH_CREATE_PER_IP`). Поріг, а
#: не нове значення: **жодне штатне число під нього не потрапляє**, тож прогін
#: зі звичайним `.env` іде рівно так само, як і до появи цієї перевірки.
#: Спрацьовує вона лише на свідомо задертих e2e-стелях.
#:
#: 🔴 Задерті ліміти саме **повертаються до дефолтів `Settings`**, а не
#: зрізаються до однакового числа — і це не смак, а вимога тестів. Вони
#: перевіряють не величини, а співвідношення: що ліміт 2FA суворіший за
#: логіновий (`test_code_guessing_hits_the_rate_limit`) і що акаунтний вимір
#: вичерпується раніше за IP (`_exhaust_account` і все навколо нього). Від
#: плаского зрізу обидва стають рівними, і замість очікуваного 401 прилітає
#: 429 з іншого виміру. Масштабувати теж нічого: `docker-compose.e2e.yml`
#: ставить усім вимірам одне й те саме число, тож порядку в них уже немає.
RATE_LIMIT_TEST_CEILING = 60

#: Модулі, які втягнули правила через `from app.core.rate_limit import …`.
#: Патчити самі об'єкти на місці не вийде (`RateLimitRule` заморожений), а
#: патчити лише `app.core.rate_limit` марно — імена в маршрутах уже прив'язані,
#: і маршрут читав би стару константу (та сама пастка, що й з `check_database`
#: у `app/api/routes/health.py`).
_RATE_LIMIT_RULE_HOLDERS = (
    "app.core.rate_limit",
    "app.api.deps",
    "app.api.routes.auth",
    "app.api.routes.mfa",
    "app.api.routes.users",
    "app.services.auth",
)


_RATE_LIMIT_COUNTERS = ("_rate_limit_per_ip", "_rate_limit_per_account", "_rate_limit_per_user")

#: `ІМ'Я ПРАВИЛА → поле Settings, з якого взято його `limit``.
#:
#: Виписано явно, бо вивести не виходить: `restore:account` живе в
#: `account_restore_rate_limit_per_account`, `link:user` —
#: у `telegram_link_rate_limit_per_user`, і будь-яка регулярка тут
#: спотикається. Щоб таблиця не відставала від нових лімітів мовчки, її
#: повноту стереже `tests/test_rate_limit.py::test_every_rule_maps_to_a_setting`.
RULE_SETTING = {
    "LOGIN_PER_IP": "login_rate_limit_per_ip",
    "LOGIN_PER_ACCOUNT": "login_rate_limit_per_account",
    "MFA_VERIFY_PER_ACCOUNT": "mfa_rate_limit_per_account",
    "MFA_VERIFY_PER_IP": "mfa_rate_limit_per_ip",
    "MFA_MANAGE_PER_USER": "mfa_rate_limit_per_account",
    "MFA_MANAGE_PER_IP": "mfa_rate_limit_per_ip",
    "REGISTER_PER_IP": "register_rate_limit_per_ip",
    "REGISTER_PER_ACCOUNT": "register_rate_limit_per_account",
    "PASSWORD_CHANGE_PER_USER": "password_change_rate_limit_per_user",
    "PASSWORD_CHANGE_PER_IP": "password_change_rate_limit_per_ip",
    "ACCOUNT_RESTORE_PER_ACCOUNT": "account_restore_rate_limit_per_account",
    "ACCOUNT_RESTORE_PER_IP": "account_restore_rate_limit_per_ip",
    "TELEGRAM_LINK_PER_USER": "telegram_link_rate_limit_per_user",
    "TELEGRAM_LINK_PER_IP": "telegram_link_rate_limit_per_ip",
    "WATCH_CREATE_PER_USER": "watch_create_rate_limit_per_user",
    "WATCH_CREATE_PER_IP": "watch_create_rate_limit_per_ip",
}


def _restore_default_rate_limits() -> None:
    """Повернути бойові дефолти лімітів, якщо оточення задерло їх до e2e-стель.

    ⚠️ Викликається **на імпорті conftest**, а не фікстурою, і саме тому, що
    `tests/test_rate_limit.py` читає `settings.login_rate_limit_per_*` у
    константи модуля. Ті обчислюються на збиранні тестів — тобто раніше за
    будь-яку фікстуру, — і повернутий фікстурою ліміт розійшовся б із уже
    захопленим числом: цикл на 100000 проти лічильника на 8. Правка ж до
    імпорту тестових модулів однаково видима і правилам, і константам.
    """
    model_fields = type(settings).model_fields
    raised = [
        field
        for field in vars(settings).copy()
        if field.endswith(_RATE_LIMIT_COUNTERS)
        and getattr(settings, field) > RATE_LIMIT_TEST_CEILING
    ]
    if not raised:
        # Штатний `.env`: числа вже бойові, чіпати нема чого.
        return

    for field in raised:
        setattr(settings, field, model_fields[field].default)

    # Правила зібрані з `settings` ще на імпорті `app.core.rate_limit`, тож
    # самого `setattr` вище замало — треба перескласти й їх, причому в кожному
    # модулі, який втягнув їх поіменно.
    rebuilt = {
        name: replace(rule, limit=getattr(settings, RULE_SETTING[name]))
        for name, rule in vars(rate_limit_rules).items()
        if isinstance(rule, RateLimitRule) and name in RULE_SETTING
    }
    for module_name in _RATE_LIMIT_RULE_HOLDERS:
        module = importlib.import_module(module_name)
        for attribute, rule in rebuilt.items():
            if isinstance(vars(module).get(attribute), RateLimitRule):
                setattr(module, attribute, rule)


_restore_default_rate_limits()


@pytest.fixture(autouse=True)
def no_real_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Жоден тест не має права надіслати справжній лист."""
    monkeypatch.setattr(settings, "smtp_host", None)


@pytest.fixture(autouse=True)
def no_real_webpush(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Жоден тест не має права постукати в справжній push-сервіс.

    Ключі в `.env` цілком можуть бути справжніми (людина згенерувала їх, щоб
    перевірити канал наживо), і без цього запобіжника кожен прогін тестів
    ходив би в Google і Mozilla.
    """
    monkeypatch.setattr(settings, "vapid_public_key", None)
    monkeypatch.setattr(settings, "vapid_private_key", None)
    public_key.cache_clear()
    yield
    public_key.cache_clear()


@pytest.fixture
def vapid(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Справжня пара ключів на час тесту — генерується щоразу нова."""
    public, private = generate_keys()
    monkeypatch.setattr(settings, "vapid_public_key", public)
    monkeypatch.setattr(settings, "vapid_private_key", SecretStr(private))
    public_key.cache_clear()
    yield public
    public_key.cache_clear()


@pytest.fixture(autouse=True)
def no_real_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    """Жоден тест не має права постукати в справжній чужий сервер.

    ⚠️ Запобіжник тут потрібніший, ніж у пошти й push, і влаштований інакше.
    Там канал вимикається сам, бо в оточенні немає креденшелів; вебхуку
    креденшели не потрібні — адресу приносить користувач, — тож він увімкнений
    **завжди**, і без цього рядка тест, який створив канал на
    `https://hooks.example.com`, зробив би справжній POST у чужий домен.

    Хто перевіряє сам вебхук, вмикає його фікстурою `webhooks` і підставляє
    транспорт — рівно як `vapid` вмикає push.
    """
    monkeypatch.setattr(settings, "webhook_enabled", False)


@pytest.fixture
def webhooks(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeWebhookTransport]:
    """Увімкнений канал вебхука з підставним приймачем.

    Робить одразу дві речі, бо поодинці вони нічого не варті: вмикає
    `WEBHOOK_ENABLED` (інакше маршрут чесно віддає 503) і підміняє транспорт
    (інакше запит пішов би в мережу). Дзеркалить пару `vapid` + `push`.
    """
    monkeypatch.setattr(settings, "webhook_enabled", True)
    transport = FakeWebhookTransport()
    app.dependency_overrides[get_webhook_transport] = lambda: transport
    yield transport
    app.dependency_overrides.pop(get_webhook_transport, None)


@pytest.fixture
def mail() -> Iterator[FakeMailTransport]:
    """Підставний SMTP замість справжнього — і ним же ловимо лист."""
    transport = FakeMailTransport()
    app.dependency_overrides[get_mail_transport] = lambda: transport
    yield transport
    app.dependency_overrides.pop(get_mail_transport, None)


@pytest.fixture
def push(vapid: str) -> Iterator[FakeWebPushTransport]:
    """Підставний push-сервіс — і ним же ловимо сповіщення.

    Тягне за собою `vapid`: без ключів маршрут підписки чесно віддає 503, і
    тест перевіряв би не те, що збирався.
    """
    transport = FakeWebPushTransport()
    app.dependency_overrides[get_webpush_transport] = lambda: transport
    yield transport
    app.dependency_overrides.pop(get_webpush_transport, None)


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свій Redis на кожен тест: ні denylist, ні лічильники спроб не «протікають»."""
    client = FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


@pytest.fixture
def denylist(redis: FakeRedis) -> TokenDenylist:
    return TokenDenylist(redis)


@pytest.fixture
def rate_limiter(redis: FakeRedis) -> RateLimiter:
    return RateLimiter(redis)


@pytest.fixture
async def client(
    db_session: AsyncSession,
    denylist: TokenDenylist,
    rate_limiter: RateLimiter,
    redis: FakeRedis,
) -> AsyncIterator[AsyncClient]:
    """HTTP-клієнт до справжнього застосунку, без мережі (ASGI напряму)."""
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    app.dependency_overrides[get_redis] = lambda: redis
    async with AsyncClient(
        transport=ASGITransport(app=app, client=(DEFAULT_CLIENT_IP, 12345)),
        base_url="http://testserver",
    ) as http_client:
        yield http_client
    app.dependency_overrides.clear()


# ─────────────────────────────── хелпери ───────────────────────────────

DEFAULT_PASSWORD = "correct-horse-battery"


def auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def register_user(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD, *, verified: bool = True
) -> dict[str, object]:
    response = await client.post("/auth/register", json={"email": email, "password": password})
    assert response.status_code == 201, response.text
    if verified:
        await verify_account_email(email)
    return dict(response.json())


async def verify_account_email(email: str) -> None:
    """Проставити `users.email_verified_at` повз HTTP — «людина підтвердила пошту».

    Без цього майже кожен пролог «зареєструвався → створив фільтр» упирався б у
    гейт (`VerifiedUser` в `app/api/deps.py`) і давав 403. Проходити справжній
    шлях підтвердження в кожному тесті означало б перевіряти одне й те саме сто
    разів і тягнути підставний SMTP туди, де мова взагалі не про пошту; сам
    шлях перевіряє `tests/test_email_verification.py`, а гейт — тести поруч,
    які реєструються з `verified=False`.

    Сесія береться з підміни залежності, яку поставила фікстура `client`: це та
    сама транзакція, у якій живе застосунок під час тесту, тож зміну видно
    одразу й вона відкочується разом з усім іншим.
    """
    session: AsyncSession = app.dependency_overrides[get_session]()
    await session.execute(
        update(User)
        .where(User.email == email.strip().lower())
        .values(email_verified_at=datetime.now(UTC))
    )
    await session.commit()


async def login_user(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD
) -> dict[str, str]:
    """Вхід і пара токенів.

    ⚠️ **Хелпер придатний лише для акаунтів БЕЗ 2FA** — тобто для переважної
    більшості тестів, і саме тому лишається з такою сигнатурою. Від хвилі 2FA
    `POST /auth/login` віддає розрізнюване об'єднання, і в гілці з увімкненим
    другим фактором токенів у відповіді немає взагалі; тут це ловиться
    твердженням нижче, а не мовчазним `KeyError` через три рядки в тесті, який
    про 2FA не знає нічого.

    Хто перевіряє саме двокроковий вхід, ходить обома запитами явно — див.
    `tests/test_mfa.py::login_with_mfa`.

    Прапорець `mfa_required` із тіла тут відкидається свідомо: у результаті
    лишаються самі токени (`dict[str, str]`), бо рівно їх і чекають три сотні
    місць виклику.
    """
    response = await client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    body = dict(response.json())
    assert body.get("mfa_required") is False, (
        "у цього акаунта увімкнена 2FA — вхід у два кроки, див. tests/test_mfa.py"
    )
    return {key: str(value) for key, value in body.items() if key != "mfa_required"}


async def create_user_with_tokens(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD, *, verified: bool = True
) -> dict[str, str]:
    """Зареєструвати й одразу залогінити — типовий пролог більшості тестів.

    Пошта акаунта за замовчуванням **підтверджена**: інакше гейт на створення
    закрив би фільтри й канали майже в кожному тесті (див. `verify_account_email`).
    Тест про сам гейт передає `verified=False`.
    """
    await register_user(client, email, password, verified=verified)
    return await login_user(client, email, password)


class QueryCounter:
    """Лічильник SQL-запитів у межах блоку `with`. Доказова база анти-N+1.

    🔴 **Потрібен, бо «немає N+1» неможливо перевірити твердженням про
    результат.** Маршрут із п'ятьма підзапитами на рядок віддає рівно ті самі
    числа, що й маршрут із п'ятьма груповими запитами; різниця видна лише в
    тому, скільки разів код сходив у базу. Тому єдиний спосіб зафіксувати цю
    властивість — лічити запити, а єдиний спосіб довести, що вона не зникне, —
    порівняти два прогони з різним розміром сторінки.

    Слухач вішається на `sync_engine` конкретного з'єднання, а не на клас
    `Engine` глобально: тести бігають в одній сесії pytest, і глобальний
    слухач лічив би чужі запити з паралельних фікстур.

    ⚠️ Лічаться **всі** оператори, включно з `SAVEPOINT`/`RELEASE`, які
    породжує `join_transaction_mode="create_savepoint"` (див. докстрінг модуля).
    Це навмисно: тест порівнює **дві** цифри між собою, а не звіряє одну з
    константою, тож стала домішка скорочується й не робить перевірку крихкою.
    """

    def __init__(self) -> None:
        self.statements: list[str] = []

    @property
    def count(self) -> int:
        return len(self.statements)


@contextmanager
def count_queries(session: AsyncSession) -> Iterator[QueryCounter]:
    """Порахувати запити, які пройдуть через з'єднання цієї сесії.

    Сесію передають, а не engine, рівно тому, що застосунок під тестом ходить
    у базу **тією самою** сесією (її підставляє фікстура `client`), — тож
    лічильник бачить запити HTTP-маршруту, а не лише ті, що тест зробив сам.
    """
    counter = QueryCounter()
    # Сесія тесту прив'язана до з'єднання (див. фікстуру `db_session`), і
    # `get_bind().engine` віддає вже **синхронний** `Engine` — той самий, у
    # який стріляє asyncpg під капотом. У випадку прив'язки до `AsyncEngine`
    # потрібен його `.sync_engine`; підтримуються обидва, щоб хелпер не
    # ламався від зміни в обв'язці фікстур.
    bind = session.get_bind().engine
    engine = getattr(bind, "sync_engine", bind)

    def before_cursor_execute(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        counter.statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def error_code(response: object) -> str:
    """Дістати `error.code` з конверта помилки (єдиний формат для всього API)."""
    body = response.json()  # type: ignore[attr-defined]
    assert "error" in body, f"відповідь не в форматі помилки API: {body}"
    return str(body["error"]["code"])


VALID_PARAMS: dict[str, object] = {
    "query": "iphone 15",
    "category_id": 85,
    "city_id": 268,
    "price_from": 5000,
    "price_to": 20000,
    "currency": "UAH",
}


def filter_payload(name: str = "iPhone 15 у Києві", **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "params": dict(VALID_PARAMS),
        "check_interval_seconds": 300,
    }
    payload.update(overrides)
    return payload
