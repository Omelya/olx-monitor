"""Схеми користувача."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserRead(BaseModel):
    """Профіль користувача.

    `password_hash` тут немає і не з'явиться: схема перелічує поля явно, тож
    додавання колонки в модель нічого не «протече» назовні автоматично.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Внутрішній ідентифікатор", examples=[42])
    email: EmailStr = Field(
        description="Email у нормалізованому вигляді", examples=["me@example.com"]
    )
    is_active: bool = Field(
        description="Деактивований користувач лишається в БД, але не логіниться",
        examples=[True],
    )
    email_verified_at: datetime | None = Field(
        default=None,
        description=(
            "Коли підтверджено пошту акаунта (UTC). `null` — не підтверджено, і тоді "
            "**створення** нового (фільтр, канал) відповідає `403 email_not_verified`. "
            "Читати, редагувати й видаляти наявне можна й так. Лист замовляється в "
            "`POST /me/email/verification`."
        ),
        examples=["2026-08-20T09:41:03.114000Z"],
    )
    created_at: datetime = Field(
        description="Коли зареєструвався (UTC)", examples=["2026-08-13T18:24:11.482913Z"]
    )
