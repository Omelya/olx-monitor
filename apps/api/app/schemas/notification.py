"""Схеми історії сповіщень — те, що бачить користувач у розділі «Історія».

**Рівнів у розділі два, і схеми в них різні.** Список
(`NotificationListingPage`) — рядок на **оголошення**: остання зміна плюс
лічильник, скільки всього подій за ним є. Повна історія одного оголошення
(`NotificationPage`) — рядок на **подію**, як було раніше. Список відповідає на
«що нового», історія оголошення — на «а що з ним відбувалося весь цей час»; той
самий `NotificationRead` обслуговує обидва, бо рядок у списку — це і є остання
подія оголошення, лише з довішеним `events_total`.

Головна ідея розділу: показати не лише «що ми вам надсилали», а й **що з тим
оголошенням стало потім**. Тому в кожному рядку два зрізи одного оголошення:

* `listing` — яке воно **зараз**: активне чи знято, за скільки продається;
* `version` — яким воно було **на момент сповіщення**, узяте з найсвіжішого
  `listing_snapshots` не пізніше за `notifications.created_at`;
* `previous` — яким воно було **до тієї зміни**: попередній зліпок, тобто
  версія, яку ця подія й замінила;
* `price_changed` / `description_changed` — чи розійшлися зріз події й «зараз».

⚠️ **`version`/`previous` — це версії оголошення, а не «поточне і поточне».**
Саме цього історії й бракувало: рядок про зміну опису показував заголовок і
ціну **сьогоднішні**, тож уся стрічка виглядала однаково, скільки б разів
оголошення не правили. Тепер кожна подія несе свій зріз і той, що був до неї,
— і «до/після» видно на самому рядку, без здогадів.

`previous` порожній у першої події оголошення: до неї нічого не було, і
підставляти туди щось означало б вигадати версію, якої не існувало.

Порівняння рахує SQL, а не клієнт: інакше «покажи лише те, де змінилася ціна»
довелося б робити фільтрацією вже завантаженої сторінки, і пагінація поїхала б.

Оголошення без жодного зліпка — штатний випадок (рядок міг з'явитися в базі не
через `ListingStore`): тоді «ціна на момент сповіщення» невідома, обидва
прапорці `false`, і жодна ознака зміни не вигадується.

Типи події перелічує `NotificationType`, і плутати їх не можна. `new_listing`
— «фільтр знайшов оголошення»; `price_drop` — «у вже надісланому впала ціна», і
в такому рядку є `price_drop` із обома цінами. Це не те саме, що
`price_changed`: тип події — те, **про що ми сповістили**, а прапорець — те, що
сталося з оголошенням **після** сповіщення й нікому не надсилалося.

Друга ідея — **доставок у однієї події кілька**. Користувач із Telegram і
поштою отримує обидва повідомлення, і статуси в них можуть розійтися. Тому в
рядку два рівні: `delivery_status`/`sent_at`/`failure` — підсумок («доїхало хоч
кудись?»), а `deliveries` — по рядку на канал із власним статусом і причиною
невдачі. Підсумок рахує не клієнт: за ним ще й фільтрують, і рахувати його на
завантаженій сторінці означало б зламати пагінацію.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final, assert_never

from pydantic import BaseModel, ConfigDict, Field

from app.models import (
    REMOVED_GRACE_PERIOD_SECONDS,
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    ListingStatus,
    NotificationSourceKind,
    NotificationType,
)

# ⚠️ Сусідній модуль **контракту**, а не сервісу: `SegmentScope` — голий
# `StrEnum` без залежностей, і живе він тут саме тому (докстрінг
# `app/services/price_benchmark.py`). Імпорт з `app.services.*` на рівні модуля
# тут замкнув би цикл і впав би аж при завантаженні `tests/conftest.py`.
from app.schemas.price_benchmark import SegmentScope
from app.schemas.watch import WatchIdInList

#: Скільки рядків віддається без явного `limit` і скільки максимум.
DEFAULT_PAGE_SIZE: Final = 20
MAX_PAGE_SIZE: Final = 100

#: Розмір фото-мініатюри в картці історії. Картка показує ~96 px, множник 4 —
#: запас під екрани з високою щільністю пікселів.
CARD_PHOTO_SIZE: Final = 400


class ListingChange(StrEnum):
    """Що саме мало змінитися в оголошенні, щоб рядок потрапив у вибірку."""

    #: Будь-яка з відстежуваних змін.
    ANY = "any"
    PRICE = "price"
    DESCRIPTION = "description"


class ListingType(StrEnum):
    """Про що саме оголошення — авто, квартира чи щось інше.

    Вісь, перпендикулярна до решти фільтрів історії: ті відбирають **події**
    («ціна впала», «знято»), а цей — **товар**. Тому вони поєднуються, а не
    змагаються: «авто, у яких упала ціна» — законний запит, і саме так
    інтерфейс їх і розкладає (окремий ряд вкладок над смужкою чипсів).

    🔴 **Гілка таксономії, а не `category_id`.** В `listings.category_id` для
    авто лежить **марка** (973 — BMW, 1037 — Kia), а не «Легкові автомобілі»:
    `WHERE category_id = 108` віддав би майже порожньо. Кожне значення тут —
    це корінь гілки, який `app/olx/taxonomy.py` розгортає в повний набір id
    під `IN (...)`. Виміряно на живій базі: з 37 037 оголошень жодне не
    лежало під самим 108 — усі під марками.

    `APARTMENT` — це **1757 «Квартири»** цілком, тобто і продаж (1758), і
    довгострокова оренда (1760). Взяти 1758, як у e2e-фікстурі, означало б
    мовчки викинути половину квартир із вкладки, названої «Квартири».

    `OTHER` — доповнення до решти, а не третя гілка: усе, що не авто й не
    квартира, разом із оголошеннями **без** категорії. Інакше вкладки не
    покривали б «Усі», і сума трьох не сходилася б із загальною.
    """

    CAR = "car"
    APARTMENT = "apartment"
    OTHER = "other"


class NotificationDeliveryRead(BaseModel):
    """Що сталося з подією в одному конкретному каналі.

    `channel_id` — `null`, якщо канал уже від'єднали (або доставляти не було
    куди взагалі). Саме тому поруч є `channel_type`: «поїхало в Telegram» —
    історичний факт, і він має пережити від'єднання каналу.

    ⚠️ **Тексту помилки тут немає навмисно, хоч у БД він є.** У колонці
    `notification_deliveries.error` лежить сирий рядок від чужого сервісу
    («535 5.7.8 Resend: invalid API key», відповідь push-сервісу), і для
    розбору інцидентів він безцінний — тому колонка лишається як є. А от
    клієнту цей рядок називав би провайдера, коди релея й подробиці нашої
    конфігурації, тобто був би витоком через історію сповіщень.

    З двох варіантів — «не віддавати колонку» і «писати в колонку наше
    коротке формулювання» — обрано перший, бо він єдиний нічого не втрачає:
    другий зіпсував би саме ту діагностику, заради якої колонка існує.
    Клієнту від цього не гірше: причина невдачі віддається машиночитним
    `failure`, і README прямо вимагає, щоб фронтенд не порівнював тексти
    (`DeliveryFailure`). Тексти помилок доставки живуть у логах.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "channel_id": 3,
                    "channel_type": "telegram",
                    "status": "sent",
                    "sent_at": "2026-08-13T18:30:04Z",
                    "failure": None,
                }
            ]
        }
    )

    channel_id: int | None = Field(
        default=None,
        description="Канал, у який доставляли. `null` — канал від'єднано або його не було.",
        examples=[3],
    )
    channel_type: ChannelType | None = Field(
        default=None,
        description="Чим доставляли. `null` — доставляти не було куди.",
        examples=[ChannelType.TELEGRAM],
    )
    status: DeliveryStatus = Field(
        description="`pending` — у черзі, `sent` — доставлено, `failed` — не вдалося",
        examples=[DeliveryStatus.SENT],
    )
    sent_at: datetime | None = Field(default=None, description="Коли доставили в цей канал (UTC)")
    failure: DeliveryFailure | None = Field(
        default=None,
        description="Причина невдачі, машиночитно",
        examples=[DeliveryFailure.NO_CHANNEL],
    )


class NotificationPriceDrop(BaseModel):
    """Про яку саме зміну ціни ми сповістили — «було → стало».

    Береться з самої події (`notifications.event_key`), а не з поточних цін:
    після сповіщення ціна могла змінитися ще раз, а рядок історії має
    показувати те, що ми справді надіслали. Різниця в грошах і відсотках
    рахується там же, де й для повідомлення в канал, — щоб веб і Telegram не
    округляли по-різному.

    Блок обслуговує **дві** події, і межі в них різні. `price_drop` (фільтр) —
    завжди падіння з обома цінами. `price_change` (стеження) — зміна в
    будь-який бік, і там бувають випадки, яких у падіння не буває:
    ціни не було з одного боку («віддам даром» → ціна) або продавець
    перевиставив її в іншій валюті. Саме тому `was`/`now` необов'язкові, а
    `amount`/`percent` — `null`, коли віднімати нема чого: вигадане число тут
    гірше за його відсутність.

    Напрямок клієнт визначає порівнянням `was` і `now`, а не окремим полем:
    два джерела правди про одне й те саме розійшлися б.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "was": "29500.00",
                    "now": "27800.00",
                    "currency": "UAH",
                    "amount": "1700.00",
                    "percent": "5.8",
                }
            ]
        }
    )

    was: Decimal | None = Field(
        default=None,
        description="Ціна, про яку сповіщали до цього. `null` — ціни не було взагалі",
        examples=["29500.00"],
    )
    now: Decimal | None = Field(
        default=None,
        description="Ціна, про яку сповістили тепер. `null` — ціну прибрали",
        examples=["27800.00"],
    )
    currency: str | None = Field(default=None, description="Валюта обох цін", examples=["UAH"])
    was_currency: str | None = Field(
        default=None,
        description=(
            "Валюта ціни «було», якщо вона відрізняється від `currency`. `null` — валюта "
            "не змінювалася, і тоді обидві ціни в `currency`."
        ),
        examples=["USD"],
    )
    amount: Decimal | None = Field(
        default=None,
        description=(
            "На скільки змінилася — завжди додатне число; напрямок видно з `was` і `now`. "
            "`null` — віднімати нема чого (змінилася валюта або ціни не було)."
        ),
        examples=["1700.00"],
    )
    percent: Decimal | None = Field(
        default=None,
        description="На скільки змінилася у відсотках. `null` — з тієї ж причини, що `amount`",
        examples=["5.8"],
    )


class NotificationCheapPrice(BaseModel):
    """Проти чого ціна виявилася низькою — усе, на чому стоїть це твердження.

    Береться з самої події (`notifications.event_key`), а не з поточного стану
    агрегатів: межі кошика пливуть із часом, а рядок історії має показувати те,
    про що ми справді сповістили. Той самий принцип, що в
    `NotificationPriceDrop`.

    🔴 **Межі кошика доїжджають нерозмитими, і зводити їх в одне число не
    можна.** `median_low` і `median_high` — це та точність, з якою медіана
    відома (`app/services/price_aggregates.py`, `median_from_buckets`);
    `(median_low + median_high) / 2` було б твердженням про точність, якої в
    даних немає. Клієнт друкує обидві межі.

    🔴 **`median_high: null` означає «і вище»**, а не «даних немає»: останній
    кошик шкали не має стелі. Стану «даних немає» тут не буває взагалі —
    подія без даних не створюється (`app/services/cheap_price.py`).

    🔴 **`scope` показувати обов'язково.** «Дешевше за типову в Києві» і
    «дешевше за типову по Україні» — твердження різної ваги, і надрукувати їх
    однаково означало б ввести людину в оману.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "price": "18000.00",
                    "median_low": "23713.74",
                    "median_high": "31622.78",
                    "currency": "UAH",
                    "scope": "city",
                    "percent": "24.1",
                }
            ]
        }
    )

    price: Decimal = Field(
        description="Ціна оголошення — те, що порівнювали", examples=["18000.00"]
    )
    median_low: Decimal = Field(
        description="Нижня межа кошика, у якому лежить медіана сегмента",
        examples=["23713.74"],
    )
    median_high: Decimal | None = Field(
        default=None,
        description=(
            "Верхня межа того самого кошика, **виключна**. `null` означає «і вище»: "
            "останній кошик шкали не має стелі. ⚠️ Це не «даних немає»."
        ),
        examples=["31622.78"],
    )
    currency: str = Field(
        description=(
            "Валюта оголошення, вона ж валюта розподілу: валюти не зводяться, "
            "перерахунку за курсом немає."
        ),
        examples=["UAH"],
    )
    scope: SegmentScope = Field(
        description=(
            "Наскільки широкий зріз довелося взяти, щоб набрати даних. Показувати "
            "обов'язково: «в Києві» і «по Україні» — різні за вагою твердження."
        ),
        examples=["city"],
    )
    percent: Decimal = Field(
        description="На скільки відсотків ціна нижча за `median_low`", examples=["24.1"]
    )


class NotificationSourceRef(BaseModel):
    """Джерело події — фільтр або стеження, рівно стільки, скільки треба списку.

    Одне посилання на два випадки, а не два необов'язкові поля: у кожної події
    джерело рівно одне (`CHECK (num_nonnulls(filter_id, watch_id) = 1)`), і
    пара «то одне заповнене, то інше» змусила б клієнта перевіряти обидва й
    вигадувати, що показати, коли порожні обидва.

    `kind` — машиночитний, і саме за ним клієнт обирає підпис і куди веде
    посилання: `id` у фільтра і в стеження свій, зіставляти їх між собою не
    можна.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"kind": "filter", "id": 7, "name": "iPhone 15"}]}
    )

    kind: NotificationSourceKind = Field(
        description=(
            "Що породило подію: `filter` — фільтр, `watch` — стеження за окремим оголошенням"
        ),
        examples=[NotificationSourceKind.FILTER],
    )
    id: int = Field(
        description="Ідентифікатор фільтра або стеження — залежно від `kind`", examples=[7]
    )
    name: str = Field(
        description=(
            "Назва фільтра. Для стеження — заголовок оголошення: власного імені в стеження немає."
        ),
        examples=["iPhone 15 у Києві до 20 000"],
    )


class NotificationVersion(BaseModel):
    """Версія оголошення — його зліпок на певний момент.

    Один клас на обидва кінці зміни (`version` і `previous`), бо це буквально
    два рядки однієї таблиці `listing_snapshots`: окремі схеми «до» і «після»
    розійшлися б у полях при першому ж новому, і клієнту довелося б мати два
    розбори того самого зліпка.

    Поля необов'язкові не для зручності: зліпок пишеться з того, що віддав OLX,
    і оголошення «ціна договірна» або без опису — штатний випадок. `null`
    означає «цього в оголошенні тоді не було», а не «ми не знаємо».
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "captured_at": "2026-08-13T18:30:00Z",
                    "title": "iPhone 15 Pro 256GB",
                    "description": "Стан ідеальний, повний комплект.",
                    "price": "25000.00",
                    "currency": "UAH",
                }
            ]
        }
    )

    captured_at: datetime = Field(description="Коли зафіксували цю версію (UTC)")
    title: str | None = Field(
        default=None, description="Заголовок у цій версії", examples=["iPhone 15 Pro 256GB"]
    )
    description: str | None = Field(
        default=None,
        description="Опис у цій версії. `null` — оголошення тоді було без опису.",
        examples=["Стан ідеальний, повний комплект."],
    )
    price: Decimal | None = Field(
        default=None,
        description="Ціна в цій версії. `null` — оголошення тоді було без ціни.",
        examples=["25000.00"],
    )
    currency: str | None = Field(default=None, description="Валюта в цій версії", examples=["UAH"])
    mileage_thou: int | None = Field(
        default=None,
        description=(
            "Пробіг у цій версії, у **тисячах кілометрів** — саме в тих одиницях, у яких його "
            "друкують обидва джерела («116 тис.км.»). Множити на 1000 при показі обов'язково, "
            "якщо потрібні кілометри.\n\n"
            "`null` означає **«пробігу в оголошенні не було»**, а не нуль: у не-авто його немає "
            "ніколи, а в нових авто форма «без пробігу» числа не містить навмисно. Нуль тут "
            "означав би виміряний нульовий пробіг — це інше твердження, і показувати його як "
            "падіння не можна.\n\n"
            "⚠️ У зліпків, знятих до появи колонки (міграція `b8e2d4a71f39`), тут `null` "
            "**завжди** — не тому, що пробігу не було, а тому, що ми його тоді не зберігали. "
            "Відрізнити ці два `null` постфактум неможливо."
        ),
        examples=[258],
    )


class NotificationListing(BaseModel):
    """Оголошення **зараз** — те, чим воно стало після сповіщення."""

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
    status: ListingStatus = Field(
        description=(
            "Стан на боці OLX: `active` — ще продається, `removed` — знято, "
            "`unknown` — перевірити не вдалося.\n\n"
            "`archived` — знято достатньо давно, щоб ми прибрали з рядка персональні "
            "дані продавця. Це **не** «глибше знято»: оголошення так само не продається, "
            "просто його вже не перевіряють, а ім'я продавця й сирі дані OLX з нього "
            "вичищені. Назва, ціна й історія змін лишаються читними."
        ),
        examples=[ListingStatus.ACTIVE],
    )
    removed_at: datetime | None = Field(
        default=None, description="Коли помітили, що оголошення зникло (UTC)"
    )
    price: Decimal | None = Field(
        default=None, description="Ціна зараз. `null` — оголошення без ціни.", examples=["24000.00"]
    )
    currency: str | None = Field(default=None, description="Валюта зараз", examples=["UAH"])
    watch_id: WatchIdInList = None


class NotificationRead(BaseModel):
    """Один рядок історії: що сталося, чим це закінчилося і що змінилося.

    ⚠️ Доставок у однієї події стільки, скільки в користувача активних каналів.
    Тому `delivery_status` тут — **підсумок**, а подробиці по кожному каналу —
    у `deliveries`.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 512,
                    "created_at": "2026-08-13T18:30:00Z",
                    "type": "new_listing",
                    "delivery_status": "sent",
                    "sent_at": "2026-08-13T18:30:04Z",
                    "failure": None,
                    "deliveries": [
                        {
                            "channel_id": 3,
                            "channel_type": "telegram",
                            "status": "sent",
                            "sent_at": "2026-08-13T18:30:04Z",
                            "failure": None,
                        }
                    ],
                    "source": {
                        "kind": "filter",
                        "id": 7,
                        "name": "iPhone 15 у Києві до 20 000",
                    },
                    "listing": {
                        "id": 142,
                        "olx_id": 930202706,
                        "title": "iPhone 15 Pro 256GB",
                        "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html",
                        "photo_url": None,
                        "status": "active",
                        "removed_at": None,
                        "price": "24000.00",
                        "currency": "UAH",
                    },
                    "version": {
                        "captured_at": "2026-08-13T18:30:00Z",
                        "title": "iPhone 15 Pro 256GB",
                        "description": "Стан ідеальний, повний комплект.",
                        "price": "25000.00",
                        "currency": "UAH",
                    },
                    "previous": {
                        "captured_at": "2026-08-11T09:15:00Z",
                        "title": "iPhone 15 Pro",
                        "description": "Стан ідеальний.",
                        "price": "27000.00",
                        "currency": "UAH",
                    },
                    "price_at_notification": "25000.00",
                    "currency_at_notification": "UAH",
                    "title_changed": True,
                    "description_changed_here": True,
                    "price_changed_here": True,
                    "price_changed": True,
                    "description_changed": False,
                }
            ]
        }
    )

    id: int = Field(description="Ідентифікатор сповіщення", examples=[512])
    created_at: datetime = Field(
        description="Коли сповіщення поставлено в чергу, тобто коли знайшли оголошення (UTC)"
    )
    type: NotificationType = Field(
        description=(
            "Що сталося: `new_listing` — знайдено нове оголошення, "
            "`price_drop` — у вже надісланому впала ціна (подробиці — у `price_drop`), "
            "`cheap_price` — ціна знайденого помітно нижча за типову для його сегмента "
            "(подробиці — у `cheap_price`)"
        ),
        examples=[NotificationType.NEW_LISTING],
    )
    delivery_status: DeliveryStatus = Field(
        description=(
            "**Підсумок** по всіх каналах: `pending` — хоч одна доставка ще в черзі, "
            "`sent` — хоч одна доїхала, `failed` — не доїхала жодна."
        ),
        examples=[DeliveryStatus.SENT],
    )
    sent_at: datetime | None = Field(
        default=None,
        description="Коли доставили вперше (UTC). `null` — ще нікуди не доставлено.",
    )
    failure: DeliveryFailure | None = Field(
        default=None,
        description=(
            "Причина невдачі, машиночитно. `null` — доставка не провалювалася. "
            "`no_channel` варто показувати як підказку «підключіть канал», а не як помилку."
        ),
        examples=[DeliveryFailure.NO_CHANNEL],
    )
    deliveries: list[NotificationDeliveryRead] = Field(
        default_factory=list,
        description=(
            "Подробиці по кожному каналу — рядок на пару «подія × канал». "
            "Порожній список — подію ще не встигли розвести по каналах."
        ),
    )
    source: NotificationSourceRef = Field(
        description=(
            "Що породило подію: фільтр, який знайшов оголошення, або стеження за окремим "
            "оголошенням. Який саме — каже `source.kind`."
        )
    )
    listing: NotificationListing = Field(description="Оголошення в поточному стані")
    version: NotificationVersion | None = Field(
        default=None,
        description=(
            "Версія оголошення на момент цієї події — найсвіжіший зліпок не пізніше "
            "`created_at`. Саме її, а не `listing`, треба показувати як «що було в цьому "
            "рядку історії»: `listing` — це сьогоднішній стан, однаковий у всіх рядків.\n\n"
            "`null` — зліпків до цього моменту немає (рядок оголошення міг з'явитися в базі "
            "не через `ListingStore`)."
        ),
    )
    previous: NotificationVersion | None = Field(
        default=None,
        description=(
            "Версія, яку ця подія замінила, — зліпок безпосередньо перед `version`. "
            "Разом вони дають «до → після» для заголовка, опису й ціни.\n\n"
            "`null` у першої події оголошення: до неї нічого не було."
        ),
    )
    price_at_notification: Decimal | None = Field(
        default=None,
        description=(
            "Ціна на момент сповіщення — з найсвіжішого зліпка не пізніше `created_at`. "
            "`null` — зліпків до цього моменту немає.\n\n"
            "Те саме, що `version.price`; лишається окремим полем, щоб не ламати клієнтів, "
            "які читали його до появи `version`."
        ),
        examples=["25000.00"],
    )
    currency_at_notification: str | None = Field(
        default=None,
        description="Валюта на момент сповіщення. Те саме, що `version.currency`.",
        examples=["UAH"],
    )
    title_changed: bool = Field(
        default=False,
        description=(
            "Заголовок у цій події відрізняється від попередньої версії — тобто саме в цей "
            "момент оголошення перейменували. Не плутати з `price_changed`/"
            "`description_changed`: ті порівнюють подію з **сьогоднішнім** станом, а це — "
            "з тим, що було **до** події."
        ),
        examples=[False],
    )
    description_changed_here: bool = Field(
        default=False,
        description=(
            "Опис у цій події відрізняється від попередньої версії — правку зробили саме тут."
        ),
        examples=[True],
    )
    price_changed_here: bool = Field(
        default=False,
        description=(
            "Ціна (або валюта) у цій події відрізняється від попередньої версії — "
            "ціну змінили саме тут."
        ),
        examples=[False],
    )
    price_changed: bool = Field(
        description="Ціна (або валюта) зараз відрізняється від ціни на момент сповіщення",
        examples=[True],
    )
    description_changed: bool = Field(
        description="Опис оголошення змінювався після сповіщення", examples=[False]
    )
    price_drop: NotificationPriceDrop | None = Field(
        default=None,
        description=(
            "Про яку зміну ціни ми сповістили. `null` для всіх подій, крім `price_drop` "
            "(падіння у фільтра) і `price_change` (зміна в будь-який бік у стеження). "
            "⚠️ Не плутати з `price_changed`: той каже, що ціна змінилася **після** "
            "сповіщення, а це — те, про що сповіщення й було."
        ),
    )
    cheap_price: NotificationCheapPrice | None = Field(
        default=None,
        description=(
            "Проти чого ціна виявилася низькою. `null` для всіх подій, крім "
            "`cheap_price`.\n\n"
            "🔴 Межі медіанного кошика приходять **обома** числами й зводити їх в одне "
            "не можна: кошик — це та точність, з якою медіана відома. `median_high: "
            "null` означає «і вище» (останній кошик шкали), а не «даних немає». `scope` "
            "показувати обов'язково — «в Києві» і «по Україні» різні за вагою."
        ),
    )
    removed_grace_period_seconds: int | None = Field(
        default=None,
        description=(
            "Скільки ще перевіряємо зняте оголошення, секунди. **Обчислюється при "
            "читанні з `REMOVED_GRACE_PERIOD`, у БД не зберігається** — як `warnings` "
            "у фільтра.\n\n"
            "`null` для всіх подій, крім `listing_removed`: відстрочка — це обіцянка, "
            "яку дає саме ця подія («перевірятимемо ще 14 днів»), і в решти рядків "
            "історії їй немає чого означати. Поле існує, щоб клієнт писав це число з "
            "відповіді, а не зі своєї копії константи: дублікат розсинхронізується "
            "мовчки, і побачить це тільки користувач."
        ),
        examples=[REMOVED_GRACE_PERIOD_SECONDS],
    )


def _check_detail_fields_complete() -> None:
    """Гейт повноти контракту: кожен тип події названий у полях `NotificationRead`.

    🔴 **Тут немає жодного `if` по типу події — і саме тому гейт потрібен
    окремий.** Схема декларативна: тип події приїжджає полем `type`, а
    подробиці лежать у полях, чий опис обіцяє «`null` для всіх подій, крім
    X». Обіцянка ця тримається виключно на тому, що хтось прочитав опис:
    восьмий тип події не змінив би тут **нічого**, а `type` мовчки почав би
    віддавати значення, про яке в контракті не написано ні слова. Рівно так
    у документованій сімці колись бракувало опису `cheap_price`.

    Тому перелік «тип → поле з подробицями» стоїть явно й розбирається
    `match`-ем **без** `case _`: при `warn_unreachable = true` mypy доводить,
    що названі всі члени `NotificationType`, і новий тип падає на `mypy
    --strict` — тобто автор нового типу мусить сюди прийти й вирішити, чи
    потрібне йому власне поле подробиць і що написати в описі `type`.

    ⚠️ **Імпорту тут немає навмисно**: `app/schemas/*` не може тягнути
    `app.services.*` на рівні модуля (цикл падає аж при завантаженні
    `tests/conftest.py`), а дублювати сюди `event_detail` означало б завести
    другий діалект того самого переліку. Тому перевірка локальна й перевіряє
    рівно те, що є в цьому файлі, — назви полів контракту.

    Функція не викликається ніде й не повинна: її робота вся відбувається в
    mypy. `# pragma: no cover` — саме тому.
    """
    for type_ in NotificationType:  # pragma: no cover — працює лише в mypy
        match type_:
            case NotificationType.PRICE_DROP | NotificationType.PRICE_CHANGE:
                assert "price_drop" in NotificationRead.model_fields
            case NotificationType.CHEAP_PRICE:
                assert "cheap_price" in NotificationRead.model_fields
            case NotificationType.LISTING_REMOVED:
                assert "removed_grace_period_seconds" in NotificationRead.model_fields
            case (
                NotificationType.NEW_LISTING
                | NotificationType.CONTENT_CHANGE
                | NotificationType.LISTING_RESTORED
            ):
                # Подробиць у контракті не мають: подія вичерпується власним
                # типом плюс спільними полями рядка.
                pass
            case _:
                assert_never(type_)


class NotificationListingRead(NotificationRead):
    """Рядок **згрупованого** списку: оголошення та його остання зміна.

    Це звичайний рядок історії — остання подія оголошення з усіма її
    подробицями — плюс `events_total`. Окремої «згорнутої» схеми немає
    навмисно: користувач у списку бачить рівно те, що побачить і в історії
    оголошення, і клієнту не доводиться мати два розбори одного й того самого.

    ⚠️ **«Остання» тут означає «остання з тих, що пройшли фільтри».** Фільтри
    за подією (`type`, `changed`, `delivery_status`) відбирають оголошення, у
    яких є **хоч одна** підхожа подія, і показують останню саме з них — див.
    докстрінг `NotificationService.history`. Без фільтрів це просто остання
    подія оголошення.
    """

    events_total: int = Field(
        description=(
            "Скільки всього подій за цим оголошенням підходить під запит — тобто скільки "
            "рядків віддасть повна історія оголошення з тими самими фільтрами. `1` — "
            "клікати нема за чим, ця подія єдина."
        ),
        examples=[3],
    )


class NotificationPage(BaseModel):
    """Сторінка історії **одного оголошення** — рядок на подію.

    Конверт, а не голий масив: без `total` неможливо ні показати «1–20 з 137»,
    ні зрозуміти, чи є куди гортати далі, — а другим запитом за лічильником
    ходити безглуздо, коли він рахується тим самим `WHERE`.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"items": [], "total": 0, "limit": 20, "offset": 0, "has_more": False}]
        }
    )

    items: list[NotificationRead] = Field(description="Рядки історії, найновіші згори")
    total: int = Field(description="Скільки всього рядків підходить під фільтри", examples=[137])
    limit: int = Field(description="Скільки просили", examples=[DEFAULT_PAGE_SIZE])
    offset: int = Field(description="Скільки пропустили", examples=[0])
    has_more: bool = Field(description="Чи є ще рядки далі", examples=[True])
    listing: NotificationListing | None = Field(
        default=None,
        description=(
            "Саме оголошення — заголовок, ціна, стан. Заповнене лише в історії "
            "**одного** оголошення (`GET /notifications/listings/{listing_id}`); "
            "у стрічці сповіщень воно `null`, бо там кожен рядок несе своє.\n\n"
            "🔴 **Потрібне саме тоді, коли `items` порожній.** Оголошення, яке "
            "знайшов фільтр, події не має доти, доки з ним щось не сталося: "
            "перший прохід воркера пише збіги мовчки. Доки історія бралася лише "
            "з подій, клієнту не було з чого намалювати навіть заголовок такої "
            "сторінки — і вона віддавала 404 попри те, що звіт про авто за цим "
            "оголошенням сусідній маршрут віддає повністю."
        ),
    )


class NotificationListingPage(BaseModel):
    """Сторінка згрупованого списку — рядок на **оголошення**.

    ⚠️ `limit`/`offset`/`total` тут рахують **оголошення**, а не сповіщення.
    Оголошення з трьома змінами ціни займає в цій сторінці один рядок і одну
    одиницю в `total`; три його події видно лише в повній історії оголошення.
    Інакше `limit=20` означало б «двадцять рядків, з яких скільки завгодно про
    одне й те саме», і гортання давало б різну кількість карток на сторінці.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"items": [], "total": 0, "limit": 20, "offset": 0, "has_more": False}]
        }
    )

    items: list[NotificationListingRead] = Field(
        description="Оголошення, найновіша зміна згори — рядок на оголошення"
    )
    total: int = Field(
        description="Скільки всього **оголошень** підходить під фільтри", examples=[42]
    )
    limit: int = Field(description="Скільки оголошень просили", examples=[DEFAULT_PAGE_SIZE])
    offset: int = Field(description="Скільки оголошень пропустили", examples=[0])
    has_more: bool = Field(description="Чи є ще оголошення далі", examples=[True])
