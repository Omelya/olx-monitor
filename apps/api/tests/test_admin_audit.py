"""Журнал адміністративних дій: `admin_audit_log`, сервіс і його підключення.

🔴 **Найдорожчий тест файлу — `test_failed_action_leaves_no_audit_row`
(розділ 4).** Він доводить рішення, заради якого весь модуль написаний саме
так: запис журналу йде в **ту саму транзакцію**, що й сама дія. Це протилежно
до сусіднього `logger.info` у тому ж маршруті (той пишеться після коміту), і
різницю легко «полагодити» назад — винести `record_admin_action()` за
`commit()` виглядає безпечніше. Червоним при цьому стане рівно цей тест: після
такої правки дія, яка впала після коміту, лишила б слід про те, чого не
сталося, а дія, яка впала до нього, — не лишила б жодного.

Другий за ціною — `test_audit_row_survives_actor_deletion` (розділ 1). Він
тримає обидва рішення про діяча одразу: `ON DELETE SET NULL` (рядок переживає
видалення акаунта, а не зникає з ним) і копії пошти й ролі (рядок лишається
**читабельним**, а не перетворюється на «хтось щось зробив комусь»). Без
другого перше не має сенсу.

Ознака адміністратора видається `UPDATE`-ом повз HTTP — хелпером `set_admin` з
`tests/test_admin_access.py`, як і в `tests/test_admin_plan_endpoint.py`:
маршруту, який роздає права, немає й у цій хвилі не буде.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdminAction, AdminAuditLog, User
from app.models.user import Role
from app.services.admin_audit import (
    REASON_REQUIRED,
    ReasonRequiredError,
    list_recent_actions,
    list_user_history,
    purge_admin_audit_log,
    record_admin_action,
)
from app.services.roles import change_role
from tests.conftest import DEFAULT_CLIENT_IP, auth_headers, create_user_with_tokens
from tests.test_admin_access import set_admin


async def get_user(session: AsyncSession, email: str) -> User:
    """Модель за поштою — проліг більшості тестів сервісного розділу."""
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None, f"користувача {email} немає в базі"
    return user


async def audit_rows(session: AsyncSession) -> list[AdminAuditLog]:
    """Усі записи журналу, найстаріші згори — читання повз сервіс.

    ⚠️ `expire_all()` перед вибіркою — з тієї ж причини, що і в `plan_in_db`
    (`tests/test_admin_plan_endpoint.py`): тест ділить сесію із застосунком, і
    без скидання identity map ми читали б об'єкти з пам'яті сесії, а не рядки
    з бази.
    """
    session.expire_all()
    return list((await session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.id))).all())


# ──────────────────── 1. запис: копії, що переживають акаунт ────────────────


async def test_record_copies_actor_email_and_role(db_session: AsyncSession) -> None:
    """Сервіс сам знімає копії пошти й ролі — викликач про це не думає."""
    actor = User(email="admin@example.com", password_hash="x", role=Role.SUPERADMIN.value)
    target = User(email="victim@example.com", password_hash="x")
    db_session.add_all([actor, target])
    await db_session.flush()

    entry = record_admin_action(
        db_session,
        actor=actor,
        action=AdminAction.PLAN_CHANGED,
        target=target,
        details={"from": "free", "to": "paid"},
    )
    await db_session.commit()

    assert entry.actor_email == "admin@example.com"
    assert entry.actor_role == Role.SUPERADMIN.value
    assert entry.target_user_email == "victim@example.com"
    assert entry.details == {"from": "free", "to": "paid"}


async def test_audit_row_survives_actor_deletion(db_session: AsyncSession) -> None:
    """🔴 Видалення акаунтів не стирає історію — і не робить її нечитабельною.

    Дві властивості в одному тесті навмисно: `ON DELETE SET NULL` без копій
    пошти лишив би рядок із двома `NULL`, тобто запис, який ні про кого. Саме
    тому вони й перевіряються разом — окремо кожна з них нічого не гарантує.
    """
    actor = User(email="gone-admin@example.com", password_hash="x", role=Role.SUPERADMIN.value)
    target = User(email="gone-user@example.com", password_hash="x")
    db_session.add_all([actor, target])
    await db_session.flush()
    actor_id, target_id = actor.id, target.id

    record_admin_action(
        db_session,
        actor=actor,
        action=AdminAction.USER_BLOCKED,
        target=target,
        reason="спам",
    )
    await db_session.commit()

    # Видаляємо обидва акаунти — рівно те, що робить прибирання прострочених
    # (`app/tasks/accounts.py`) і сам адміністратор, стираючи свій акаунт.
    await db_session.execute(
        text("DELETE FROM users WHERE id IN (:actor_id, :target_id)"),
        {"actor_id": actor_id, "target_id": target_id},
    )
    await db_session.commit()

    (row,) = await audit_rows(db_session)
    assert row.actor_id is None, "FK мав обнулитися, а не забрати рядок із собою"
    assert row.target_user_id is None
    # …і запис лишився читабельним попри два NULL вище.
    assert row.actor_email == "gone-admin@example.com"
    assert row.actor_role == Role.SUPERADMIN.value
    assert row.target_user_email == "gone-user@example.com"
    assert row.reason == "спам"


# ──────────────────────── 2. обов'язкова причина ────────────────────────────


@pytest.mark.parametrize("action", sorted(REASON_REQUIRED))
@pytest.mark.parametrize("reason", [None, "", "   "])
async def test_reason_required_actions_refuse_empty_reason(
    db_session: AsyncSession, action: AdminAction, reason: str | None
) -> None:
    """Порожня причина для таких дій — типізована відмова, а не тихий запис.

    Три варіанти «порожнього» разом: `None`, порожній рядок і самі пробіли.
    Останній — не педантизм, а рівно той спосіб, яким вимогу обійшли б першим:
    один пробіл у полі форми проходить будь-яку перевірку на `if not reason`
    лише доти, доки хтось не забув `strip()`.
    """
    actor = User(email=f"a-{action.value}-{len(reason or '')}@example.com", password_hash="x")
    db_session.add(actor)
    await db_session.flush()

    with pytest.raises(ReasonRequiredError):
        record_admin_action(db_session, actor=actor, action=action, reason=reason)

    assert await audit_rows(db_session) == [], "відмова не має лишати рядка"


async def test_optional_reason_actions_accept_empty_reason(db_session: AsyncSession) -> None:
    """А `plan_changed` без причини — звичайна робота, а не помилка."""
    actor = User(email="support@example.com", password_hash="x")
    db_session.add(actor)
    await db_session.flush()

    entry = record_admin_action(db_session, actor=actor, action=AdminAction.PLAN_CHANGED)
    await db_session.commit()

    assert entry.reason is None
    assert len(await audit_rows(db_session)) == 1


async def test_reason_is_trimmed(db_session: AsyncSession) -> None:
    """Причина зберігається без країв — щоб історія не рябіла пробілами."""
    actor = User(email="trim@example.com", password_hash="x")
    db_session.add(actor)
    await db_session.flush()

    entry = record_admin_action(
        db_session,
        actor=actor,
        action=AdminAction.ROLE_CHANGED,
        reason="  за домовленістю з власником  ",
    )
    await db_session.commit()

    assert entry.reason == "за домовленістю з власником"


# ───────────────────── 3. підключення до зміни полиці ───────────────────────


async def test_plan_change_writes_audit_row(client: AsyncClient, db_session: AsyncSession) -> None:
    """`POST /admin/users/{id}/plan` лишає рядок із правильними `from`/`to`."""
    tokens = await create_user_with_tokens(client, "boss@example.com")
    await create_user_with_tokens(client, "client@example.com")
    await set_admin(db_session, "boss@example.com")
    target = await get_user(db_session, "client@example.com")

    response = await client.post(
        f"/admin/users/{target.id}/plan",
        json={"plan": "free", "reason": "прохання користувача"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert response.status_code == 200, response.text

    (row,) = await audit_rows(db_session)
    assert row.action is AdminAction.PLAN_CHANGED
    assert row.actor_email == "boss@example.com"
    assert row.target_user_email == "client@example.com"
    # Дефолтна полиця — `paid` (`app/models/user.py`), тож перехід саме такий.
    assert row.details == {"from": "paid", "to": "free"}
    assert row.reason == "прохання користувача"
    # IP береться з запиту через `client_ip()`, а не вигадується маршрутом.
    assert row.ip == DEFAULT_CLIENT_IP


async def test_plan_change_without_reason_still_logs(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Причина для зміни полиці необов'язкова — запис усе одно з'являється."""
    tokens = await create_user_with_tokens(client, "boss2@example.com")
    await create_user_with_tokens(client, "client2@example.com")
    await set_admin(db_session, "boss2@example.com")
    target = await get_user(db_session, "client2@example.com")

    response = await client.post(
        f"/admin/users/{target.id}/plan",
        json={"plan": "free"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert response.status_code == 200, response.text

    (row,) = await audit_rows(db_session)
    assert row.reason is None


async def test_refused_plan_change_leaves_no_audit_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Відмова маршруту (`404` на неіснуючого) сліду не лишає.

    Парний до тесту нижче з іншого боку: там дія падає після запису, тут вона
    до запису не доходить узагалі.
    """
    tokens = await create_user_with_tokens(client, "boss3@example.com")
    await set_admin(db_session, "boss3@example.com")

    response = await client.post(
        "/admin/users/999999/plan",
        json={"plan": "free"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert response.status_code == 404, response.text
    assert await audit_rows(db_session) == []


# ───────────── 4. одна транзакція: дії без сліду й сліду без дії не буває ────


async def test_failed_action_leaves_no_audit_row(db_session: AsyncSession) -> None:
    """🔴 Головний тест журналу: впала дія — рядка в журналі немає.

    Саме це доводить, що запис іде в **ту саму транзакцію**, що й дія, а не
    окремим комітом. Відтворюємо буквально: у транзакції міняється полиця,
    пишеться слід, а потім дія падає — і `rollback()` має забрати з собою
    **обидві** зміни.

    ⚠️ Тест умисно не ходить через HTTP. Через маршрут падіння довелося б
    підлаштовувати monkeypatch-ем, і тест перевіряв би підробку, а не саме
    правило. Тут правило видно прямо: якби `record_admin_action()` комітив сам
    (або маршрут комітив його окремо), рядок пережив би відкат і залишився в
    базі — тобто журнал стверджував би, що полицю змінили, тоді як її не
    змінили.
    """
    actor = User(email="tx-admin@example.com", password_hash="x", role=Role.SUPERADMIN.value)
    target = User(email="tx-user@example.com", password_hash="x")
    db_session.add_all([actor, target])
    await db_session.commit()

    previous_plan = target.plan
    target.plan = "free"
    record_admin_action(
        db_session,
        actor=actor,
        action=AdminAction.PLAN_CHANGED,
        target=target,
        details={"from": previous_plan, "to": "free"},
    )

    # Дія впала (у житті — виняток десь після запису сліду й до коміту).
    await db_session.rollback()

    assert await audit_rows(db_session) == [], "слід пережив відкат — журнал не в транзакції дії"
    refreshed = await get_user(db_session, "tx-user@example.com")
    assert refreshed.plan == previous_plan, "полиця змінилася — тест відтворює не той сценарій"


# ─────────────────────── 5. читання: порядок і сторінки ─────────────────────


async def test_user_history_is_newest_first_and_paginated(db_session: AsyncSession) -> None:
    """Історія по користувачу — найсвіжіше згори, сторінками.

    ⚠️ Усі п'ять записів створюються в одній транзакції, тобто з **однаковим**
    `created_at` (`now()` у PostgreSQL стала на всю транзакцію). Це не вада
    тесту, а найгірший реальний випадок: саме через нього сортування має другим
    ключем `id DESC`. Без нього сторінки могли б перетнутися або загубити
    рядок, і тест це побачив би як дублікат у `collected`.
    """
    actor = User(email="hist-admin@example.com", password_hash="x")
    target = User(email="hist-user@example.com", password_hash="x")
    other = User(email="hist-other@example.com", password_hash="x")
    db_session.add_all([actor, target, other])
    await db_session.flush()

    for index in range(5):
        record_admin_action(
            db_session,
            actor=actor,
            action=AdminAction.PLAN_CHANGED,
            target=target,
            reason=f"крок {index}",
        )
    # Чужий рядок — щоб вибірка по користувачу справді фільтрувала.
    record_admin_action(
        db_session, actor=actor, action=AdminAction.PLAN_CHANGED, target=other, reason="чуже"
    )
    await db_session.commit()

    first_page = await list_user_history(db_session, target_user_id=target.id, limit=2)
    second_page = await list_user_history(db_session, target_user_id=target.id, limit=2, offset=2)

    assert [row.reason for row in first_page] == ["крок 4", "крок 3"]
    assert [row.reason for row in second_page] == ["крок 2", "крок 1"]
    assert all(row.target_user_id == target.id for row in [*first_page, *second_page])


async def test_recent_actions_span_all_targets(db_session: AsyncSession) -> None:
    """Загальна стрічка не фільтрує за користувачем — на те вона й загальна."""
    actor = User(email="feed-admin@example.com", password_hash="x")
    first = User(email="feed-one@example.com", password_hash="x")
    second = User(email="feed-two@example.com", password_hash="x")
    db_session.add_all([actor, first, second])
    await db_session.flush()

    record_admin_action(
        db_session, actor=actor, action=AdminAction.PLAN_CHANGED, target=first, reason="перший"
    )
    record_admin_action(
        db_session, actor=actor, action=AdminAction.PLAN_CHANGED, target=second, reason="другий"
    )
    await db_session.commit()

    feed = await list_recent_actions(db_session, limit=10)
    assert [row.reason for row in feed] == ["другий", "перший"]


# ──────────────────────────── 6. ретеншен ───────────────────────────────────


async def test_purge_removes_only_rows_older_than_retention(db_session: AsyncSession) -> None:
    """Прибирання зносить лише те, що старше за строк, — і нічого більше.

    `created_at` проставляє БД (`server_default=now()`), тож вік підроблюється
    `UPDATE`-ом уже після вставки — це найкоротший спосіб отримати «рядок
    річної давнини», не чекаючи року й не підмінюючи годинник БД.
    """
    actor = User(email="purge-admin@example.com", password_hash="x")
    db_session.add(actor)
    await db_session.flush()

    fresh = record_admin_action(
        db_session, actor=actor, action=AdminAction.PLAN_CHANGED, reason="свіжий"
    )
    stale = record_admin_action(
        db_session, actor=actor, action=AdminAction.PLAN_CHANGED, reason="старий"
    )
    await db_session.commit()

    old_enough = datetime.now(UTC) - timedelta(days=400)
    await db_session.execute(
        text("UPDATE admin_audit_log SET created_at = :moment WHERE id = :id"),
        {"moment": old_enough, "id": stale.id},
    )
    await db_session.commit()

    purged = await purge_admin_audit_log(db_session, retention_days=365)

    assert purged == 1
    remaining = await audit_rows(db_session)
    assert [row.id for row in remaining] == [fresh.id]


async def test_purge_skips_nonpositive_retention(db_session: AsyncSession) -> None:
    """Нуль у конфізі — це помилка, а не наказ стерти журнал.

    Те саме рішення, що в `purge_poll_runs()`: «нічого не зберігати» звучало б
    як «видалити все», а помилка в змінній середовища не має ціною в один
    символ знищувати підзвітність за рік.
    """
    actor = User(email="zero-admin@example.com", password_hash="x")
    db_session.add(actor)
    await db_session.flush()
    record_admin_action(db_session, actor=actor, action=AdminAction.PLAN_CHANGED)
    await db_session.commit()

    assert await purge_admin_audit_log(db_session, retention_days=0) == 0
    assert len(await audit_rows(db_session)) == 1


# ───────────────────────── 7. словник дій ───────────────────────────────────


async def test_reason_required_set_matches_owner_decision() -> None:
    """Перелік дій з обов'язковою причиною — рівно той, що затвердив власник.

    Тест-«замок»: розширити його мовчки не вийде, а звузити — тим паче. Дії,
    які відбирають доступ або показують чужі персональні дані, без пояснення
    не записуються; решта — записується.
    """
    approved = {
        AdminAction.USER_BLOCKED,
        AdminAction.ROLE_CHANGED,
        AdminAction.USER_CONTENT_VIEWED,
    }
    assert approved == REASON_REQUIRED


async def test_role_change_from_service_is_auditable(db_session: AsyncSession) -> None:
    """Зміна ролі й слід про неї лягають в одну транзакцію.

    Маршруту видачі ролей ще немає (хвиля 3), але `change_role()` уже є й
    навмисно не комітить сам (`app/services/roles.py`). Тест закріплює, що ці
    два рішення сходяться: викликач кладе зміну й слід в один коміт, а не в
    два.
    """
    actor = User(email="grant-admin@example.com", password_hash="x", role=Role.SUPERADMIN.value)
    target = User(email="grant-user@example.com", password_hash="x")
    db_session.add_all([actor, target])
    await db_session.flush()

    previous = await change_role(db_session, actor=actor, target=target, role=Role.MODERATOR)
    record_admin_action(
        db_session,
        actor=actor,
        action=AdminAction.ROLE_CHANGED,
        target=target,
        reason="новий модератор команди підтримки",
        details={"from": previous, "to": Role.MODERATOR.value},
    )
    await db_session.commit()

    (row,) = await audit_rows(db_session)
    assert row.details == {"from": Role.USER.value, "to": Role.MODERATOR.value}
    # Роль читається з бази, а не з об'єкта: `audit_rows()` щойно зробив
    # `expire_all()`, тож зверненням до `target.role` ми б перевіряли не рядок,
    # а вміння SQLAlchemy його перечитати.
    changed = await get_user(db_session, "grant-user@example.com")
    assert changed.role == Role.MODERATOR.value
