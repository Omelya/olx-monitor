"""Схеми користувача."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.user import DEFAULT_LIST_VIEW

#: Вигляд списку оголошень: рядками чи плиткою.
#:
#: `Literal`, а не `enum` у БД: значень два, вони суто про інтерфейс, і
#: додавання третього не має коштувати міграції типу в PostgreSQL. Колонка —
#: звичайний `String(16)`, а стежить за словником цей тип: невідоме значення
#: відсіює FastAPI на вході (`422`), тож у базу воно не потрапляє.
#:
#: Дублювати літерали з `LIST_VIEWS` доводиться тому, що `Literal` вимагає
#: констант на місці — розгорнути кортеж у нього не можна. Щоб копія не
#: розійшлася з оригіналом мовчки, її стереже тест
#: (`tests/test_user_preferences.py::test_list_views_match_model`).
ListView = Literal["list", "grid"]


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
    list_view: ListView = Field(
        default=DEFAULT_LIST_VIEW,
        description=(
            "Яким виглядом показувати списки оголошень: `list` — рядками, `grid` — "
            "плиткою. Змінюється в `PATCH /me/preferences`."
        ),
        examples=["grid"],
    )
    created_at: datetime = Field(
        description="Коли зареєструвався (UTC)", examples=["2026-08-13T18:24:11.482913Z"]
    )


class UserPreferencesUpdate(BaseModel):
    """Що саме міняємо в налаштуваннях інтерфейсу.

    Поля необов'язкові: `PATCH` міняє те, що передали, і не чіпає решти. Зараз
    налаштування одне, і схема виглядає надлишковою — але саме вона робить
    додавання другого зміною на один рядок, а не новим ендпоінтом.
    """

    model_config = ConfigDict(extra="forbid")

    list_view: ListView | None = Field(
        default=None,
        description="Новий вигляд списку. `null` або відсутнє поле — не міняти.",
        examples=["grid"],
    )
