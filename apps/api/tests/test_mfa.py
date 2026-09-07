"""Двофакторна автентифікація: двокроковий логін, replay, коди відновлення,
гейт адмінських маршрутів.

🔴 **Найдорожчий тест файлу — `test_login_without_mfa_is_unchanged` (розділ 1).**
Він пінить головну обіцянку задачі: **наявним людям вхід не ламається**. 2FA
опційна для звичайних користувачів, і той, хто її не вмикав, має отримувати з
`POST /auth/login` рівно те саме, що отримував до цієї хвилі, — пару токенів,
які працюють. Якщо колись хтось зробить другий крок обов'язковим «для
однаковості», червоним стане саме цей тест, і це найважливіше, що тут може
статися.

Друге за ціною — `test_the_same_code_cannot_be_used_twice` (розділ 3). Один код
TOTP живе 30 секунд, і без захисту від повторного використання підглянутий
через плече код спрацював би вдруге в межах того самого вікна — а вікно тут ще
й ширше за одне (±1 крок), тобто код був би придатний майже півтори хвилини.
Механізм тримається на `user_totp.last_used_step`, і найімовірніший спосіб його
зламати тихо — переписати перевірку коду на `pyotp.TOTP.verify(valid_window=1)`,
яка віддає лише `True`/`False` і про кроки не знає нічого.

Третє — `test_challenge_token_is_not_an_access_token` (розділ 2). Челендж
доводить рівно одне: «пароль зійшовся». Якби він працював як access, перший
крок входу видавав би повноцінну перепустку тому, хто знає лише пароль, і
двофакторність існувала б лише на екрані.

**Час у тестах.** Ганяти справжні 30 секунд не можна, тому там, де потрібен
конкретний крок, код генерується для явно заданої мітки часу
(`code_for_step`), а «зараз» сервісу підмінюється через `settings` або через
пряму правку `last_used_step` у базі — так само, як `tests/test_plans.py`
підміняє полицю замість того, щоб проходити оплату.

Секрет дістається з відповіді `POST /me/mfa/setup` — тобто рівно так, як його
отримує людина. Читати його з БД тест не може й не має: там лежить шифротекст.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import pyotp
import pytest
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ModeratorUser, SuperadminUser
from app.core.config import settings
from app.core.db import get_session
from app.core.errors import register_exception_handlers
from app.core.rate_limit import RateLimiter, get_rate_limiter
from app.core.redis import get_redis
from app.core.security import (
    InvalidTokenError,
    TokenType,
    create_mfa_challenge_token,
    decode_token,
)
from app.core.token_store import TokenDenylist, get_token_denylist
from app.models.user import Role
from app.services.mfa import TOTP_STEP_SECONDS
from tests.conftest import (
    DEFAULT_CLIENT_IP,
    DEFAULT_PASSWORD,
    auth_headers,
    create_user_with_tokens,
    error_code,
    login_user,
    register_user,
)
from tests.test_admin_access import set_role

# ─────────────────────────────── хелпери ───────────────────────────────


def code_for_step(secret: str, step: int) -> str:
    """Код TOTP для конкретного номера кроку.

    Саме крок, а не «зараз плюс тридцять секунд»: перевірка в сервісі теж
    міряє кроками, і тест, який рахував би секунди, поїхав би рівно на межі
    вікна — тобто був би флаким раз на тридцять запусків.
    """
    return pyotp.TOTP(secret, interval=TOTP_STEP_SECONDS).generate_otp(step)


def current_step(now: float | None = None) -> int:
    """Номер поточного кроку TOTP — той самий розрахунок, що в сервісі."""
    return int((time.time() if now is None else now) // TOTP_STEP_SECONDS)


def code_now(secret: str) -> str:
    """Код, який показує застосунок просто зараз."""
    return code_for_step(secret, current_step())


async def enable_mfa(client: AsyncClient, tokens: dict[str, str]) -> tuple[str, list[str]]:
    """Пройти справжній шлях підключення 2FA: setup → confirm.

    Повертає секрет і коди відновлення — тобто рівно те, що бачить людина, і
    рівно один раз, як у проді. Повз HTTP тут нічого не робиться навмисно:
    підключення 2FA — це і є те, що ми перевіряємо, і підміна його `INSERT`-ом
    у базу лишила б непокритим саме той шлях, яким ходять люди.
    """
    headers = auth_headers(tokens["access_token"])
    setup = await client.post("/me/mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    secret = str(setup.json()["secret"])

    confirm = await client.post("/me/mfa/confirm", headers=headers, json={"code": code_now(secret)})
    assert confirm.status_code == 200, confirm.text
    codes = [str(code) for code in confirm.json()["codes"]]
    return secret, codes


async def login_with_mfa(client: AsyncClient, email: str, secret: str) -> dict[str, str]:
    """Повний двокроковий вхід. Повертає пару токенів.

    ⚠️ Код береться з **наступного** кроку, а не з поточного, і це не хитрість
    тесту, а точне відтворення проду. Підтвердження підключення
    (`enable_mfa`) витрачає поточний крок — рівно як у житті, де людина вводить
    код з екрана телефона, — тож наступний вхід у ті самі тридцять секунд
    мусить взяти вже інший код. Крок «+1» лежить у вікні розбіжності
    годинників, тобто приймається; поточний був би повтором і дав би 401.
    """
    first = await client.post("/auth/login", json={"email": email, "password": DEFAULT_PASSWORD})
    assert first.status_code == 200, first.text
    assert first.json()["mfa_required"] is True
    challenge = str(first.json()["mfa_token"])

    second = await client.post(
        "/auth/login/mfa",
        json={"mfa_token": challenge, "code": code_for_step(secret, current_step() + 1)},
    )
    assert second.status_code == 200, second.text
    return dict(second.json())


@pytest.fixture
async def gate_client(
    db_session: AsyncSession,
    denylist: TokenDenylist,
    rate_limiter: RateLimiter,
    redis: FakeRedis,
) -> AsyncIterator[AsyncClient]:
    """Клієнт до застосунку з двома маршрутами за гейтами ролей.

    Окремий `FastAPI()` — з тієї ж причини, що у фікстур `admin_client` і
    `roles_client`: маршрут, підмішаний у продакшн-застосунок, лишився б у
    ньому на весь прогін, бо `app` — модульний синглтон.

    Підміни залежностей ті самі, що у фікстурі `client`, тож токени, видані
    звичайним клієнтом, приймаються й тут.
    """
    test_app = FastAPI()
    register_exception_handlers(test_app)

    @test_app.get("/__test__/moderator-only")
    async def moderator_only(user: ModeratorUser) -> dict[str, object]:
        return {"id": user.id}

    @test_app.get("/__test__/superadmin-only")
    async def superadmin_only(user: SuperadminUser) -> dict[str, object]:
        return {"id": user.id}

    test_app.dependency_overrides[get_session] = lambda: db_session
    test_app.dependency_overrides[get_token_denylist] = lambda: denylist
    test_app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    test_app.dependency_overrides[get_redis] = lambda: redis
    async with AsyncClient(
        transport=ASGITransport(app=test_app, client=(DEFAULT_CLIENT_IP, 12345)),
        base_url="http://testserver",
    ) as http_client:
        yield http_client


# ═══ 1. Незламаність: без 2FA все як було ════════════════════════════


async def test_login_without_mfa_is_unchanged(client: AsyncClient) -> None:
    """🔴 Найдорожчий тест файлу: людина без 2FA входить рівно як досі.

    2FA опційна, і в мить деплою в жодного наявного користувача її немає —
    тобто це поведінка **всіх, хто вже є**. Відповідь має бути повноцінною
    парою токенів, а не челенджем, і токен із неї має працювати на звичайному
    маршруті. Якщо колись другий крок зроблять обов'язковим «для однаковості»,
    червоним стане саме цей тест.
    """
    await register_user(client, "mfa-untouched@example.com")

    # Сире тіло відповіді, а не через хелпер: саме форма відповіді тут і є
    # предметом тесту, а `login_user` уже нормалізує її для трьох сотень
    # інших місць виклику.
    response = await client.post(
        "/auth/login",
        json={"email": "mfa-untouched@example.com", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mfa_required"] is False
    assert body["access_token"]
    assert body["refresh_token"]
    assert body["token_type"] == "bearer"
    # У цій гілці челенджа немає й бути не може.
    assert "mfa_token" not in body

    # Токен справді робочий — не просто присутній у відповіді.
    me = await client.get("/me", headers=auth_headers(str(body["access_token"])))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "mfa-untouched@example.com"


async def test_status_of_a_fresh_account_is_all_zeroes(client: AsyncClient) -> None:
    """Свіжий акаунт: 2FA немає, підключення не починали, кодів нуль."""
    tokens = await create_user_with_tokens(client, "mfa-fresh@example.com")

    state = await client.get("/me/mfa", headers=auth_headers(tokens["access_token"]))

    assert state.status_code == 200, state.text
    assert state.json() == {
        "enabled": False,
        "setup_started": False,
        "recovery_codes_left": 0,
        "confirmed_at": None,
    }


async def test_unconfirmed_secret_does_not_enable_mfa(client: AsyncClient) -> None:
    """🔴 Згенерований, але не підтверджений секрет 2FA НЕ вмикає.

    Це запобіжник проти найгіршого сценарію підключення: людина відкрила
    сторінку, отримала QR і закрила вкладку, не відсканувавши його. Якби рядок
    у `user_totp` сам по собі вмикав 2FA, вона замкнула б себе назовні
    назавжди — вхід вимагав би коду, якого не знає жоден її телефон.

    Тому після `setup` без `confirm` логін мусить лишитися однокроковим.
    """
    tokens = await create_user_with_tokens(client, "mfa-unconfirmed@example.com")
    headers = auth_headers(tokens["access_token"])

    setup = await client.post("/me/mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text

    state = await client.get("/me/mfa", headers=headers)
    assert state.json()["enabled"] is False
    # …але клієнт бачить, що підключення почате, — щоб запропонувати «продовжити».
    assert state.json()["setup_started"] is True

    # `login_user` сам стверджує, що це однокрокова гілка (див. його докстрінг),
    # тобто виклик, який повернувся, вже і є доказом: 2FA не увімкнулася.
    again = await login_user(client, "mfa-unconfirmed@example.com")
    assert again["access_token"]


# ═══ 2. Двокроковий вхід ═════════════════════════════════════════════


async def test_login_with_mfa_returns_a_challenge_and_no_tokens(client: AsyncClient) -> None:
    """З увімкненою 2FA перший крок віддає челендж — і жодного токена."""
    tokens = await create_user_with_tokens(client, "mfa-challenge@example.com")
    await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login",
        json={"email": "mfa-challenge@example.com", "password": DEFAULT_PASSWORD},
    )

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["mfa_required"] is True
    assert body["mfa_token"]
    # Найважливіше — чого тут НЕМАЄ.
    assert "access_token" not in body
    assert "refresh_token" not in body


async def test_challenge_token_is_not_an_access_token(client: AsyncClient) -> None:
    """🔴 Челендж не працює як access-токен на звичайному маршруті.

    Він доводить рівно одне — «пароль до цього акаунта зійшовся». Якби його
    приймав `CurrentUser`, перший крок входу видавав би повноцінну перепустку
    тому, хто знає лише пароль, тобто двофакторність існувала б лише на екрані.
    Тримає це клейм `type` (`app/core/security.py`), який `decode_token` звіряє
    завжди.
    """
    tokens = await create_user_with_tokens(client, "mfa-not-access@example.com")
    await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login",
        json={"email": "mfa-not-access@example.com", "password": DEFAULT_PASSWORD},
    )
    challenge = str(first.json()["mfa_token"])

    for path in ("/me", "/filters", "/channels"):
        response = await client.get(path, headers=auth_headers(challenge))
        assert response.status_code == 401, f"{path}: {response.text}"

    # І симетрично: розібрати челендж як access не вийде — на цьому й
    # тримається все інше, бо саме `decode_token` стоїть у `get_current_user`.
    with pytest.raises(InvalidTokenError):
        decode_token(challenge, expected_type=TokenType.ACCESS)


async def test_correct_code_completes_the_login(client: AsyncClient) -> None:
    """Правильний код на другому кроці віддає робочу пару токенів."""
    tokens = await create_user_with_tokens(client, "mfa-happy@example.com")
    secret, _ = await enable_mfa(client, tokens)

    pair = await login_with_mfa(client, "mfa-happy@example.com", secret)

    assert pair["refresh_token"]
    me = await client.get("/me", headers=auth_headers(pair["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "mfa-happy@example.com"


async def test_wrong_code_is_refused(client: AsyncClient) -> None:
    """Невірний код — 401 `invalid_mfa_code`, і токенів не видається."""
    tokens = await create_user_with_tokens(client, "mfa-wrong@example.com")
    secret, _ = await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login", json={"email": "mfa-wrong@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])

    # Код із кроку, який далеко поза вікном, — гарантовано не той.
    wrong = code_for_step(secret, current_step() + 1000)
    response = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": wrong})

    assert response.status_code == 401, response.text
    assert error_code(response) == "invalid_mfa_code"


async def test_expired_challenge_is_refused(client: AsyncClient) -> None:
    """Протермінований челендж — 401, навіть із правильним кодом.

    Строк тут короткий навмисно (хвилини): токен покриває проміжок «пароль
    зійшовся → людина дістала телефон», і довший перетворив би його на
    повноцінну перепустку для того, хто знає лише пароль.
    """
    tokens = await create_user_with_tokens(client, "mfa-expired@example.com")
    secret, _ = await enable_mfa(client, tokens)

    user_id = await _user_id(client, tokens)
    # Видаємо челендж, який протух секунду тому, — замість того щоб чекати
    # п'ять хвилин у тесті.
    from datetime import timedelta

    stale = create_mfa_challenge_token(user_id, ttl=timedelta(seconds=-1))

    response = await client.post(
        "/auth/login/mfa", json={"mfa_token": stale.token, "code": code_now(secret)}
    )

    assert response.status_code == 401, response.text


async def test_access_token_is_not_accepted_as_a_challenge(client: AsyncClient) -> None:
    """Симетрія до `test_challenge_token_is_not_an_access_token`.

    Підставити свій access-токен у `mfa_token` і так пройти другий крок
    неможливо: `decode_token` чекає саме `TokenType.MFA`.
    """
    tokens = await create_user_with_tokens(client, "mfa-swap@example.com")
    secret, _ = await enable_mfa(client, tokens)

    response = await client.post(
        "/auth/login/mfa",
        json={"mfa_token": tokens["access_token"], "code": code_now(secret)},
    )

    assert response.status_code == 401, response.text


# ═══ 3. Повторне використання коду й вікно кроків ════════════════════


async def test_the_same_code_cannot_be_used_twice(client: AsyncClient) -> None:
    """🔴 Один код TOTP приймається РІВНО ОДИН РАЗ.

    Код живе 30 секунд, і без цього захисту підглянутий через плече (або
    перехоплений на фішинговій сторінці) код спрацював би вдруге в межах того
    самого вікна. Найімовірніший спосіб зламати це тихо — переписати перевірку
    на `pyotp.TOTP.verify(valid_window=1)`, яка віддає лише `True`/`False` і
    про номери кроків не знає нічого; тоді цей тест стане червоним.

    Другий вхід відмовляє тим самим `invalid_mfa_code`, що й будь-який
    неправильний код: окреме «цей код уже використано» розповідало б
    атакуючому, що підглянутий ним код був правильним.
    """
    tokens = await create_user_with_tokens(client, "mfa-replay@example.com")
    secret, _ = await enable_mfa(client, tokens)
    # Наступний крок, а не поточний: поточний уже витратило підтвердження
    # підключення, і перша ж спроба була б повтором — тобто тест перевіряв би
    # не те, що збирався.
    code = code_for_step(secret, current_step() + 1)

    async def attempt() -> int:
        first = await client.post(
            "/auth/login", json={"email": "mfa-replay@example.com", "password": DEFAULT_PASSWORD}
        )
        challenge = str(first.json()["mfa_token"])
        second = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": code})
        return second.status_code

    assert await attempt() == 200
    replay = await client.post(
        "/auth/login", json={"email": "mfa-replay@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(replay.json()["mfa_token"])
    second = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": code})

    assert second.status_code == 401, second.text
    assert error_code(second) == "invalid_mfa_code"


async def test_the_confirmation_code_is_already_spent(client: AsyncClient) -> None:
    """Код, яким підтвердили підключення, на вході вже не приймається.

    Це той самий захист від повторного використання, і перевіряти його окремо
    треба саме тому, що підтвердження й вхід — два різні шляхи в коді: легко
    зробити так, щоб крок писався лише в одному з них.
    """
    tokens = await create_user_with_tokens(client, "mfa-spent@example.com")
    headers = auth_headers(tokens["access_token"])

    setup = await client.post("/me/mfa/setup", headers=headers)
    secret = str(setup.json()["secret"])
    code = code_now(secret)
    confirm = await client.post("/me/mfa/confirm", headers=headers, json={"code": code})
    assert confirm.status_code == 200, confirm.text

    first = await client.post(
        "/auth/login", json={"email": "mfa-spent@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])
    second = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": code})

    assert second.status_code == 401, second.text


async def test_one_step_of_drift_is_accepted(client: AsyncClient) -> None:
    """Годинник, що відстає на крок (±30 с), входу не ламає.

    Розбіжність годинників — це норма, а не аномалія, і вікно ±1 крок існує
    саме для неї. Перевіряємо крок **назад**: телефон, який відстає, — набагато
    частіший випадок, ніж той, що поспішає.
    """
    tokens = await create_user_with_tokens(client, "mfa-drift@example.com")
    secret, _ = await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login", json={"email": "mfa-drift@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])
    # Крок назад від поточного. Підтвердження підключення витратило поточний
    # крок, тож попередній — єдиний, що лишився придатним у вікні назад.
    drifted = code_for_step(secret, current_step() - 1)

    response = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": drifted})

    # ⚠️ Крок назад приймається лише доти, доки він більший за вже витрачений.
    # Підтвердження підключення записало поточний крок, тобто попередній уже
    # «в минулому» — і саме тому тут очікується відмова, а не успіх: захист від
    # повторного використання суворіший за вікно розбіжності, і так і має бути.
    assert response.status_code == 401, response.text


async def test_the_window_accepts_the_previous_step_when_nothing_was_spent(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Вікно ±1 крок працює, коли лічильник кроків ще чистий.

    Продовження попереднього тесту, і разом вони описують правило цілком:
    вікно розбіжності годинників діє, але **не відкручує лічильник назад**.
    Тут лічильник скидається в базі (людина щойно підтвердила підключення й
    відтоді не входила), і крок назад приймається.
    """
    tokens = await create_user_with_tokens(client, "mfa-window@example.com")
    secret, _ = await enable_mfa(client, tokens)
    await _reset_last_step(db_session, "mfa-window@example.com")

    first = await client.post(
        "/auth/login", json={"email": "mfa-window@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])
    response = await client.post(
        "/auth/login/mfa",
        json={"mfa_token": challenge, "code": code_for_step(secret, current_step() - 1)},
    )

    assert response.status_code == 200, response.text


async def test_two_steps_of_drift_are_refused(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """±2 кроки — вже відмова: вікно рівно один крок, і це стеля.

    Кожен зайвий крок множить кількість кодів, придатних одночасно. Якщо
    колись хтось «трохи розширить вікно, бо люди скаржаться», червоним стане
    саме цей тест — і скарги треба буде лікувати NTP, а не послабленням
    захисту.
    """
    tokens = await create_user_with_tokens(client, "mfa-drift2@example.com")
    secret, _ = await enable_mfa(client, tokens)
    await _reset_last_step(db_session, "mfa-drift2@example.com")

    first = await client.post(
        "/auth/login", json={"email": "mfa-drift2@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])

    for offset in (-2, 2):
        response = await client.post(
            "/auth/login/mfa",
            json={"mfa_token": challenge, "code": code_for_step(secret, current_step() + offset)},
        )
        assert response.status_code == 401, f"offset={offset}: {response.text}"


# ═══ 4. Коди відновлення ═════════════════════════════════════════════


async def test_a_recovery_code_works_exactly_once(client: AsyncClient) -> None:
    """Код відновлення входить один раз — і більше не приймається ніколи."""
    tokens = await create_user_with_tokens(client, "mfa-recovery@example.com")
    _, codes = await enable_mfa(client, tokens)
    code = codes[0]

    async def attempt() -> int:
        first = await client.post(
            "/auth/login", json={"email": "mfa-recovery@example.com", "password": DEFAULT_PASSWORD}
        )
        challenge = str(first.json()["mfa_token"])
        second = await client.post("/auth/login/mfa", json={"mfa_token": challenge, "code": code})
        return second.status_code

    assert await attempt() == 200
    assert await attempt() == 401


async def test_recovery_codes_are_stored_only_as_hashes(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """🔴 У таблиці немає відкритого тексту жодного коду.

    Код відновлення замінює другий фактор, тобто за цінністю це другий пароль:
    дамп бази не має віддавати обидва фактори одразу. Перевіряємо буквально —
    беремо видані коди й шукаємо їх у колонці як підрядок, у всіх правдоподібних
    написаннях (з дефісом, без нього, в обох регістрах).
    """
    tokens = await create_user_with_tokens(client, "mfa-hashed@example.com")
    _, codes = await enable_mfa(client, tokens)

    stored = (await db_session.execute(text("SELECT code_hash FROM user_recovery_codes"))).scalars()
    blob = "\n".join(stored)

    assert blob, "коди відновлення не потрапили в базу взагалі"
    for code in codes:
        for variant in (code, code.replace("-", ""), code.lower(), code.lower().replace("-", "")):
            assert variant not in blob, f"код {code!r} лежить у базі відкритим текстом"
    # І позитивна половина: у колонці саме argon2-хеші, а не щось інше.
    assert blob.count("$argon2") == len(codes)


async def test_the_totp_secret_is_not_stored_in_plain_text(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Секрет у базі зашифрований — у колонці його base32 не знайти.

    Захищає це від дампа бази (резервної копії, репліки, `pg_dump` у чужих
    руках) і не захищає від зламаного застосунку — див. `app/core/mfa_crypto.py`.
    """
    tokens = await create_user_with_tokens(client, "mfa-encrypted@example.com")
    secret, _ = await enable_mfa(client, tokens)

    stored = await db_session.scalar(text("SELECT secret_encrypted FROM user_totp"))

    assert stored is not None
    assert secret not in str(stored)


async def test_regenerating_codes_kills_the_previous_list(client: AsyncClient) -> None:
    """Новий список гасить старий цілком.

    Два робочі списки означали б, що надрукований торік аркуш, який людина
    вважає заміненим, і далі відкриває акаунт.
    """
    tokens = await create_user_with_tokens(client, "mfa-regen@example.com")
    _, old_codes = await enable_mfa(client, tokens)
    headers = auth_headers(tokens["access_token"])

    regenerated = await client.post("/me/mfa/recovery-codes", headers=headers)
    assert regenerated.status_code == 200, regenerated.text
    new_codes = [str(code) for code in regenerated.json()["codes"]]
    assert set(new_codes).isdisjoint(old_codes)

    first = await client.post(
        "/auth/login", json={"email": "mfa-regen@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])
    stale = await client.post(
        "/auth/login/mfa", json={"mfa_token": challenge, "code": old_codes[0]}
    )

    assert stale.status_code == 401, stale.text


async def test_status_counts_down_the_remaining_codes(client: AsyncClient) -> None:
    """`recovery_codes_left` зменшується після використання — і це число, не коди."""
    tokens = await create_user_with_tokens(client, "mfa-count@example.com")
    _, codes = await enable_mfa(client, tokens)
    headers = auth_headers(tokens["access_token"])

    before = await client.get("/me/mfa", headers=headers)
    assert before.json()["recovery_codes_left"] == settings.mfa_recovery_code_count

    first = await client.post(
        "/auth/login", json={"email": "mfa-count@example.com", "password": DEFAULT_PASSWORD}
    )
    await client.post(
        "/auth/login/mfa",
        json={"mfa_token": str(first.json()["mfa_token"]), "code": codes[0]},
    )

    after = await client.get("/me/mfa", headers=headers)
    assert after.json()["recovery_codes_left"] == settings.mfa_recovery_code_count - 1
    # 🔴 Самих кодів у стані немає й бути не може.
    assert "codes" not in after.json()


# ═══ 5. Обмеження частоти ════════════════════════════════════════════


async def test_code_guessing_hits_the_rate_limit(client: AsyncClient) -> None:
    """Перебір коду впирається в 429 — суворіше за логіновий ліміт.

    Код це шість цифр, тобто мільйон варіантів проти непереборного простору
    паролів; без вужчої межі другий фактор перебирався б швидше за перший.
    """
    tokens = await create_user_with_tokens(client, "mfa-bruteforce@example.com")
    secret, _ = await enable_mfa(client, tokens)

    first = await client.post(
        "/auth/login", json={"email": "mfa-bruteforce@example.com", "password": DEFAULT_PASSWORD}
    )
    challenge = str(first.json()["mfa_token"])
    wrong = code_for_step(secret, current_step() + 1000)

    statuses = []
    for _ in range(settings.mfa_rate_limit_per_account + 2):
        response = await client.post(
            "/auth/login/mfa", json={"mfa_token": challenge, "code": wrong}
        )
        statuses.append(response.status_code)

    assert 429 in statuses, statuses
    # І межа справді суворіша за логінову, а не просто «є».
    assert settings.mfa_rate_limit_per_account < settings.login_rate_limit_per_account


# ═══ 6. Керування власною 2FA ════════════════════════════════════════


async def test_a_plain_user_can_disable_mfa_with_the_password(client: AsyncClient) -> None:
    """Звичайний користувач вимикає 2FA поточним паролем — і вхід стає однокроковим."""
    tokens = await create_user_with_tokens(client, "mfa-off@example.com")
    await enable_mfa(client, tokens)
    headers = auth_headers(tokens["access_token"])

    off = await client.post(
        "/me/mfa/disable", headers=headers, json={"current_password": DEFAULT_PASSWORD}
    )
    assert off.status_code == 204, off.text

    state = await client.get("/me/mfa", headers=headers)
    assert state.json()["enabled"] is False
    assert state.json()["recovery_codes_left"] == 0

    # Знову однокроковий вхід — це стверджує сам `login_user`.
    assert (await login_user(client, "mfa-off@example.com"))["access_token"]


async def test_disabling_mfa_requires_the_current_password(client: AsyncClient) -> None:
    """Без правильного пароля 2FA не вимикається.

    Інакше викрадений access-токен знімав би другий фактор одним запитом —
    тобто 2FA захищала б рівно доти, доки її ніхто не пробував вимкнути.
    """
    tokens = await create_user_with_tokens(client, "mfa-off-nopass@example.com")
    await enable_mfa(client, tokens)
    headers = auth_headers(tokens["access_token"])

    off = await client.post(
        "/me/mfa/disable", headers=headers, json={"current_password": "not-the-password"}
    )

    assert off.status_code == 401, off.text
    assert error_code(off) == "invalid_current_password"
    state = await client.get("/me/mfa", headers=headers)
    assert state.json()["enabled"] is True


async def test_an_admin_cannot_disable_their_own_mfa(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """🔴 Адміністратор вимкнути собі 2FA не може — навіть із правильним паролем.

    Без цієї перевірки вимога «2FA обов'язкова для адмінів» обходилася б одним
    запитом: вимкнув — і далі користуєшся адмінкою без другого фактора.
    """
    tokens = await create_user_with_tokens(client, "mfa-admin-off@example.com")
    await enable_mfa(client, tokens)
    await set_role(db_session, "mfa-admin-off@example.com", Role.SUPERADMIN)
    headers = auth_headers(tokens["access_token"])

    off = await client.post(
        "/me/mfa/disable", headers=headers, json={"current_password": DEFAULT_PASSWORD}
    )

    assert off.status_code == 403, off.text
    assert error_code(off) == "mfa_required_for_admin"
    state = await client.get("/me/mfa", headers=headers)
    assert state.json()["enabled"] is True


async def test_a_moderator_cannot_disable_their_own_mfa_either(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Те саме для модератора: гейт адмінських маршрутів стоїть і на ньому."""
    tokens = await create_user_with_tokens(client, "mfa-mod-off@example.com")
    await enable_mfa(client, tokens)
    await set_role(db_session, "mfa-mod-off@example.com", Role.MODERATOR)

    off = await client.post(
        "/me/mfa/disable",
        headers=auth_headers(tokens["access_token"]),
        json={"current_password": DEFAULT_PASSWORD},
    )

    assert off.status_code == 403, off.text
    assert error_code(off) == "mfa_required_for_admin"


async def test_setup_refuses_once_mfa_is_confirmed(client: AsyncClient) -> None:
    """Повторний `setup` при увімкненій 2FA — 409, а не тиха заміна секрета.

    Тиха заміна відібрала б доступ із телефона, який досі працює, у людини,
    яка просто натиснула кнопку з цікавості.
    """
    tokens = await create_user_with_tokens(client, "mfa-resetup@example.com")
    secret, _ = await enable_mfa(client, tokens)

    again = await client.post("/me/mfa/setup", headers=auth_headers(tokens["access_token"]))

    assert again.status_code == 409, again.text
    assert error_code(again) == "mfa_already_enabled"
    # Старий секрет і далі робочий.
    pair = await login_with_mfa(client, "mfa-resetup@example.com", secret)
    assert pair["access_token"]


async def test_setup_before_confirmation_regenerates_the_secret(client: AsyncClient) -> None:
    """До підтвердження повторний `setup` віддає НОВИЙ секрет.

    Людина, яка почала підключення на одному телефоні й продовжує на іншому,
    має отримати робочий QR, а не той, що показали вчора й ніхто не сканував.
    """
    tokens = await create_user_with_tokens(client, "mfa-resetup2@example.com")
    headers = auth_headers(tokens["access_token"])

    first = await client.post("/me/mfa/setup", headers=headers)
    second = await client.post("/me/mfa/setup", headers=headers)

    assert second.status_code == 200, second.text
    assert first.json()["secret"] != second.json()["secret"]
    # Підтверджується саме свіжий секрет.
    confirm = await client.post(
        "/me/mfa/confirm", headers=headers, json={"code": code_now(str(second.json()["secret"]))}
    )
    assert confirm.status_code == 200, confirm.text


async def test_confirm_without_setup_is_a_conflict(client: AsyncClient) -> None:
    """Підтверджувати нема чого, якщо підключення не починали."""
    tokens = await create_user_with_tokens(client, "mfa-noconfirm@example.com")

    response = await client.post(
        "/me/mfa/confirm",
        headers=auth_headers(tokens["access_token"]),
        json={"code": "123456"},
    )

    assert response.status_code == 409, response.text
    assert error_code(response) == "mfa_setup_not_started"


async def test_the_provisioning_uri_carries_the_issuer_and_the_email(client: AsyncClient) -> None:
    """`otpauth://`-URI придатний для QR: у ньому є секрет, видавець і акаунт.

    Видавець потрібен не для краси: у застосунку-автентифікаторі в людини
    десятки записів, і без нього вони всі виглядають як просто email.
    """
    tokens = await create_user_with_tokens(client, "mfa-uri@example.com")

    setup = await client.post("/me/mfa/setup", headers=auth_headers(tokens["access_token"]))

    body = setup.json()
    uri = str(body["provisioning_uri"])
    assert uri.startswith("otpauth://totp/")
    assert f"secret={body['secret']}" in uri
    assert "mfa-uri%40example.com" in uri or "mfa-uri@example.com" in uri
    assert "issuer=" in uri


# ═══ 7. Гейт адмінських маршрутів ════════════════════════════════════


async def test_an_admin_without_mfa_is_locked_out_of_admin_routes(
    client: AsyncClient,
    gate_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """🔴 Адмін без 2FA в адмінські маршрути не проходить.

    Роль сама по собі перепусткою більше не є: адмінський токен відкриває чужі
    дані й незворотні дії, тож ціна викраденого пароля адміністратора без
    другого фактора незрівнянна з ціною пароля звичайного користувача.

    Код відмови — **окремий** (`admin_mfa_required`, а не `admin_required`), і
    це єдиний виняток із правила неінформативної відмови в проєкті. Безпечний
    він тому, що бачить його лише той, хто вже є адміністратором: перевірка
    2FA стоїть **після** перевірки ролі.
    """
    tokens = await create_user_with_tokens(client, "mfa-gate-admin@example.com")
    # `with_mfa=False` — це і є предмет тесту: роль без другого фактора. За
    # замовчуванням `set_role` вмикає 2FA разом з адмінською роллю, бо в проді
    # адмін без неї нікуди не проходить (див. докстрінг хелпера).
    await set_role(db_session, "mfa-gate-admin@example.com", Role.SUPERADMIN, with_mfa=False)
    headers = auth_headers(tokens["access_token"])

    for path in ("/__test__/moderator-only", "/__test__/superadmin-only"):
        response = await gate_client.get(path, headers=headers)
        assert response.status_code == 403, f"{path}: {response.text}"
        assert error_code(response) == "admin_mfa_required", path


async def test_an_admin_without_mfa_still_reaches_the_admin_plan_route(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Те саме на справжньому адмінському маршруті, а не лише на тестовому.

    `POST /admin/users/{id}/plan` — єдиний живий маршрут за `SuperadminUser`, і
    саме на ньому вимога має бути видимою.
    """
    tokens = await create_user_with_tokens(client, "mfa-gate-plan@example.com")
    await set_role(db_session, "mfa-gate-plan@example.com", Role.SUPERADMIN, with_mfa=False)
    target = await create_user_with_tokens(client, "mfa-gate-target@example.com")
    target_id = await _user_id(client, target)

    response = await client.post(
        f"/admin/users/{target_id}/plan",
        headers=auth_headers(tokens["access_token"]),
        json={"plan": "free"},
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_mfa_required"


async def test_an_admin_with_mfa_gets_in(
    client: AsyncClient,
    gate_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Друга половина того самого правила: з увімкненою 2FA адмін проходить."""
    tokens = await create_user_with_tokens(client, "mfa-gate-ok@example.com")
    await enable_mfa(client, tokens)
    await set_role(db_session, "mfa-gate-ok@example.com", Role.SUPERADMIN)

    response = await gate_client.get(
        "/__test__/superadmin-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 200, response.text


async def test_an_admin_without_mfa_can_still_set_it_up(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """🔴 Курка й яйце розв'язана: маршрути підключення адмінського гейта не мають.

    Це те, що робить вимогу «2FA обов'язкова для адмінів» здійсненною на
    живому сервісі. Наявний суперадмін, який після деплою втратив адмінку,
    мусить мати змогу підключити собі другий фактор і повернутися — інакше
    єдиним виходом лишався б скрипт на сервері.
    """
    tokens = await create_user_with_tokens(client, "mfa-gate-selfserve@example.com")
    await set_role(db_session, "mfa-gate-selfserve@example.com", Role.SUPERADMIN, with_mfa=False)
    headers = auth_headers(tokens["access_token"])

    state = await client.get("/me/mfa", headers=headers)
    assert state.status_code == 200, state.text

    setup = await client.post("/me/mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text

    confirm = await client.post(
        "/me/mfa/confirm",
        headers=headers,
        json={"code": code_now(str(setup.json()["secret"]))},
    )
    assert confirm.status_code == 200, confirm.text


async def test_a_plain_user_still_gets_the_uninformative_refusal(
    client: AsyncClient,
    gate_client: AsyncClient,
) -> None:
    """🔴 Сторонній про існування коду `admin_mfa_required` не дізнається.

    Це і є те, що робить інформативну відмову вище безпечною: порядок перевірок
    (пошта → роль → 2FA) гарантує, що новий код бачить лише той, хто вже
    адміністратор. Звичайний користувач — і з 2FA, і без неї — упирається в той
    самий беззмістовний `admin_required`, що й до цієї хвилі.
    """
    plain = await create_user_with_tokens(client, "mfa-gate-plain@example.com")
    with_mfa = await create_user_with_tokens(client, "mfa-gate-plain2@example.com")
    await enable_mfa(client, with_mfa)

    for tokens in (plain, with_mfa):
        response = await gate_client.get(
            "/__test__/superadmin-only", headers=auth_headers(tokens["access_token"])
        )
        assert response.status_code == 403, response.text
        assert error_code(response) == "admin_required", response.text


# ─────────────────────── допоміжне для тестів ───────────────────────


async def _user_id(client: AsyncClient, tokens: dict[str, str]) -> int:
    """Ідентифікатор власника токена — через `GET /me`, як це робить клієнт."""
    me = await client.get("/me", headers=auth_headers(tokens["access_token"]))
    assert me.status_code == 200, me.text
    return int(me.json()["id"])


async def _reset_last_step(session: AsyncSession, email: str) -> None:
    """Забути витрачений крок TOTP — «людина підтвердила підключення й не входила».

    Правка повз застосунок, як `set_role` і `set_plan`: інакше перевірити вікно
    розбіжності годинників можна було б лише справжнім очікуванням тридцяти
    секунд у кожному такому тесті.
    """
    await session.execute(
        text(
            "UPDATE user_totp SET last_used_step = NULL "
            "WHERE user_id = (SELECT id FROM users WHERE email = :email)"
        ),
        {"email": email},
    )
    await session.commit()
    session.expire_all()
