"""Видалення акаунта з вікном відновлення: `DELETE /me` і `POST /auth/restore`.

Головне тут — **не розповісти зайвого**. Логін навмисно відповідає однаково на
невірний email і на невірний пароль (`app/services/auth.py`), і код
`account_deleted` не має цього ламати: він з'являється лише після того, як
пароль зійшовся. Найважливіший тест файлу саме про це — «невірний пароль до
видаленого акаунта відповідає рівно так само, як до живого».

Друге за важливістю — що м'яке видалення справді вимикає акаунт скрізь, а не
лише на формі входу: токени (і access, і refresh), опитування фільтрів,
доставка сповіщень. Без цього людина «видалилася» й далі отримує листи.

Третє — прибирання. Воно єдине в сервісі щось видаляє назавжди, тож перевірено
з обох боків: що бере лише прострочених і що **не чіпає `listings`** — ті
глобальні й спільні, і зникнути разом з одним користувачем не мають права.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient, Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import ChannelRegistry, TelegramChannelSender
from app.core.config import settings
from app.models import DeliveryStatus, Filter, FilterMatch, Listing, User
from app.olx import DEFAULT_MAX_PAGES, MAX_LIMIT, OlxRequestStats, SearchPage
from app.olx.client import ShouldContinue
from app.schemas.filter import FilterParams
from app.services.accounts import purge_expired_accounts, restore_deadline
from app.services.delivery import NotificationDispatcher
from app.services.polling import FilterPoller, PollStatus, select_due_filter_ids
from app.telegram import TelegramSender
from tests.conftest import (
    DEFAULT_PASSWORD,
    auth_headers,
    create_user_with_tokens,
    error_code,
    filter_payload,
    login_user,
    register_user,
)
from tests.delivery_helpers import (
    make_channel,
    make_filter,
    make_listing,
    make_notification,
    make_user,
)
from tests.telegram_fakes import FakeTransport, RecordingSleeper

WRONG_PASSWORD = "definitely-not-the-password"


class NeverCalledOlx:
    """Клієнт OLX, який падає від самого дотику.

    Підставні сторінки видачі тут не потрібні: перевіряється, що опитування
    **не доходить** до мережі. Фейк, який щось віддає, довелося б звіряти з
    лічильником викликів; цей ловить помилку в тому самому рядку, де вона
    сталася б.
    """

    @property
    def stats(self) -> OlxRequestStats:
        """Похід не відбувся — і лічильники в `poll_runs` це показують нулями."""
        return OlxRequestStats()

    def iter_search(
        self,
        params: FilterParams,
        *,
        should_continue: ShouldContinue,
        limit: int = MAX_LIMIT,
        offset: int = 0,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> AsyncIterator[SearchPage]:
        raise AssertionError("опитування видаленого користувача пішло в OLX")


# ─────────────────────────────── хелпери ───────────────────────────────


async def delete_account(
    client: AsyncClient, access_token: str, *, password: str = DEFAULT_PASSWORD
) -> Response:
    """`DELETE /me` з тілом. Саме `request`: `client.delete` не приймає `json`."""
    return await client.request(
        "DELETE", "/me", json={"current_password": password}, headers=auth_headers(access_token)
    )


async def restore(client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD) -> Response:
    return await client.post("/auth/restore", json={"email": email, "password": password})


async def backdate_deletion(session: AsyncSession, email: str, *, days: int) -> None:
    """Зсунути мітку видалення в минуле — «це сталося `days` днів тому».

    Прямим `UPDATE`, а не підміною `ACCOUNT_RESTORE_WINDOW_DAYS`: строк — це
    домовленість про продукт, і тест, який її переписує, перевіряв би вже інший
    строк. Тут же перевіряється саме поведінка на межі справжнього вікна.
    """
    await session.execute(
        update(User)
        .where(User.email == email)
        .values(deleted_at=datetime.now(UTC) - timedelta(days=days))
    )
    await session.commit()


async def user_by_email(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None, f"користувача {email} немає в базі"
    await session.refresh(user)
    return user


# ────────────────────────── видалення: сам запит ──────────────────────────


async def test_delete_marks_account_and_returns_restore_deadline(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await create_user_with_tokens(client, "bye@example.com")

    response = await delete_account(client, tokens["access_token"])

    assert response.status_code == 200, response.text
    body = response.json()
    deleted_at = datetime.fromisoformat(body["deleted_at"])
    restore_until = datetime.fromisoformat(body["restore_until"])
    assert restore_until - deleted_at == timedelta(days=settings.account_restore_window_days)

    user = await user_by_email(db_session, "bye@example.com")
    assert user.deleted_at is not None
    # Рядок лишається на місці — у цьому й сенс м'якого видалення.
    assert user.email == "bye@example.com"


async def test_delete_without_password_is_refused(client: AsyncClient) -> None:
    """Порожнє тіло — 422, і акаунт лишається на місці."""
    tokens = await create_user_with_tokens(client, "nopassword@example.com")

    response = await client.request(
        "DELETE", "/me", json={}, headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    me = await client.get("/me", headers=auth_headers(tokens["access_token"]))
    assert me.status_code == 200


async def test_delete_with_wrong_password_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Викрадений токен без пароля акаунта не зносить.

    Окремий код (`invalid_current_password`), а не `invalid_credentials`: тут
    ми точно знаємо, хто перед нами, і фронтенд має підсвітити саме поле.
    """
    tokens = await create_user_with_tokens(client, "stolen@example.com")

    response = await delete_account(client, tokens["access_token"], password=WRONG_PASSWORD)

    assert response.status_code == 401
    assert error_code(response) == "invalid_current_password"
    user = await user_by_email(db_session, "stolen@example.com")
    assert user.deleted_at is None


async def test_delete_requires_authentication(client: AsyncClient) -> None:
    response = await client.request("DELETE", "/me", json={"current_password": DEFAULT_PASSWORD})

    assert response.status_code == 401


# ───────────────────────── токени після видалення ─────────────────────────


async def test_access_token_stops_working_after_deletion(client: AsyncClient) -> None:
    """Той самий токен, яким щойно видаляли, більше нікуди не пускає."""
    tokens = await create_user_with_tokens(client, "deadtoken@example.com")
    assert (await delete_account(client, tokens["access_token"])).status_code == 200

    me = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert me.status_code == 401
    assert error_code(me) == "account_deleted"


async def test_refresh_token_stops_working_after_deletion(client: AsyncClient) -> None:
    """Refresh живе 30 днів — і саме тому його треба перевірити окремо."""
    tokens = await create_user_with_tokens(client, "deadrefresh@example.com")
    await delete_account(client, tokens["access_token"])

    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert refreshed.status_code == 401
    assert error_code(refreshed) == "account_deleted"


async def test_other_device_token_stops_working_after_deletion(client: AsyncClient) -> None:
    """Видалення вибиває всі сесії, а не лише ту, з якої його зробили."""
    first = await create_user_with_tokens(client, "twodevices@example.com")
    second = await login_user(client, "twodevices@example.com")

    await delete_account(client, first["access_token"])

    stale = await client.get("/me", headers=auth_headers(second["access_token"]))
    assert stale.status_code == 401
    assert error_code(stale) == "account_deleted"


# ────────────────────────────── вхід у вікні ──────────────────────────────


async def test_login_within_window_offers_restore(client: AsyncClient) -> None:
    """Вірний пароль до видаленого акаунта — окремий код і дата в повідомленні."""
    tokens = await create_user_with_tokens(client, "comeback@example.com")
    deleted = await delete_account(client, tokens["access_token"])
    restore_until = datetime.fromisoformat(deleted.json()["restore_until"])

    response = await client.post(
        "/auth/login", json={"email": "comeback@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 403
    assert error_code(response) == "account_deleted"
    # Дата в тексті — щоб людині не довелося рахувати два тижні самій.
    assert restore_until.strftime("%d.%m.%Y") in response.json()["error"]["message"]


async def test_wrong_password_for_deleted_account_looks_like_any_other(
    client: AsyncClient,
) -> None:
    """🔴 Головний тест файлу: логін не став оракулом існування акаунтів.

    Невірний пароль до **видаленого** акаунта має дати рівно ту саму відповідь,
    що й невірний пароль до живого, — той самий статус, той самий код, те саме
    повідомлення. Інакше форма входу перетворюється на перевірку «чи існує
    такий обліковий запис», і фіктивний хеш у `_verify_credentials` перестає
    мати сенс.
    """
    alive = await create_user_with_tokens(client, "alive@example.com")
    deleted = await create_user_with_tokens(client, "deleted@example.com")
    await delete_account(client, deleted["access_token"])

    to_alive = await client.post(
        "/auth/login", json={"email": "alive@example.com", "password": WRONG_PASSWORD}
    )
    to_deleted = await client.post(
        "/auth/login", json={"email": "deleted@example.com", "password": WRONG_PASSWORD}
    )
    to_nobody = await client.post(
        "/auth/login", json={"email": "never-existed@example.com", "password": WRONG_PASSWORD}
    )

    assert alive["access_token"]  # живий акаунт справді живий
    assert to_deleted.status_code == to_alive.status_code == to_nobody.status_code == 401
    assert to_deleted.json() == to_alive.json() == to_nobody.json()


async def test_login_after_window_looks_like_missing_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Строк вийшов — сліду від акаунта не лишається навіть для власника."""
    tokens = await create_user_with_tokens(client, "gone@example.com")
    await delete_account(client, tokens["access_token"])
    await backdate_deletion(
        db_session, "gone@example.com", days=settings.account_restore_window_days + 1
    )

    response = await client.post(
        "/auth/login", json={"email": "gone@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 401
    assert error_code(response) == "invalid_credentials"


# ─────────────────────────────── відновлення ───────────────────────────────


async def test_restore_returns_working_tokens_and_data(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Відновлення повертає той самий кабінет: фільтри на місці, пошта підтверджена."""
    tokens = await create_user_with_tokens(client, "restore@example.com")
    created = await client.post(
        "/filters", json=filter_payload("Мій фільтр"), headers=auth_headers(tokens["access_token"])
    )
    assert created.status_code == 201, created.text
    await delete_account(client, tokens["access_token"])

    response = await restore(client, "restore@example.com")

    assert response.status_code == 200, response.text
    fresh = response.json()["access_token"]
    me = await client.get("/me", headers=auth_headers(fresh))
    assert me.status_code == 200
    # Стан підтвердженості пошти той самий, що був до видалення (п.7).
    assert me.json()["email_verified_at"] is not None
    filters = await client.get("/filters", headers=auth_headers(fresh))
    assert [item["name"] for item in filters.json()] == ["Мій фільтр"]

    user = await user_by_email(db_session, "restore@example.com")
    assert user.deleted_at is None


async def test_restore_keeps_unverified_account_unverified(client: AsyncClient) -> None:
    """Відновлення нічого не «покращує»: непідтверджена пошта такою й лишається."""
    await register_user(client, "unverified@example.com", verified=False)
    tokens = await login_user(client, "unverified@example.com")
    await delete_account(client, tokens["access_token"])

    response = await restore(client, "unverified@example.com")

    assert response.status_code == 200, response.text
    me = await client.get("/me", headers=auth_headers(response.json()["access_token"]))
    assert me.json()["email_verified_at"] is None


async def test_restore_with_wrong_password_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Відновлення — та сама поверхня перебору, що й логін, і відповідає так само."""
    tokens = await create_user_with_tokens(client, "brute@example.com")
    await delete_account(client, tokens["access_token"])

    response = await restore(client, "brute@example.com", WRONG_PASSWORD)
    missing = await restore(client, "never-existed@example.com", WRONG_PASSWORD)

    assert response.status_code == 401
    assert response.json() == missing.json()
    user = await user_by_email(db_session, "brute@example.com")
    assert user.deleted_at is not None


async def test_restore_after_window_is_impossible(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await create_user_with_tokens(client, "toolate@example.com")
    await delete_account(client, tokens["access_token"])
    await backdate_deletion(
        db_session, "toolate@example.com", days=settings.account_restore_window_days + 1
    )

    response = await restore(client, "toolate@example.com")

    assert response.status_code == 401
    assert error_code(response) == "invalid_credentials"
    user = await user_by_email(db_session, "toolate@example.com")
    assert user.deleted_at is not None


async def test_restore_of_live_account_just_logs_in(client: AsyncClient) -> None:
    """Не видалений акаунт помилкою не вважається — інакше це був би ще один оракул."""
    await create_user_with_tokens(client, "notdeleted@example.com")

    response = await restore(client, "notdeleted@example.com")

    assert response.status_code == 200, response.text
    me = await client.get("/me", headers=auth_headers(response.json()["access_token"]))
    assert me.status_code == 200


async def test_restore_is_rate_limited(client: AsyncClient) -> None:
    """Без власного ліміту відновлення просто обходило б ліміт логіна."""
    tokens = await create_user_with_tokens(client, "flood@example.com")
    await delete_account(client, tokens["access_token"])

    limit = settings.account_restore_rate_limit_per_account
    for _ in range(limit):
        assert (await restore(client, "flood@example.com", WRONG_PASSWORD)).status_code == 401

    blocked = await restore(client, "flood@example.com", WRONG_PASSWORD)
    assert blocked.status_code == 429
    assert error_code(blocked) == "too_many_requests"
    assert int(blocked.headers["Retry-After"]) >= 1


# ────────────────── повторна реєстрація на ту саму адресу ──────────────────


async def test_register_on_deleted_email_within_window_points_to_restore(
    client: AsyncClient,
) -> None:
    """Людина, яка передумала, найчастіше йде реєструватися заново.

    Голий `email_already_registered` лишив би її ні з чим: адреса «зайнята»
    акаунтом, який вона щойно сама й видалила. Окремий код веде туди, де є
    вихід, — увійти й відновити.
    """
    tokens = await create_user_with_tokens(client, "again@example.com")
    await delete_account(client, tokens["access_token"])

    response = await client.post(
        "/auth/register", json={"email": "again@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 409
    assert error_code(response) == "email_belongs_to_deleted_account"


async def test_register_on_expired_email_frees_the_address(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Прострочений акаунт віддає адресу одразу, не чекаючи добового прибирання."""
    tokens = await create_user_with_tokens(client, "reused@example.com")
    await delete_account(client, tokens["access_token"])
    old = await user_by_email(db_session, "reused@example.com")
    old_id = old.id
    await backdate_deletion(
        db_session, "reused@example.com", days=settings.account_restore_window_days + 1
    )

    response = await client.post(
        "/auth/register", json={"email": "reused@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 201, response.text
    assert response.json()["id"] != old_id
    assert await db_session.get(User, old_id) is None


async def test_register_on_live_email_still_conflicts(client: AsyncClient) -> None:
    """Звичайний зайнятий email відповідає як і раніше."""
    await create_user_with_tokens(client, "taken@example.com")

    response = await client.post(
        "/auth/register", json={"email": "taken@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 409
    assert error_code(response) == "email_already_registered"


# ────────────────────────── воркер і доставка ──────────────────────────


async def test_filters_of_deleted_user_are_not_polled(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Видалений акаунт зникає з вибірки планувальника — в OLX за нього не ходимо."""
    tokens = await create_user_with_tokens(client, "nopoll@example.com")
    created = await client.post(
        "/filters", json=filter_payload(), headers=auth_headers(tokens["access_token"])
    )
    filter_id = created.json()["id"]
    assert filter_id in await select_due_filter_ids(db_session, limit=10)

    await delete_account(client, tokens["access_token"])

    assert filter_id not in await select_due_filter_ids(db_session, limit=10)


async def test_poller_skips_filter_of_deleted_user(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """І задача, яка вже стояла в черзі, теж нічого не робить.

    Між вибіркою й виконанням минає час — рівно в нього людина й могла
    натиснути «видалити».
    """
    tokens = await create_user_with_tokens(client, "queued@example.com")
    created = await client.post(
        "/filters", json=filter_payload(), headers=auth_headers(tokens["access_token"])
    )
    await delete_account(client, tokens["access_token"])

    result = await FilterPoller(db_session, NeverCalledOlx()).poll(created.json()["id"])

    assert result.status is PollStatus.SKIPPED


async def test_deleted_user_gets_no_deliveries(db_session: AsyncSession) -> None:
    """Черга, що набралася до видалення, нікуди не їде.

    Події лишаються `pending`: акаунт можуть відновити, і тоді доставка
    поїде далі сама.
    """
    user = await make_user(db_session, "nodelivery@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    listing = await make_listing(db_session, 2001)
    notification = await make_notification(db_session, user, instance, listing)

    user.deleted_at = datetime.now(UTC)
    await db_session.commit()

    transport = FakeTransport()
    sender = TelegramSender(transport, sleep=RecordingSleeper(), min_interval_per_chat=0)
    report = await NotificationDispatcher(
        db_session, ChannelRegistry([TelegramChannelSender(sender)])
    ).run()

    assert report.sent == 0
    assert transport.sent == []
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.PENDING


# ─────────────────────────────── прибирання ───────────────────────────────


async def test_purge_takes_only_expired_accounts(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Прибирання — про строк, а не про мітку: у вікні акаунт лишається жити."""
    fresh = await create_user_with_tokens(client, "fresh-delete@example.com")
    expired = await create_user_with_tokens(client, "expired-delete@example.com")
    alive = await create_user_with_tokens(client, "still-here@example.com")
    await delete_account(client, fresh["access_token"])
    await delete_account(client, expired["access_token"])
    await backdate_deletion(
        db_session, "expired-delete@example.com", days=settings.account_restore_window_days + 1
    )

    report = await purge_expired_accounts(db_session)

    assert report.purged == 1
    assert (
        await db_session.scalar(select(User).where(User.email == "expired-delete@example.com"))
        is None
    )
    assert await user_by_email(db_session, "fresh-delete@example.com") is not None
    assert await user_by_email(db_session, "still-here@example.com") is not None
    assert alive["access_token"]


async def test_purge_removes_filters_but_keeps_shared_listings(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Оголошення переживають прибирання й лишаються видними іншим.

    `listings` глобальні: один рядок на весь сервіс незалежно від того,
    скільком людям він підійшов, і жоден FK з них на `users` не веде. Якби
    прибирання їх зачіпало, видалення одного акаунта дірявило б стрічки всім
    іншим — включно з тими, хто це оголошення ще й не бачив.
    """
    doomed = await create_user_with_tokens(client, "doomed@example.com")
    survivor = await create_user_with_tokens(client, "survivor@example.com")
    doomed_filter = (
        await client.post(
            "/filters", json=filter_payload(), headers=auth_headers(doomed["access_token"])
        )
    ).json()["id"]
    survivor_filter = (
        await client.post(
            "/filters", json=filter_payload(), headers=auth_headers(survivor["access_token"])
        )
    ).json()["id"]

    # Одне оголошення знайдене обома фільтрами — саме так це й буває в житті.
    listing = Listing(
        olx_id=987654,
        url="https://www.olx.ua/d/uk/obyavlenie/shared-ID987654.html",
        title="Спільне оголошення",
        raw={},
    )
    db_session.add(listing)
    await db_session.flush()
    db_session.add_all(
        [
            FilterMatch(filter_id=doomed_filter, listing_id=listing.id),
            FilterMatch(filter_id=survivor_filter, listing_id=listing.id),
        ]
    )
    await db_session.commit()
    listing_id = listing.id

    await delete_account(client, doomed["access_token"])
    await backdate_deletion(
        db_session, "doomed@example.com", days=settings.account_restore_window_days + 1
    )
    report = await purge_expired_accounts(db_session)

    assert report.purged == 1
    # Фільтр видаленого зник разом з ним — разом зі своїм збігом.
    assert await db_session.get(Filter, doomed_filter) is None
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(FilterMatch)
            .where(FilterMatch.filter_id == doomed_filter)
        )
        == 0
    )
    # А оголошення лишилося — і його досі бачить чужий фільтр.
    assert await db_session.get(Listing, listing_id) is not None
    listings = await client.get(
        f"/filters/{survivor_filter}/listings", headers=auth_headers(survivor["access_token"])
    )
    assert [item["title"] for item in listings.json()["items"]] == ["Спільне оголошення"]


async def test_purge_respects_batch_size(client: AsyncClient, db_session: AsyncSession) -> None:
    """Пачка обмежена: залишок поїде наступного дня, поспішати нікуди."""
    for index in range(3):
        tokens = await create_user_with_tokens(client, f"batch-{index}@example.com")
        await delete_account(client, tokens["access_token"])
        await backdate_deletion(
            db_session,
            f"batch-{index}@example.com",
            days=settings.account_restore_window_days + 1,
        )

    first = await purge_expired_accounts(db_session, limit=2)
    second = await purge_expired_accounts(db_session, limit=2)

    assert (first.purged, second.purged) == (2, 1)


async def test_purge_is_a_no_op_without_expired_accounts(db_session: AsyncSession) -> None:
    assert (await purge_expired_accounts(db_session)).purged == 0


def test_restore_deadline_uses_configured_window() -> None:
    """Строк — налаштування, а не константа в коді."""
    deleted_at = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)

    assert restore_deadline(deleted_at) == deleted_at + timedelta(
        days=settings.account_restore_window_days
    )
