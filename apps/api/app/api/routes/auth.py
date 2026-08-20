"""`/auth/*` — реєстрація, логін, оновлення токена, вихід, підтвердження пошти.

Підтвердження пошти акаунта живе саме тут, а не в `/me`, з тієї ж причини, що
й `POST /channels/email/confirm` у каналах: **сесії немає**. Лист відкривають у
поштовому клієнті на телефоні, і єдиний доказ, хто ти, — одноразовий код із
посилання. Маршрут під `/me` обіцяв би поточного користувача, якого тут нема.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps import AccessTokenPayload, AuthServiceDep, MailDep, RateLimiterDep, SessionDep
from app.core.errors import error_responses
from app.core.rate_limit import (
    LOGIN_PER_ACCOUNT,
    LOGIN_PER_IP,
    REGISTER_PER_ACCOUNT,
    REGISTER_PER_IP,
    client_ip,
)
from app.schemas.auth import (
    EmailVerificationConfirm,
    EmailVerificationResult,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.user import UserRead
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
        "OLX: падіння допоміжного шматка не ламає головний сценарій." + _RATE_LIMIT_NOTE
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
    await limiter.guard(
        (REGISTER_PER_IP, client_ip(request)),
        (REGISTER_PER_ACCOUNT, payload.email),
    )
    user = await auth.register(payload.email, payload.password)
    # Fail-open: лист супроводжує реєстрацію, але не є її частиною — усе, що
    # може піти не так у пошті, лишається всередині (`send_verification_quietly`).
    await send_verification_quietly(session, user, mail)
    return UserRead.model_validate(user)


@router.post(
    "/login",
    response_model=TokenPair,
    summary="Увійти й отримати пару токенів",
    description=(
        "Повертає короткоживучий `access_token` (для звичайних запитів) і довгоживучий "
        "`refresh_token` (лише для `POST /auth/refresh`).\n\n"
        "На невірний email і на невірний пароль відповідь однакова — щоб не можна було "
        "перебором з'ясувати, які email зареєстровані." + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def login(
    payload: LoginRequest,
    request: Request,
    auth: AuthServiceDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    account = (LOGIN_PER_ACCOUNT, payload.email)
    await limiter.guard((LOGIN_PER_IP, client_ip(request)), account)
    user = await auth.authenticate(payload.email, payload.password)
    # Хто ввійшов, той не перебирає: серію невдалих спроб по цьому обліковому
    # запису забуваємо. Лічильник IP лишається — див. `RateLimiter.reset`.
    await limiter.reset(account)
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
