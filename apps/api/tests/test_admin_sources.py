"""`GET`/`POST /admin/sources` — рантайм-перемикач джерел збору.

Окремий файл, а не розділ у `test_admin_users.py`: там уся адмінка **про
користувачів**, а цей маршрут не про людину взагалі — він міняє поведінку
сервісу для всіх одразу. Різниця не стилістична, вона в моделі доступу
(читання — модератор, зміна — суперадмін) і в тому, що тут перевіряється.

Три групи тверджень:

1. **Доступ.** Читати стан джерел може модератор, перемикати — тільки
   суперадмін. Без 2FA не пускає нікого з них.
2. **Пріоритет і чесність відповіді.** `enabled` — це те, що діє зараз, а
   `origin` каже, звідки воно взялося. Пара потрібна тому, що без неї
   «увімкнено» не відрізнити від «хтось увімкнув», а це різні стани сервісу.
3. **Слід у журналі.** Перемикання — дія, яка змінює поведінку сервісу для
   всіх користувачів, тож рядок у `admin_audit_log` обов'язковий. Але **саме на
   зміну**, а не на натискання: повторний `POST` з тим самим значенням журнал
   не засмічує.

⚠️ **Кеш прапорця скидається перед кожним тестом** (`_clean_flag_cache`): він
живе 30 секунд у пам'яті процесу, а прогін набору коротший за цей строк — без
скидання тести труїли б один одного через спільний модульний словник.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import RUNTIME_AUTORIA_ENABLED, AdminAction, AdminAuditLog, RuntimeSetting
from app.models.user import Role
from app.services import runtime_settings
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.test_admin_access import set_role

SOURCES = "/admin/sources"
AUTORIA = f"{SOURCES}/{RUNTIME_AUTORIA_ENABLED}"


@pytest.fixture(autouse=True)
def _clean_flag_cache() -> Iterator[None]:
    """Забути закешований прапорець до й після кожного тесту — див. докстрінг модуля."""
    runtime_settings.invalidate()
    yield
    runtime_settings.invalidate()


async def make_actor(
    client: AsyncClient, session: AsyncSession, email: str, role: Role, *, with_mfa: bool = True
) -> str:
    """Зареєструвати людину, видати роль (і 2FA), повернути **токен доступу**.

    Саме рядок, а не словник із `create_user_with_tokens`: `auth_headers()`
    приймає токен, і словник, переданий у нього помилково, дає не 403, а 401 —
    відмову, яку легко прийняти за працюючий гейт доступу.
    """
    tokens = await create_user_with_tokens(client, email)
    await set_role(session, email, role, with_mfa=with_mfa)
    return str(tokens["access_token"])


async def audit_rows(session: AsyncSession) -> list[AdminAuditLog]:
    session.expire_all()
    return list((await session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.id))).all())


async def stored_row(session: AsyncSession) -> RuntimeSetting | None:
    """Рядок прапорця, прочитаний повз кеш і повз identity map сесії."""
    session.expire_all()
    return await session.get(RuntimeSetting, RUNTIME_AUTORIA_ENABLED)


def autoria_of(payload: dict[str, Any]) -> dict[str, Any]:
    """Дістати з відповіді саме AUTO.RIA — щоб тести не залежали від порядку."""
    sources: list[dict[str, Any]] = payload["sources"]
    found = [item for item in sources if item["key"] == RUNTIME_AUTORIA_ENABLED]
    assert found, f"AUTO.RIA немає у відповіді: {payload}"
    return found[0]


# ──────────────────────────────── 1. доступ ────────────────────────────────


async def test_plain_user_sees_nothing(client: AsyncClient) -> None:
    """Звичайний користувач не читає стан джерел і не перемикає їх."""
    tokens = await create_user_with_tokens(client, "plain-sources@example.com")
    headers = auth_headers(str(tokens["access_token"]))

    assert (await client.get(SOURCES, headers=headers)).status_code == 403
    toggle = await client.post(AUTORIA, headers=headers, json={"enabled": True})
    assert toggle.status_code == 403
    assert error_code(toggle) == "admin_required"


async def test_admin_without_mfa_passes_nothing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Роль сама по собі не перепустка: без увімкненої 2FA — `admin_mfa_required`.

    Перевіряється разом із рештою адмінки не заради симетрії: цей маршрут
    змінює поведінку сервісу, тобто саме той клас дій, заради якого другий
    фактор і вимагається.
    """
    tokens = await make_actor(
        client, db_session, "nomfa-sources@example.com", Role.SUPERADMIN, with_mfa=False
    )
    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": True})

    assert response.status_code == 403
    assert error_code(response) == "admin_mfa_required"


async def test_moderator_reads_but_does_not_switch(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Модератор бачить стан джерел, але перемкнути не може.

    Поділ той самий, що в решті адмінки: дивитися на сервіс — частина роботи
    модератора, міняти його поведінку для всіх — ні.
    """
    tokens = await make_actor(client, db_session, "mod-sources@example.com", Role.MODERATOR)
    headers = auth_headers(tokens)

    assert (await client.get(SOURCES, headers=headers)).status_code == 200

    toggle = await client.post(AUTORIA, headers=headers, json={"enabled": True})
    assert toggle.status_code == 403
    assert await stored_row(db_session) is None, "відмовлений запит не має лишати рядка"


# ─────────────────── 2. пріоритет, `origin` і сам перемикач ───────────────────


async def test_empty_table_reports_the_env_value(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Прапорця ще не торкались — відповідь каже `env` і показує значення оточення."""
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", False)
    tokens = await make_actor(client, db_session, "empty-sources@example.com", Role.SUPERADMIN)

    response = await client.get(SOURCES, headers=auth_headers(tokens))

    assert response.status_code == 200, response.text
    autoria = autoria_of(response.json())
    assert autoria["enabled"] is False
    assert autoria["origin"] == "env"
    assert autoria["env_default"] is False
    assert autoria["updated_at"] is None
    assert autoria["updated_by_user_id"] is None


async def test_switch_on_overrides_the_env_and_says_so(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Увімкнули при `AUTORIA_ENABLED=false` — діє БД, і `origin` це визнає.

    🔴 Саме `origin` тут головне поле, а не `enabled`. Без нього адміністратор,
    який бачить «увімкнено», не відрізнив би налаштування розгортання від
    чийогось натискання — тобто не знав би, чи поведінка сервісу комусь
    належить.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", False)
    tokens = await make_actor(client, db_session, "switch-on@example.com", Role.SUPERADMIN)

    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": True})

    assert response.status_code == 200
    autoria = autoria_of(response.json())
    assert autoria["enabled"] is True
    assert autoria["origin"] == "database"
    # `env_default` лишається тим, чим був: поле відповідає на питання «до чого
    # повернеться поведінка, якщо рядок прибрати», а не дублює `enabled`.
    assert autoria["env_default"] is False
    assert autoria["updated_at"] is not None

    row = await stored_row(db_session)
    assert row is not None and row.value == "true"


async def test_switch_off_overrides_an_enabled_env(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Вимкнути те, що ввімкнене оточенням, — випадок, заради якого все й робилось.

    Джерело починає збоїти вночі; зупинити його має бути можна без збирання
    образу й редеплою. Тест стоїть проти реалізації, яка вміє лише вмикати.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", True)
    tokens = await make_actor(client, db_session, "switch-off@example.com", Role.SUPERADMIN)

    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": False})

    autoria = autoria_of(response.json())
    assert autoria["enabled"] is False
    assert autoria["origin"] == "database"
    assert autoria["env_default"] is True

    row = await stored_row(db_session)
    assert row is not None and row.value == "false"


async def test_switch_records_who_did_it(client: AsyncClient, db_session: AsyncSession) -> None:
    """У рядку прапорця лишається автор — швидка відповідь на «хто останній»."""
    tokens = await make_actor(client, db_session, "author@example.com", Role.SUPERADMIN)
    await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": True})

    row = await stored_row(db_session)
    assert row is not None and row.updated_by_user_id is not None


async def test_unknown_source_is_404(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ключ, якого немає в переліку керованих джерел, не створює рядка.

    Інакше `POST /admin/sources/whatever` тихо засівав би таблицю сміттям, яке
    ніхто ніколи не прочитає, — і виглядало б це як успіх.
    """
    tokens = await make_actor(client, db_session, "unknown-source@example.com", Role.SUPERADMIN)

    response = await client.post(
        f"{SOURCES}/olx_enabled", headers=auth_headers(tokens), json={"enabled": False}
    )

    assert response.status_code == 404
    db_session.expire_all()
    assert list(await db_session.scalars(select(RuntimeSetting.key))) == []


async def test_unknown_body_field_is_422(client: AsyncClient, db_session: AsyncSession) -> None:
    """`extra="forbid"`: одруківка в полі — це 422, а не мовчазне ігнорування."""
    tokens = await make_actor(client, db_session, "typo-body@example.com", Role.SUPERADMIN)

    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enable": True})

    assert response.status_code == 422


# ───────────────────────────── 3. слід у журналі ─────────────────────────────


async def test_switch_leaves_an_audit_trace(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Зміна прапорця пише в журнал: хто, що саме, з чого на що й навіщо.

    Це дія, що змінює поведінку сервісу для **всіх** користувачів, тож питання
    «хто це зробив» до неї поставлять обов'язково — і поставлять постфактум,
    коли згадувати вже пізно.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", False)
    tokens = await make_actor(client, db_session, "audited@example.com", Role.SUPERADMIN)

    await client.post(
        AUTORIA,
        headers=auth_headers(tokens),
        json={"enabled": True, "reason": "юрист підтвердив оферту"},
    )

    rows = await audit_rows(db_session)
    assert len(rows) == 1
    entry = rows[0]
    assert entry.action is AdminAction.SOURCE_TOGGLED
    assert entry.actor_email == "audited@example.com"
    assert entry.reason == "юрист підтвердив оферту"
    assert entry.details == {
        "source": RUNTIME_AUTORIA_ENABLED,
        "from": False,
        "to": True,
    }


async def test_reason_is_optional(client: AsyncClient, db_session: AsyncSession) -> None:
    """Без причини перемкнути можна — і журнал усе одно пише рядок.

    Асиметрія з блокуванням навмисна (`app/schemas/sources.py`): перемикач
    нікого доступу не позбавляє, а обов'язкова причина там, де її нема з чого
    писати, дає лише рядки виду «.».
    """
    tokens = await make_actor(client, db_session, "noreason@example.com", Role.SUPERADMIN)

    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": True})

    assert response.status_code == 200
    rows = await audit_rows(db_session)
    assert len(rows) == 1
    assert rows[0].reason is None


async def test_repeating_the_same_value_writes_nothing(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Те саме значення вдруге — `200`, але без другого рядка в журналі.

    🔴 Слід лишає **зміна поведінки сервісу**, а не натискання кнопки. Інакше
    журнал, у який заглядають по одному питанню («коли це зламалося»), засіявся
    б шумом від подвійних кліків і перезавантажень сторінки.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", False)
    tokens = await make_actor(client, db_session, "idempotent@example.com", Role.SUPERADMIN)
    headers = auth_headers(tokens)

    first = await client.post(AUTORIA, headers=headers, json={"enabled": True})
    second = await client.post(AUTORIA, headers=headers, json={"enabled": True})

    assert first.status_code == second.status_code == 200
    assert autoria_of(second.json())["enabled"] is True
    assert len(await audit_rows(db_session)) == 1


async def test_first_switch_matching_the_env_still_stores_a_row(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """«Вимкнути» там, де оточення вже вимкнене, таки створює рядок.

    🔴 Тонке місце, і саме воно було б зламане найпростішою реалізацією
    ідемпотентності («значення не змінилось — виходимо»). Адміністратор, який
    натиснув «вимкнено», ухвалив рішення; без рядка в базі це рішення
    випарувалося б від найближчої зміни `AUTORIA_ENABLED` у конфігу
    розгортання — тобто мовчки й у найгірший момент.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", False)
    tokens = await make_actor(client, db_session, "explicit-off@example.com", Role.SUPERADMIN)

    response = await client.post(AUTORIA, headers=auth_headers(tokens), json={"enabled": False})

    assert autoria_of(response.json())["origin"] == "database"
    row = await stored_row(db_session)
    assert row is not None and row.value == "false"
    assert len(await audit_rows(db_session)) == 1


async def test_unparsable_stored_value_reads_as_untouched(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Зіпсоване значення в колонці — екран показує дефолт і каже `env`.

    🔴 Пара `enabled`/`origin` мусить лишатися **узгодженою навіть на сміттєвих
    даних**. Реалізація, яка звела б нерозпізнане до `False`, показала б
    «вимкнено, виставлено в адмінці» — тобто приписала б комусь рішення, якого
    той не ухвалював, і сховала б те, що в колонці сміття. Значення в базу
    правлять і руками через `psql`, тож випадок не гіпотетичний.
    """
    monkeypatch.setattr("app.api.routes.admin_sources.settings.autoria_enabled", True)
    tokens = await make_actor(client, db_session, "junk-value@example.com", Role.SUPERADMIN)
    db_session.add(RuntimeSetting(key=RUNTIME_AUTORIA_ENABLED, value="maybe"))
    await db_session.flush()
    runtime_settings.invalidate()

    response = await client.get(SOURCES, headers=auth_headers(tokens))

    autoria = autoria_of(response.json())
    assert autoria["enabled"] is True, "нерозпізнане мусить читатись як дефолт, а не як «ні»"
    assert autoria["origin"] == "env", "рядок зі сміттям — це «не торкались», а не «виставлено»"
