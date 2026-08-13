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
    created_at: datetime = Field(
        description="Коли зареєструвався (UTC)", examples=["2026-08-13T18:24:11.482913Z"]
    )
