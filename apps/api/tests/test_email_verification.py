"""Підтвердження пошти акаунта й гейт на створення.

Тут перевіряється не «щасливий шлях», а межа — рівно як у
`tests/test_email_link.py`: **що не дає створювати** й **що все одно дає
робити**. Друге не менш важливе за перше: гейт, який заодно забороняє видалити
власний фільтр, замикає людину в кабінеті, з якого нема виходу.

Гарантії коду ті самі чотири, що в прив'язки адреси сповіщень: одноразовість,
термін, чужий/вигаданий код, гасіння попереднього.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mail import MailTemporaryError
from app.models import ChannelType, EmailAddress, NotificationChannel, User
from tests.conftest import (
    DEFAULT_PASSWORD,
    auth_headers,
    create_user_with_tokens,
    error_code,
    filter_payload,
    login_user,
    register_user,
)
from tests.mail_fakes import FakeMailTransport

PUSH_SUBSCRIPTION = {
    "endpoint": "https://fcm.googleapis.com/fcm/send/verify-gate",
    "keys": {
        # Довільні, але правильної довжини: маршрут перевіряє ключі ще до БД, і
        # гейт має спрацювати раніше за цю перевірку.
        "p256dh": (
            "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXY"
            "p5Nksh8U"
        ),
        "auth": "8eDyX_uCN0XRhSbY5hs7Hg",
    },
}


async def unverified_user(client: AsyncClient, email: str) -> dict[str, str]:
    """Зареєструватися й увійти, **не** підтверджуючи пошту."""
    await register_user(client, email, verified=False)
    return await login_user(client, email)


async def token_of(session: AsyncSession, email: str) -> str:
    """Код із листа — той самий, що поїхав людині посиланням."""
    token = await session.scalar(select(User.email_verify_token).where(User.email == email))
    assert token is not None, "коду підтвердження не видано"
    return token


async def verify_via_api(client: AsyncClient, token: str) -> dict[str, object]:
    response = await client.post("/auth/email/confirm", json={"token": token})
    assert response.status_code == 200, response.text
    return dict(response.json())


# ───────────────────────────── лист і код ─────────────────────────────


async def test_registration_sends_the_verification_letter(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Лист іде сам: людина не має знати про існування кнопки «надіслати»."""
    await register_user(client, "fresh@example.com", verified=False)

    assert mail.recipients == ["fresh@example.com"]
    assert "Підтвердьте пошту акаунта" in mail.last.subject
    # Обидві частини листа обов'язкові — інакше він падає в спам.
    assert mail.last.text.strip()
    assert mail.last.html.strip()


async def test_registration_survives_dead_smtp(client: AsyncClient) -> None:
    """Fail-open: без SMTP акаунт усе одно створюється.

    Локальний стек без `SMTP_HOST` — штатний стан, і реєстрація в ньому має
    працювати. Те саме правило, що для Redis і OLX: падіння допоміжного шматка
    не ламає головний сценарій.
    """
    response = await client.post(
        "/auth/register", json={"email": "nosmtp@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 201, response.text
    # Але підтвердженою вона від цього не стала.
    assert response.json()["email_verified_at"] is None


async def test_registration_survives_smtp_failure(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """І коли SMTP є, але відмовляє, — теж."""
    mail.always = MailTemporaryError("451 try again later")

    response = await client.post(
        "/auth/register", json={"email": "flaky-smtp@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 201, response.text
    tokens = await login_user(client, "flaky-smtp@example.com")
    assert (await client.get("/me", headers=auth_headers(tokens["access_token"]))).json()[
        "email_verified_at"
    ] is None


async def test_me_exposes_verification_state(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Без цього поля фронт не покаже ні стану, ні врізки про гейт."""
    tokens = await unverified_user(client, "state@example.com")
    headers = auth_headers(tokens["access_token"])

    assert (await client.get("/me", headers=headers)).json()["email_verified_at"] is None

    await verify_via_api(client, await token_of(db_session, "state@example.com"))

    assert (await client.get("/me", headers=headers)).json()["email_verified_at"] is not None


async def test_confirmation_by_code_lifts_the_gate(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Головний сценарій: код із листа → фільтр створюється."""
    tokens = await unverified_user(client, "lift@example.com")
    headers = auth_headers(tokens["access_token"])
    assert (
        await client.post("/filters", json=filter_payload(), headers=headers)
    ).status_code == 403

    result = await verify_via_api(client, await token_of(db_session, "lift@example.com"))

    assert result["email"] == "lift@example.com"
    assert result["channel_connected"] is False
    assert (
        await client.post("/filters", json=filter_payload(), headers=headers)
    ).status_code == 201


async def test_confirmation_needs_no_session(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Лист відкривають на телефоні, де сесії немає, — заголовка тут не буде."""
    await register_user(client, "phone@example.com", verified=False)

    response = await client.post(
        "/auth/email/confirm", json={"token": await token_of(db_session, "phone@example.com")}
    )

    assert response.status_code == 200, response.text


async def test_code_is_single_use(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Повторний перехід за тим самим посиланням — рівно як вигаданий код."""
    await register_user(client, "twice@example.com", verified=False)
    token = await token_of(db_session, "twice@example.com")
    await verify_via_api(client, token)

    response = await client.post("/auth/email/confirm", json={"token": token})

    assert response.status_code == 404
    assert error_code(response) == "email_verification_not_found"


async def test_made_up_code_is_404(client: AsyncClient) -> None:
    response = await client.post("/auth/email/confirm", json={"token": "definitely-not-a-token"})

    assert response.status_code == 404
    assert error_code(response) == "email_verification_not_found"


async def test_expired_code_is_409_and_burns(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Прострочений код гасне одразу: він уже ні на що не придатний."""
    await register_user(client, "stale@example.com", verified=False)
    token = await token_of(db_session, "stale@example.com")
    user = await db_session.scalar(select(User).where(User.email == "stale@example.com"))
    assert user is not None
    user.email_verify_token_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    response = await client.post("/auth/email/confirm", json={"token": token})

    assert response.status_code == 409
    assert error_code(response) == "email_verification_expired"
    await db_session.refresh(user)
    assert user.email_verify_token is None
    assert user.email_verified_at is None


async def test_new_letter_replaces_the_previous_code(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Живий код у користувача завжди один."""
    tokens = await unverified_user(client, "replace@example.com")
    first = await token_of(db_session, "replace@example.com")
    # Пауза між листами відрахована від першого — відсуваємо її в минуле.
    user = await db_session.scalar(select(User).where(User.email == "replace@example.com"))
    assert user is not None
    user.email_verify_sent_at = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.commit()

    resend = await client.post(
        "/me/email/verification", headers=auth_headers(tokens["access_token"])
    )
    assert resend.status_code == 202, resend.text

    assert (await client.post("/auth/email/confirm", json={"token": first})).status_code == 404
    await verify_via_api(client, await token_of(db_session, "replace@example.com"))


async def test_resend_is_throttled(client: AsyncClient, mail: FakeMailTransport) -> None:
    """Інакше кнопка — це «завали свою скриньку листами» циклом."""
    tokens = await unverified_user(client, "flood-account@example.com")

    response = await client.post(
        "/me/email/verification", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 429
    assert error_code(response) == "email_confirmation_throttled"
    # Другого листа не було: рахуємо разом із тим, що пішов при реєстрації.
    assert len(mail.sent) == 1


async def test_failed_send_does_not_lock_the_button(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Пауза рахується від надісланого листа, а не від спроби.

    Інакше збій SMTP при реєстрації замикав би «Надіслати ще раз» на хвилину —
    саме тоді, коли він найпотрібніший.
    """
    mail.always = MailTemporaryError("451 try again later")
    tokens = await unverified_user(client, "retry@example.com")
    mail.always = None

    response = await client.post(
        "/me/email/verification", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 202, response.text
    assert mail.recipients == ["retry@example.com"]


async def test_resend_without_smtp_is_503(client: AsyncClient) -> None:
    """Той самий код, що й на підключенні пошти: клієнт уже вміє його читати."""
    tokens = await unverified_user(client, "nosmtp-resend@example.com")

    response = await client.post(
        "/me/email/verification", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 503
    assert error_code(response) == "email_not_configured"


async def test_resend_on_verified_account_is_409(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    tokens = await create_user_with_tokens(client, "done@example.com")

    response = await client.post(
        "/me/email/verification", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 409
    assert error_code(response) == "email_already_verified"


async def test_resend_requires_authentication(client: AsyncClient) -> None:
    assert (await client.post("/me/email/verification")).status_code == 401


# ──────────────────────────────── гейт ────────────────────────────────


async def test_creating_a_filter_is_closed(client: AsyncClient) -> None:
    tokens = await unverified_user(client, "gate-filter@example.com")

    response = await client.post(
        "/filters", json=filter_payload(), headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403
    assert error_code(response) == "email_not_verified"


async def test_telegram_link_token_is_closed(client: AsyncClient) -> None:
    tokens = await unverified_user(client, "gate-telegram@example.com")

    response = await client.post(
        "/channels/telegram/link-token", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403
    assert error_code(response) == "email_not_verified"


async def test_email_channel_is_closed(client: AsyncClient, mail: FakeMailTransport) -> None:
    """І жодного листа: гейт спрацьовує до того, як щось піде на чужу адресу."""
    tokens = await unverified_user(client, "gate-email@example.com")
    mail.reset()

    response = await client.post(
        "/channels/email",
        headers=auth_headers(tokens["access_token"]),
        json={"email": "victim@example.com"},
    )

    assert response.status_code == 403
    assert error_code(response) == "email_not_verified"
    assert mail.sent == []


async def test_webpush_subscription_is_closed(client: AsyncClient, vapid: str) -> None:
    tokens = await unverified_user(client, "gate-push@example.com")

    response = await client.post(
        "/channels/webpush",
        headers=auth_headers(tokens["access_token"]),
        json=PUSH_SUBSCRIPTION,
    )

    assert response.status_code == 403
    assert error_code(response) == "email_not_verified"


async def test_reading_and_cleaning_up_stay_open(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Гейт — про створення нового, а не про замикання кабінету.

    Фільтр створюємо ще підтвердженим користувачем, а потім знімаємо
    підтвердження: так виглядає наявний користувач, який ще не пройшов
    підтвердження, — з даними, які вже є, і які він має право прибрати.
    """
    tokens = await create_user_with_tokens(client, "cleanup@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await client.post("/filters", json=filter_payload(), headers=headers)
    assert created.status_code == 201, created.text
    filter_id = created.json()["id"]

    user = await db_session.scalar(select(User).where(User.email == "cleanup@example.com"))
    assert user is not None
    user.email_verified_at = None
    await db_session.commit()

    assert (await client.get("/filters", headers=headers)).status_code == 200
    assert (await client.get(f"/filters/{filter_id}", headers=headers)).status_code == 200
    assert (await client.get(f"/filters/{filter_id}/listings", headers=headers)).status_code == 200
    assert (await client.get("/channels", headers=headers)).status_code == 200
    assert (await client.get("/notifications", headers=headers)).status_code == 200
    assert (
        await client.put(
            f"/filters/{filter_id}", json=filter_payload("Інша назва"), headers=headers
        )
    ).status_code == 200
    assert (
        await client.patch(
            f"/filters/{filter_id}/active", json={"is_active": False}, headers=headers
        )
    ).status_code == 200
    assert (await client.delete(f"/filters/{filter_id}", headers=headers)).status_code == 204


async def test_gate_does_not_stop_existing_filters(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Воркер гейту не бачить: уже створений фільтр лишається активним."""
    tokens = await create_user_with_tokens(client, "worker@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await client.post("/filters", json=filter_payload(), headers=headers)
    assert created.status_code == 201, created.text

    user = await db_session.scalar(select(User).where(User.email == "worker@example.com"))
    assert user is not None
    user.email_verified_at = None
    await db_session.commit()

    listed = await client.get("/filters", headers=headers)
    assert listed.status_code == 200
    assert [item["is_active"] for item in listed.json()] == [True]


# ────────────────── автопідключення пошти акаунта ──────────────────


async def make_invitation(session: AsyncSession, user_id: int, email: str) -> EmailAddress:
    """Непідтверджене запрошення прямо в БД — рядок «з-перед гейта».

    Через API його вже не створити: непідтвердженому користувачу `POST
    /channels/email` віддає 403, а підтвердженому власна адреса підключається
    без листа. А в базі такі рядки є — їх лишили наявні користувачі, які
    замовили підтвердження адреси ще до появи гейта. Саме заради них цей
    напрямок і потрібен.
    """
    invitation = EmailAddress(
        user_id=user_id,
        email=email,
        confirm_token=f"invite-{email}",
        confirm_token_expires_at=datetime.now(UTC) + timedelta(hours=12),
        unsubscribe_token=f"unsub-{email}",
    )
    session.add(invitation)
    await session.commit()
    return invitation


async def test_pending_invitation_on_own_address_is_adopted(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Напрямок перший: запрошення висіло → підтвердження акаунта його підбирає.

    Просити людину натиснути ще й перше посилання після того, як вона щойно
    довела доступ до тієї самої скриньки, було б знущанням.
    """
    email = "adopt@example.com"
    tokens = await unverified_user(client, email)
    headers = auth_headers(tokens["access_token"])
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    invitation = await make_invitation(db_session, user.id, email)

    result = await verify_via_api(client, await token_of(db_session, email))

    assert result["channel_connected"] is True
    channels = (await client.get("/channels", headers=headers)).json()
    assert [(item["type"], item["is_active"], item["email"]) for item in channels] == [
        ("email", True, email)
    ]
    await db_session.refresh(invitation)
    assert invitation.confirmed_at is not None
    assert invitation.confirm_token is None


async def test_foreign_pending_invitation_is_not_adopted(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Інша адреса лишається непідтвердженою: доступ до неї ніхто не доводив."""
    email = "keeps@example.com"
    tokens = await unverified_user(client, email)
    headers = auth_headers(tokens["access_token"])
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    invitation = await make_invitation(db_session, user.id, "someone@example.com")

    result = await verify_via_api(client, await token_of(db_session, email))

    assert result["channel_connected"] is False
    assert (await client.get("/channels", headers=headers)).json() == []
    await db_session.refresh(invitation)
    assert invitation.confirmed_at is None


async def test_own_address_connects_without_a_letter(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Напрямок другий: підтверджений користувач подає свою ж адресу логіна."""
    email = "self@example.com"
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    mail.reset()

    response = await client.post("/channels/email", headers=headers, json={"email": email})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body == {"email": email, "expires_at": None, "confirmed": True}
    assert mail.sent == [], "другий лист на ту саму скриньку нічого б не додав"
    channels = (await client.get("/channels", headers=headers)).json()
    assert [(item["type"], item["is_active"], item["email"]) for item in channels] == [
        ("email", True, email)
    ]


async def test_own_address_connects_even_without_smtp(client: AsyncClient) -> None:
    """SMTP потрібен рівно тоді, коли справді треба щось надіслати."""
    email = "self-nosmtp@example.com"
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])

    response = await client.post("/channels/email", headers=headers, json={"email": email})

    assert response.status_code == 202, response.text
    assert response.json()["confirmed"] is True


async def test_connected_account_email_can_be_used_for_delivery(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Канал без листа має бути повноцінним, а не «активним, але порожнім».

    Доставка бере адресу й код відписки з `config`; без них канал виглядав би
    робочим і мовчки нічого не надсилав.
    """
    email = "delivery@example.com"
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    await client.post("/channels/email", headers=headers, json={"email": email})

    channel = await db_session.scalar(
        select(NotificationChannel).where(NotificationChannel.type == ChannelType.EMAIL)
    )
    assert channel is not None
    assert channel.config["email"] == email
    assert channel.config["unsubscribe_token"]
    address = await db_session.scalar(select(EmailAddress))
    assert address is not None
    assert channel.config["email_address_id"] == address.id


async def test_account_email_replaces_the_previous_address(
    client: AsyncClient, db_session: AsyncSession, mail: FakeMailTransport
) -> None:
    """Адреса в користувача одна — і підключення без листа не виняток.

    Інакше стара адреса лишилася б у базі з живим кодом відписки, але без
    каналу: рядок, який ні на що не впливає й нікому не видимий.
    """
    email = "replace-address@example.com"
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    await make_invitation(db_session, user.id, "old@example.com")

    response = await client.post("/channels/email", headers=headers, json={"email": email})

    assert response.status_code == 202, response.text
    addresses = list(await db_session.scalars(select(EmailAddress.email)))
    assert addresses == [email]


async def test_other_address_still_needs_a_letter(
    client: AsyncClient, mail: FakeMailTransport
) -> None:
    """Для чужої адреси не змінилося нічого — інакше це знову спам-машина."""
    tokens = await create_user_with_tokens(client, "sender@example.com")
    headers = auth_headers(tokens["access_token"])
    mail.reset()

    response = await client.post(
        "/channels/email", headers=headers, json={"email": "stranger@example.com"}
    )

    assert response.status_code == 202, response.text
    assert response.json()["confirmed"] is False
    assert mail.recipients == ["stranger@example.com"]
    assert (await client.get("/channels", headers=headers)).json() == []
