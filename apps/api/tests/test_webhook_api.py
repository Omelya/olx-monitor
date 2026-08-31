"""`/channels/webhook` — створення каналу, секрет і відмови на небезпечні адреси.

Головні твердження файлу два, і обидва — про секрет:

* він **повертається рівно один раз**, у відповіді на створення;
* його немає в жодній іншій відповіді API, зокрема в `GET /channels`.

Решта — що небезпечна адреса не доходить до бази взагалі, і що кожна причина
відмови має власний `code`, за яким фронт може сказати людині, що виправляти.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChannelType, NotificationChannel
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.webhook_fakes import FakeWebhookTransport

URL = "https://hooks.example.com/olx"


async def user_headers(client: AsyncClient, email: str) -> dict[str, str]:
    tokens = await create_user_with_tokens(client, email)
    return auth_headers(tokens["access_token"])


async def connect(client: AsyncClient, headers: dict[str, str], url: str = URL) -> Response:
    return await client.post("/channels/webhook", json={"url": url}, headers=headers)


# ──────────────────────────── створення каналу ────────────────────────────


async def test_connecting_creates_an_active_channel(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    headers = await user_headers(client, "hook@example.com")

    response = await connect(client, headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["channel"]["type"] == "webhook"
    assert body["channel"]["is_active"] is True
    assert body["channel"]["webhook_url"] == URL
    assert body["secret"], "секрет має приїхати разом із каналом"


async def test_secret_is_never_returned_again(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """⚠️ Головна вимога безпеки: секрет видно один раз і більше ніде."""
    headers = await user_headers(client, "secret@example.com")
    created = (await connect(client, headers)).json()
    secret = created["secret"]

    listing = await client.get("/channels", headers=headers)

    assert listing.status_code == 200
    (channel,) = listing.json()
    assert channel["webhook_url"] == URL, "адреса — так"
    assert "secret" not in channel, "секрет — ні"
    # І його немає ніде в тілі відповіді, навіть під іншим ім'ям.
    assert secret not in listing.text


async def test_reconnecting_the_same_url_rotates_the_secret(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """Ідемпотентно за адресою, але секрет новий — це спосіб відновити втрачений."""
    headers = await user_headers(client, "again@example.com")

    first = (await connect(client, headers)).json()
    second = (await connect(client, headers)).json()

    assert first["channel"]["id"] == second["channel"]["id"], "другого каналу не з'явилось"
    assert first["secret"] != second["secret"], "секрет обернувся"
    assert len((await client.get("/channels", headers=headers)).json()) == 1


async def test_different_urls_are_different_channels(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    headers = await user_headers(client, "two-hooks@example.com")

    await connect(client, headers, "https://hooks.example.com/one")
    await connect(client, headers, "https://hooks.example.com/two")

    assert len((await client.get("/channels", headers=headers)).json()) == 2


async def test_secret_is_stored_but_not_exposed(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """У базі секрет є — інакше підписувати було б нічим."""
    headers = await user_headers(client, "stored@example.com")
    secret = (await connect(client, headers)).json()["secret"]

    channel = await db_session.scalar(
        select(NotificationChannel).where(NotificationChannel.type == ChannelType.WEBHOOK)
    )
    assert channel is not None
    assert channel.config["secret"] == secret
    assert channel.config["url"] == URL


# ─────────────────────────── відмови на SSRF ───────────────────────────


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://localhost/hook", "webhook_url_private_host"),
        ("https://127.0.0.1/hook", "webhook_url_private_host"),
        ("https://169.254.169.254/latest/meta-data/", "webhook_url_private_host"),
        ("https://10.0.0.1/hook", "webhook_url_private_host"),
        ("https://postgres:5432/hook", "webhook_url_private_host"),
        ("https://metadata.google.internal/x", "webhook_url_private_host"),
    ],
)
async def test_dangerous_urls_are_refused_with_their_own_code(
    client: AsyncClient, webhooks: FakeWebhookTransport, url: str, code: str
) -> None:
    """⚠️ Ці адреси не мають доходити до бази взагалі."""
    headers = await user_headers(client, f"ssrf-{abs(hash(url))}@example.com")

    response = await connect(client, headers, url)

    assert response.status_code == 422, response.text
    assert error_code(response) == code
    assert (await client.get("/channels", headers=headers)).json() == []


async def test_http_is_refused_by_default(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """Тіло підписане, але не зашифроване — по http його читає будь-хто дорогою."""
    headers = await user_headers(client, "plain@example.com")

    response = await connect(client, headers, "http://hooks.example.com/olx")

    assert response.status_code == 422
    assert error_code(response) == "webhook_url_scheme"


async def test_http_is_accepted_when_explicitly_allowed(
    client: AsyncClient, webhooks: FakeWebhookTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`WEBHOOK_ALLOW_HTTP` — ручка для локального приймача в compose."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "webhook_allow_http", True)
    headers = await user_headers(client, "devhook@example.com")

    response = await connect(client, headers, "http://hooks.example.com/olx")

    assert response.status_code == 201, response.text


async def test_allowing_http_still_refuses_private_hosts(
    client: AsyncClient, webhooks: FakeWebhookTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """⚠️ Ручка про схему, а не про SSRF: внутрішні адреси лишаються закритими."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "webhook_allow_http", True)
    headers = await user_headers(client, "devhook2@example.com")

    response = await connect(client, headers, "http://localhost:5432/x")

    assert response.status_code == 422
    assert error_code(response) == "webhook_url_private_host"


# ───────────────────────────── вимкнений канал ─────────────────────────────


async def test_disabled_webhooks_answer_503(client: AsyncClient) -> None:
    """Без фікстури `webhooks` канал вимкнений — і мовчазно каналу не заводимо.

    Зберегти адресу, у яку сервіс не піде, — та сама обіцянка, якої він не
    виконає, що й підписка push без VAPID.
    """
    headers = await user_headers(client, "off@example.com")

    response = await connect(client, headers)

    assert response.status_code == 503
    assert error_code(response) == "webhook_not_configured"


# ────────────────────────── перевірка й від'єднання ──────────────────────────


async def test_test_endpoint_sends_a_signed_probe(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """`POST /channels/{id}/test` шле той самий конверт із `event.type = test`."""
    headers = await user_headers(client, "probe@example.com")
    channel_id = (await connect(client, headers)).json()["channel"]["id"]

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["delivered"] is True
    (sent,) = webhooks.sent
    assert sent.json()["event"]["type"] == "test"
    assert sent.url == URL


async def test_disconnecting_removes_the_channel(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    headers = await user_headers(client, "bye@example.com")
    channel_id = (await connect(client, headers)).json()["channel"]["id"]

    response = await client.delete(f"/channels/{channel_id}", headers=headers)

    assert response.status_code == 204
    assert (await client.get("/channels", headers=headers)).json() == []


async def test_someone_elses_webhook_is_a_404(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """Ізоляція користувачів така сама, як у решти каналів."""
    owner = await user_headers(client, "owner@example.com")
    channel_id = (await connect(client, owner)).json()["channel"]["id"]
    stranger = await user_headers(client, "stranger@example.com")

    response = await client.delete(f"/channels/{channel_id}", headers=stranger)

    assert response.status_code == 404


# ──────────────── критерій роадмапу: видно в GET /notifications ────────────────


async def test_failed_webhook_is_a_separate_delivery_status_in_history(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """**Критерій роадмапу дослівно**: падіння вебхука видно в `GET /notifications`.

    Тобто рівно так само, як уже поводяться три наявні канали: подія `sent`
    (бо Telegram доїхав), а в `deliveries` окремий рядок `webhook` зі статусом
    `failed` і машиночитною причиною `send_failed`.
    """
    from app.channels import ChannelRegistry, TelegramChannelSender
    from app.models import User
    from app.services.delivery import NotificationDispatcher
    from app.telegram import TelegramSender
    from app.webhook import WebhookTemporaryError
    from tests.delivery_helpers import (
        make_channel,
        make_filter,
        make_listing,
        make_notification,
    )
    from tests.telegram_fakes import FakeTransport, RecordingSleeper
    from tests.test_webhook_channel import channel_sender

    tokens = await create_user_with_tokens(client, "history@example.com")
    headers = auth_headers(tokens["access_token"])
    user = await db_session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None

    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.WEBHOOK,
        config={"url": URL, "secret": "s"},
        is_active=True,
    )
    db_session.add(channel)
    await db_session.commit()
    listing = await make_listing(db_session, 7777)
    await make_notification(db_session, user, instance, listing)

    telegram = FakeTransport()
    hook, _ = channel_sender(WebhookTemporaryError("приймач відповів 500"))
    dispatcher = NotificationDispatcher(
        db_session,
        ChannelRegistry(
            [
                TelegramChannelSender(
                    TelegramSender(telegram, sleep=RecordingSleeper(), min_interval_per_chat=0)
                ),
                hook,
            ]
        ),
    )
    await dispatcher.run()

    response = await client.get("/notifications", headers=headers)

    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["delivery_status"] == "sent", "Telegram доїхав — подія не провалена"

    rows = {row["channel_type"]: row for row in item["deliveries"]}
    assert rows["telegram"]["status"] == "sent"
    assert rows["webhook"]["status"] == "failed", "вебхук видно окремим статусом"
    assert rows["webhook"]["failure"] == "send_failed"
    # Текст помилки чужого сервера користувачу не показується — як і в решти.
    assert "error" not in rows["webhook"]
