"""Підтвердження поштової адреси й відписка.

Це найважливіший тест каналу пошти, і ось чому. Без підтвердження сервіс —
готовий інструмент розсилання спаму: будь-хто вписує чужу адресу й починає
слати туди оголошення від нашого імені, поки домен не забанять. Тому тут
перевіряється не «щасливий шлях», а рівно межа: **що НЕ дає слати**.

Гарантії ті самі, що в прив'язці Telegram (`tests/test_telegram_link.py`):
одноразовість, термін, чужий код, гасіння попередніх запрошень.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mail import MailConfigError, MailTemporaryError
from app.models import ChannelType, EmailAddress, NotificationChannel
from app.services.email_link import (
    ConfirmStatus,
    confirm_email_address,
    unsubscribe_by_token,
)
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.mail_fakes import FakeMailTransport

ADDRESS = "inbox@example.com"


async def request_confirmation(
    client: AsyncClient, headers: dict[str, str], email: str = ADDRESS
) -> None:
    response = await client.post("/channels/email", headers=headers, json={"email": email})
    assert response.status_code == 202, response.text


async def token_of(session: AsyncSession, email: str = ADDRESS) -> str:
    """Код із листа — його ж людина отримує посиланням."""
    token = await session.scalar(
        select(EmailAddress.confirm_token).where(EmailAddress.email == email)
    )
    assert token is not None
    return token


async def connect_email(
    client: AsyncClient, session: AsyncSession, headers: dict[str, str], email: str = ADDRESS
) -> int:
    """Пройти підтвердження так, як це робить жива людина, і повернути id каналу."""
    await request_confirmation(client, headers, email)
    result = await confirm_email_address(session, token=await token_of(session, email))
    assert result.ok, result.status
    channels = await client.get("/channels", headers=headers)
    assert channels.status_code == 200, channels.text
    return int(next(item["id"] for item in channels.json() if item["type"] == "email"))


# ────────────────────────── запрошення підтвердити ──────────────────────────


async def test_confirmation_letter_goes_to_the_address(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "asks@example.com")
    # Реєстрація щойно надіслала свій лист — підтвердження пошти акаунта. Мова
    # тут не про нього.
    mail.reset()

    response = await client.post(
        "/channels/email", headers=auth_headers(tokens["access_token"]), json={"email": ADDRESS}
    )

    assert response.status_code == 202, response.text
    assert response.json()["email"] == ADDRESS
    assert mail.recipients == [ADDRESS]
    assert "Підтвердьте адресу" in mail.last.subject


async def test_channel_does_not_exist_until_confirmation(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Головна межа: до переходу за посиланням каналу немає, і слати нікуди."""
    tokens = await create_user_with_tokens(client, "pending@example.com")
    headers = auth_headers(tokens["access_token"])

    await request_confirmation(client, headers)

    assert (await client.get("/channels", headers=headers)).json() == []


async def test_address_is_normalized(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """«Vlad@Ex.COM» і «vlad@ex.com» — одна адреса, інакше UNIQUE марний."""
    tokens = await create_user_with_tokens(client, "case@example.com")

    await request_confirmation(client, auth_headers(tokens["access_token"]), "  MiXeD@Example.COM ")

    stored = await db_session.scalar(select(EmailAddress.email))
    assert stored == "mixed@example.com"


async def test_invalid_address_is_rejected_before_sending(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "typo@example.com")
    mail.reset()

    response = await client.post(
        "/channels/email",
        headers=auth_headers(tokens["access_token"]),
        json={"email": "не-адреса"},
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert mail.sent == []


async def test_new_request_replaces_the_previous_invitation(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Живий код у користувача рівно один — як і в прив'язці Telegram."""
    tokens = await create_user_with_tokens(client, "twice@example.com")
    headers = auth_headers(tokens["access_token"])
    await request_confirmation(client, headers)
    first = await token_of(db_session)
    # Пауза проти зловживань міряється від створення запрошення — відсуваємо його.
    await _age_invitation(db_session)

    await request_confirmation(client, headers, "another@example.com")

    assert await db_session.scalar(select(func.count()).select_from(EmailAddress)) == 1
    assert (await confirm_email_address(db_session, token=first)).status is ConfirmStatus.UNKNOWN


async def test_repeated_request_within_a_minute_is_throttled(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Інакше форма — це «надішли N листів на будь-яку чужу адресу» циклом."""
    tokens = await create_user_with_tokens(client, "flood@example.com")
    headers = auth_headers(tokens["access_token"])
    mail.reset()
    await request_confirmation(client, headers)

    response = await client.post(
        "/channels/email", headers=headers, json={"email": "victim@example.com"}
    )

    assert response.status_code == 429
    assert error_code(response) == "email_confirmation_throttled"
    assert mail.recipients == [ADDRESS]


async def test_already_confirmed_address_is_a_conflict(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "again@example.com")
    headers = auth_headers(tokens["access_token"])
    await connect_email(client, db_session, headers)

    response = await client.post("/channels/email", headers=headers, json={"email": ADDRESS})

    assert response.status_code == 409
    assert error_code(response) == "email_already_confirmed"


async def test_request_without_smtp_is_503(client: AsyncClient) -> None:
    """SMTP не налаштований — канал недоступний із поясненням, як бот без токена."""
    tokens = await create_user_with_tokens(client, "nosmtp@example.com")

    response = await client.post(
        "/channels/email", headers=auth_headers(tokens["access_token"]), json={"email": ADDRESS}
    )

    assert response.status_code == 503
    assert error_code(response) == "email_not_configured"


#: Дослівна відповідь релея, яку Resend віддає на недійсний ключ. У тесті вона
#: цінна саме дослівністю: назва провайдера, код SMTP і згадка ключа — рівно те,
#: що не має доїхати до клієнта.
RELAY_REJECTION = "535 5.7.8 Resend: invalid API key"


async def test_smtp_error_text_never_reaches_the_client(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Відповідь релея — не для очей користувача, і навіть не частинами.

    Провайдер на проді — Resend через SMTP-шлюз, тож у сирому тексті їдуть його
    назва, код релея й натяк на нашу конфігурацію. Клієнту лишається `code`, за
    яким він і має розрізняти випадки (README, «Формат помилок»); текст —
    у логах.
    """
    tokens = await create_user_with_tokens(client, "leaky@example.com")
    mail.always = MailTemporaryError(RELAY_REJECTION)

    response = await client.post(
        "/channels/email", headers=auth_headers(tokens["access_token"]), json={"email": ADDRESS}
    )

    assert response.status_code == 502
    assert error_code(response) == "email_send_failed"
    # Не «немає підрядка цілком», а «немає жодної з його прикмет»: витік
    # частинами — той самий витік.
    assert "Resend" not in response.text
    assert "535" not in response.text
    assert RELAY_REJECTION not in response.text


async def test_smtp_config_error_text_never_reaches_the_client(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Те саме для 503: у `MailConfigError` прямо згадані Resend і Mailpit."""
    tokens = await create_user_with_tokens(client, "leaky-config@example.com")
    mail.always = MailConfigError("STARTTLS not supported by mailpit:1025")

    response = await client.post(
        "/channels/email", headers=auth_headers(tokens["access_token"]), json={"email": ADDRESS}
    )

    assert response.status_code == 503
    assert error_code(response) == "email_not_configured"
    assert "mailpit" not in response.text.lower()
    assert "STARTTLS" not in response.text


async def test_email_test_message_hides_the_relay_answer(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """`POST /channels/{id}/test` — той самий шлях і та сама вимога."""
    tokens = await create_user_with_tokens(client, "test-leak@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_email(client, db_session, headers, "test-leak-box@example.com")
    mail.always = MailTemporaryError(RELAY_REJECTION)

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 502
    assert error_code(response) == "email_send_failed"
    assert "Resend" not in response.text
    assert "535" not in response.text


async def test_requests_require_authentication(client: AsyncClient) -> None:
    response = await client.post("/channels/email", json={"email": ADDRESS})

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


# ─────────────────────────────── підтвердження ───────────────────────────────


async def test_confirmation_creates_an_active_channel(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "ok@example.com")
    headers = auth_headers(tokens["access_token"])
    await request_confirmation(client, headers)

    result = await confirm_email_address(db_session, token=await token_of(db_session))

    assert result.status is ConfirmStatus.CONFIRMED
    assert result.email == ADDRESS
    channel = (await client.get("/channels", headers=headers)).json()[0]
    assert channel["type"] == "email"
    assert channel["is_active"] is True
    assert channel["email"] == ADDRESS
    assert channel["linked_at"] is not None


async def test_confirmation_over_http_needs_no_authentication(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Лист відкривають у поштовому клієнті, де сесії немає, — це не помилка."""
    tokens = await create_user_with_tokens(client, "anon@example.com")
    await request_confirmation(client, auth_headers(tokens["access_token"]))
    token = await token_of(db_session)

    response = await client.post("/channels/email/confirm", json={"token": token})

    assert response.status_code == 200, response.text
    assert response.json() == {"email": ADDRESS}


async def test_token_burns_after_first_use(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Одноразовість: повторний перехід за тим самим посиланням нічого не дає."""
    tokens = await create_user_with_tokens(client, "once@example.com")
    await request_confirmation(client, auth_headers(tokens["access_token"]))
    token = await token_of(db_session)
    assert (await confirm_email_address(db_session, token=token)).ok

    repeat = await confirm_email_address(db_session, token=token)

    assert repeat.status is ConfirmStatus.UNKNOWN


async def test_expired_token_is_refused_and_cleaned_up(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "stale@example.com")
    headers = auth_headers(tokens["access_token"])
    await request_confirmation(client, headers)
    token = await token_of(db_session)
    await _expire_invitation(db_session)

    result = await confirm_email_address(db_session, token=token)

    assert result.status is ConfirmStatus.EXPIRED
    assert await db_session.scalar(select(func.count()).select_from(EmailAddress)) == 0
    assert (await client.get("/channels", headers=headers)).json() == []


async def test_expired_token_over_http_is_409(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "stale-http@example.com")
    await request_confirmation(client, auth_headers(tokens["access_token"]))
    token = await token_of(db_session)
    await _expire_invitation(db_session)

    response = await client.post("/channels/email/confirm", json={"token": token})

    assert response.status_code == 409
    assert error_code(response) == "email_confirmation_expired"


async def test_unknown_token_over_http_is_404(client: AsyncClient) -> None:
    response = await client.post("/channels/email/confirm", json={"token": "вигаданий"})

    assert response.status_code == 404
    assert error_code(response) == "email_confirmation_not_found"


async def test_foreign_token_confirms_only_its_own_owner(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Чужий код підключає канал тому, хто його замовляв, а не тому, хто натиснув."""
    owner = await create_user_with_tokens(client, "owner@example.com")
    owner_headers = auth_headers(owner["access_token"])
    await request_confirmation(client, owner_headers, "owner-inbox@example.com")
    token = await token_of(db_session, "owner-inbox@example.com")
    stranger = await create_user_with_tokens(client, "stranger@example.com")

    assert (await confirm_email_address(db_session, token=token)).ok

    assert len((await client.get("/channels", headers=owner_headers)).json()) == 1
    stranger_channels = await client.get(
        "/channels", headers=auth_headers(stranger["access_token"])
    )
    assert stranger_channels.json() == []


async def test_confirming_a_second_address_replaces_the_first(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Адреса в користувача одна: інакше на кожну новинку приходило б два листи."""
    tokens = await create_user_with_tokens(client, "swap@example.com")
    headers = auth_headers(tokens["access_token"])
    await connect_email(client, db_session, headers, "first@example.com")
    await _age_invitation(db_session)
    await request_confirmation(client, headers, "second@example.com")

    assert (
        await confirm_email_address(
            db_session, token=await token_of(db_session, "second@example.com")
        )
    ).ok

    channels = (await client.get("/channels", headers=headers)).json()
    assert [channel["email"] for channel in channels] == ["second@example.com"]
    assert await db_session.scalar(select(func.count()).select_from(EmailAddress)) == 1


# ─────────────────────────────── відписка ───────────────────────────────


async def test_unsubscribe_removes_channel_and_forgets_the_address(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """«Відписатися» має означати «ви більше нічого не отримаєте», а не «вимкнено»."""
    tokens = await create_user_with_tokens(client, "bye@example.com")
    headers = auth_headers(tokens["access_token"])
    await connect_email(client, db_session, headers)
    token = await db_session.scalar(select(EmailAddress.unsubscribe_token))
    assert token is not None

    response = await client.post("/channels/email/unsubscribe", json={"token": token})

    assert response.status_code == 200, response.text
    assert response.json() == {"email": ADDRESS}
    assert (await client.get("/channels", headers=headers)).json() == []
    assert await db_session.scalar(select(func.count()).select_from(EmailAddress)) == 0


async def test_second_unsubscribe_is_still_a_success(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Хто натиснув «відписатися» двічі, має обидва рази побачити «готово»."""
    tokens = await create_user_with_tokens(client, "twice-bye@example.com")
    await connect_email(client, db_session, auth_headers(tokens["access_token"]))
    token = await db_session.scalar(select(EmailAddress.unsubscribe_token))
    assert token is not None
    assert await unsubscribe_by_token(db_session, token=token) == ADDRESS

    response = await client.post("/channels/email/unsubscribe", json={"token": token})

    assert response.status_code == 200
    assert response.json() == {"email": None}


async def test_unsubscribe_touches_only_its_own_owner(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    victim = await create_user_with_tokens(client, "victim@example.com")
    victim_headers = auth_headers(victim["access_token"])
    await connect_email(client, db_session, victim_headers, "victim-inbox@example.com")
    other = await create_user_with_tokens(client, "other@example.com")
    other_headers = auth_headers(other["access_token"])
    await connect_email(client, db_session, other_headers, "other-inbox@example.com")
    victim_token = await db_session.scalar(
        select(EmailAddress.unsubscribe_token).where(
            EmailAddress.email == "victim-inbox@example.com"
        )
    )
    assert victim_token is not None

    await unsubscribe_by_token(db_session, token=victim_token)

    assert (await client.get("/channels", headers=victim_headers)).json() == []
    assert len((await client.get("/channels", headers=other_headers)).json()) == 1


async def test_unsubscribe_with_an_unknown_token_changes_nothing(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "safe@example.com")
    headers = auth_headers(tokens["access_token"])
    await connect_email(client, db_session, headers)

    assert await unsubscribe_by_token(db_session, token="вигаданий") is None

    assert len((await client.get("/channels", headers=headers)).json()) == 1


# ─────────────────────────────── від'єднання ───────────────────────────────


async def test_disconnect_forgets_the_address_too(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Інакше лишилася б підтверджена адреса без каналу — тобто мовчазна згода."""
    tokens = await create_user_with_tokens(client, "drop@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_email(client, db_session, headers)

    response = await client.delete(f"/channels/{channel_id}", headers=headers)

    assert response.status_code == 204
    assert await db_session.scalar(select(func.count()).select_from(EmailAddress)) == 0


async def test_channel_config_carries_address_and_unsubscribe_token(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Доставці не має бути потрібен запит у `email_addresses` заради адреси."""
    tokens = await create_user_with_tokens(client, "config@example.com")
    await connect_email(client, db_session, auth_headers(tokens["access_token"]))

    channel = await db_session.scalar(
        select(NotificationChannel).where(NotificationChannel.type == ChannelType.EMAIL)
    )

    assert channel is not None
    assert channel.config["email"] == ADDRESS
    assert channel.config["unsubscribe_token"]
    assert channel.config["email_address_id"]


# ──────────────────────────────── хелпери ────────────────────────────────


async def _expire_invitation(session: AsyncSession) -> None:
    """Відсунути строк життя коду в минуле — інакше довелося б чекати добу."""
    invitation = await session.scalar(
        select(EmailAddress).where(EmailAddress.confirmed_at.is_(None))
    )
    assert invitation is not None
    invitation.confirm_token_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()


async def _age_invitation(session: AsyncSession) -> None:
    """Постаріти запрошення, щоб пауза проти зловживань не заважала тесту."""
    invitation = await session.scalar(
        select(EmailAddress).where(EmailAddress.confirmed_at.is_(None))
    )
    if invitation is not None:
        invitation.created_at = datetime.now(UTC) - timedelta(minutes=5)
        await session.commit()
