"""Перегляд чужого вмісту: доступ, обов'язкова причина, слід і fail-closed.

П'ять груп тверджень, і кожна закриває свій клас помилки.

**Доступ.** Вміст бачить лише суперадміністратор. Модератор отримує ту саму
відмову, що й сторонній, — інакше за різницею відповідей будь-хто з'ясував би
власний рівень доступу. Адмін без 2FA не проходить узагалі.

**Причина.** Без неї вміст **не віддається**. Це не косметична валідація: сенс
маршруту в тому, що кожен перегляд пояснений, і відповідь із вмістом на запит
без причини знецінила б увесь журнал.

**Слід.** Кожен успішний перегляд лишає рівно один рядок `user_content_viewed`
з тією самою причиною, яку передали, і з поштою того, хто дивився.

🔴 **Fail-closed.** Головна група. Збій запису в журнал **не віддає вміст** —
на відміну від `auth_events`, де збій запису події входу не заважає дії. Тест
ламає саме коміт, а не сервіс журналу: перевіряти треба властивість порядку
кроків, а не наявність `if`.

**Приватність.** Ні секретів у відповіді, ні побічного перегляду: картка
користувача (`GET /admin/users/{id}`) рядка `user_content_viewed` не пише — і
це рівно те розділення, заради якого маршрут існує окремо.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdminAuditLog, Filter, FilterMatch, Listing, User
from app.models.enums import AdminAction, ListingSource, ListingStatus
from app.models.user import Role
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.test_admin_access import set_role
from tests.test_admin_users import audit_rows, make_actor, user_id_of

pytestmark = pytest.mark.anyio

#: Причина, яку тести передають маршруту. Рядок навмисно впізнаваний: його
#: шукають і в журналі, і у відповіді.
REASON = "Скарга на шахрайські оголошення, звернення #2117"

#: Те, що людина шукає. Цей рядок є у відповіді на перегляд вмісту й **не
#: має** бути ніде більше — саме на ньому тримається твердження про те, що
#: картка користувача вмісту не віддає.
SECRET_QUERY = "НАЙТАЄМНІШИЙ-ЗАПИТ"
SECRET_FILTER_NAME = "НАЙТАЄМНІШИЙ-ФІЛЬТР"


async def seed_content(session: AsyncSession, user: User, *, listings: int = 3) -> Filter:
    """Дати людині один фільтр із упізнаваною назвою і кілька знахідок під ним.

    Повз HTTP і з наскрізь фіксованими значеннями: тестам цього модуля
    потрібен не реалістичний фільтр, а рядок, який видно у відповіді.
    """
    now = datetime.now(UTC)
    target_filter = Filter(
        user_id=user.id,
        name=SECRET_FILTER_NAME,
        params={"query": SECRET_QUERY, "price_to": 30000},
        check_interval_seconds=300,
    )
    session.add(target_filter)
    await session.flush()

    for index in range(listings):
        olx_id = 900_000 + user.id * 100 + index
        listing = Listing(
            olx_id=olx_id,
            source=ListingSource.OLX,
            url=f"https://olx.ua/{olx_id}",
            title=f"знахідка {index}",
            status=ListingStatus.ACTIVE,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(listing)
        await session.flush()
        session.add(FilterMatch(filter_id=target_filter.id, listing_id=listing.id))

    await session.commit()
    return target_filter


async def make_target(client: AsyncClient, session: AsyncSession, email: str) -> int:
    """Завести жертву перегляду разом із її вмістом; повернути ідентифікатор."""
    await create_user_with_tokens(client, email)
    target_id = await user_id_of(session, email)
    target = await session.get(User, target_id)
    assert target is not None
    await seed_content(session, target)
    return target_id


async def content_rows(session: AsyncSession) -> list[AdminAuditLog]:
    """Рядки журналу саме про перегляд вмісту, найстаріші згори."""
    session.expire_all()
    query = (
        select(AdminAuditLog)
        .where(AdminAuditLog.action == AdminAction.USER_CONTENT_VIEWED)
        .order_by(AdminAuditLog.id)
    )
    return list((await session.scalars(query)).all())


# ──────────────────────────────── доступ ──────────────────────────────────


async def test_superadmin_sees_content_and_leaves_audit_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Суперадмін із причиною бачить вміст **і** лишає рядок із цією причиною.

    Головний позитивний сценарій: обидві половини перевіряються в одному
    тесті навмисно. Роздільно вони проходили б і в реалізації, де вміст
    віддається, а слід пишеться в іншій транзакції, — а саме цього маршрут і
    не має права робити.
    """
    tokens = await make_actor(client, db_session, "content-super@example.com", Role.SUPERADMIN)
    target_id = await make_target(client, db_session, "content-target@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/content",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": REASON},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert len(body["filters"]) == 1
    shown = body["filters"][0]
    assert shown["name"] == SECRET_FILTER_NAME
    assert shown["params"]["query"] == SECRET_QUERY
    assert shown["listings_total"] == 3
    assert len(shown["listings"]) == 3

    rows = await content_rows(db_session)
    assert len(rows) == 1, "перегляд вмісту має лишати рівно один рядок"
    assert rows[0].reason == REASON
    assert rows[0].actor_email == "content-super@example.com"
    assert rows[0].target_user_id == target_id


async def test_moderator_is_refused_exactly_like_a_stranger(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Модератор і сторонній отримують **однакову** відмову.

    Звіряються і код статусу, і код помилки. Різниця бодай в одному з них
    перетворила б маршрут на оракул: за нею модератор дізнався б, що така
    дія взагалі існує, а сторонній — що він не модератор.
    """
    moderator = await make_actor(client, db_session, "content-mod@example.com", Role.MODERATOR)
    stranger = await create_user_with_tokens(client, "content-stranger@example.com")
    target_id = await make_target(client, db_session, "content-victim@example.com")

    responses = [
        await client.post(
            f"/admin/users/{target_id}/content",
            headers=auth_headers(tokens["access_token"]),
            json={"reason": REASON},
        )
        for tokens in (moderator, stranger)
    ]

    for response in responses:
        assert response.status_code == 403, response.text
    assert error_code(responses[0]) == error_code(responses[1])

    assert await content_rows(db_session) == [], "відмова не лишає сліду"


async def test_admin_without_mfa_is_stopped_by_the_gate(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Суперадмін без другого фактора не проходить — `admin_mfa_required`.

    Гейт живе в `SuperadminUser` (`_require_admin_mfa` в `app/api/deps.py`), і
    маршрут про нього не знає нічого. Тест перевіряє саме те, що маршрут не
    обійшов його випадково — наприклад, іншою залежністю.
    """
    tokens = await create_user_with_tokens(client, "content-nomfa@example.com")
    await set_role(db_session, "content-nomfa@example.com", Role.SUPERADMIN, with_mfa=False)
    target_id = await make_target(client, db_session, "content-nomfa-target@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/content",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": REASON},
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_mfa_required"
    assert await content_rows(db_session) == []


# ──────────────────────────────── причина ─────────────────────────────────


@pytest.mark.parametrize("payload", [{}, {"reason": ""}, {"reason": "   "}])
async def test_content_is_not_returned_without_a_reason(
    client: AsyncClient, db_session: AsyncSession, payload: dict[str, str]
) -> None:
    """🔴 Без причини — `422`, і **вміст не віддається**.

    Три форми порожнечі перевіряються разом, бо відсіюють їх різні рубежі:
    відсутнє поле й порожній рядок зупиняє схема (`min_length=1`), а причину з
    самих пробілів — уже сервіс журналу (`_clean_reason()`). Пропустити третю
    означало б лишити вимогу, яку обходить один пробіл.

    Твердження про **відсутність вмісту** тут не менш важливе за код відповіді:
    422 з тілом, у якому лежать чужі фільтри, формально був би помилкою й
    фактично — витоком.
    """
    tokens = await make_actor(client, db_session, "content-noreason@example.com", Role.SUPERADMIN)
    target_id = await make_target(client, db_session, "content-noreason-t@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/content",
        headers=auth_headers(tokens["access_token"]),
        json=payload,
    )

    assert response.status_code == 422, response.text
    assert SECRET_FILTER_NAME not in response.text
    assert SECRET_QUERY not in response.text
    assert await content_rows(db_session) == []


# ─────────────────────────────── fail-closed ──────────────────────────────


async def test_content_is_not_returned_when_audit_write_fails(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 **Головний тест принципу**: не записався журнал — вмісту немає.

    Це протилежність `auth_events` (fail-open) і саме те твердження, заради
    якого маршрут написаний так, як написаний.

    Ламається **коміт**, а не `record_admin_action()`, і різниця принципова.
    Підміна сервісу журналу перевіряла б, що маршрут його кличе, — а це вже
    сказано попереднім тестом. Тут перевіряється інше: що вміст і слід
    **нероздільні**. Реалізація, яка зібрала б вміст, віддала його й лише
    потім спробувала записати рядок, пройшла б будь-яку перевірку виклику й
    провалила б цю.

    Підміняється `commit` **на тому самому об'єкті сесії**, який отримує
    маршрут (`client` підставляє його через `dependency_overrides`), а не на
    класі: другий варіант зачепив би й сесію самого тесту, і прибирання за
    ним. `monkeypatch.undo()` повертає метод до перевірки журналу — інакше
    перевіряти було б нічим.
    """
    tokens = await make_actor(client, db_session, "content-fail@example.com", Role.SUPERADMIN)
    target_id = await make_target(client, db_session, "content-fail-target@example.com")

    async def explode() -> None:
        raise RuntimeError("журнал недоступний")

    monkeypatch.setattr(db_session, "commit", explode)

    with pytest.raises(RuntimeError, match="журнал недоступний"):
        await client.post(
            f"/admin/users/{target_id}/content",
            headers=auth_headers(tokens["access_token"]),
            json={"reason": REASON},
        )

    monkeypatch.undo()
    await db_session.rollback()
    assert await content_rows(db_session) == [], "нічого не закомічено — сліду немає"


# ─────────────────────────────── приватність ──────────────────────────────


async def test_content_response_has_no_secrets(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Ні паролів, ні токенів, ні TOTP — у серіалізованій відповіді.

    Шукається **в тексті**, а не в переліку полів схеми, — за тим самим
    правилом, що в `test_admin_users.py`: пошук по тексту ловить і поле,
    додане в схему завтра, і вкладений об'єкт, зібраний через `model_dump()`.
    """
    tokens = await make_actor(client, db_session, "content-secrets@example.com", Role.SUPERADMIN)
    target_id = await make_target(client, db_session, "content-secrets-t@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/content",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": REASON},
    )

    assert response.status_code == 200, response.text
    payload = response.text
    forbidden = (
        "password_hash",
        "email_verify_token",
        "secret_encrypted",
        "code_hash",
        "recovery_code",
        "totp",
        # Сирий JSON від OLX: у ньому лежить усе, що віддав чужий API.
        "raw",
    )
    for needle in forbidden:
        assert needle not in payload, f"у відповіді знайдено {needle!r}: {payload[:400]}"


async def test_user_card_does_not_record_a_content_view(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Картка користувача **не** є переглядом вмісту.

    Це перевірка самого рішення про окремий маршрут. Якби вміст їхав у картці,
    кожне її відкриття писало б `user_content_viewed`, і вимога причини
    знецінилася б: журнал заповнився б рядками з причиною «дивлюсь», у яких
    неможливо знайти той єдиний перегляд, заради якого журнал заводили.

    Тому тут два твердження: у картці немає вмісту **і** картка не пише
    рядка. Перше без другого лишало б можливість писати слід на порожньому
    місці, друге без першого — віддавати вміст без сліду.
    """
    tokens = await make_actor(client, db_session, "content-card@example.com", Role.SUPERADMIN)
    target_id = await make_target(client, db_session, "content-card-target@example.com")

    response = await client.get(
        f"/admin/users/{target_id}", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 200, response.text
    assert SECRET_FILTER_NAME not in response.text
    assert SECRET_QUERY not in response.text
    assert await content_rows(db_session) == []
    # І взагалі жодного рядка: читання картки подією не є.
    assert await audit_rows(db_session) == []


# ─────────────────────────────── пагінація ────────────────────────────────


async def test_paging_is_capped_and_reports_more(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Сторінка не віддає більше, ніж просили, і чесно каже, що є ще.

    Стеля тут не косметична: перегляд вмісту має лишатися переглядом, а не
    способом вивантажити чужий акаунт одним запитом.
    """
    tokens = await make_actor(client, db_session, "content-page@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "content-page-target@example.com")
    target_id = await user_id_of(db_session, "content-page-target@example.com")
    target = await db_session.get(User, target_id)
    assert target is not None
    for index in range(3):
        db_session.add(
            Filter(
                user_id=target.id,
                name=f"фільтр {index}",
                params={"query": f"запит {index}"},
                check_interval_seconds=300,
            )
        )
    await db_session.commit()

    headers = auth_headers(tokens["access_token"])
    first = await client.post(
        f"/admin/users/{target_id}/content",
        headers=headers,
        params={"limit": 2},
        json={"reason": REASON},
    )
    assert first.status_code == 200, first.text
    assert len(first.json()["filters"]) == 2
    assert first.json()["total"] == 3
    assert first.json()["has_more"] is True

    second = await client.post(
        f"/admin/users/{target_id}/content",
        headers=headers,
        params={"limit": 2, "offset": 2},
        json={"reason": REASON},
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["filters"]) == 1
    assert second.json()["has_more"] is False

    # Два перегляди — два рядки: кожен показ чужих даних лишає власний слід.
    assert len(await content_rows(db_session)) == 2


async def test_unknown_user_is_404_without_a_trace(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Неіснуючий акаунт — `404`, і жодного рядка про перегляд того, чого немає."""
    tokens = await make_actor(client, db_session, "content-404@example.com", Role.SUPERADMIN)

    response = await client.post(
        "/admin/users/999999/content",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": REASON},
    )

    assert response.status_code == 404, response.text
    assert await content_rows(db_session) == []
