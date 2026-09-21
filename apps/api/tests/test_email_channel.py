"""Канал «пошта»: переклад помилок SMTP у рішення й доставка наживо (без мережі).

Найважливіше тут — не «лист поїхав», а **що робиться, коли не поїхав**. Різниця
між 4xx і 5xx у SMTP коштує дорого в обидва боки: не повторити після 4xx означає
не доставити взагалі (сіре списування — штатна практика релеїв), а повторювати
після 5xx у неіснуючу скриньку — найшвидший спосіб посадити репутацію домену й
підставити всіх інших користувачів.

Окремо перевіряється, що **помилка автентифікації не вимикає чужі канали**: у
Resend вона означає недійсний API-ключ, тобто нашу помилку розгортання.
"""

from __future__ import annotations

import smtplib
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_mail_transport
from app.channels import (
    ChannelRegistry,
    ChannelRejectedError,
    ChannelSendError,
    ChannelUnavailableError,
    EmailChannelSender,
    NotificationPayload,
    TelegramChannelSender,
)
from app.core.config import settings
from app.mail import (
    MailAuthError,
    MailConfigError,
    MailNotConfiguredError,
    MailRejectedError,
    MailSender,
    MailTemporaryError,
)
from app.mail.transport import _translate
from app.main import app
from app.models import (
    ChannelType,
    DeliveryStatus,
    NotificationChannel,
    NotificationSourceKind,
    NotificationType,
    User,
)
from app.notifications import NBSP
from app.services.delivery import NotificationDispatcher
from app.services.price_drop import PriceDrop
from app.telegram import TelegramSender
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.delivery_helpers import (
    ADDRESS,
    CHAT_ID,
    deliveries_of,
    make_channel,
    make_email_channel,
    make_filter,
    make_listing,
    make_notification,
    make_user,
)
from tests.mail_fakes import FakeMailTransport
from tests.telegram_fakes import FakeTransport, RecordingSleeper


def email_sender(transport: FakeMailTransport, **kwargs: Any) -> EmailChannelSender:
    """Канал із підставним SMTP і сном, який не спить."""
    kwargs.setdefault("sleep", RecordingSleeper())
    return EmailChannelSender(MailSender(transport, min_interval_per_address=0, **kwargs))


# ─────────────────────── переклад помилок smtplib ───────────────────────


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        # 535 — недійсний API-ключ Resend. Найважливіший рядок таблиці: без
        # окремої гілки він виглядав би як 5xx і вимикав користувачам канали.
        (smtplib.SMTPAuthenticationError(535, b"5.7.8 auth failed"), MailAuthError),
        (smtplib.SMTPResponseException(530, "auth required"), MailAuthError),
        (smtplib.SMTPResponseException(451, "greylisted, try later"), MailTemporaryError),
        (smtplib.SMTPResponseException(550, "mailbox does not exist"), MailRejectedError),
        (smtplib.SMTPServerDisconnected("connection lost"), MailTemporaryError),
        (smtplib.SMTPConnectError(421, "too busy"), MailTemporaryError),
        (smtplib.SMTPNotSupportedError("STARTTLS not supported"), MailConfigError),
    ],
)
def test_smtp_exceptions_become_decisions(
    exception: smtplib.SMTPException, expected: type[Exception]
) -> None:
    """4xx — повторити, 5xx — назавжди, 530/535 — наша конфігурація."""
    assert type(_translate(exception)) is expected


def test_refused_recipient_is_a_hard_bounce() -> None:
    """«Адреса не існує» приходить саме так — словником по адресатах."""
    exception = smtplib.SMTPRecipientsRefused({ADDRESS: (550, b"5.1.1 user unknown")})

    assert isinstance(_translate(exception), MailRejectedError)


def test_temporarily_refused_recipient_is_retried() -> None:
    exception = smtplib.SMTPRecipientsRefused({ADDRESS: (450, b"4.2.0 try later")})

    assert isinstance(_translate(exception), MailTemporaryError)


# ─────────────────────── переклад у наслідки доставки ───────────────────────


async def _send(channel: NotificationChannel, sender: EmailChannelSender, listing: Any) -> None:
    await sender.send(
        channel,
        [
            NotificationPayload(
                type=NotificationType.NEW_LISTING,
                listing=listing,
                source_name="Фільтр",
                source_kind=NotificationSourceKind.FILTER,
            )
        ],
    )


async def test_hard_bounce_becomes_a_rejection(db_session: AsyncSession) -> None:
    """5xx → канал треба вимкнути; рішення ухвалює черга, канал лише каже це."""
    user = await make_user(db_session, "bounce@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5001)
    transport = FakeMailTransport(always=MailRejectedError("550 user unknown"))

    with pytest.raises(ChannelRejectedError):
        await _send(channel, email_sender(transport), listing)


async def test_temporary_failure_is_retried_then_reported(db_session: AsyncSession) -> None:
    """Сіре списування: не повторити після 4xx означає не доставити взагалі."""
    user = await make_user(db_session, "grey@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5002)
    transport = FakeMailTransport(MailTemporaryError("451"), MailTemporaryError("451"))

    await _send(channel, email_sender(transport, max_retries=2), listing)

    assert transport.attempts == 3
    assert transport.recipients == [ADDRESS]


async def test_exhausted_retries_are_a_plain_send_failure(db_session: AsyncSession) -> None:
    """Спроби скінчилися — доставка `failed`, але канал живий."""
    user = await make_user(db_session, "flaky@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5003)
    transport = FakeMailTransport(always=MailTemporaryError("timeout"))

    with pytest.raises(ChannelSendError):
        await _send(channel, email_sender(transport, max_retries=1), listing)


@pytest.mark.parametrize("failure", [MailAuthError("535"), MailNotConfiguredError()])
async def test_our_configuration_stops_the_run(
    db_session: AsyncSession, failure: Exception
) -> None:
    """Недійсний ключ Resend — не привід вимикати канали користувачів."""
    user = await make_user(db_session, "misconfigured@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5004)

    with pytest.raises(ChannelUnavailableError):
        await _send(channel, email_sender(FakeMailTransport(always=failure)), listing)


async def test_letter_carries_the_channels_unsubscribe_token(db_session: AsyncSession) -> None:
    """Посилання відписки береться з `config`, а не з зайвого запиту в БД."""
    user = await make_user(db_session, "unsub@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5005)
    transport = FakeMailTransport()

    await _send(channel, email_sender(transport), listing)

    assert f"token=unsub-{ADDRESS}".replace("@", "%40") in transport.last.text


# ───────────────────────────── у черзі доставки ─────────────────────────────


async def test_hard_bounce_deactivates_the_channel(db_session: AsyncSession) -> None:
    """Наскрізно: 5xx у черзі → доставка `failed` і канал вимкнено."""
    user = await make_user(db_session, "dead@example.com")
    instance = await make_filter(db_session, user)
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5100)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeMailTransport(always=MailRejectedError("550 5.1.1 user unknown"))
    registry = ChannelRegistry([email_sender(transport)])

    report = await NotificationDispatcher(db_session, registry).run()

    assert report.failed == 1
    assert report.deactivated == 1
    await db_session.refresh(channel)
    assert channel.is_active is False
    delivery = (await deliveries_of(db_session, notification))[0]
    assert delivery.status is DeliveryStatus.FAILED
    assert "550" in (delivery.error or "")


async def test_user_with_telegram_and_email_gets_both(db_session: AsyncSession) -> None:
    """Обидва справжні канали на одній події — і жоден не витісняє інший."""
    user = await make_user(db_session, "both-real@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5101)
    notification = await make_notification(db_session, user, instance, listing)
    telegram = FakeTransport()
    smtp = FakeMailTransport()
    registry = ChannelRegistry(
        [
            TelegramChannelSender(
                TelegramSender(telegram, sleep=RecordingSleeper(), min_interval_per_chat=0)
            ),
            email_sender(smtp),
        ]
    )

    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 2
    assert telegram.chats == [CHAT_ID]
    assert smtp.recipients == [ADDRESS]
    rows = await deliveries_of(db_session, notification)
    assert {row.channel_type for row in rows} == {ChannelType.TELEGRAM, ChannelType.EMAIL}
    assert {row.status for row in rows} == {DeliveryStatus.SENT}
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_letters_are_capped_per_address_per_run(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Стеля на адресу рахує **листи**, а не події, — і групування її не підняло.

    Шість новинок, по дві в лист, стеля два листи: поїдуть чотири новинки
    двома листами, решта дочекається наступного циклу. До групування той самий
    тест давав два листи на дві новинки — стеля не змінилася, змінилося лише
    те, скільки в неї вміщається.
    """
    monkeypatch.setattr(settings, "email_max_messages_per_address_per_run", 2)
    monkeypatch.setattr(settings, "email_max_events_per_message", 2)
    user = await make_user(db_session, "many@example.com")
    instance = await make_filter(db_session, user)
    await make_email_channel(db_session, user)
    for index in range(6):
        listing = await make_listing(db_session, 5200 + index)
        await make_notification(db_session, user, instance, listing)
    transport = FakeMailTransport()

    report = await NotificationDispatcher(
        db_session, ChannelRegistry([email_sender(transport)])
    ).run()

    assert len(transport.sent) == 2
    assert report.sent == 4
    assert report.postponed == 2


# ──────────────────────────── тестовий лист (API) ────────────────────────────


async def _own_email_channel(client: AsyncClient, db_session: AsyncSession, email: str) -> int:
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    user_id = int((await client.get("/me", headers=headers)).json()["id"])
    user = await db_session.get(User, user_id)
    assert user is not None
    channel = await make_email_channel(db_session, user)
    return channel.id


async def test_test_letter_reaches_the_address(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "check@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    channel = await make_email_channel(db_session, user)
    # Лист підтвердження пошти акаунта з реєстрації — не той, який тут міряють.
    mail.reset()

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert mail.recipients == [ADDRESS]
    assert settings.brand_name in mail.last.subject
    assert mail.last.text.strip()


async def test_test_letter_without_smtp_is_503(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """І це саме `email_not_configured`, а не «телеграм не налаштований»."""
    tokens = await create_user_with_tokens(client, "nosmtp-test@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    channel = await make_email_channel(db_session, user)

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 503
    assert error_code(response) == "email_not_configured"


async def test_test_letter_hard_bounce_deactivates_the_channel(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await create_user_with_tokens(client, "bounce-test@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    channel = await make_email_channel(db_session, user)
    app.dependency_overrides[get_mail_transport] = lambda: FakeMailTransport(
        always=MailRejectedError("550 user unknown")
    )

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "email_rejected"
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is False
    app.dependency_overrides.pop(get_mail_transport, None)


async def test_test_letter_temporary_failure_is_502(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Релей мовчить — 502, і канал при цьому не чіпаємо."""
    tokens = await create_user_with_tokens(client, "flaky-test@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    channel = await make_email_channel(db_session, user)
    app.dependency_overrides[get_mail_transport] = lambda: FakeMailTransport(
        always=MailTemporaryError("connection reset")
    )

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 502
    assert error_code(response) == "email_send_failed"
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is True
    app.dependency_overrides.pop(get_mail_transport, None)


async def test_test_letter_on_a_foreign_channel_is_404(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Ізоляція користувачів: чужий канал — 404, і жодного листа."""
    channel_id = await _own_email_channel(client, db_session, "owner-mail@example.com")
    attacker = await create_user_with_tokens(client, "thief-mail@example.com")
    mail.reset()

    response = await client.post(
        f"/channels/{channel_id}/test", headers=auth_headers(attacker["access_token"])
    )

    assert response.status_code == 404
    assert error_code(response) == "channel_not_found"
    assert mail.sent == []


async def test_successful_test_switches_the_channel_back_on(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Типовий шлях: адресу полагодили — перевірка має повернути канал у стрій."""
    tokens = await create_user_with_tokens(client, "revive@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    channel = await make_email_channel(db_session, user, is_active=False)

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is True


# ──────────────────────── падіння ціни доїжджає в лист ────────────────────────
#
# Подія «ціна впала» несе обидві ціни в собі (`app/services/price_drop.py`), і
# канал зобов'язаний віддати їх білдеру. Довго не віддавав: `send()` передавав
# лише `price_shift`, тобто подію стеження, а падіння у фільтра мовчки губилося
# — лист про знижку показував одну поточну ціну замість двох.


async def test_a_price_drop_reaches_the_letter_with_both_prices(
    db_session: AsyncSession,
) -> None:
    """Канал не має губити `price_drop` дорогою до білдера."""
    user = await make_user(db_session, "drop-mail@example.com")
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 5900)
    transport = FakeMailTransport()

    await email_sender(transport).send(
        channel,
        [
            NotificationPayload(
                type=NotificationType.PRICE_DROP,
                listing=listing,
                source_name="Смартфони",
                source_kind=NotificationSourceKind.FILTER,
                price_drop=PriceDrop(
                    was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH"
                ),
            )
        ],
    )

    letter = transport.last
    for part in (letter.html, letter.text):
        assert f"29{NBSP}500{NBSP}грн" in part
        assert f"27{NBSP}800{NBSP}грн" in part
        # Поточної ціни оголошення (25 000 грн) у листі немає: ціни — з події.
        assert f"25{NBSP}000" not in part
