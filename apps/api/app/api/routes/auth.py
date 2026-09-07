"""`/auth/*` — реєстрація, логін, оновлення токена, вихід, підтвердження пошти.

Підтвердження пошти акаунта живе саме тут, а не в `/me`, з тієї ж причини, що
й `POST /channels/email/confirm` у каналах: **сесії немає**. Лист відкривають у
поштовому клієнті на телефоні, і єдиний доказ, хто ти, — одноразовий код із
посилання. Маршрут під `/me` обіцяв би поточного користувача, якого тут нема.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps import (
    AccessTokenPayload,
    AuthServiceDep,
    MailDep,
    MfaServiceDep,
    RateLimiterDep,
    SessionDep,
)
from app.core.config import settings
from app.core.errors import error_responses
from app.core.rate_limit import (
    ACCOUNT_RESTORE_PER_ACCOUNT,
    ACCOUNT_RESTORE_PER_IP,
    LOGIN_PER_ACCOUNT,
    LOGIN_PER_IP,
    MFA_VERIFY_PER_ACCOUNT,
    MFA_VERIFY_PER_IP,
    REGISTER_PER_ACCOUNT,
    REGISTER_PER_IP,
    RateLimitExceededError,
    RateLimitRule,
    client_ip,
)
from app.core.security import create_mfa_challenge_token
from app.models import AuthEventType
from app.schemas.auth import (
    AccountRestoreRequest,
    EmailVerificationConfirm,
    EmailVerificationResult,
    LoginRequest,
    LoginResult,
    LogoutRequest,
    MfaChallenge,
    MfaLoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.user import UserRead
from app.services.auth_events import record_auth_event
from app.services.email_verification import (
    VerificationExpiredError,
    VerificationNotFoundError,
    VerificationStatus,
    send_verification_quietly,
    verify_email,
)

router = APIRouter(prefix="/auth", tags=["auth"])

_RATE_LIMIT_NOTE = (
    "\n\n**Обмеження частоти.** Спроби рахуються у двох вимірах одразу — за "
    "адресою запиту й за надісланим email — і на вичерпаному будь-якому з них "
    "приходить `429` із заголовком `Retry-After`. Повідомлення однакове в усіх "
    "випадках: інакше воно розповідало б, чи існує такий обліковий запис. "
    "Якщо Redis недоступний, обмеження мовчки пропускається (fail-open) — "
    "падіння кеша не має вимикати вхід усім."
)

#: Обмеження частоти живе прямо в маршрутах, а не в залежностях, рівно з
#: однієї причини: другий вимір — це email із тіла запиту. Залежність, яка
#: оголосила б те саме тіло вдруге, змусила б FastAPI загорнути його в
#: `{"payload": …}` і зламала б контракт API.


async def _guard(
    limiter: RateLimiterDep,
    session: SessionDep,
    request: Request,
    *dimensions: tuple[RateLimitRule, str],
    email: str | None = None,
) -> None:
    """`limiter.guard()` плюс подія `rate_limited` у журнал автентифікації.

    Обгортка, а не `try/except` на кожному з чотирьох маршрутів, — і причина
    саме в кількості. Спрацювання ліміту це **прямий сигнал «ддосять»**: до
    перевірки пароля такий запит навіть не доходить, тож ніде більше сліду від
    нього не лишається — ні в `auth_events` (маршрут не дійшов до запису), ні в
    журналі адмінських дій, ні деінде. Пропустити його означало б не побачити
    рівно ту атаку, заради якої таблиця й заводилася.

    Тримати ту саму `try/except` у чотирьох маршрутах — це четверо місць, де
    наступний маршрут `/auth/*` про неї забуде, і забуде мовчки. Тут вона одна,
    і забути її можна лише разом із самим лімітом.

    ⚠️ Виняток після запису **піднімається далі незмінним** — клієнт отримує
    той самий `429` із тим самим `Retry-After`. Журнал не має права ні на що
    впливати; він лише дивиться (пор. `record_auth_event`, який до того ж не
    падає й сам).
    """
    try:
        await limiter.guard(*dimensions)
    except RateLimitExceededError:
        await record_auth_event(session, request, AuthEventType.RATE_LIMITED, email=email)
        raise


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Зареєструвати користувача",
    description=(
        "Створює обліковий запис за email і паролем. Email нормалізується "
        "(обрізаються пробіли, регістр приводиться до нижнього), пароль зберігається "
        "як argon2id-хеш.\n\n"
        "Токенів **не видає** — після реєстрації треба зробити `POST /auth/login`.\n\n"
        "На вказану адресу одразу йде **лист підтвердження**: поки пошта не "
        "підтверджена, у кабінеті не створюється нічого нового (`403 email_not_verified` "
        "на `POST /filters` і `POST /channels/*`). Якщо лист не дійшов — "
        "`POST /me/email/verification` надішле новий.\n\n"
        "⚠️ Невдала відправка листа реєстрацію **не скасовує**: без налаштованого SMTP "
        "(штатний стан локального стека) або при недоступному поштовому сервері акаунт "
        "усе одно створюється, а помилка йде в лог. Це те саме правило, що для Redis і "
        "OLX: падіння допоміжного шматка не ламає головний сценарій.\n\n"
        "Зайнятий email — **409** `email_already_registered`. Окремий випадок: якщо адреса "
        "належить **видаленому** акаунту, який ще у вікні відновлення, код інший — "
        "`email_belongs_to_deleted_account`, і він веде людину увійти й відновити замість "
        "того, щоб починати з нуля. Оракула це не додає: 409 на зайняту адресу маршрут "
        "віддає й так, змінюється лише текст. Якщо ж строк відновлення того акаунта вже "
        "вийшов, адреса звільняється просто зараз і реєстрація проходить." + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def register(
    payload: RegisterRequest,
    request: Request,
    auth: AuthServiceDep,
    session: SessionDep,
    mail: MailDep,
    limiter: RateLimiterDep,
) -> UserRead:
    await _guard(
        limiter,
        session,
        request,
        (REGISTER_PER_IP, client_ip(request)),
        (REGISTER_PER_ACCOUNT, payload.email),
        email=payload.email,
    )
    user = await auth.register(payload.email, payload.password)
    # Подія антифроду. Головний сигнал мультиакаунтингу — саме реєстрації: за
    # їх щільністю з однієї адреси (і однієї підмережі) видно людину, яка
    # заводить десятий акаунт заради обходу тарифу.
    #
    # Fail-open, як і лист нижче: збій запису телеметрії не має скасовувати
    # реєстрацію — усе, що може піти не так, лишається всередині
    # (`app/services/auth_events.py`, докстрінг модуля).
    await record_auth_event(
        session, request, AuthEventType.REGISTER, user_id=user.id, email=payload.email
    )
    # Fail-open: лист супроводжує реєстрацію, але не є її частиною — усе, що
    # може піти не так у пошті, лишається всередині (`send_verification_quietly`).
    await send_verification_quietly(session, user, mail)
    return UserRead.from_user(user)


@router.post(
    "/login",
    response_model=LoginResult,
    summary="Увійти: пара токенів або виклик другого фактора",
    description=(
        "🔴 **Відповідь має дві форми, і розрізняє їх поле `mfa_required`.**\n\n"
        "* `mfa_required: false` — 2FA не увімкнена, вхід завершено: у відповіді "
        "короткоживучий `access_token` (для звичайних запитів) і довгоживучий "
        "`refresh_token` (лише для `POST /auth/refresh`). Це **та сама** відповідь, що "
        "маршрут віддавав завжди, плюс одне нове поле-ознака.\n"
        "* `mfa_required: true` — увімкнена 2FA: токенів у відповіді немає **жодних**, "
        "є лише короткоживучий `mfa_token`. Його треба віддати в `POST /auth/login/mfa` "
        "разом із кодом. Як `Authorization: Bearer` цей токен не працює ніде.\n\n"
        "Гілки розведені літеральним полем, а не необов'язковими токенами, навмисно: "
        "у TypeScript це звуження типу, тобто клієнт **не скомпілюється**, якщо "
        "збереже токени, не перевіривши ознаку.\n\n"
        "На невірний email і на невірний пароль відповідь однакова — щоб не можна було "
        "перебором з'ясувати, які email зареєстровані.\n\n"
        "🔴 **Видалений акаунт — `403` з кодом `account_deleted`**, і тільки після того, "
        "як пароль зійшовся. Повідомлення містить дату, до якої акаунт ще можна повернути "
        "(`POST /auth/restore`). До перевірки пароля цей код не з'являється ніколи: інакше "
        "форма входу перетворилася б на перевірку «чи існує такий акаунт», заради "
        "уникнення якої тут і зроблено все решта. Невірний пароль до видаленого акаунта "
        "дає звичайний `401 invalid_credentials` — рівно як до живого.\n\n"
        "Коли строк відновлення вийшов, відповідь теж `401 invalid_credentials`: "
        "відновлювати вже нічого, і сліду від акаунта лишатися не має." + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def login(
    payload: LoginRequest,
    request: Request,
    auth: AuthServiceDep,
    session: SessionDep,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> LoginResult:
    account = (LOGIN_PER_ACCOUNT, payload.email)
    await _guard(
        limiter, session, request, (LOGIN_PER_IP, client_ip(request)), account, email=payload.email
    )

    # 🔴 Запис невдалої спроби стоїть саме в `except`, а не після вдалого
    # виклику, і не в самому `authenticate()`. Причина в тому, чим цей маршрут
    # закінчується частіше за все з погляду антифроду: **винятком**.
    # `authenticate()` кидає на невірний пароль, на неіснуючий email, на
    # деактивований і на видалений акаунт — тобто рівно ті випадки, які й є
    # сигналом перебору, до рядка `user = ...` не доходять узагалі.
    #
    # ⚠️ Ловиться `Exception`, а не конкретні класи помилок автентифікації, і
    # це навмисно: у `authenticate()` їх уже чотири (`InvalidCredentialsError`,
    # `InactiveUserError`, `AccountRestorableError`, і кожна нова приїде без
    # оглядки на цей рядок), а для журналу всі вони — одна подія «вхід не
    # відбувся». Перелічувати їх тут означало б завести список, який мовчки
    # застаріє: п'ята помилка просто зникла б із журналу, нічого не зламавши.
    #
    # ⚠️ **Відповідь клієнтові не змінюється ні на байт** — виняток
    # піднімається далі як був. Однакова відмова на невірний email і на
    # невірний пароль — це властивість маршруту, задокументована вище й укрита
    # тестами; журнал бачить різницю (у нього лягає `user_id`), клієнт — ні.
    try:
        user = await auth.authenticate(payload.email, payload.password)
    except Exception:
        # `user_id` тут не проставляємо навіть тоді, коли акаунт існує: щоб
        # його дізнатися, довелося б зробити власний запит до `users` **до**
        # перевірки пароля, і цей запит перетворив би маршрут на оракула
        # «чи є такий акаунт» рівно тим часом відповіді, заради вирівнювання
        # якого `_verify_credentials()` хешує фіктивний пароль. Введена адреса
        # в рядку є, і саме за нею перебір пошт і видно.
        await record_auth_event(session, request, AuthEventType.LOGIN_FAILED, email=payload.email)
        raise

    if await mfa.is_enabled(user):
        # 🔴 Лічильник спроб тут НЕ скидаємо — на відміну від гілки нижче й на
        # відміну від того, як цей маршрут поводився до появи 2FA.
        #
        # Причина в тому, що саме означає скидання. Рядок нижче читається як
        # «хто ввійшов, той не перебирає», і поки вхід закінчувався тут, це
        # була правда. З 2FA вдалий перший крок доводить лише «ця людина знає
        # пароль» — а це рівно те становище, у якому опиняється зловмисник із
        # витоку паролів. Скидати йому лічильник означало б віддати
        # безкоштовний скид ліміту за пред'явлення краденого пароля: маючи
        # його, він міг би нескінченно чергувати вдалий перший крок і пачку
        # спроб підбору коду, і акаунтний ліміт перестав би існувати.
        #
        # Тому лічильник живе далі, а скидає його `POST /auth/login/mfa` —
        # після справді завершеного входу.
        # Події тут немає навмисно, і це та сама межа, що й у лічильнику вище:
        # вхід ще не відбувся. `login_success` на цій гілці означав би, що
        # журнал рахує успішним вхід, який зупинився на першому кроці, — тобто
        # той самий стан, у якому опиняється зловмисник із витоку паролів.
        # Успіх запише `POST /auth/login/mfa`, коли вхід справді завершиться.
        challenge = create_mfa_challenge_token(user.id)
        return MfaChallenge(mfa_token=challenge.token, expires_in=challenge.expires_in)

    # Хто ввійшов, той не перебирає: серію невдалих спроб по цьому обліковому
    # запису забуваємо. Лічильник IP лишається — див. `RateLimiter.reset`.
    await limiter.reset(account)
    await record_auth_event(
        session, request, AuthEventType.LOGIN_SUCCESS, user_id=user.id, email=payload.email
    )
    return auth.issue_tokens(user)


@router.post(
    "/login/mfa",
    response_model=TokenPair,
    summary="Другий крок входу: код двофакторної автентифікації",
    description=(
        "Обмінює `mfa_token` із `POST /auth/login` разом із кодом на **пару токенів**. "
        "Відповідь тут завжди одна — та сама `TokenPair`, що й у логіні без 2FA.\n\n"
        "У полі `code` приймається **або** шестизначний код із застосунку-"
        "автентифікатора, **або** код відновлення (`XXXX-XXXX`). Пробіли, дефіси й "
        "регістр не мають значення — код нормалізується.\n\n"
        "🔴 **Код одноразовий.** Той самий код TOTP приймається рівно один раз, навіть "
        "поки не минули його 30 секунд: повторна спроба дає `401 invalid_mfa_code`, як і "
        "будь-який невірний код. Код відновлення так само гасне після використання.\n\n"
        "Приймається розбіжність годинників у **±1 крок** (±30 с). Ширше вікно — це вже "
        "не про годинник, а про послаблення захисту.\n\n"
        "Прострочений або чужий `mfa_token` — `401`, як і будь-який непридатний токен. "
        "Невірний код — `401 invalid_mfa_code`, без уточнення, що саме не так: різниця "
        "у відповідях розповідала б, чи був підглянутий код правильним.\n\n"
        "Окремий випадок — `503 mfa_secret_unreadable`: секрет у базі не розшифровується "
        "(на сервері змінили `JWT_SECRET_KEY`). Код людини при цьому правильний, і "
        "єдиний вихід — код відновлення; саме тому в цього стану окремий код помилки, а "
        "не мовчазна відмова.\n\n"
        "**Обмеження частоти суворіше за логінове** — і за адресою, і за обліковим "
        "записом: код це шість цифр, тобто мільйон варіантів, і без вужчої межі другий "
        "фактор перебирався б швидше за перший. На вичерпаному ліміті — `429` із "
        "`Retry-After`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def login_mfa(
    payload: MfaLoginRequest,
    request: Request,
    auth: AuthServiceDep,
    session: SessionDep,
    mfa: MfaServiceDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    # Токен розбираємо ПЕРШИМ — до лічильника за акаунтом, бо вимір тут саме
    # обліковий запис із токена, а не email із тіла (його клієнт на другому
    # кроці вже не шле). Вимір за IP при цьому в тій самій `guard` нижче: до
    # неї доходить лише запит із придатним челенджем, а непридатні відсікає
    # сам розбір токена, який нічого не коштує.
    user = await auth.resolve_mfa_challenge(payload.mfa_token)
    account = (MFA_VERIFY_PER_ACCOUNT, str(user.id))
    # Email тут не передаємо: на другому кроці клієнт його вже не шле, а брати
    # адресу з `users` означало б записати в колонку `auth_events.email` не те,
    # що вона обіцяє («що ввели»), — див. докстрінг моделі.
    await _guard(limiter, session, request, (MFA_VERIFY_PER_IP, client_ip(request)), account)

    # Невдалий код — окрема подія, а не `login_failed`: сюди доходить лише той,
    # хто вже пред'явив правильний пароль, тобто це підбір **другого** фактора.
    # Для скорингу це інша загроза й інша вага, і зливати їх в один тип
    # означало б втратити саме цю різницю.
    try:
        await mfa.verify_login_code(user, payload.code)
    except Exception:
        await record_auth_event(session, request, AuthEventType.MFA_FAILED, user_id=user.id)
        raise

    # Ось тепер вхід справді завершено — і саме тут доречно забути невдалі
    # спроби. Гасимо обидва лічильники входу: і другого кроку, і першого
    # (`LOGIN_PER_ACCOUNT`), який `POST /auth/login` навмисно лишив жити, поки
    # другий фактор не пред'явлено (див. коментар там).
    await limiter.reset(account, (LOGIN_PER_ACCOUNT, user.email))
    await record_auth_event(session, request, AuthEventType.MFA_SUCCESS, user_id=user.id)
    return auth.issue_tokens(user)


@router.post(
    "/restore",
    response_model=TokenPair,
    summary="Відновити видалений обліковий запис",
    description=(
        "Повертає у стрій акаунт, видалений не більше ніж "
        f"**{settings.account_restore_window_days} днів** тому, і одразу видає пару "
        "токенів — щоб людині не довелося робити вхід удруге тими самими даними.\n\n"
        "Email і пароль — ті самі, що при вході. Стан акаунта повертається **той, що "
        "був**: підтверджена пошта лишається підтвердженою, фільтри — своїми, канали — "
        "підключеними. Знімається одна мітка, більше не змінюється нічого.\n\n"
        "Невірні дані — `401 invalid_credentials`, дослівно як у логіні. Так само "
        "відповідає й акаунт, у якого строк відновлення вже вийшов: відновлювати "
        "нічого. **Не видалений** акаунт помилкою не вважається — людина хотіла "
        "опинитися в сесії й опиняється в ній." + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def restore_account(
    payload: AccountRestoreRequest,
    request: Request,
    auth: AuthServiceDep,
    session: SessionDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    # Ліміт обов'язковий і саме тут: ендпоінт перевіряє пароль, тобто це друга
    # така сама поверхня для перебору, що й `/auth/login`. Без власних
    # лічильників вона просто обходила б лічильники логіна.
    account = (ACCOUNT_RESTORE_PER_ACCOUNT, payload.email)
    await _guard(
        limiter,
        session,
        request,
        (ACCOUNT_RESTORE_PER_IP, client_ip(request)),
        account,
        email=payload.email,
    )

    # Невдале відновлення — це `login_failed`, а не власний тип: перевірка тут
    # та сама (`_verify_credentials`), поверхня перебору та сама, і для скорингу
    # це та сама спроба вгадати пароль. Окремий тип роздрібнив би один сигнал
    # на два й змусив би кожен агрегат складати їх назад.
    try:
        user = await auth.restore(payload.email, payload.password)
    except Exception:
        await record_auth_event(session, request, AuthEventType.LOGIN_FAILED, email=payload.email)
        raise

    # Як і в логіні: хто ввійшов, той не перебирає.
    await limiter.reset(account)
    await record_auth_event(
        session, request, AuthEventType.RESTORE, user_id=user.id, email=payload.email
    )
    return auth.issue_tokens(user)


@router.post(
    "/refresh",
    response_model=TokenPair,
    summary="Оновити пару токенів",
    description=(
        "Обмінює `refresh_token` на **нову пару**. Старий refresh при цьому гаситься "
        "(ротація), тому повторний виклик з тим самим токеном дасть 401 — це навмисно: "
        "так викрадений токен не можна використовувати паралельно з власником."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def refresh(payload: RefreshRequest, auth: AuthServiceDep) -> TokenPair:
    return await auth.refresh(payload.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Вийти",
    description=(
        "Відкликає access-токен поточного запиту і, якщо переданий, refresh-токен.\n\n"
        "Відкликані токени лежать у Redis рівно до власного `exp` — після цього запис "
        "зникає сам. Непридатний або чужий `refresh_token` у тілі помилкою не вважається: "
        "поточний access усе одно погашено."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def logout(
    payload: LogoutRequest,
    access: AccessTokenPayload,
    auth: AuthServiceDep,
) -> Response:
    await auth.logout(access, payload.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/email/confirm",
    response_model=EmailVerificationResult,
    summary="Підтвердити пошту акаунта за кодом із листа",
    description=(
        "**Без автентифікації**: лист відкривають у поштовому клієнті, де сесії немає, "
        "і єдиний доказ, хто ти, — сам код.\n\n"
        "Успіх знімає гейт створення: після нього `POST /filters` і `POST /channels/*` "
        "працюють. Код гасне після використання, тож повторний запит дає **404** — так "
        "само, як вигаданий код; прострочений — **409**.\n\n"
        "Якщо в людини висіло непідтверджене запрошення на **ту саму** адресу "
        "(`POST /channels/email` на пошту акаунта), воно підтверджується заразом і канал "
        "`email` вмикається — у відповіді це `channel_connected: true`. Просити друге "
        "підтвердження тієї самої скриньки не має сенсу."
    ),
    responses=error_responses(
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def confirm_email(
    session: SessionDep, payload: EmailVerificationConfirm
) -> EmailVerificationResult:
    result = await verify_email(session, token=payload.token)
    if result.status is VerificationStatus.EXPIRED:
        raise VerificationExpiredError
    if not result.ok or result.email is None:
        raise VerificationNotFoundError
    return EmailVerificationResult(email=result.email, channel_connected=result.channel_connected)
