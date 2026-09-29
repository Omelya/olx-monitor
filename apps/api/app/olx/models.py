"""Типізовані моделі відповіді OLX.

Це **не** моделі SQLAlchemy і не схеми нашого HTTP-API: це проміжний шар, який
перетворює сирий JSON OLX на щось, з чим можна працювати, не заглядаючи щоразу
в `docs/olx-api/README.md`. Запис у БД — справа наступної задачі; тут ми лише
розбираємо відповідь.

Три рішення, які варто пояснити.

**Розбір — явним `from_api()`, а не аліасами Pydantic.** Половина потрібних
полів лежить не там, де називається: ціна — всередині `params[]`, координати —
в `map`, назва міста — в `location.city.name`. Аліасами це не описується, а
`model_validator(mode="before")` перетворився б на ту саму функцію, тільки
захованою. Явний конструктор ще й дає зрозумілу помилку `OlxParseError`, коли
схема поїде.

**Толерантність до відсутніх полів.** API неофіційне (§«Ризики»), тому
обов'язковими вважаємо лише `id`, `url` і `title` — без них об'єкт безглуздий.
Решта — `None`. Оголошення без ціни (вакансії) — це валідний випадок, а не збій.

**`raw` зберігається за явним списком, а не цілком.** У схемі БД під це є
колонка `listings.raw` (див. `docs/schema.md`), і донедавна туди лягав увесь
item OLX. Разом з ним осідали `user` (ім'я, uuid, `last_seen`) і `contact`
(ім'я, ознака телефону) — персональні дані продавця-фізособи, яких ми ніде не
читаємо (§12.1 `docs/competitors.md`, місія М1 роадмапу). Тепер `from_api()`
лишає тільки `RAW_KEPT_KEYS`, і робить це **на вході**: у модель, а отже й у
БД, зайве просто не потрапляє. Список короткий навмисно — кожен ключ у ньому
має названого читача в коді.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from app.core.vin import normalize_vin
from app.olx.errors import OlxParseError
from app.olx.text import strip_html

logger = logging.getLogger(__name__)

#: Ключ у `params[]`, під яким лежить ціна (§8.2).
PRICE_PARAM_KEY: Final = "price"
#: Ключ у `params[]` зі станом товару: `new` / `used` (§8.2).
STATE_PARAM_KEY: Final = "state"
#: Ключ у `params[]`, під яким лежить VIN авто (§2.5.5 п. 1).
#:
#: ⚠️ **Не `filter_enum_vin_number`** — попри спокусу. Той префікс належить
#: простору імен *фільтрів пошуку* (`docs/olx-api/samples/filters-motors.json`),
#: а в тілі самого оголошення той самий VIN приїжджає коротким ключем
#: `vin_number`. Переплутати їх — значить мовчки не знайти VIN ніколи.
VIN_PARAM_KEY: Final = "vin_number"
#: Ключ у `params[]`, під яким лежить пробіг авто.
#:
#: ⚠️ **Значення — у тисячах кілометрів**, і суфікс `_thou` у ключі саме про
#: це. Так його тримають обидва джерела: OLX пише прозою («116 тис.км.»),
#: AUTO.RIA кладе сюди число (`app/autoria/parsing.py`), але одиниця в обох
#: одна. Порівняти тисячі з кілометрами означає помилитися в тисячу разів.
#:
#: ⚠️ Не `filter_float_motor_mileage_thou` — та сама пастка, що з
#: `VIN_PARAM_KEY`: довгий `filter_*` належить простору **фільтрів пошуку**, а
#: в тілі оголошення ключ короткий.
MILEAGE_PARAM_KEY: Final = "motor_mileage_thou"
#: Перше ціле число рядка пробігу — одиниця в ньому завжди суфікс («116
#: тис.км.»), тож множити чи ділити те, що знайшли, не треба.
_MILEAGE_DIGITS_RE: Final = re.compile(r"\d+")
#: Розмір фото за замовчуванням для `OfferPhoto.url()`. 1000×1000 — рекомендація
#: розвідки для Telegram (§8.4); `link` приймає будь-які значення.
DEFAULT_PHOTO_SIZE: Final = 1000

#: Єдині ключі сирого item OLX, які доживають до `Offer.raw` (і до колонки
#: `listings.raw`). Кожен має читача в коді — список виведений з нього, а не
#: зі здорового глузду:
#:
#: * `id` — блоб має лишатися впізнаваним сам по собі: у вивантаженні чи в
#:   логах без нього неможливо сказати, чиє це тіло. Читається в
#:   `tests/test_polling.py`;
#: * `params` — позначка «договірна» (`price.negotiable` / `price.arranged`)
#:   не має власної колонки, і сповіщення дістають її саме звідси
#:   (`app/notifications/content.py`, `_is_negotiable`). Тут же лежать
#:   атрибути категорії, які ми не розкладаємо.
#:
#: Решта відсівається. `user` і `contact` — персональні дані (§12.1), і те
#: мінімальне, що з них потрібне, вже лежить у колонках `listings.seller_id`
#: та `seller_name`. `category`, `location`, `map`, `photos`, `partner`,
#: `status`, `description`, `*_time` — уже розкладені в колонки, дубль у JSONB
#: нічого не додає. `safedeal`, `delivery`, `shop`, `promotion`, `key_params`,
#: `offer_type`, `protect_phone`, `isGpsrAvailable`, `pushup_time` — не читає
#: ніхто. Дедуплікація (`app/dedup/`) `raw` не торкається взагалі.
#:
#: Додавати ключ сюди можна разом із кодом, який його читає, — і тільки
#: переконавшись, що це не персональні дані.
RAW_KEPT_KEYS: Final[frozenset[str]] = frozenset({"id", "params"})


def render_photo_url(
    link_template: str, width: int = DEFAULT_PHOTO_SIZE, height: int = DEFAULT_PHOTO_SIZE
) -> str:
    """Шаблон CDN → готовий URL картинки потрібного розміру.

    Функція, а не лише метод `OfferPhoto.url()`: у `listing_photos` лежить той
    самий шаблон (`docs/schema.md`), і підставляють у нього розмір усі, хто
    показує фото, — і Telegram, і історія сповіщень. Знання про
    `{width}x{height}` має бути в одному місці.

    OLX ресайзить під будь-які значення (перевірено розвідкою на 800×600 і
    1000×1000). Якщо в шаблоні плейсхолдерів немає — повертається як є.
    """
    return link_template.replace("{width}", str(width)).replace("{height}", str(height))


class OfferLiveness(StrEnum):
    """Три стани, які розрізняє `GET /offers/{id}/` (§7).

    Саме три, а не два: 404 — це **не** «оголошення видалили», а «id взагалі
    не резолвиться». Оголошення, яке точно існувало й зникло, дає 410.
    """

    #: 200 — оголошення живе.
    ACTIVE = "active"
    #: 410 — було і зникло (видалене або протерміноване).
    GONE = "gone"
    #: 404 — OLX такого id не знає. Могло не існувати ніколи.
    UNKNOWN = "unknown"


class OlxModel(BaseModel):
    """Спільні налаштування для моделей цього шару."""

    #: `extra="ignore"` навмисно: у відповіді купа полів, які нам не потрібні
    #: (`safedeal`, `delivery`, конфіг рекламної мережі), і поява нових не має
    #: ламати розбір. Те, що нам потрібне, перелічене явно.
    model_config = ConfigDict(extra="ignore", frozen=True)


class OfferPrice(OlxModel):
    """Ціна оголошення — з `params[key="price"].value` (§8.2).

    `previous_value` тягнемо не «про запас»: це готове відстеження зниження
    ціни, яке OLX віддає безкоштовно (заповнюється для Omnibus-директиви ЄС).
    """

    #: `Decimal`, а не `float`: у БД ціна лежить у `Numeric` (`docs/schema.md`),
    #: і конвертувати краще один раз тут, ніж у кожному місці використання.
    value: Decimal | None = Field(default=None, description="Поточна ціна")
    currency: str | None = Field(default=None, description="ISO-4217: UAH, USD, EUR")
    #: «Договірна». OLX має два прапорці — `negotiable` і `arranged`; беремо
    #: обидва, бо в зразках вони не завжди збігаються.
    negotiable: bool = False
    arranged: bool = False
    previous_value: Decimal | None = Field(
        default=None, description="Попередня ціна; `None` — ціну не знижували"
    )

    @property
    def is_reduced(self) -> bool:
        """Чи ціна нижча за попередню (те саме «зниження ціни» для хвилі 3)."""
        return (
            self.value is not None
            and self.previous_value is not None
            and self.value < self.previous_value
        )

    @classmethod
    def from_param_value(cls, value: Mapping[str, Any]) -> OfferPrice:
        return cls(
            value=_as_decimal(value.get("value")),
            currency=_as_str(value.get("currency")),
            negotiable=bool(value.get("negotiable")),
            arranged=bool(value.get("arranged")),
            previous_value=_as_decimal(value.get("previous_value")),
        )


class OfferPhoto(OlxModel):
    """Фото оголошення. `link` — це **шаблон** із `{width}`/`{height}` (§8.4)."""

    id: int | None = None
    filename: str | None = None
    #: Розміри **оригіналу**, а не того, що поверне `url()`.
    width: int | None = None
    height: int | None = None
    #: Шаблон зберігаємо як є: підставити розмір можна будь-коли, а відновити
    #: шаблон з підставленого URL — уже ні.
    link_template: str

    def url(self, width: int = DEFAULT_PHOTO_SIZE, height: int = DEFAULT_PHOTO_SIZE) -> str:
        """Готовий URL картинки потрібного розміру."""
        return render_photo_url(self.link_template, width, height)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> OfferPhoto | None:
        link = _as_str(payload.get("link"))
        if not link:
            return None
        return cls(
            id=_as_int(payload.get("id")),
            filename=_as_str(payload.get("filename")),
            width=_as_int(payload.get("width")),
            height=_as_int(payload.get("height")),
            link_template=link,
        )


class OfferLocation(OlxModel):
    """Регіон / місто / район — id та назви разом (§8.3).

    Назви дублюють довідник навмисно: у сповіщення треба покласти «Київ,
    Солом'янський», не ходячи по дорозі в БД.
    """

    region_id: int | None = None
    region_name: str | None = None
    city_id: int | None = None
    city_name: str | None = None
    district_id: int | None = None
    district_name: str | None = None

    @property
    def as_text(self) -> str:
        """«Київська область, Київ, Солом'янський» — для сповіщень і дедуплікації."""
        parts = [self.region_name, self.city_name, self.district_name]
        return ", ".join(part for part in parts if part)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> OfferLocation:
        region = _as_mapping(payload.get("region"))
        city = _as_mapping(payload.get("city"))
        district = _as_mapping(payload.get("district"))
        return cls(
            region_id=_as_int(region.get("id")),
            region_name=_as_str(region.get("name")),
            city_id=_as_int(city.get("id")),
            city_name=_as_str(city.get("name")),
            district_id=_as_int(district.get("id")),
            district_name=_as_str(district.get("name")),
        )


class Offer(OlxModel):
    """Оголошення OLX — однакове і в пошуку, і в `/offers/{id}/` (§8)."""

    id: int
    url: str
    title: str
    #: Сирий HTML — як прийшов. Джерело правди.
    description_html: str = ""
    #: Він же, очищений: саме це показуємо людині.
    description: str = ""

    #: Справжня дата створення.
    created_time: datetime | None = None
    #: Час підняття/оновлення. ⚠️ Може бути **меншим** за `created_time` у
    #: партнерських імпортах (§6.3) — інваріанту «refresh >= created» немає.
    last_refresh_time: datetime | None = None
    valid_to_time: datetime | None = None

    #: У живих оголошеннях завжди `"active"`; інших значень розвідка не бачила.
    status: str | None = None
    #: `true` — компанія, `false` — приватна особа. ⚠️ Ознака бізнесу лежить
    #: саме тут, на верхньому рівні, а не в `user` (§8.5).
    business: bool | None = None
    category_id: int | None = None
    category_type: str | None = None

    #: `user.id` / `user.name` — продавець. Решта об'єкта `user` (вік акаунта,
    #: `last_seen`, `uuid`) не потрібна нікому — і саме тому весь `user` не
    #: доживає до `raw`: це персональні дані, які нічого не обслуговують
    #: (§12.1). Тут — рівно те, без чого не працюють дедуплікація й сповіщення.
    seller_id: int | None = None
    seller_name: str | None = None

    location: OfferLocation = OfferLocation()
    #: `map.lat` / `map.lon`. Координати навмисно розмиті продавцем (`map.radius`),
    #: тож це орієнтир, а не адреса.
    latitude: float | None = None
    longitude: float | None = None

    photos: tuple[OfferPhoto, ...] = ()
    #: `None` для вакансій та інших оголошень без ціни — це валідний випадок.
    price: OfferPrice | None = None
    #: `new` / `used` з `params[key="state"]`. Рядок, а не enum: невідоме
    #: значення має долетіти до нас як дані, а не впасти під час розбору.
    state: str | None = None
    #: `partner.code` — ознака імпорту ззовні (напр. `otomoto_pl_form`).
    #: Саме в таких записах трапляється `last_refresh_time < created_time`.
    partner_code: str | None = None

    #: Не вся відповідь, а лише `RAW_KEPT_KEYS` — див. докстринг модуля.
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)

    @property
    def was_bumped(self) -> bool:
        """Оголошення підняли після створення (різниця > хвилини).

        Половина «найновішої» видачі — саме такі (§6.1). Хвилина допуску — щоб
        не рахувати підняттям звичайний лаг індексації.
        """
        if self.created_time is None or self.last_refresh_time is None:
            return False
        return (self.last_refresh_time - self.created_time).total_seconds() > 60

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> Offer:
        """Сирий елемент `data[]` → `Offer`. Кидає `OlxParseError`, якщо це не оголошення."""
        offer_id = _as_int(payload.get("id"))
        url = _as_str(payload.get("url"))
        title = _as_str(payload.get("title"))
        if offer_id is None or not url or title is None:
            raise OlxParseError(
                "Не схоже на оголошення OLX: очікувалися id/url/title, "
                f"прийшли ключі {sorted(payload)[:15]}"
            )

        description_html = _as_str(payload.get("description")) or ""
        category = _as_mapping(payload.get("category"))
        geo = _as_mapping(payload.get("map"))
        partner = _as_mapping(payload.get("partner"))
        seller = _as_mapping(payload.get("user"))
        params = payload.get("params")

        return cls(
            id=offer_id,
            url=url,
            title=title,
            description_html=description_html,
            description=strip_html(description_html),
            created_time=_as_datetime(payload.get("created_time")),
            last_refresh_time=_as_datetime(payload.get("last_refresh_time")),
            valid_to_time=_as_datetime(payload.get("valid_to_time")),
            status=_as_str(payload.get("status")),
            business=_as_bool(payload.get("business")),
            category_id=_as_int(category.get("id")),
            category_type=_as_str(category.get("type")),
            seller_id=_as_int(seller.get("id")),
            seller_name=_as_str(seller.get("name")),
            location=OfferLocation.from_api(_as_mapping(payload.get("location"))),
            latitude=_as_float(geo.get("lat")),
            longitude=_as_float(geo.get("lon")),
            photos=_parse_photos(payload.get("photos")),
            price=parse_price(params),
            state=_parse_state(params),
            partner_code=_as_str(partner.get("code")),
            raw=_kept_raw(payload),
        )


class SearchPage(OlxModel):
    """Одна сторінка видачі `GET /api/v1/offers/`.

    ⚠️ Головне, заради чого існує ця модель: **`limit` стосується лише
    органічної видачі** (§3.4). `limit=50` повертає 65 елементів, бо промо
    додаються понад ліміт, а `metadata.promoted` — це **позиційні індекси** в
    `data[]`, не id. Тому органіка й промо тут роздільно, і `offers` — це
    завжди чиста органіка.
    """

    #: Органічна видача — те, що справді відповідає фільтру.
    offers: tuple[Offer, ...] = ()
    #: Платні слоти, відкинуті за індексами. Лежать окремо, а не викинуті:
    #: інколи корисно знати, що саме OLX намагався підсунути.
    promoted: tuple[Offer, ...] = ()
    #: Сирі індекси з `metadata.promoted` — як прийшли.
    promoted_indexes: tuple[int, ...] = ()
    #: Стеля пагінації (завжди ≤ 1000), **не** кількість збігів.
    total_elements: int | None = None
    #: Справжня кількість збігів за фільтром.
    visible_total_count: int | None = None
    #: `links.next` є, поки не досягнуто стелі `offset=1000`.
    has_next: bool = False
    limit: int = 0
    offset: int = 0

    @property
    def oldest_offer(self) -> Offer | None:
        """Найстаріше **органічне** оголошення сторінки за `created_time`.

        Потрібне тому, хто вирішує, чи дочитувати наступну сторінку.
        """
        dated = [offer for offer in self.offers if offer.created_time is not None]
        if not dated:
            return None
        return min(dated, key=lambda offer: offer.created_time or datetime.min)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any], *, limit: int, offset: int) -> SearchPage:
        data = payload.get("data")
        if not isinstance(data, list):
            raise OlxParseError(
                f"У відповіді пошуку немає списку `data` (ключі: {sorted(payload)[:15]})"
            )
        metadata = _as_mapping(payload.get("metadata"))
        links = _as_mapping(payload.get("links"))

        indexes = _promoted_indexes(metadata.get("promoted"), len(data))
        organic: list[Offer] = []
        promoted: list[Offer] = []
        for position, item in enumerate(data):
            if not isinstance(item, Mapping):
                raise OlxParseError(
                    f"Елемент data[{position}] — не об'єкт, а {type(item).__name__}"
                )
            (promoted if position in indexes else organic).append(Offer.from_api(item))

        return cls(
            offers=tuple(organic),
            promoted=tuple(promoted),
            promoted_indexes=tuple(sorted(indexes)),
            total_elements=_as_int(metadata.get("total_elements")),
            visible_total_count=_as_int(metadata.get("visible_total_count")),
            has_next=bool(links.get("next")),
            limit=limit,
            offset=offset,
        )


class OfferCheck(OlxModel):
    """Результат перевірки стану одного оголошення (`OlxClient.check_offer`).

    Альтернатива винятковій гілці: коли треба саме **опитати стан** (а не
    отримати оголошення), `try/except` на два типи винятків читається гірше,
    ніж один `match` по `liveness`.
    """

    offer_id: int
    liveness: OfferLiveness
    #: Заповнене лише для `ACTIVE`.
    offer: Offer | None = None

    @property
    def is_active(self) -> bool:
        return self.liveness is OfferLiveness.ACTIVE


# ──────────────────────────── допоміжне ────────────────────────────
# Розбір «як прийшло»: жодне з цих перетворень не має падати на несподіваному
# типі — впасти має тільки відсутність id/url/title (див. `Offer.from_api`).


def _as_mapping(value: Any) -> Mapping[str, Any]:
    """Вкладений об'єкт або порожній словник. `partner: null` — звичайна річ."""
    return value if isinstance(value, Mapping) else {}


def _as_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _as_int(value: Any) -> int | None:
    # `bool` — підклас `int`, і `True` як id був би сюрпризом.
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _as_float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _as_datetime(value: Any) -> datetime | None:
    """`"2026-07-28T13:11:38+03:00"` → aware `datetime`.

    Часовий пояс лишаємо як прийшов (у OLX це +02:00/+03:00 залежно від сезону).
    Приведення до UTC — справа шару, який пише в БД: тут ми не вигадуємо за
    нього, у якому вигляді він хоче час.
    """
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        logger.warning("Не вдалося розібрати дату OLX: %r", value[:40])
        return None


def _as_decimal(value: Any) -> Decimal | None:
    """Число з JSON → `Decimal` через рядок (щоб 4500.1 не стало 4500.099999…)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def _find_param(params: Any, key: str) -> Mapping[str, Any] | None:
    """Елемент `params[]` за ключем — те саме, що робить розвідка в §8.2."""
    if not isinstance(params, Sequence) or isinstance(params, (str, bytes)):
        return None
    for param in params:
        if isinstance(param, Mapping) and param.get("key") == key:
            return param
    return None


def parse_price(params: Any) -> OfferPrice | None:
    """Ціна з `params[]` оголошення.

    Публічна навмисно: та сама структура лежить у `listings.raw`, і сповіщення
    дістає з неї позначку «договірна» — знання про діалект OLX має жити в
    одному модулі, а не дублюватися в форматувальнику повідомлень.
    """
    param = _find_param(params, PRICE_PARAM_KEY)
    if param is None:
        return None
    value = param.get("value")
    if not isinstance(value, Mapping):
        return None
    return OfferPrice.from_param_value(value)


def parse_vin(params: Any) -> str | None:
    """VIN авто з `params[]` оголошення — нормалізований або `None`.

    Публічна з тієї самої причини, що й `parse_price`: та сама структура лежить
    у `listings.raw`, і звіт про авто (`app/services/vehicle_report.py`) читає
    VIN звідти, а не з живої відповіді OLX. Знання про діалект OLX має жити в
    одному модулі.

    🔴 **`None` тут означає два різні стани, і розрізняє їх викликач.** Ключа
    немає зовсім — продавець не вказав VIN (73 % оголошень, §2.5.5 п. 2); ключ
    є, але `normalize_vin` його відкинув — VIN вказано, та він не VIN (13 % тих,
    де поле заповнене: там трапляється і `1111111`, і номер кузова радянського
    авто). Щоб звіт міг назвати обидва стани чесно, сира присутність значення
    віддається окремо — `raw_vin`.

    ⚠️ Форма `value` для полів типу `input` у зразках розвідки не зафіксована
    (там лише `select` і `price`), тож беремо обидві: і голий рядок, і
    `{"key"|"label": …}`, як у `select`. Дешевше, ніж дізнатися про помилку
    здогадки з порожніх звітів у проді.
    """
    return normalize_vin(raw_vin(params))


def raw_vin(params: Any) -> str | None:
    """Те, що продавець написав у полі VIN, **без** перевірки формату.

    Потрібне рівно для того, щоб відрізнити «VIN не вказано» від «вказано
    сміття»: `parse_vin` обидва випадки зводить до `None`.
    """
    param = _find_param(params, VIN_PARAM_KEY)
    if param is None:
        return None
    value = param.get("value")
    if isinstance(value, Mapping):
        value = value.get("key") or value.get("label")
    text = _as_str(value)
    return text or None


def parse_mileage_thou(params: Any) -> int | None:
    """Пробіг авто з `params[]` — у **тисячах кілометрів** — або `None`.

    Публічна з тієї самої причини, що `parse_price` і `parse_vin`: та сама
    структура лежить у `listings.raw`, і читає її звідти і зліпок
    (`app/services/listings.py`), і відсів другого джерела. Знання про діалект
    OLX має жити в одному модулі, а не розповзтися трьома розборами того
    самого рядка.

    🔴 **`None` — це «пробігу в оголошенні немає», і воно ніколи не `0`.**
    Різниця тут не педантизм: нуль означав би виміряний нульовий пробіг, тобто
    нове авто з салону. Підставивши його замість «не вказано», ми б намалювали
    в історії падіння з 258 тис. до нуля на оголошенні, де продавець просто
    прибрав поле. Те саме рішення вже ухвалене в `_MILEAGE_RE`
    (`app/autoria/parsing.py`), де форма «без пробігу» числа не містить
    **навмисно**.

    ⚠️ **Форм значення три, і всі три реальні:**

    * число — так пише картку AUTO.RIA (`{"key": …, "value": 258}`);
    * голий рядок із одиницею — так пише OLX («116 тис.км.», а в сусідньому
      `motor_year` трапляється й «2007 » із хвостовим пробілом);
    * `{"key"|"label": …}` — форма `select`, яку поле типу `input` теж може
      прийняти (див. `parse_vin`: у зразках розвідки вона не зафіксована, тож
      дешевше прийняти обидві, ніж дізнатися про помилку здогадки з порожніх
      рядів у проді).

    Беремо **перше ціле число** рядка, бо одиниця в ньому завжди суфікс, а не
    множник: «116 тис.км.» → 116. Дробові («1.5 тис.») OLX у цьому полі не
    друкує, а якби друкував — округлення вниз тут чесніше за вигадане
    значення.

    >>> parse_mileage_thou([{"key": "motor_mileage_thou", "value": 258}])
    258
    >>> parse_mileage_thou([{"key": "motor_mileage_thou", "value": "116 тис.км."}])
    116
    >>> parse_mileage_thou([{"key": "motor_mileage_thou", "value": {"label": "370"}}])
    370
    >>> parse_mileage_thou([{"key": "car_body", "value": "Седан"}]) is None
    True
    """
    param = _find_param(params, MILEAGE_PARAM_KEY)
    if param is None:
        return None
    value = param.get("value")
    if isinstance(value, Mapping):
        value = value.get("key") or value.get("label")
    # `bool` — підклас `int` у Python, і `int(True)` дало б одиницю замість
    # чесного «це не пробіг».
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = _as_str(value)
    if text is None:
        return None
    digits = _MILEAGE_DIGITS_RE.search(text.replace("\xa0", "").replace(" ", ""))
    if digits is None:
        return None
    try:
        return int(digits.group())
    except ValueError:  # pragma: no cover — регулярка пропускає лише цифри
        return None


def _parse_state(params: Any) -> str | None:
    param = _find_param(params, STATE_PARAM_KEY)
    if param is None:
        return None
    value = param.get("value")
    return _as_str(value.get("key")) if isinstance(value, Mapping) else None


def _kept_raw(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Сирий item → тільки `RAW_KEPT_KEYS`.

    Відсів тут, а не перед записом у БД, — свідомо: усе, що дійшло до `Offer`,
    рано чи пізно опиняється в `listings.raw` (`services/listings.py`), тож
    єдина надійна межа — там, де дані входять у наш код (М1).
    """
    return {key: value for key, value in payload.items() if key in RAW_KEPT_KEYS}


def _parse_photos(photos: Any) -> tuple[OfferPhoto, ...]:
    if not isinstance(photos, list):
        return ()
    parsed = (OfferPhoto.from_api(item) for item in photos if isinstance(item, Mapping))
    return tuple(photo for photo in parsed if photo is not None)


def _promoted_indexes(raw: Any, data_length: int) -> set[int]:
    """`metadata.promoted` → множина індексів у межах `data[]`.

    Індекси поза межами не помилка, а очікувана ситуація: зразки в
    `docs/olx-api/samples/` обрізані до 2–3 оголошень, а `metadata` лишилася
    від повної відповіді. Мовчки їх пропускаємо — але гучно скаржимося, якщо
    `promoted` узагалі не список чисел: це вже зміна схеми.
    """
    if raw is None:
        return set()
    if not isinstance(raw, list):
        logger.warning("metadata.promoted має тип %s, очікувався список", type(raw).__name__)
        return set()
    return {
        index
        for index in raw
        if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < data_length
    }
