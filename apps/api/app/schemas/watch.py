"""Схеми стеження за окремим оголошенням — `/watches/*`.

Стеження — це **не фільтр**. Фільтр описує пошуковий запит (`params`, звірка
значень проти довідника категорії, `warnings`, п'ять рубежів новизни); стеження
описує **одне конкретне оголошення**, яке людина вже знайшла й відкрила. Звідси
й форма: на вході — саме посилання, а не два десятки полів пошуку.

**Період — перелік, а не діапазон.** У фільтрів `check_interval_seconds` — це
`ge`/`le` між 180 с і добою, тобто клієнт вільний надіслати будь-яке число.
Тут навпаки: чотири значення, і більше ніяких. Причини дві.

*Продуктова.* Стеження заводять одним рухом — вставив посилання, обрав «раз на
годину», зберіг. Селект із чотирьох варіантів — це рівно та форма, яку людина
заповнює не думаючи; поле «введіть секунди» на її місці змусило б рахувати.

*Технічна, і головніша.* Один прохід перевірки стеження — це **один запит в OLX
на кожне оголошення** (на відміну від фільтра, який читає видачу пачкою по 50).
Тобто вартість лінійна від кількості рядків і від частоти, і довільне число
секунд у цій формулі означало б, що навантаження на чужий API визначає клієнт.

Перелік лежить тут, у `CHECK_INTERVAL_PRESETS`, і з нього ж будується `Literal`
для Pydantic — тому пресети видно в OpenAPI як `enum`, і фронтенд бере варіанти
звідти, а не дублює числа в селекті. Розійтися вони не можуть: список один.

⚠️ **БД перевіряє лише `check_interval_seconds > 0`** — рівно як у фільтрів, і
це навмисно. Пресети — домовленість про продукт, вона змінюватиметься частіше
за схему; `CHECK` зі списком чисел довелося б знімати міграцією щоразу, коли
продукт додасть «раз на 3 години». Але дефолт у БД зобов'язаний бути пресетом
(див. міграцію `e1c2a97f4b30`): значення, якого не можна обрати в формі, але
яке лежить дефолтом, — це пастка для всього, що вставляє рядки в обхід API.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import REMOVED_GRACE_PERIOD_SECONDS, ListingStatus, WatchStatus

#: Дозволені періоди перевірки, секунди: 15 хв / 1 год / 6 год / 24 год.
#:
#: Порядок від частішого до рідшого — він же й порядок у селекті. Нижня межа
#: (15 хв) свідомо рідша за фільтрову (180 с): оголошення міняється значно
#: повільніше за видачу, а платить за кожну перевірку окремий запит в OLX.
#: Верхня — доба, як і у фільтрів: рідше означає, що моніторинг уже не
#: моніторинг.
CHECK_INTERVAL_PRESETS: Final[tuple[int, ...]] = (900, 3600, 21600, 86400)

#: Що з пресетів обирається, коли клієнт не передав нічого. Година — той самий
#: порядок величини, що й колишній дефолт моделі (30 хв), але валідне значення.
DEFAULT_CHECK_INTERVAL: Final = 3600

#: Тип поля. `Literal` з того самого кортежа — щоб перелік у OpenAPI і перелік
#: у валідації не могли розійтися: джерело одне.
CheckIntervalPreset = Literal[CHECK_INTERVAL_PRESETS]  # type: ignore[valid-type]

# Дешевий запобіжник від правки, яка розсинхронізує дефолт із переліком:
# помилка тут вилізе на імпорті модуля, а не на першому `POST /watches`.
assert DEFAULT_CHECK_INTERVAL in CHECK_INTERVAL_PRESETS

#: Розмір фото-мініатюри в картці стеження — той самий, що в історії сповіщень
#: і в стрічці фільтра: списки показують ту саму сутність тим самим компонентом.
CARD_PHOTO_SIZE: Final = 400

CheckInterval = Annotated[
    CheckIntervalPreset,
    Field(
        description=(
            "Періодичність перевірки, секунди. Дозволені лише пресети: "
            + ", ".join(str(value) for value in CHECK_INTERVAL_PRESETS)
            + " (15 хв, 1 год, 6 год, 24 год). Інше значення — **422**: одна перевірка "
            "коштує окремий запит в OLX, тому частоту задаємо ми, а не клієнт."
        ),
        examples=[DEFAULT_CHECK_INTERVAL],
    ),
]


class WatchCreate(BaseModel):
    """Тіло `POST /watches` — посилання й що саме сповіщати."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html",
                    "check_interval_seconds": DEFAULT_CHECK_INTERVAL,
                    "notify_price": True,
                    "notify_content": True,
                    "notify_removed": True,
                }
            ]
        },
    )

    url: str = Field(
        min_length=1,
        max_length=2048,
        description=(
            "Посилання на оголошення olx.ua. Приймається все, чим люди реально "
            "користуються: `www.`/`m.`/голий домен, зі схемою й без, з хвостом "
            "`?utm_source=…`, а також голий код `ID10X2ds` або числовий id.\n\n"
            "Розбір **офлайновий** (`app/olx/links.py`): id закодований у самому "
            "посиланні, тож ходити в OLX заради нього не треба. Кожна причина відмови "
            "має власний код — `olx_link_empty`, `olx_link_not_olx`, "
            "`olx_link_foreign_country`, `olx_link_not_an_offer`, `olx_link_bad_code`, — "
            "бо «ти скопіював сторінку пошуку» і «це польський OLX» лікуються "
            "по-різному."
        ),
        examples=["https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html"],
    )
    check_interval_seconds: CheckInterval = DEFAULT_CHECK_INTERVAL
    notify_price: bool = Field(
        default=True,
        description="Сповіщати про будь-яку зміну ціни — і вниз, і вгору",
        examples=[True],
    )
    notify_content: bool = Field(
        default=True,
        description="Сповіщати про зміну опису **чи заголовка** — це одна подія на двох",
        examples=[True],
    )
    notify_removed: bool = Field(
        default=True,
        description="Сповіщати, що оголошення зняли (і що воно повернулося)",
        examples=[True],
    )

    @model_validator(mode="after")
    def _at_least_one_notify(self) -> WatchCreate:
        """Стеження, яке мовчить про все, — це витрачені запити в OLX.

        Той самий інваріант тримає `CHECK` у БД; тут він повторений, щоб
        людина отримала зрозуміле 422 замість 500 від бази.
        """
        if not (self.notify_price or self.notify_content or self.notify_removed):
            raise ValueError(
                "Увімкніть хоча б один тип сповіщень — інакше стеження нічого не повідомить"
            )
        return self


class WatchUpdate(BaseModel):
    """Тіло `PATCH /watches/{watch_id}` — часткове оновлення.

    Саме PATCH, а не PUT (на відміну від фільтрів): змінних полів усього п'ять,
    усі незалежні, і найчастіша дія — перемкнути один прапорець. `PUT`, який
    скидав би не передані поля до дефолтів, тут коштував би рівно того, від
    чого фільтрам довелося рятуватися окремим маршрутом `/active`.

    Не передане поле лишається як було; `null` не приймається — щоб «прибрати
    значення» і «не чіпати» не виглядали однаково.
    """

    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"examples": [{"check_interval_seconds": 21600}]}
    )

    check_interval_seconds: CheckInterval | None = None
    notify_price: bool | None = Field(default=None, description="Зміна ціни", examples=[True])
    notify_content: bool | None = Field(
        default=None, description="Зміна опису чи заголовка", examples=[True]
    )
    notify_removed: bool | None = Field(
        default=None, description="Зняття та відновлення", examples=[True]
    )
    is_active: bool | None = Field(
        default=None,
        description="Призупинити (`false`) чи відновити (`true`) перевірки",
        examples=[False],
    )

    def changes(self) -> dict[str, object]:
        """Тільки те, що клієнт справді надіслав.

        `exclude_unset` — не косметика: без нього «не передав `notify_price`» і
        «передав `false`» злилися б в одне, і будь-який PATCH мовчки збивав би
        прапорці, яких людина не чіпала.
        """
        return self.model_dump(exclude_unset=True, exclude_none=True)


class WatchListing(BaseModel):
    """Зріз оголошення в картці стеження.

    Поля названі так само, як у `NotificationListing` і `FilterListingRead`:
    списки показують ту саму сутність, і фронтенд має малювати їх одним
    компонентом, а не вчити три діалекти для одного оголошення.
    """

    id: int = Field(description="Ідентифікатор оголошення в нашій базі", examples=[142])
    olx_id: int = Field(description="Ідентифікатор оголошення в OLX", examples=[930202706])
    title: str = Field(description="Заголовок", examples=["iPhone 15 Pro 256GB"])
    url: str = Field(
        description="Посилання на оголошення в OLX",
        examples=["https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html"],
    )
    photo_url: str | None = Field(
        default=None,
        description=(
            "Перше фото, готове до показу: розмір у шаблон CDN уже підставлено. "
            "`null` — фото немає."
        ),
        examples=["https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s=400x400"],
    )
    price: Decimal | None = Field(
        default=None,
        description="Ціна зараз. `null` — оголошення без ціни (наприклад, «договірна»).",
        examples=["24000.00"],
    )
    currency: str | None = Field(default=None, description="Валюта ціни", examples=["UAH"])
    status: ListingStatus = Field(
        description=(
            "Стан на боці OLX: `active` — ще продається, `removed` — знято, "
            "`unknown` — перевірити не вдалося."
        ),
        examples=[ListingStatus.ACTIVE],
    )


class WatchRead(BaseModel):
    """Стеження так, як його бачить власник, — разом зі зрізом оголошення.

    Оголошення вкладене навмисно: сторінка списку має малюватися **без другого
    запиту**. Заголовок, ціна й фото приїжджають тим самим запитом, що й самі
    стеження (один `LEFT JOIN LATERAL` на фото — прийом із
    `app/services/notifications.py`), а не по запиту на рядок.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 12,
                    "listing": {
                        "id": 142,
                        "olx_id": 930202706,
                        "title": "iPhone 15 Pro 256GB",
                        "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html",
                        "photo_url": (
                            "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s=400x400"
                        ),
                        "price": "24000.00",
                        "currency": "UAH",
                        "status": "active",
                    },
                    "check_interval_seconds": DEFAULT_CHECK_INTERVAL,
                    "notify_price": True,
                    "notify_content": True,
                    "notify_removed": True,
                    "is_active": True,
                    "status": "active",
                    "removed_at": None,
                    "removed_grace_period_seconds": REMOVED_GRACE_PERIOD_SECONDS,
                    "last_checked_at": None,
                    "created_at": "2026-08-20T18:30:00Z",
                    "updated_at": "2026-08-20T18:30:00Z",
                }
            ]
        }
    )

    id: int = Field(description="Ідентифікатор стеження", examples=[12])
    listing: WatchListing = Field(description="Оголошення, за яким стежимо, — зріз для картки")
    check_interval_seconds: int = Field(
        description="Періодичність перевірки, секунди", examples=[DEFAULT_CHECK_INTERVAL]
    )
    notify_price: bool = Field(description="Сповіщати про зміну ціни", examples=[True])
    notify_content: bool = Field(
        description="Сповіщати про зміну опису чи заголовка", examples=[True]
    )
    notify_removed: bool = Field(description="Сповіщати про зняття та відновлення", examples=[True])
    is_active: bool = Field(
        description="Чи перевіряє його воркер. `false` — людина призупинила.", examples=[True]
    )
    status: WatchStatus = Field(
        description=(
            "Що зі стеженням: `active` — перевіряємо; `gone` — OLX відповів 410 і "
            "триває відстрочка (оголошення ще можуть відновити) завдовжки "
            "`removed_grace_period_seconds`; "
            "`deleted` — відстрочка минула, оголошення не повернулося, і "
            "перевіряти його більше не будемо."
        ),
        examples=[WatchStatus.ACTIVE],
    )
    removed_at: datetime | None = Field(
        default=None,
        description="Коли отримали 410 — початок відстрочки. `null` — оголошення на місці.",
    )
    removed_grace_period_seconds: int = Field(
        default=REMOVED_GRACE_PERIOD_SECONDS,
        description=(
            "Скільки триває відстрочка після 410, секунди. **Обчислюється при читанні з "
            "`REMOVED_GRACE_PERIOD`, у БД не зберігається** — як `warnings` у фільтра. "
            "Однакове для всіх стежень і не залежить від статусу: це не властивість "
            "рядка, а правило сервісу.\n\n"
            "Поле існує заради тексту: `removed_at` каже, коли відстрочка почалася, але "
            "без її довжини клієнт не може написати «перевіряємо ще 24 години», не "
            "продублювавши число в себе. Дублікат — це розсинхрон, який видно лише "
            "користувачеві."
        ),
        examples=[REMOVED_GRACE_PERIOD_SECONDS],
    )
    last_checked_at: datetime | None = Field(
        default=None,
        description="Коли воркер востаннє ходив в OLX за цим стеженням. `null` — жодного разу.",
    )
    created_at: datetime = Field(description="Створено (UTC)")
    updated_at: datetime = Field(description="Востаннє змінено (UTC)")
