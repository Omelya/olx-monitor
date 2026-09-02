"""`/me` — профіль поточного користувача, зміна пароля й підтвердження пошти.

Друга половина підтвердження пошти живе **не тут**, а в `/auth/email/confirm`:
там немає й не може бути сесії (лист відкривають у поштовому клієнті на
телефоні), і маршрут «поточного користувача» без поточного користувача був би
брехнею в самій назві.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import AuthServiceDep, CurrentUser, MailDep, RateLimiterDep, SessionDep
from app.core.config import settings
from app.core.errors import error_responses
from app.core.rate_limit import (
    PASSWORD_CHANGE_PER_IP,
    PASSWORD_CHANGE_PER_USER,
    client_ip,
)
from app.schemas.auth import (
    AccountDeleteRequest,
    AccountDeletionResult,
    EmailVerificationRead,
    PasswordChangeRequest,
    TokenPair,
)
from app.schemas.user import UserPreferencesUpdate, UserRead
from app.services.email_verification import issue_verification

router = APIRouter(tags=["users"])


@router.get(
    "/me",
    response_model=UserRead,
    summary="Профіль поточного користувача",
    description=(
        "Повертає власника access-токена з заголовка `Authorization`.\n\n"
        "Найдешевший спосіб для фронтенду перевірити, чи токен ще живий."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def read_me(user: CurrentUser) -> UserRead:
    return UserRead.model_validate(user)


@router.patch(
    "/me/preferences",
    response_model=UserRead,
    summary="Змінити налаштування інтерфейсу",
    description=(
        "Міняє те, як застосунок виглядає для цієї людини, і **нічого більше**: "
        "пароль, пошта й стан акаунта міняються своїми ендпоінтами.\n\n"
        "Зараз налаштування одне — `list_view`: `list` показує оголошення рядками, "
        "`grid` — плиткою. Невідоме значення відсіює валідація (`422`).\n\n"
        "`PATCH` міняє лише передані поля: `{}` — коректний запит, який нічого не "
        "робить і просто повертає профіль. Підтвердження пошти тут **не** потрібне: "
        "вигляд списку — це не створення нової сутності, а те, як людина дивиться "
        "на вже свої дані.\n\n"
        "У відповіді — увесь профіль, той самий, що з `GET /me`: клієнту не треба "
        "робити другий запит, щоб оновити свій стан."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def update_my_preferences(
    payload: UserPreferencesUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> UserRead:
    # `exclude_unset` відрізняє «не передали» від «передали null»: перше має
    # лишити значення як є, і без цього прапорця `PATCH` з одним полем гасив би
    # решту дефолтами схеми.
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    for field, value in changes.items():
        setattr(user, field, value)
    await session.commit()
    await session.refresh(user)
    return UserRead.model_validate(user)


@router.post(
    "/me/password",
    response_model=TokenPair,
    summary="Змінити пароль",
    description=(
        "Змінює пароль і **розлогінює всі інші сесії**: усі токени, видані до цієї "
        "миті, перестають працювати — і access, і refresh.\n\n"
        "Поточний пароль обов'язковий, попри те що запит уже автентифікований. Без "
        "нього викрадений access-токен дозволяв би забрати обліковий запис назавжди; "
        "з ним він лишається тим, чим є, — перепусткою на 15 хвилин. Невірний "
        "поточний пароль — `401` з кодом `invalid_current_password`.\n\n"
        "Вимоги до нового пароля ті самі, що при реєстрації.\n\n"
        "У відповіді — **нова пара токенів**. Інакше запит гасив би сесію, з якої "
        "його ж і зробили: клієнту довелося б відправляти людину на форму входу "
        "одразу після успішної зміни пароля.\n\n"
        "**Обмеження частоти** — за користувачем і за адресою запиту, як на "
        "`POST /auth/login`: ендпоінт перевіряє поточний пароль, тобто придатний "
        "для перебору. На вичерпаному ліміті — `429` із заголовком `Retry-After`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    user: CurrentUser,
    auth: AuthServiceDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    # Ліміт — до перевірки пароля, інакше він не обмежував би саме перебір.
    # Вимір користувача береться з токена (`user.id`), а не з тіла запиту, тож
    # обидва відомі до входу сюди — але залишати перевірку в маршруті все одно
    # правильніше: залежність довелося б протягувати через `CurrentUser`, а
    # порядок «спочатку ліміт, потім argon2» тут видно очима.
    await limiter.guard(
        (PASSWORD_CHANGE_PER_USER, str(user.id)),
        (PASSWORD_CHANGE_PER_IP, client_ip(request)),
    )
    # Пару видає сам сервіс: її `iat` має бути узгоджений із міткою
    # `password_changed_at` до секунди, інакше свіжа пара потрапила б під
    # власний же відсів старих токенів (див. `AuthService.change_password`).
    return await auth.change_password(user, payload.current_password, payload.new_password)


@router.delete(
    "/me",
    response_model=AccountDeletionResult,
    summary="Видалити обліковий запис",
    description=(
        "**М'яке видалення з вікном відновлення.** Акаунт одразу перестає існувати для "
        "всього сервісу: усі раніше видані токени (і access, і refresh) перестають "
        "працювати, фільтри більше не опитуються, сповіщення не доставляються. Дані "
        f"при цьому лишаються ще **{settings.account_restore_window_days} днів** — саме "
        "стільки акаунт можна повернути входом (`POST /auth/restore`). Після строку його "
        "прибирає щоденна задача, і відновлювати стає нічого.\n\n"
        "**Поточний пароль обов'язковий**, попри те що запит уже автентифікований — рівно "
        "як у `POST /me/password`: інакше викрадений access-токен зносив би чужий "
        "обліковий запис одним запитом. Невірний пароль — `401` з кодом "
        "`invalid_current_password`.\n\n"
        "У відповіді — момент видалення й межа відновлення (UTC), щоб клієнт не рахував "
        "строк сам.\n\n"
        "Оголошення (`listings`) не зникають ні зараз, ні при прибиранні: вони спільні "
        "для всього сервісу й нікому не належать."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def delete_me(
    payload: AccountDeleteRequest,
    user: CurrentUser,
    auth: AuthServiceDep,
) -> AccountDeletionResult:
    # Обмеження частоти тут навмисно немає, хоча пароль і перевіряється.
    # Перебирати цим ендпоінтом нічого: перша ж вдала спроба видаляє акаунт і
    # разом з ним — власний токен, тобто «оракул» гасне після одного успіху.
    # Невдалі спроби впираються в ліміт `/me/password` не менш зручним для
    # атакуючого способом, а зайва межа тут коштувала б 429 людині, яка просто
    # двічі помилилася в паролі перед тим, як піти.
    deletion = await auth.delete_account(user, payload.current_password)
    return AccountDeletionResult(
        deleted_at=deletion.deleted_at, restore_until=deletion.restore_until
    )


@router.post(
    "/me/email/verification",
    response_model=EmailVerificationRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Надіслати лист підтвердження пошти акаунта",
    description=(
        "Кнопка «Надіслати ще раз» у налаштуваннях. Той самий лист іде автоматично при "
        "реєстрації — цей маршрут потрібен, коли він не дійшов, згорів або людина "
        "зареєструвалася ще до того, як підтвердження з'явилося в сервісі.\n\n"
        f"Посилання живе **{settings.email_confirm_token_ttl_seconds // 3600} годин** і "
        "гасне після першого використання. Попередній код перестає діяти: живий код у "
        "користувача завжди один.\n\n"
        "202, а не 200: підтвердження станеться, коли людина натисне кнопку в листі, а "
        "не зараз.\n\n"
        "Повторний запит частіше ніж раз на хвилину дає **429** з кодом "
        "`email_confirmation_throttled` — інакше кнопка стала б способом завалити "
        "скриньку листами циклом. Пауза рахується від **успішно** надісланого листа: "
        "збій SMTP не замикає кнопку.\n\n"
        "Уже підтверджена пошта — **409** `email_already_verified`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_409_CONFLICT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_502_BAD_GATEWAY,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def send_email_verification(
    user: CurrentUser, session: SessionDep, mail: MailDep
) -> EmailVerificationRead:
    # Саме `CurrentUser`, а не `VerifiedUser`: це той єдиний маршрут, яким
    # непідтверджений користувач і виходить зі свого стану.
    sent = await issue_verification(session, user, mail)
    return EmailVerificationRead(email=sent.email, expires_at=sent.expires_at)
