"""`/me/mfa/*` — керування власною двофакторною автентифікацією.

Окремий файл, а не розділ у `users.py`, з тієї ж причини, з якої окремим є
`admin.py`: маршрутів тут п'ять, у них спільний передпис (обмеження частоти,
гейт підтвердженої пошти) і спільна вимога, якої немає більше ніде в проєкті —
**жодна відповідь, крім двох, не має права містити секрет**.

🔴 **Усе тут стоїть поверх звичайного `VerifiedUser`, а НЕ за адмінським
гейтом**, і це не недогляд, а те, що робить вимогу «2FA обов'язкова для
адмінів» здійсненною взагалі. Гейт `ModeratorUser`/`SuperadminUser`
(`app/api/deps.py`) від цієї хвилі вимагає увімкненої 2FA — тобто в мить
деплою наявний суперадмін, який 2FA ще не має, втрачає доступ до адмінки.
Якби маршрути підключення теж ховалися за тим гейтом, вийшло б замкнене коло:
щоб підключити 2FA, треба мати 2FA. Тут його немає: підключити собі другий
фактор може будь-яка людина з підтвердженою поштою, включно з адміністратором,
який щойно втратив адмінку. Аварійний вихід на випадок, коли й це не
спрацювало, — `scripts/grant_role.py` на сервері.

**Чому `VerifiedUser`, а не `CurrentUser`.** Наскрізне правило проєкту —
`VerifiedUser` гейтить **створення** — тут виконується буквально: підключення
2FA створює довготривалий стан акаунта, і робити це з непідтвердженої скриньки
не можна з тієї ж причини, що й у `get_moderator_user`: непідтверджена пошта —
це або незавершена реєстрація, або чужий вхід. Друге тут особливо дороге:
зловмисник, який підключив би 2FA на чужий свіжий акаунт, замкнув би власника
назовні остаточно.

⚠️ **Читання стану (`GET /me/mfa`) — теж `VerifiedUser`.** Виняток напрошується
(читання в проєкті зазвичай на `CurrentUser`), але сенсу не має: людина без
підтвердженої пошти нічого тут підключити не може, і показувати їй екран, з
якого не працює жодна кнопка, гірше, ніж чесно відмовити тим самим кодом, що
й решта маршрутів групи.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps import MfaServiceDep, RateLimiterDep, VerifiedUser
from app.core.config import settings
from app.core.errors import error_responses
from app.core.rate_limit import MFA_MANAGE_PER_IP, MFA_MANAGE_PER_USER, client_ip
from app.schemas.mfa import (
    MfaConfirmRequest,
    MfaDisableRequest,
    MfaRecoveryCodes,
    MfaSetupRead,
    MfaStatusRead,
)

router = APIRouter(prefix="/me/mfa", tags=["mfa"])

_SECRET_NOTE = (
    "\n\n🔴 **Секрет і коди відновлення не віддаються повторно ніколи.** У базі лежать "
    "зашифрований секрет і argon2-хеші кодів, тобто показати їх удруге фізично неможливо. "
    "Ні в стан (`GET /me/mfa`), ні в профіль, ні в адмінські відповіді, ні в журнал "
    "`admin_audit_log`, ні в логи вони не потрапляють."
)


async def _limit_manage(request: Request, user: VerifiedUser, limiter: RateLimiterDep) -> None:
    """Обмеження частоти на керування 2FA — залежність, як `limit_telegram_link`.

    Обидва виміри відомі ще до тіла запиту (користувач із токена й адреса
    з'єднання), тож перевірка лягає в залежність і не засмічує п'ять маршрутів
    однаковими трьома рядками.

    Межа тут потрібна з тієї ж причини, що на `POST /me/password`: маршрут
    підтвердження приймає той самий шестизначний код, що й другий крок входу,
    тобто це така сама поверхня для перебору — тільки під уже виданим
    access-токеном.
    """
    await limiter.guard(
        (MFA_MANAGE_PER_USER, str(user.id)),
        (MFA_MANAGE_PER_IP, client_ip(request)),
    )


@router.get(
    "",
    response_model=MfaStatusRead,
    summary="Стан двофакторної автентифікації",
    description=(
        "Чи 2FA увімкнена, чи є незавершене підключення й скільки кодів відновлення "
        "лишилося.\n\n"
        "⚠️ `enabled` — це **підтверджений** секрет, а не просто наявність секрета: "
        "згенерований і не підтверджений кодом секрет 2FA не вмикає. Інакше людина, яка "
        "відкрила сторінку підключення й закрила її, не встигнувши відсканувати QR, "
        "замкнула б себе назовні назавжди.\n\n"
        "`recovery_codes_left` — саме **число**, а не самі коди." + _SECRET_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def get_mfa_status(user: VerifiedUser, mfa: MfaServiceDep) -> MfaStatusRead:
    # Обмеження частоти тут навмисно немає: маршрут нічого не перевіряє й
    # нічого не змінює, а сторінка налаштувань смикає його на кожне
    # відкриття — 429 на читанні власного стану був би чистою шкодою.
    state = await mfa.status(user)
    return MfaStatusRead(
        enabled=state.enabled,
        setup_started=state.setup_started,
        recovery_codes_left=state.recovery_codes_left,
        confirmed_at=state.confirmed_at,
    )


@router.post(
    "/setup",
    response_model=MfaSetupRead,
    summary="Почати підключення: згенерувати секрет",
    description=(
        "Генерує секрет і віддає його двома способами: `provisioning_uri` "
        "(`otpauth://…`) для QR-коду й `secret` у base32 для ручного вводу, якщо камери "
        "немає.\n\n"
        "**QR малює клієнт.** У відповіді рядок, а не картинка: генератор зображень у "
        "бекенді був би зайвою залежністю заради того, що браузер робить сам — і ще "
        "одним місцем, через яке проходить секрет.\n\n"
        "🔴 **2FA цим ще НЕ вмикається.** Поки код не підтверджено "
        "(`POST /me/mfa/confirm`), вхід працює як раніше. Це не формальність, а "
        "запобіжник: інакше людина, яка закрила сторінку, не встигнувши відсканувати "
        "QR, більше не увійшла б ніколи.\n\n"
        "Повторний виклик до підтвердження **перегенеровує** секрет — щоб той, хто "
        "продовжує підключення з іншого телефона, отримав робочий QR. Після "
        "підтвердження маршрут відповідає **409** `mfa_already_enabled`: тиха заміна "
        "робочого секрета відібрала б доступ із телефона, який досі працює." + _SECRET_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def start_mfa_setup(
    request: Request,
    user: VerifiedUser,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> MfaSetupRead:
    await _limit_manage(request, user, limiter)
    setup = await mfa.start_setup(user)
    return MfaSetupRead(secret=setup.secret, provisioning_uri=setup.provisioning_uri)


@router.post(
    "/confirm",
    response_model=MfaRecoveryCodes,
    summary="Підтвердити підключення й отримати коди відновлення",
    description=(
        "Звіряє код із застосунку із секретом, **вмикає 2FA** і віддає коди "
        "відновлення.\n\n"
        "🔴 **Це єдина відповідь у всьому API, що містить коди відновлення.** Клієнт "
        "зобов'язаний дати людині зберегти або роздрукувати їх просто зараз: у базі "
        "лежать лише argon2-хеші, і показати список удруге фізично неможливо. "
        "Далі лишається тільки згенерувати новий (`POST /me/mfa/recovery-codes`).\n\n"
        "Невірний код — `401 invalid_mfa_code`. Підключення при цьому не скасовується: "
        "секрет лишається, і код можна ввести ще раз.\n\n"
        "Підключення не починали — **409** `mfa_setup_not_started`; уже увімкнена 2FA — "
        "**409** `mfa_already_enabled`.\n\n"
        "⚠️ Код, яким підтвердили підключення, **вже витрачений**: на найближчому вході "
        "треба ввести наступний. Це той самий захист від повторного використання, що "
        "діє на `POST /auth/login/mfa`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def confirm_mfa_setup(
    payload: MfaConfirmRequest,
    request: Request,
    user: VerifiedUser,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> MfaRecoveryCodes:
    await _limit_manage(request, user, limiter)
    codes = await mfa.confirm_setup(user, payload.code)
    return MfaRecoveryCodes(codes=codes)


@router.post(
    "/recovery-codes",
    response_model=MfaRecoveryCodes,
    summary="Згенерувати новий список кодів відновлення",
    description=(
        "Видає новий список і **гасить попередній цілком**. Два робочі списки означали б, "
        "що надрукований торік аркуш, який людина вважає заміненим, і далі відкриває "
        "акаунт.\n\n"
        "Потрібен, коли коди закінчуються або аркуш загублено. 2FA має бути увімкнена — "
        "інакше **409** `mfa_not_enabled`.\n\n"
        "🔴 Як і при підтвердженні, коди показуються **один раз**." + _SECRET_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def regenerate_recovery_codes(
    request: Request,
    user: VerifiedUser,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> MfaRecoveryCodes:
    await _limit_manage(request, user, limiter)
    codes = await mfa.regenerate_recovery_codes(user)
    return MfaRecoveryCodes(codes=codes)


@router.post(
    "/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Вимкнути двофакторну автентифікацію",
    description=(
        "Видаляє секрет і всі коди відновлення. Наступне підключення почнеться з нуля й "
        "нового QR — старий секрет не воскресає.\n\n"
        "**Поточний пароль обов'язковий**, попри те що запит уже автентифікований — рівно "
        f"як у `POST /me/password` і `DELETE /me`: інакше викрадений access-токен знімав "
        "би другий фактор одним запитом, тобто 2FA захищала б доти, доки її ніхто не "
        "пробував вимкнути. Невірний пароль — `401 invalid_current_password`.\n\n"
        "🔴 **Адміністратору (модератор або суперадмін) відмовляємо — `403` "
        "`mfa_required_for_admin`.** Вимога «2FA обов'язкова для адмінів» інакше "
        "обходилася б одним запитом. Вихід чесний і є: спершу зняти з себе роль (або "
        "попросити іншого суперадміна), і аж тоді вимикати.\n\n"
        "2FA не увімкнена — **409** `mfa_not_enabled`.\n\n"
        f"Строк життя челендж-токена входу — {settings.mfa_challenge_ttl_seconds // 60} хв; "
        "після вимикання він не потрібен нікому й просто протухає."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def disable_mfa(
    payload: MfaDisableRequest,
    request: Request,
    user: VerifiedUser,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> Response:
    await _limit_manage(request, user, limiter)
    await mfa.disable(user, payload.current_password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
