"""Композиційний корінь доставки: які канали цей процес узагалі вміє слати.

Це **не** тест розведення подій по каналах — те перевіряє
`tests/test_delivery.py`, збираючи `ChannelRegistry` руками. Тут перевіряється
рівно те, що той тест обходить: чотири `if` у `app/tasks/delivery.py`, за
якими за конфігом вирішується, чи потрапить канал у реєстр. Досі це було
перевірено читанням коду — прибрати `if settings.webhook_configured` не
червонило жодного тесту.

**Чому підмінюється диспетчер, а не будується справжня доставка.** Питання
тут — склад реєстру, а не те, що з ним зроблять далі: справжній прохід по
черзі вимагав би користувача, каналів і подій у базі на кожну з комбінацій, і
провалювався б з причин, до складу реєстру не дотичних. Тому
`NotificationDispatcher` підміняється на записувач: він запам'ятовує типи
каналів, які йому передали, і повертає порожній звіт.

**Транспорти підмінюються всі чотири.** Справжні пішли б у мережу (Telegram,
push-сервіс) або впали б на відсутній конфігурації (`build_mail_transport`
кидає `MailNotConfiguredError` без `SMTP_HOST`) — а конфігурацію ми тут якраз
підробляємо прапорцями, не заповнюючи справжніх креденшелів. Підміняються
імена, **прив'язані в `app.tasks.delivery`**: модуль імпортує їх через
`from … import`, тож патч на `app.mail.build_transport` не спрацював би.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any, ClassVar

import pytest
from fakeredis.aioredis import FakeRedis
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import ChannelRegistry
from app.core.config import settings
from app.core.locks import RedisLock
from app.core.loop import close_loop
from app.models import ChannelType
from app.services.delivery import DeliveryReport
from app.tasks import delivery as delivery_task
from app.tasks.delivery import DELIVERY_LOCK_KEY, _deliver

#: Токен потрібної форми — його ніхто не використає, транспорт підставний, але
#: `settings.telegram_token` обрізає пробіли й вважає порожній рядок «немає».
TELEGRAM_TOKEN = "123456:test-token-not-a-real-one"


# ────────────────────────────── обв'язка ──────────────────────────────


class _RecordingDispatcher:
    """Замість `NotificationDispatcher`: запам'ятати реєстр і нічого не робити."""

    #: Реєстри, з якими диспетчер створювали за цей тест. Список, а не одне
    #: значення: «диспетчер узагалі не створювали» — теж твердження.
    created: ClassVar[list[ChannelRegistry]] = []

    def __init__(self, session: AsyncSession, registry: ChannelRegistry) -> None:
        self.created.append(registry)

    async def run(self, *, limit: int | None = None) -> DeliveryReport:
        return DeliveryReport()


class _FakeTransport:
    """Заглушка транспорту: жоден канал її не смикне, реєстр лише збирається."""


@asynccontextmanager
async def _fake_open() -> AsyncIterator[_FakeTransport]:
    yield _FakeTransport()


@pytest.fixture
def registries(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ChannelRegistry]]:
    """Композиційний корінь без мережі; віддає зібрані ним реєстри.

    Разом із цим — свій Redis (лок доставки) і відсутність справжньої сесії:
    сесію відкриває `session_factory`, і за замовчуванням тут вона теж
    підставна, бо диспетчер її все одно не використовує.
    """
    _RecordingDispatcher.created = []
    monkeypatch.setattr(delivery_task, "NotificationDispatcher", _RecordingDispatcher)
    monkeypatch.setattr(delivery_task, "open_transport", _fake_open)
    monkeypatch.setattr(delivery_task, "build_mail_transport", _FakeTransport)
    monkeypatch.setattr(delivery_task, "build_webpush_transport", _fake_open)
    monkeypatch.setattr(delivery_task, "build_webhook_transport", _fake_open)
    monkeypatch.setattr(delivery_task, "session_factory", _fake_open)
    yield _RecordingDispatcher.created
    _RecordingDispatcher.created = []


@pytest.fixture
async def delivery_redis(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeRedis]:
    """Свій Redis на тест: лок доставки не має протікати між тестами."""
    client = FakeRedis(decode_responses=True)
    monkeypatch.setattr(delivery_task, "redis_client", client)
    yield client
    await client.aclose()


def enable(
    monkeypatch: pytest.MonkeyPatch,
    *,
    telegram: bool = False,
    email: bool = False,
    webpush: bool = False,
    webhook: bool = False,
) -> None:
    """Конфіг стенду під час тесту — рівно ті прапорці, на які дивиться корінь.

    Значення справжні (токен, хост, ключі), бо корінь читає саме властивості
    `settings`, а не булеві прапорці: підміняти самі властивості означало б
    перевіряти підміну.
    """
    monkeypatch.setattr(
        settings, "telegram_bot_token", SecretStr(TELEGRAM_TOKEN) if telegram else None
    )
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com" if email else None)
    monkeypatch.setattr(settings, "vapid_public_key", "public-key" if webpush else None)
    monkeypatch.setattr(
        settings, "vapid_private_key", SecretStr("private-key") if webpush else None
    )
    monkeypatch.setattr(settings, "webhook_enabled", webhook)


async def assemble(registries: list[ChannelRegistry]) -> list[ChannelType]:
    """Прогнати доставку й віддати типи каналів, які потрапили в реєстр."""
    report = await _deliver()
    assert report == DeliveryReport(), "підставний диспетчер нічого не рахує"
    assert len(registries) == 1, f"диспетчер створили {len(registries)} раз(и), очікували один"
    return registries[0].types


# ──────────────────────────── склад реєстру ────────────────────────────


async def test_all_four_channels_are_registered(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Стенд налаштований повністю — у реєстрі всі чотири канали."""
    enable(monkeypatch, telegram=True, email=True, webpush=True, webhook=True)

    assert set(await assemble(registries)) == {
        ChannelType.TELEGRAM,
        ChannelType.EMAIL,
        ChannelType.WEBPUSH,
        ChannelType.WEBHOOK,
    }


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        pytest.param({"telegram": True}, ChannelType.TELEGRAM, id="telegram-only"),
        pytest.param({"email": True}, ChannelType.EMAIL, id="email-only"),
        pytest.param({"webpush": True}, ChannelType.WEBPUSH, id="webpush-only"),
        # Вебхук окремо — найменш покритий канал і єдиний, чия умова не
        # «чи є креденшели», а «чи дозволив адміністратор».
        pytest.param({"webhook": True}, ChannelType.WEBHOOK, id="webhook-only"),
    ],
)
async def test_single_configured_channel_is_the_only_one_registered(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    flags: dict[str, bool],
    expected: ChannelType,
) -> None:
    """Увімкнений один канал — у реєстрі рівно він, без «за компанію».

    Саме цей набір червоніє, якщо прибрати чи переплутати будь-який з чотирьох
    `if`: зайвий канал ловиться так само, як відсутній.
    """
    enable(monkeypatch, **flags)

    assert await assemble(registries) == [expected]


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        pytest.param(
            {"telegram": True, "email": True},
            {ChannelType.TELEGRAM, ChannelType.EMAIL},
            id="telegram+email",
        ),
        pytest.param(
            {"email": True, "webhook": True},
            {ChannelType.EMAIL, ChannelType.WEBHOOK},
            id="email+webhook",
        ),
        pytest.param(
            {"telegram": True, "webpush": True, "webhook": True},
            {ChannelType.TELEGRAM, ChannelType.WEBPUSH, ChannelType.WEBHOOK},
            id="all-but-email",
        ),
    ],
)
async def test_mixed_configuration_registers_exactly_the_enabled_channels(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    flags: dict[str, bool],
    expected: set[ChannelType],
) -> None:
    """Змішаний конфіг: у реєстрі рівно ввімкнені канали й жодного зайвого."""
    enable(monkeypatch, **flags)

    assert set(await assemble(registries)) == expected


async def test_disabled_webhook_keeps_the_channel_out_of_the_registry(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`WEBHOOK_ENABLED=false` вимикає канал, навіть коли решта стенду жива.

    Окремим тестом, бо це єдиний канал, який вимикають рішенням адміністратора,
    а не відсутністю креденшелів: вимкнення тут — не «нічого не налаштували», а
    свідома заборона ходити на адреси ззовні.
    """
    enable(monkeypatch, telegram=True, email=True, webpush=True, webhook=False)

    assert ChannelType.WEBHOOK not in await assemble(registries)


# ─────────────────────── жодного каналу не налаштовано ───────────────────────


@pytest.fixture
def fresh_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Прапорець «попередження вже показували» — модульний, тобто спільний.

    Без скидання порядок тестів вирішував би, гучне попередження чи тихе.
    """
    monkeypatch.setattr(delivery_task, "_no_channels_warning_shown", False)


async def test_no_channels_configured_skips_delivery_without_failing(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    fresh_warning: None,
) -> None:
    """Нічого не налаштовано — порожній звіт, без винятку й без диспетчера."""
    enable(monkeypatch)

    assert await _deliver() == DeliveryReport()
    assert registries == [], "диспетчер не мав створюватися взагалі"


async def test_no_channels_configured_does_not_take_the_lock(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    fresh_warning: None,
) -> None:
    """Вихід стається до лока — інакше ключ висів би весь TTL дарма."""
    enable(monkeypatch)

    await _deliver()

    assert await delivery_redis.get(DELIVERY_LOCK_KEY) is None


async def test_missing_channels_warns_loudly_once_then_quietly(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
    fresh_warning: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Перший прохід — WARNING, наступні — DEBUG.

    Задача крутиться раз на 15 секунд: без цього лог перетворився б на стрічку
    з одного й того самого рядка.
    """
    enable(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger=delivery_task.logger.name):
        await _deliver()
        first = [record.levelno for record in caplog.records]
        caplog.clear()
        await _deliver()
        await _deliver()
        rest = [record.levelno for record in caplog.records]

    assert first == [logging.WARNING]
    assert rest == [logging.DEBUG, logging.DEBUG]


# ───────────────────────────── лок доставки ─────────────────────────────


async def test_delivery_exits_empty_when_already_running(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Лок уже взято — прохід тихо виходить, а не бореться за ті самі рядки."""
    enable(monkeypatch, telegram=True, email=True, webpush=True, webhook=True)
    held = RedisLock(delivery_redis, DELIVERY_LOCK_KEY, ttl_seconds=60)
    assert await held.acquire() is True

    assert await _deliver() == DeliveryReport()
    assert registries == [], "реєстр не мав збиратися: транспорти коштують з'єднань"


async def test_lock_is_released_after_a_normal_run(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Після проходу лок знято — наступна задача не чекає на TTL."""
    enable(monkeypatch, webhook=True)

    await assemble(registries)

    assert await delivery_redis.get(DELIVERY_LOCK_KEY) is None


async def test_lock_is_released_when_the_run_blows_up(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Прохід упав — лок усе одно знято, інакше доставка стоїть до кінця TTL."""
    enable(monkeypatch, webhook=True)

    class _Exploding(_RecordingDispatcher):
        async def run(self, *, limit: int | None = None) -> DeliveryReport:
            raise RuntimeError("канал упав посеред проходу")

    monkeypatch.setattr(delivery_task, "NotificationDispatcher", _Exploding)

    with pytest.raises(RuntimeError):
        await _deliver()

    assert await delivery_redis.get(DELIVERY_LOCK_KEY) is None


async def test_batch_size_from_settings_reaches_the_dispatcher(
    registries: list[ChannelRegistry],
    delivery_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Розмір пачки — з конфіга, а не зашитий: інакше стеля черги некерована."""
    enable(monkeypatch, webhook=True)
    monkeypatch.setattr(settings, "notification_delivery_batch_size", 7)
    limits: list[int | None] = []

    class _RecordingLimit(_RecordingDispatcher):
        async def run(self, *, limit: int | None = None) -> DeliveryReport:
            limits.append(limit)
            return DeliveryReport()

    monkeypatch.setattr(delivery_task, "NotificationDispatcher", _RecordingLimit)

    await _deliver()

    assert limits == [7]


def test_celery_task_returns_the_report_as_a_dict(
    registries: list[ChannelRegistry],
    monkeypatch: pytest.MonkeyPatch,
    fresh_warning: None,
) -> None:
    """Обгортка задачі віддає звіт словником — саме це лягає в result backend.

    Тест **синхронний**, і це не випадковість: задача крутить власний event
    loop (`run_async`, `app/core/loop.py`), а всередині вже запущеного циклу
    pytest-asyncio це неможливо — `RuntimeError: Cannot run the event loop
    while another loop is running`. Тобто перевіряти обгортку можна лише
    звідти, де циклу ще немає.

    Канали не налаштовані навмисно: так шлях не доходить ні до лока, ні до
    транспортів, і твердження лишається про одне — про формат результату.
    """
    enable(monkeypatch)

    result: dict[str, Any] = delivery_task.deliver_pending_notifications()

    assert result == DeliveryReport().as_dict()
    close_loop()
