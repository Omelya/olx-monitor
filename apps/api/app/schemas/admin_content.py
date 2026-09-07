"""Контракт перегляду чужого вмісту: тіло запиту з причиною і сама відповідь.

**Окремий модуль, а не розділ у `app/schemas/admin.py`, і причина та сама, з
якої окремий сам маршрут.** Верхній докстрінг `admin.py` формулює наскрізний
принцип того контракту одним рядком: *«жодного вмісту — тільки числа й
метадані»*. Схеми цього модуля роблять рівно протилежне, і покласти їх туди
означало б, що правило й виняток із нього живуть в одному файлі, — тобто через
пів року ніхто не скаже, яке з двох діє.

🔴 **Секретів тут немає структурно.** Поля перелічені поіменно, `from_attributes`
немає жодного, і збирає ці об'єкти сервіс, який відповідних колонок навіть не
вибирає з бази (`app/services/user_content.py`). Три рубежі замість одного, і
жоден із них не покладається на уважність автора наступної правки. Закріплено
тестом `tests/test_admin_content.py::test_content_response_has_no_secrets`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.admin import REASON_MAX_LENGTH
from app.services.user_content import FilterContent, ListingPreview, UserContent


class ContentViewRequest(BaseModel):
    """Тіло перегляду вмісту: сама причина, і вона **обов'язкова**.

    🔴 **Причина їде в тілі, а не в query, і саме тому маршрут — `POST`.**
    `GET /admin/users/{id}/content?reason=...` виглядав би природніше для
    читання, але текст причини потрапив би в лог зворотного проксі, в історію
    браузера й у `Referer` наступного запиту — тобто пояснення, навіщо
    дивилися чужі дані, розтеклося б по трьох місцях, жодне з яких не є
    журналом. Тіло `POST` не логується й не кешується.

    Форма — та сама, що в `BlockRequest`: `min_length=1` і спільна стеля
    `REASON_MAX_LENGTH`. Схема тут перший рубіж, сервіс журналу
    (`REASON_REQUIRED` в `app/services/admin_audit.py`) — останній; причину з
    самих пробілів зріже саме він, і 422 прийде звідти.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description=(
            "Навіщо дивимося чужий вміст. **Обов'язкова**: цей перегляд лишає "
            "рядок у журналі з вашим ім'ям і цією причиною, і саме її прочитає "
            "людина, чиї дані ви відкрили."
        ),
        examples=["Скарга на шахрайські оголошення, звернення #2117"],
    )


class ContentListingRead(BaseModel):
    """Оголошення, знайдене чужим фільтром, — у тому обсязі, який видно адміну.

    Ні опису, ні координат, ні даних продавця, ні сирого `raw` від OLX: щоб
    зрозуміти, що саме знаходить фільтр, вистачає заголовка, ціни, міста й
    посилання. Решта — чужі персональні дані без питання, на яке вони
    відповідають.
    """

    id: int = Field(description="Ідентифікатор оголошення в нашій базі.", examples=[9012])
    olx_id: int = Field(description="Ідентифікатор на боці джерела.", examples=[812345678])
    url: str = Field(description="Посилання на оголошення.")
    title: str = Field(description="Заголовок.", examples=["iPhone 15 Pro 256Gb"])
    price: Decimal | None = Field(default=None, description="Ціна, якщо вказана.")
    currency: str | None = Field(default=None, description="Валюта ціни.", examples=["UAH"])
    city_name: str | None = Field(default=None, description="Місто.", examples=["Київ"])
    status: str = Field(description="Стан оголошення.", examples=["active"])
    published_at: datetime | None = Field(default=None, description="Коли опубліковано.")
    matched_at: datetime = Field(description="Коли цей фільтр його знайшов.")

    @classmethod
    def from_preview(cls, preview: ListingPreview) -> ContentListingRead:
        """Поле в поле, руками — з тієї ж причини, що в `AdminUserRead.from_user()`.

        `from_attributes=True` над dataclass сервісу працював би, але почав би
        протягувати сюди кожне нове його поле мовчки. Тут це рівно та помилка,
        якої модуль і уникає: наступний, хто додасть у `ListingPreview` опис
        або продавця «для внутрішньої логіки», віддав би їх адміністраторові,
        не помітивши.
        """
        return cls(
            id=preview.id,
            olx_id=preview.olx_id,
            url=preview.url,
            title=preview.title,
            price=preview.price,
            currency=preview.currency,
            city_name=preview.city_name,
            status=preview.status,
            published_at=preview.published_at,
            matched_at=preview.matched_at,
        )


class ContentFilterRead(BaseModel):
    """Фільтр людини разом зі зрізом його знахідок.

    `params` — найчутливіше поле всієї відповіді: це буквально те, що людина
    шукає. Воно ж і єдина причина, з якої перегляд вмісту буває корисним, — і
    саме через нього маршрут вимагає пояснення.
    """

    id: int = Field(description="Ідентифікатор фільтра.", examples=[314])
    name: str = Field(description="Як людина назвала фільтр.", examples=["iPhone у Києві"])
    is_active: bool = Field(description="Чи опитується фільтр зараз.", examples=[True])
    params: dict[str, object] = Field(
        description="Пошукові параметри фільтра — те, що саме людина шукає.",
        examples=[{"query": "iphone 15", "price_to": 30000}],
    )
    check_interval_seconds: int = Field(description="Як часто опитується.", examples=[300])
    created_at: datetime = Field(description="Коли створено.")
    last_checked_at: datetime | None = Field(default=None, description="Коли востаннє перевірявся.")
    listings_total: int = Field(
        description=(
            "Скільки **всього** оголошень знайшов цей фільтр. Може бути значно "
            "більшим за довжину `listings`: там лише зріз найсвіжіших."
        ),
        examples=[143],
    )
    listings: list[ContentListingRead] = Field(
        description="Зріз найсвіжіших знахідок цього фільтра, не більший за стелю сервісу."
    )

    @classmethod
    def from_content(cls, content: FilterContent) -> ContentFilterRead:
        """Поле в поле — з тієї ж причини, що в `ContentListingRead.from_preview()`."""
        return cls(
            id=content.id,
            name=content.name,
            is_active=content.is_active,
            params=dict(content.params),
            check_interval_seconds=content.check_interval_seconds,
            created_at=content.created_at,
            last_checked_at=content.last_checked_at,
            listings_total=content.listings_total,
            listings=[ContentListingRead.from_preview(item) for item in content.listings],
        )


class UserContentPage(BaseModel):
    """Сторінка вмісту акаунта. Конверт із `total`, за наскрізною конвенцією проєкту.

    `total` тут — **кількість фільтрів**, а не знахідок: гортають саме фільтри,
    і скільки всього знайшов кожен, сказано в його власному `listings_total`.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Вміст чужого акаунта. Кожна така відповідь **уже** залишила рядок "
                "`user_content_viewed` у журналі — див. опис маршруту."
            )
        }
    )

    filters: list[ContentFilterRead] = Field(description="Фільтри людини, найновіші згори.")
    total: int = Field(description="Скільки всього фільтрів у цієї людини.", examples=[7])
    limit: int = Field(description="Скільки просили.", examples=[20])
    offset: int = Field(description="Скільки пропустили.", examples=[0])
    has_more: bool = Field(description="Чи є ще фільтри далі.", examples=[False])

    @classmethod
    def from_content(cls, content: UserContent) -> UserContentPage:
        """Зібрати сторінку. `has_more` — з `total`, бо він тут точний.

        На відміну від журналу (`_audit_page()` в
        `app/api/routes/admin_users.py`, де `has_more` виводять із повноти
        сторінки, щоб не рахувати `count(*)` по таблиці, що росте роками),
        фільтрів у однієї людини десятки, і точний `count(*)` за індексом
        `filters.user_id` тут коштує стільки ж, скільки не коштує нічого.
        """
        return cls(
            filters=[ContentFilterRead.from_content(item) for item in content.filters],
            total=content.total,
            limit=content.limit,
            offset=content.offset,
            has_more=content.offset + len(content.filters) < content.total,
        )
