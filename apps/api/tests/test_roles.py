"""Ролі адміністрування: `users.role`, гейти `ModeratorUser`/`SuperadminUser`
і правила зміни ролі (`app/services/roles.py`).

🔴 **Найдорожчий тест файлу — не той, що пускає когось усередину, а
`test_unknown_role_grants_nothing` (розділ 3).** Він пінить fail-closed:
значення, якого немає в `Role`, не дає **жодних** підвищених прав. Це
протилежно до сусідньої полиці, де невідома назва fail-**open** віддає `paid`,
і різницю варто називати вголос, бо вона легко читається як непослідовність.
Вона нею не є: помилка в полиці коштує людині кількох фільтрів, помилка в ролі
коштувала б сервісу — рядок-одрук у базі не має відкривати адмінку. Якщо
колись хтось перепише перевірку на «все, що не `user`, — модератор», червоним
стане саме цей тест.

Друге за ціною — `test_refusal_is_identical_for_moderator_and_plain_user`
(розділ 4). Він тримає обіцянку, що відмова **не називає рівня**: модератор,
який упирається в суперадмінський гейт, отримує байт у байт те саме, що
сторонній. Інакше різниця відповідей дозволила б будь-кому з'ясувати власний
рівень доступу перебором маршрутів.

Тестові маршрути `/__test__/moderator-only` і `/__test__/superadmin-only`
живуть **тільки тут** — рівно з тієї ж причини, що й `/__test__/admin-only` у
`test_admin_access.py`: споживачів у цих залежностей поки нуль (маршрути
адмінки приїдуть у наступних хвилях), а заглушка в продакшн-роутері заради
тесту не заводиться.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ModeratorUser, SuperadminUser
from app.core.db import get_session
from app.core.errors import register_exception_handlers
from app.core.rate_limit import RateLimiter, get_rate_limiter
from app.core.redis import get_redis
from app.core.token_store import TokenDenylist, get_token_denylist
from app.models import User
from app.models.user import DEFAULT_ROLE, MODERATOR_ROLES, ROLES, SUPERADMIN_ROLES, Role
from app.schemas.user import UserRole
from app.services.roles import (
    LastSuperadminError,
    NotSuperadminError,
    SelfRoleChangeError,
    UnknownRoleError,
    change_role,
    count_superadmins,
    parse_role,
)
from tests.conftest import (
    DEFAULT_CLIENT_IP,
    auth_headers,
    create_user_with_tokens,
    error_code,
)
from tests.test_admin_access import set_role


async def get_user(session: AsyncSession, email: str) -> User:
    """Дістати модель за email — проліг більшості тестів сервісного розділу."""
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None, f"користувача {email} немає в базі"
    return user


@pytest.fixture
async def roles_client(
    db_session: AsyncSession,
    denylist: TokenDenylist,
    rate_limiter: RateLimiter,
    redis: FakeRedis,
) -> AsyncIterator[AsyncClient]:
    """Клієнт до застосунку з двома маршрутами — по одному на кожен гейт.

    Обидва в одному застосунку, а не в двох фікстурах, і це принципово: тести
    розділу 4 порівнюють **відповіді двох різних гейтів між собою**, і різниця
    в обробниках помилок чи в підмінах залежностей зробила б таке порівняння
    беззмістовним. Один застосунок — одна різниця, і вона рівно в ролі.

    Решта (окремий `FastAPI()`, ті самі `register_exception_handlers` і ті самі
    підміни, що у фікстурі `client`) — за зразком `admin_client` у
    `test_admin_access.py`; там же й пояснення, чому не `app.include_router`.
    """
    test_app = FastAPI()
    register_exception_handlers(test_app)

    @test_app.get("/__test__/moderator-only")
    async def moderator_only(user: ModeratorUser) -> dict[str, object]:
        return {"id": user.id, "email": user.email, "role": user.role}

    @test_app.get("/__test__/superadmin-only")
    async def superadmin_only(user: SuperadminUser) -> dict[str, object]:
        return {"id": user.id, "email": user.email, "role": user.role}

    test_app.dependency_overrides[get_session] = lambda: db_session
    test_app.dependency_overrides[get_token_denylist] = lambda: denylist
    test_app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    test_app.dependency_overrides[get_redis] = lambda: redis
    async with AsyncClient(
        transport=ASGITransport(app=test_app, client=(DEFAULT_CLIENT_IP, 12345)),
        base_url="http://testserver",
    ) as http_client:
        yield http_client


# ═══ 1. Міграція й дефолт ════════════════════════════════════════════


async def test_migration_promotes_admins_and_leaves_the_rest_alone(
    db_session: AsyncSession,
) -> None:
    """🔴 Backfill міграції: `is_admin = true` → `superadmin`, решта → `user`.

    Прогнати саму міграцію в тесті не можна — база вже на head, — тож
    відтворюється її вираз, буква в букву тим самим `UPDATE`, що в
    `d2b7f4e93a15`. Це пінить не механіку Alembic (її й так пінить кожен
    прогін, бо схема розгортається міграціями), а **відображення**: жодного
    нового адміністратора backfill не створює й жодного наявного не втрачає.

    ⚠️ Колонка `is_admin` тут згадується востаннє в усьому коді тестів, і
    навмисно: після цієї міграції її читає лише `downgrade`. Тому й вставка
    йде сирим SQL — модель у неї вже не пише.
    """
    await db_session.execute(
        text(
            "INSERT INTO users (email, password_hash, is_admin, role) VALUES "
            "(:legacy_admin, 'x', true, 'user'), "
            "(:legacy_plain, 'x', false, 'user')"
        ),
        {
            "legacy_admin": "role-legacy-admin@example.com",
            "legacy_plain": "role-legacy-plain@example.com",
        },
    )

    await db_session.execute(text("UPDATE users SET role = 'superadmin' WHERE is_admin = true"))

    result = await db_session.execute(
        text("SELECT email, role FROM users WHERE email LIKE 'role-legacy-%@example.com'")
    )
    rows: dict[str, str] = {row.email: row.role for row in result}

    assert rows["role-legacy-admin@example.com"] == Role.SUPERADMIN.value
    assert rows["role-legacy-plain@example.com"] == Role.USER.value


async def test_registration_gives_the_lowest_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Новий акаунт — `user`. Дефолт fail-closed, як і був у `is_admin`."""
    await create_user_with_tokens(client, "role-new@example.com")

    role = await db_session.scalar(
        text("SELECT role FROM users WHERE email = :email"),
        {"email": "role-new@example.com"},
    )

    assert role == DEFAULT_ROLE.value == "user"


def test_hierarchy_is_a_set_and_not_a_comparison() -> None:
    """🔴 Ієрархія записана переліком, і це не стилістика.

    `Role` — `StrEnum`, тобто його значення порівнюються **лексикографічно**:
    `"user" > "superadmin"` — правда. Будь-яка перевірка виду `role >= …` дала
    б звичайному користувачеві повні права абсолютно тихо. Тест фіксує і сам
    факт цієї пастки, і те, що множини від неї не страждають.
    """
    assert Role.USER.value > Role.SUPERADMIN.value, "пастка лексикографічного порядку зникла?"

    assert Role.USER not in MODERATOR_ROLES
    assert {Role.MODERATOR, Role.SUPERADMIN} == MODERATOR_ROLES
    assert {Role.SUPERADMIN} == SUPERADMIN_ROLES
    assert set(ROLES) == {Role.USER, Role.MODERATOR, Role.SUPERADMIN}


# ═══ 2. Модель: `is_admin` тепер похідне ═════════════════════════════


async def test_is_admin_follows_the_role(client: AsyncClient, db_session: AsyncSession) -> None:
    """`is_admin` — властивість від ролі, а не друга колонка.

    Пінить головне рішення задачі: двох джерел правди про права більше немає.
    Кожен рядок нижче був би зеленим і з окремою колонкою — але лише доти, доки
    хтось не забув би її оновити.
    """
    await create_user_with_tokens(client, "role-derived@example.com")
    user = await get_user(db_session, "role-derived@example.com")

    assert user.is_admin is False
    assert user.is_moderator is False

    await set_role(db_session, "role-derived@example.com", Role.MODERATOR)
    user = await get_user(db_session, "role-derived@example.com")
    assert user.is_admin is False, "модератор — не повний адміністратор"
    assert user.is_moderator is True

    await set_role(db_session, "role-derived@example.com", Role.SUPERADMIN)
    user = await get_user(db_session, "role-derived@example.com")
    assert user.is_admin is True
    assert user.is_moderator is True, "суперадмін уміє все, що модератор"


async def test_is_admin_cannot_be_assigned(client: AsyncClient, db_session: AsyncSession) -> None:
    """Присвоєння `is_admin` падає на місці, а не розходиться з роллю мовчки.

    Саме заради цього властивість не має сетера: колишній код виду
    `user.is_admin = True` тепер не «майже працює», а не компілюється в
    рантаймі — і його видно одразу.
    """
    await create_user_with_tokens(client, "role-noset@example.com")
    user = await get_user(db_session, "role-noset@example.com")

    with pytest.raises(AttributeError):
        user.is_admin = True  # type: ignore[misc]


def test_role_literal_matches_model() -> None:
    """`Literal` у схемі — копія `Role`, і копія має лишатися копією.

    Той самий сторож, що `test_plan_literal_matches_model` для полиці:
    розгорнути enum усередину `Literal` не можна, тож дублювання неминуче.
    Тест ловить момент, коли до моделі додали четверту роль, а до схеми — ні.
    Без нього людина з новою роллю просто не пройшла б серіалізацію `/me`, і
    виглядало б це як «бекенд не знає власного користувача».
    """
    assert set(UserRole.__args__) == {role.value for role in ROLES}  # type: ignore[attr-defined]


async def test_me_shows_the_role_where_is_admin_says_false(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 `GET /me` віддає роль — і в модератора вона розходиться з `is_admin`.

    Заради цього рядка поле й додавалося. `is_admin` відповідає на «чи все
    дозволено», тобто в модератора там `false`, і клієнт, який тлумачив би
    його як «чи є хоч якісь підвищені права», сховав би адмінку від того, кому
    вона належить. `role` відповідає на друге питання окремо.

    Обидва поля перевіряються поруч навмисно: тест має падати і тоді, коли
    `role` зникне, і тоді, коли хтось «спростить» `is_admin` до
    `role != user`.
    """
    tokens = await create_user_with_tokens(client, "role-me@example.com")
    headers = auth_headers(tokens["access_token"])

    body = (await client.get("/me", headers=headers)).json()
    assert body["role"] == "user"
    assert body["is_admin"] is False

    await set_role(db_session, "role-me@example.com", Role.MODERATOR)
    body = (await client.get("/me", headers=headers)).json()
    assert body["role"] == "moderator"
    assert body["is_admin"] is False, "модератор — не повний адміністратор"

    await set_role(db_session, "role-me@example.com", Role.SUPERADMIN)
    body = (await client.get("/me", headers=headers)).json()
    assert body["role"] == "superadmin"
    assert body["is_admin"] is True


# ═══ 3. Гейти крізь HTTP ═════════════════════════════════════════════


async def test_moderator_gate_lets_moderator_and_superadmin_in(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """`ModeratorUser` пускає обидві верхні ролі — ієрархія вкладена, не паралельна."""
    for email, role in (
        ("role-mod-gate-mod@example.com", Role.MODERATOR),
        ("role-mod-gate-super@example.com", Role.SUPERADMIN),
    ):
        tokens = await create_user_with_tokens(client, email)
        await set_role(db_session, email, role)

        response = await roles_client.get(
            "/__test__/moderator-only", headers=auth_headers(tokens["access_token"])
        )

        assert response.status_code == 200, f"{role.value}: {response.text}"
        assert response.json()["email"] == email


async def test_moderator_gate_refuses_a_plain_user(
    client: AsyncClient, roles_client: AsyncClient
) -> None:
    """Звичайний користувач у модераторський гейт не проходить."""
    tokens = await create_user_with_tokens(client, "role-mod-gate-plain@example.com")

    response = await roles_client.get(
        "/__test__/moderator-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_required"


async def test_superadmin_gate_lets_only_superadmin_in(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """`SuperadminUser` пускає суперадміна й відмовляє модераторові."""
    super_tokens = await create_user_with_tokens(client, "role-super-gate-super@example.com")
    await set_role(db_session, "role-super-gate-super@example.com", Role.SUPERADMIN)
    mod_tokens = await create_user_with_tokens(client, "role-super-gate-mod@example.com")
    await set_role(db_session, "role-super-gate-mod@example.com", Role.MODERATOR)

    allowed = await roles_client.get(
        "/__test__/superadmin-only", headers=auth_headers(super_tokens["access_token"])
    )
    refused = await roles_client.get(
        "/__test__/superadmin-only", headers=auth_headers(mod_tokens["access_token"])
    )

    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["role"] == Role.SUPERADMIN.value
    assert refused.status_code == 403, refused.text
    assert error_code(refused) == "admin_required"


async def test_unknown_role_grants_nothing(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Найдорожчий тест файлу: сміття в колонці — це нуль прав, а не всі.

    Колонка — звичайний `varchar`, тож рядок, якого немає в `Role`, у неї
    покласти можна: одруком у `UPDATE`, кривим імпортом, відкоченою й знову
    накоченою міграцією. **Fail-closed** означає, що такий користувач не
    проходить ЖОДЕН гейт — ні модераторський, ні суперадмінський.

    Тут і проходить межа з полицею, де тлумачення протилежне (`PlanLimits`
    віддає `paid` на невідому назву, `tests/test_plans.py`). Різниця в ціні
    помилки: зіпсована полиця коштує людині фільтрів, зіпсована роль
    коштувала б сервісу.

    Перевірка «чи є значення в переліку дозволених» дає це задарма — на
    відміну від будь-якого `!=` чи `>=`, яке відкрило б двері всьому, що не
    збіглося.
    """
    tokens = await create_user_with_tokens(client, "role-garbage@example.com")
    await db_session.execute(
        text("UPDATE users SET role = 'SUPERADMIN' WHERE email = :email"),
        {"email": "role-garbage@example.com"},
    )
    await db_session.commit()
    db_session.expire_all()
    headers = auth_headers(tokens["access_token"])

    moderator = await roles_client.get("/__test__/moderator-only", headers=headers)
    superadmin = await roles_client.get("/__test__/superadmin-only", headers=headers)

    assert moderator.status_code == 403, moderator.text
    assert superadmin.status_code == 403, superadmin.text
    assert error_code(moderator) == "admin_required"
    assert error_code(superadmin) == "admin_required"


async def test_unverified_moderator_is_refused(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Роль є, пошта не підтверджена — усередину не пускають.

    Той самий тест, що `test_unverified_admin_is_refused` у
    `test_admin_access.py`, і з тієї ж причини: обидва гейти стоять поверх
    `VerifiedUser`, і «спрощення» будь-якого з них до `CurrentUser` має
    червонити свій файл, а не сусідній.
    """
    tokens = await create_user_with_tokens(
        client, "role-mod-unverified@example.com", verified=False
    )
    await set_role(db_session, "role-mod-unverified@example.com", Role.MODERATOR)

    response = await roles_client.get(
        "/__test__/moderator-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "email_not_verified"


# ═══ 4. Відмова не називає рівня ═════════════════════════════════════


async def test_refusal_is_identical_for_moderator_and_plain_user(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Модератор і сторонній отримують від суперадмінського гейта одне й те саме.

    Байт у байт: той самий статус і те саме тіло. Інакше різниця відповідей
    сама розповідала б, який рівень доступу має той, хто питає, — а на
    майбутньому маршруті з чужим `user_id` і те, який рівень має **інший**.
    Порівнюються саме серіалізовані тіла, а не поля: тест має ловити й зайве
    поле, яке хтось колись додасть в один із випадків.
    """
    plain_tokens = await create_user_with_tokens(client, "role-quiet-plain@example.com")
    mod_tokens = await create_user_with_tokens(client, "role-quiet-mod@example.com")
    await set_role(db_session, "role-quiet-mod@example.com", Role.MODERATOR)

    plain = await roles_client.get(
        "/__test__/superadmin-only", headers=auth_headers(plain_tokens["access_token"])
    )
    moderator = await roles_client.get(
        "/__test__/superadmin-only", headers=auth_headers(mod_tokens["access_token"])
    )

    assert plain.status_code == moderator.status_code == 403
    assert plain.json() == moderator.json(), "відмова видає рівень доступу того, хто питає"


async def test_refusal_never_names_a_role(
    client: AsyncClient, roles_client: AsyncClient, db_session: AsyncSession
) -> None:
    """У тексті відмови немає ні назви ролі, ні слова «роль», ні «superadmin»."""
    tokens = await create_user_with_tokens(client, "role-quiet-text@example.com")
    await set_role(db_session, "role-quiet-text@example.com", Role.MODERATOR)

    response = await roles_client.get(
        "/__test__/superadmin-only", headers=auth_headers(tokens["access_token"])
    )
    body = response.json()["error"]

    assert body["details"] is None
    lowered = body["message"].lower()
    for leak in ("role", "роль", "moderator", "модератор", "superadmin", "суперадмін", "admin"):
        assert leak not in lowered, f"повідомлення видає рівень доступу: {body['message']}"


# ═══ 5. Правила зміни ролі (`app/services/roles.py`) ═════════════════


async def test_parse_role_normalizes_and_refuses_the_unknown() -> None:
    """Словник ролей стереже один вхід — з нормалізацією й зрозумілою відмовою."""
    assert parse_role("  SuperAdmin \n") is Role.SUPERADMIN

    with pytest.raises(UnknownRoleError) as excinfo:
        parse_role("root")

    assert "root" in excinfo.value.message
    assert "superadmin" in excinfo.value.message, "відмова має підказати, які ролі є"


async def test_ordinary_change_goes_through(client: AsyncClient, db_session: AsyncSession) -> None:
    """Штатний випадок: суперадмін підвищує когось до модератора."""
    await create_user_with_tokens(client, "role-actor@example.com")
    await create_user_with_tokens(client, "role-target@example.com")
    await set_role(db_session, "role-actor@example.com", Role.SUPERADMIN)

    actor = await get_user(db_session, "role-actor@example.com")
    target = await get_user(db_session, "role-target@example.com")

    previous = await change_role(db_session, actor=actor, target=target, role=Role.MODERATOR)
    await db_session.commit()

    assert previous == Role.USER.value
    assert target.role == Role.MODERATOR.value
    assert target.is_moderator is True


async def test_moderator_cannot_hand_out_roles(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Модератор ролей не роздає — інакше ієрархія живе до першого модератора."""
    await create_user_with_tokens(client, "role-mod-actor@example.com")
    await create_user_with_tokens(client, "role-mod-victim@example.com")
    await set_role(db_session, "role-mod-actor@example.com", Role.MODERATOR)

    actor = await get_user(db_session, "role-mod-actor@example.com")
    target = await get_user(db_session, "role-mod-victim@example.com")

    with pytest.raises(NotSuperadminError):
        await change_role(db_session, actor=actor, target=target, role=Role.MODERATOR)

    assert target.role == Role.USER.value, "відмова не має нічого міняти"


async def test_superadmin_cannot_change_own_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Собі роль не міняють — ні вниз, ні вгору.

    Головний із трьох захистів від самопострілу: суперадмін, який поставив собі
    `moderator`, у ту ж мить втрачає право це відкотити. Перевіряються обидва
    напрямки, бо заборона симетрична навмисно (див. докстрінг модуля
    `app/services/roles.py`).
    """
    await create_user_with_tokens(client, "role-self@example.com")
    await create_user_with_tokens(client, "role-self-spare@example.com")
    await set_role(db_session, "role-self@example.com", Role.SUPERADMIN)
    await set_role(db_session, "role-self-spare@example.com", Role.SUPERADMIN)

    actor = await get_user(db_session, "role-self@example.com")

    for role in (Role.USER, Role.MODERATOR, Role.SUPERADMIN):
        with pytest.raises(SelfRoleChangeError):
            await change_role(db_session, actor=actor, target=actor, role=role)

    assert actor.role == Role.SUPERADMIN.value


async def test_two_live_superadmins_can_demote_each_other_down_to_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Поки суперадмінів двоє, розжалувати одного **можна** — і це навмисно.

    Тест стоїть першим у парі не для повноти, а щоб зафіксувати межу правила:
    воно охороняє нуль, а не двійку. Без нього наступний тест був би сумісний і
    з версією «розжалувати не можна нікого», яка зламала б звичайне
    адміністрування.
    """
    await create_user_with_tokens(client, "role-pair-a@example.com")
    await create_user_with_tokens(client, "role-pair-b@example.com")
    await set_role(db_session, "role-pair-a@example.com", Role.SUPERADMIN)
    await set_role(db_session, "role-pair-b@example.com", Role.SUPERADMIN)

    first = await get_user(db_session, "role-pair-a@example.com")
    second = await get_user(db_session, "role-pair-b@example.com")

    await change_role(db_session, actor=first, target=second, role=Role.MODERATOR)
    await db_session.commit()

    assert second.role == Role.MODERATOR.value
    assert await count_superadmins(db_session) == 1


async def test_deactivated_superadmin_cannot_zero_out_the_service(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Останній **живий** суперадмін не розжалується — навіть чужими руками.

    Сценарій виглядає екзотично, але це рівно та щілина, яку не закриває жодне
    з двох попередніх правил, і саме тому вона тут. Діяч — суперадмін, якого
    деактивували (або який видалив акаунт і сидить у вікні відновлення): роль у
    нього лишилася, першу перевірку він проходить, а керування сервісом уже не
    забезпечує, бо не логіниться. Забери він права в єдиного живого колеги — і
    суперадмінів, здатних увійти, буде нуль.

    Двоє живих суперадмінів до цього стану не доводять (той, хто знімає, сам
    лишається в ліку), а «сам собі» вже заборонено окремо. Тобто без цієї
    перевірки нуль досяжний **тільки** так — і був би досяжний тихо.
    """
    await create_user_with_tokens(client, "role-zero-ghost@example.com")
    await create_user_with_tokens(client, "role-zero-live@example.com")
    await set_role(db_session, "role-zero-ghost@example.com", Role.SUPERADMIN)
    await set_role(db_session, "role-zero-live@example.com", Role.SUPERADMIN)
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE email = :email"),
        {"email": "role-zero-ghost@example.com"},
    )
    await db_session.commit()
    db_session.expire_all()

    ghost = await get_user(db_session, "role-zero-ghost@example.com")
    live = await get_user(db_session, "role-zero-live@example.com")

    with pytest.raises(LastSuperadminError):
        await change_role(db_session, actor=ghost, target=live, role=Role.USER)

    assert live.role == Role.SUPERADMIN.value, "відмова не має нічого міняти"


async def test_promoting_the_last_superadmin_is_not_a_demotion(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`superadmin → superadmin` крізь перевірку проходить: це не розжалування.

    Дрібниця, але без неї ідемпотентний виклик (та сама роль удруге) падав би
    саме на останньому суперадміні — тобто рівно там, де адміністратор найменше
    очікує помилки.
    """
    await create_user_with_tokens(client, "role-idem-ghost@example.com")
    await create_user_with_tokens(client, "role-idem-live@example.com")
    await set_role(db_session, "role-idem-ghost@example.com", Role.SUPERADMIN)
    await set_role(db_session, "role-idem-live@example.com", Role.SUPERADMIN)
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE email = :email"),
        {"email": "role-idem-ghost@example.com"},
    )
    await db_session.commit()
    db_session.expire_all()

    ghost = await get_user(db_session, "role-idem-ghost@example.com")
    live = await get_user(db_session, "role-idem-live@example.com")

    previous = await change_role(db_session, actor=ghost, target=live, role=Role.SUPERADMIN)

    assert previous == Role.SUPERADMIN.value
    assert live.role == Role.SUPERADMIN.value


async def test_deleted_superadmin_does_not_count(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Видалений або деактивований суперадмін страховкою не є.

    Він не логіниться, тобто керування сервісом не забезпечує. Рахувати його в
    ліку означало б дозволити «нуль живих суперадмінів» на практиці — рівно
    той стан, від якого правило й захищає.
    """
    await create_user_with_tokens(client, "role-ghost-live@example.com")
    await create_user_with_tokens(client, "role-ghost-dead@example.com")
    await create_user_with_tokens(client, "role-ghost-off@example.com")
    for email in (
        "role-ghost-live@example.com",
        "role-ghost-dead@example.com",
        "role-ghost-off@example.com",
    ):
        await set_role(db_session, email, Role.SUPERADMIN)

    await db_session.execute(
        text("UPDATE users SET deleted_at = now() WHERE email = :email"),
        {"email": "role-ghost-dead@example.com"},
    )
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE email = :email"),
        {"email": "role-ghost-off@example.com"},
    )
    await db_session.commit()
    db_session.expire_all()

    live = await get_user(db_session, "role-ghost-live@example.com")

    assert await count_superadmins(db_session, excluding=live.id) == 0


async def test_change_role_does_not_commit(client: AsyncClient, db_session: AsyncSession) -> None:
    """Сервіс не комітить сам — транзакцією керує місце виклику.

    Важливо для майбутнього ендпоінта: він захоче записати роль і слід аудиту
    однією транзакцією, а сервіс, який комітить усередині, такої можливості не
    лишає.
    """
    await create_user_with_tokens(client, "role-nocommit-actor@example.com")
    await create_user_with_tokens(client, "role-nocommit-target@example.com")
    await set_role(db_session, "role-nocommit-actor@example.com", Role.SUPERADMIN)

    actor = await get_user(db_session, "role-nocommit-actor@example.com")
    target = await get_user(db_session, "role-nocommit-target@example.com")

    await change_role(db_session, actor=actor, target=target, role=Role.MODERATOR)
    await db_session.rollback()
    db_session.expire_all()

    reloaded = await get_user(db_session, "role-nocommit-target@example.com")
    assert reloaded.role == Role.USER.value, "зміна пережила rollback — сервіс комітить сам?"
