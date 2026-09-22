"""Вебхук як платна межа полиці — і те, що наявні вебхуки її переживають.

🔴 **Головний тест файлу — `test_free_plan_keeps_delivering_to_existing_webhook`.**
Решта перевіряє, що межа працює; він перевіряє, що вона стоїть **у
правильному місці**. Найпростіший спосіб «зробити вебхук платним» — спитати
полицю в диспетчері доставки, і виглядав би він охайно: один `if` у
`app/services/delivery.py`, і безкоштовні користувачі вебхука не отримують. Ця
правка мовчки відібрала б канал у людей, у яких він уже працював, — а рішення
власника прямо каже протилежне: хто налаштував вебхук на `free`, продовжує
його отримувати; не можна завести **новий**.

Тому межа стоїть на мутації (`ChannelService._ensure_webhook_allowed()`), а
цей файл тримає обидва береги: три тести доводять, що завести чи оживити
вебхук на `free` не вийде, і один — що вже живий вебхук доставляє далі. Якщо
хтось перенесе перевірку в доставку, зелений залишиться перший берег, а впаде
саме той тест, який описує рішення.

Полиця тут скрізь переставляється **після** створення каналу — так само, як це
буває насправді: вебхук заводять на платній, а потім перестають платити.
Завести його на `free` неможливо за побудовою, тож інакше й не вийшло б.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import ChannelRegistry
from app.channels.webhook import WebhookChannelSender
from app.models import ChannelType, DeliveryStatus, NotificationChannel
from app.models.user import Plan
from app.services.channels import ChannelService
from app.services.delivery import NotificationDispatcher
from app.webhook import WebhookSender
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.delivery_helpers import (
    make_filter,
    make_listing,
    make_notification,
    make_user,
    make_webhook_channel,
)
from tests.webhook_fakes import URL, FakeWebhookTransport


async def set_plan(session: AsyncSession, email: str, plan: Plan) -> None:
    """Переставити полицю повз HTTP — «адміністратор зробив `UPDATE` руками».

    Копія `set_plan()` з `tests/test_plans.py` (там же — `set_watch_plan()` у
    `tests/test_watches.py`): у наборі це усталений спосіб, а спільного хелпера
    для нього немає. `expire_all()` тут навантажений: застосунок ділить сесію з
    тестом, тож без нього користувач лишився б у identity map зі старою полицею
    і `/me` віддав би вчорашню правду.
    """
    await session.execute(
        text("UPDATE users SET plan = :plan WHERE email = :email"),
        {"plan": plan.value, "email": email},
    )
    await session.commit()
    session.expire_all()


async def user_headers(client: AsyncClient, email: str) -> dict[str, str]:
    tokens = await create_user_with_tokens(client, email)
    return auth_headers(tokens["access_token"])


async def connect(client: AsyncClient, headers: dict[str, str], url: str = URL) -> Response:
    return await client.post("/channels/webhook", json={"url": url}, headers=headers)


async def no_sleep(_seconds: float) -> None: ...


def channel_sender() -> tuple[WebhookChannelSender, FakeWebhookTransport]:
    """Той самий фейковий вебхук-транспорт, що в `tests/test_webhook_channel.py`."""
    transport = FakeWebhookTransport()
    sender = WebhookSender(transport, max_retries=0, min_interval_per_url=0, sleep=no_sleep)
    return WebhookChannelSender(sender), transport


# ─────────────────────────── межа: створення ───────────────────────────


async def test_free_plan_cannot_connect_a_webhook(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """`free` + спроба завести вебхук → 403 із причиною, яку можна прочитати.

    403, а не 409: ліміт фільтрів — конфлікт зі станом («вимкни інший, і
    вийде»), а тут стан ні до чого — скільки каналів не видали, вебхук на
    `free` не з'явиться. Форма та сама, що в `email_not_verified`.
    """
    email = "free-no-webhook@example.com"
    headers = await user_headers(client, email)
    await set_plan(db_session, email, Plan.FREE)

    response = await connect(client, headers)

    assert response.status_code == 403, response.text
    assert error_code(response) == "webhook_requires_paid_plan"
    # Причина названа словами, а не самим кодом: це єдине, що людина побачить.
    assert "платному тарифі" in response.json()["error"]["message"]


async def test_refusal_leaves_no_channel_behind(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """Відмова саме відмовляє, а не заводить вимкнений канал «про запас».

    Перевірка не зайва: гейт стоїть **перед** `validate_url` і перед записом,
    тож у базі не має лишитися нічого — інакше в списку каналів людини висів
    би вебхук, якого вона не має права мати.
    """
    email = "free-webhook-no-trace@example.com"
    headers = await user_headers(client, email)
    await set_plan(db_session, email, Plan.FREE)

    await connect(client, headers)

    listed = await client.get("/channels", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [channel for channel in listed.json() if channel["type"] == "webhook"] == []


async def test_free_plan_is_refused_before_the_url_is_judged(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """Причина відмови одна — і вона не в адресі.

    Людині, якій вебхук не належить за тарифом, безглуздо спершу розповідати,
    що в неї `localhost` у полі: полагодивши адресу, вона впреться в те саме.
    Тому полиця питається першою, і код відповіді — `webhook_requires_paid_plan`,
    а не `webhook_url_private_host`.
    """
    email = "free-webhook-bad-url@example.com"
    headers = await user_headers(client, email)
    await set_plan(db_session, email, Plan.FREE)

    response = await connect(client, headers, url="http://localhost:8080/hook")

    assert response.status_code == 403, response.text
    assert error_code(response) == "webhook_requires_paid_plan"


# ─────────────────────────── межа: ввімкнення ───────────────────────────


async def test_free_plan_cannot_switch_on_a_disabled_webhook(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """🔴 Друга половина межі: вимкнений вебхук на `free` не вмикається назад.

    Без неї межа була б декоративною — «вимкни й перевір» стало б обхідним
    шляхом повз полицю рівно так само, як «вимкни фільтр, прискор, увімкни»
    (`FilterService._ensure_interval_allowed()`).

    Транспорту при цьому не турбуємо: полиця питається **до** відправки, бо
    стукати в чужий приймач, щоб потім усе одно відповісти 403, — це витрата
    чужого часу заради нічого.
    """
    email = "free-webhook-reenable@example.com"
    headers = await user_headers(client, email)
    created = await connect(client, headers)
    assert created.status_code == 201, created.text
    channel_id = created.json()["channel"]["id"]

    await set_plan(db_session, email, Plan.FREE)
    channel = await db_session.get(NotificationChannel, channel_id)
    assert channel is not None
    channel.is_active = False
    await db_session.commit()
    webhooks.sent.clear()

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 403, response.text
    assert error_code(response) == "webhook_requires_paid_plan"
    assert webhooks.sent == []
    await db_session.refresh(channel)
    assert channel.is_active is False


async def test_free_plan_may_still_test_a_working_webhook(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """Перевірити **увімкнений** вебхук на `free` можна — це не створення.

    Пара до попереднього, і саме вона робить межу межею, а не забороною на
    слово «вебхук»: людина з успадкованим каналом має могти переконатися, що
    він живий. Заборонивши й це, ми б відібрали в неї єдиний спосіб
    діагностувати власну інтеграцію.
    """
    email = "free-webhook-test-ok@example.com"
    headers = await user_headers(client, email)
    created = await connect(client, headers)
    channel_id = created.json()["channel"]["id"]
    await set_plan(db_session, email, Plan.FREE)
    webhooks.sent.clear()

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert [sent.url for sent in webhooks.sent] == [URL]


async def test_free_plan_keeps_an_existing_webhook_in_the_list(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """Полиця нічого не вимикає заднім числом — канал лишається активним.

    Ні міграції, ні скрипта, ні лінивого «вимкнемо при першому зверненні»:
    перехід на `free` не має торкатися вже наявного каналу взагалі.
    """
    email = "free-webhook-survives@example.com"
    headers = await user_headers(client, email)
    await connect(client, headers)
    await set_plan(db_session, email, Plan.FREE)

    listed = await client.get("/channels", headers=headers)

    assert listed.status_code == 200, listed.text
    hooks = [channel for channel in listed.json() if channel["type"] == "webhook"]
    assert len(hooks) == 1
    assert hooks[0]["is_active"] is True
    assert hooks[0]["webhook_url"] == URL


# ───────────────────── доставка: межі тут немає ─────────────────────


async def test_free_plan_keeps_delivering_to_existing_webhook(db_session: AsyncSession) -> None:
    """🔴 Найважливіший тест файлу: `free` + живий вебхук → сповіщення дійшло.

    Він падає, щойно хтось поставить перевірку полиці в шлях доставки
    (`app/services/delivery.py`, `app/tasks/delivery.py`) — і саме для цього
    написаний. Grandfathering — рішення власника продукту: хто вже налаштував
    вебхук на безкоштовній полиці, продовжує його отримувати.

    Тут немає ні HTTP, ні гейта каналів — диспетчер викликається напряму, бо
    доводити треба саме те, що **він** про полицю не питає.
    """
    user = await make_user(db_session, "free-hook-delivery@example.com")
    instance = await make_filter(db_session, user)
    await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 79401)
    notification = await make_notification(db_session, user, instance, listing)
    # Полиця переставляється останньою: `expire_all()` всередині скидає
    # identity map, тож усе, що тестові потрібне з ORM-об'єктів, має бути вже
    # прочитаним. Це та сама причина, з якої в решті файлу полиця йде після
    # створення каналу.
    await set_plan(db_session, "free-hook-delivery@example.com", Plan.FREE)
    hook, transport = channel_sender()

    report = await NotificationDispatcher(db_session, ChannelRegistry([hook])).run()

    assert report.sent == 1
    assert [sent.url for sent in transport.sent] == [URL]
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


# ───────────────────────── платна полиця — як досі ─────────────────────────


async def test_paid_plan_connects_a_webhook_exactly_as_before(
    client: AsyncClient, webhooks: FakeWebhookTransport
) -> None:
    """`paid` — біт у біт сьогоднішня поведінка: 201, канал і секрет.

    Пара до `test_paid_plan_is_exactly_todays_global_limits`
    (`tests/test_plans.py`): нова вісь не має нічого змінити нагорі.
    """
    headers = await user_headers(client, "paid-webhook@example.com")

    response = await connect(client, headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["channel"]["type"] == ChannelType.WEBHOOK.value
    assert body["channel"]["is_active"] is True
    assert body["channel"]["webhook_url"] == URL
    assert body["secret"]


async def test_paid_plan_switches_a_disabled_webhook_back_on(
    client: AsyncClient, db_session: AsyncSession, webhooks: FakeWebhookTransport
) -> None:
    """`paid` + вимкнений вебхук → перевірка вмикає його назад, як і раніше."""
    headers = await user_headers(client, "paid-webhook-reenable@example.com")
    created = await connect(client, headers)
    channel_id = created.json()["channel"]["id"]
    channel = await db_session.get(NotificationChannel, channel_id)
    assert channel is not None
    channel.is_active = False
    await db_session.commit()

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 200, response.text
    await db_session.refresh(channel)
    assert channel.is_active is True


# ───────────────────────── профіль знає межу заздалегідь ─────────────────────


@pytest.mark.parametrize(
    ("plan", "expected"),
    [(Plan.PAID, True), (Plan.FREE, False)],
)
async def test_profile_says_whether_the_webhook_is_available(
    client: AsyncClient, db_session: AsyncSession, plan: Plan, expected: bool
) -> None:
    """`GET /me` віддає межу до спроби, щоб веб не показував кнопку в нікуди.

    Це те саме, для чого в профілі лежать три числа полиці: єдине місце, де
    людина дізнається правду про свою полицю **до** того, як упреться в неї
    відмовою.
    """
    email = f"webhook-profile-{plan.value}@example.com"
    headers = await user_headers(client, email)
    await set_plan(db_session, email, plan)

    response = await client.get("/me", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["webhook_allowed"] is expected


async def test_service_gate_agrees_with_the_profile(db_session: AsyncSession) -> None:
    """Сервіс і профіль читають одну й ту саму вісь, а не дві схожі.

    Захист від найтихішої з можливих розбіжностей: `if plan == Plan.FREE` у
    сервісі й `webhook_allowed` у схемі жили б собі мирно, доки хтось не
    додасть третю полицю — і тоді розійшлися б мовчки. Обидва читають
    `PlanLimits`, і цей тест не дає це роз'єднати.
    """
    user = await make_user(db_session, "gate-agrees@example.com")
    user_id = user.id
    await set_plan(db_session, "gate-agrees@example.com", Plan.FREE)

    limits = await ChannelService(db_session)._limits_for(user_id)

    assert limits.webhook_allowed is False
