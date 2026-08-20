"""Схеми реєстрації, логіну й роботи з токенами."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.config import settings

#: Пароль як тип: обмеження довжини задані конфігом, а не розсипані по схемах.
#: Жодних вимог «мінімум одна велика літера й спецсимвол» — вони зайві
#: (люди у відповідь пишуть «Password1!») і в задачі прямо не потрібні.
Password = Annotated[
    str,
    Field(
        min_length=settings.password_min_length,
        max_length=settings.password_max_length,
        description=(
            f"Пароль, від {settings.password_min_length} до {settings.password_max_length} символів"
        ),
        examples=["correct-horse-battery"],
    ),
]


class _EmailNormalizingModel(BaseModel):
    """Спільна нормалізація email: `  Me@Example.COM ` → `me@example.com`.

    Робиться на рівні застосунку, бо в БД лежить лише UNIQUE-констрейнт — без
    нормалізації один і той самий ящик зареєструвався б двічі.
    """

    email: EmailStr = Field(description="Email користувача", examples=["me@example.com"])

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class RegisterRequest(_EmailNormalizingModel):
    """Тіло `POST /auth/register`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "me@example.com", "password": "correct-horse-battery"}]
        }
    )

    password: Password


class LoginRequest(_EmailNormalizingModel):
    """Тіло `POST /auth/login`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "me@example.com", "password": "correct-horse-battery"}]
        }
    )

    #: Тут довжина не обмежується: обмеження на логіні лише підказало б
    #: атакуючому формат пароля, а перевіряти все одно argon2.
    password: str = Field(description="Пароль", examples=["correct-horse-battery"])


class AccountRestoreRequest(_EmailNormalizingModel):
    """Тіло `POST /auth/restore` — повернути видалений акаунт.

    Поля ті самі, що в логіні, і це не збіг: відновлення **і є** вхід, просто
    зі знятою міткою видалення. Окрема схема (а не `LoginRequest`) існує заради
    прикладу в OpenAPI: клієнт, який бачить у Swagger «тіло як у логіна»,
    однаково має зрозуміти, що це інший маршрут з іншими наслідками.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "me@example.com", "password": "correct-horse-battery"}]
        }
    )

    password: str = Field(description="Пароль", examples=["correct-horse-battery"])


class AccountDeleteRequest(BaseModel):
    """Тіло `DELETE /me`.

    Пароль обов'язковий рівно з тієї ж причини, що й у зміні пароля: без нього
    викрадений access-токен зносив би обліковий запис одним запитом. Вимог до
    довжини тут немає — це наявний пароль, а не новий, і обмеження лише
    підказало б формат.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"current_password": "correct-horse-battery"}]}
    )

    current_password: str = Field(description="Поточний пароль", examples=["correct-horse-battery"])


class AccountDeletionResult(BaseModel):
    """Відповідь `DELETE /me` — акаунт видалено, і ось до якої миті це оборотно.

    Не 204: строк відновлення — головне, що людина має винести з цієї дії, і
    порожня відповідь змусила б клієнт рахувати його самому (тобто дублювати
    налаштування сервера у фронтенді).
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"deleted_at": "2026-08-20T14:50:00Z", "restore_until": "2026-09-03T14:50:00Z"}
            ]
        }
    )

    deleted_at: datetime = Field(description="Коли акаунт видалено (UTC)")
    restore_until: datetime = Field(
        description=(
            "До якої миті вхід поверне акаунт (UTC). Після неї відновити його вже не можна, "
            "а дані прибирає щоденна задача."
        )
    )


class PasswordChangeRequest(BaseModel):
    """Тіло `POST /me/password`.

    Старий пароль обов'язковий, і це не формальність: без нього викрадений
    access-токен дозволяв би забрати обліковий запис назавжди — зловмиснику
    вистачило б одного запиту, щоб замкнути власника назовні. З ним украдений
    токен лишається тим, чим є, — перепусткою на 15 хвилин.

    Вимоги до нового пароля — той самий тип `Password`, що й у реєстрації:
    другий набір правил означав би, що при зміні пароля можна поставити такий,
    з яким зареєструватися було б не можна (або навпаки).
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "current_password": "correct-horse-battery",
                    "new_password": "staple-thunder-marble-42",
                }
            ]
        }
    )

    current_password: str = Field(description="Поточний пароль", examples=["correct-horse-battery"])
    new_password: Password


class TokenPair(BaseModel):
    """Відповідь логіну й оновлення токена.

    Іменування полів — як в OAuth 2.0 (`access_token`, `token_type`,
    `expires_in`), щоб згенерований клієнт лягав на стандартні хелпери.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                    "token_type": "bearer",
                    "expires_in": 900,
                }
            ]
        }
    )

    access_token: str = Field(description="JWT для заголовка `Authorization: Bearer ...`")
    refresh_token: str = Field(
        description="JWT для `POST /auth/refresh`. Одноразовий: після обміну гаситься."
    )
    token_type: str = Field(default="bearer", description="Завжди `bearer`", examples=["bearer"])
    expires_in: int = Field(
        description="Скільки секунд лишилося жити access-токену", examples=[900]
    )


class RefreshRequest(BaseModel):
    """Тіло `POST /auth/refresh`."""

    refresh_token: str = Field(
        description="Refresh-токен, отриманий при логіні або попередньому оновленні",
        examples=["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."],
    )


class LogoutRequest(BaseModel):
    """Тіло `POST /auth/logout`."""

    refresh_token: str | None = Field(
        default=None,
        description=(
            "Refresh-токен, який треба погасити. Якщо не переданий, буде відкликаний "
            "лише поточний access-токен, і refresh лишиться робочим."
        ),
        examples=["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."],
    )


class EmailVerificationRead(BaseModel):
    """Відповідь `POST /me/email/verification` — лист із кодом поїхав."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "me@example.com", "expires_at": "2026-08-21T09:41:03Z"}]
        }
    )

    email: str = Field(description="Адреса, на яку надіслано лист", examples=["me@example.com"])
    expires_at: datetime = Field(description="Коли посилання в листі перестане діяти (UTC)")


class EmailVerificationConfirm(BaseModel):
    """Тіло публічного `POST /auth/email/confirm`.

    Код — єдиний доказ, хто ти: маршрут доступний без автентифікації, бо лист
    відкривають у поштовому клієнті, де сесії немає.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"token": "8Xk2mQ9vRt4LpZ7nBc1WfY3s"}]}
    )

    token: str = Field(
        description="Код із посилання в листі",
        min_length=1,
        max_length=64,
        examples=["8Xk2mQ9vRt4LpZ7nBc1WfY3s"],
    )


class EmailVerificationResult(BaseModel):
    """Відповідь `POST /auth/email/confirm` — пошту акаунта підтверджено."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"email": "me@example.com", "channel_connected": True}]}
    )

    email: str = Field(description="Підтверджена пошта акаунта", examples=["me@example.com"])
    channel_connected: bool = Field(
        description=(
            "`true` — разом із акаунтом увімкнувся канал `email` на цю ж адресу: у людини "
            "висіло непідтверджене запрошення на неї, і другого підтвердження воно вже не "
            "потребує. Клієнту це потрібно, щоб сказати «сповіщення підуть сюди» замість "
            "«тепер підключіть канал»."
        ),
        examples=[True],
    )
