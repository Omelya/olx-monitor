"""Складання push-повідомлення.

**Що показуємо** — не тут: факти про оголошення збирає спільний
`app/notifications/content.py`, той самий, з якого складається повідомлення в
Telegram і лист. Тут — форма, і рішень у ній три.

**Це JSON, а не текст.** Розмітки в push немає взагалі: браузер сам малює
системне сповіщення, а вміст — це кілька рядків, які розбирає наш service
worker (`apps/web/public/sw.js`). Той самий об'єкт лягає в
`registration.showNotification()`, тож ключі названі так, як їх очікує
`NotificationOptions` (`title`, `body`, `icon`, `image`, `tag`, `data.url`).

**⚠️ Стеля — 4 КБ на зашифроване тіло** (RFC 8291, §4): це те, що push-сервіс
зобов'язаний прийняти, а не «приблизно». Тому сюди їдуть заголовок, ціна,
місто й **посилання**, а не опис: у системному сповіщенні опис однаково
обрізається на другому рядку, а посилання — це і є те, заради чого
сповіщення відкривають. Бюджет перевіряється не «на око»: `build_push_message`
складає JSON і, якщо він не влазить, послідовно віддає найдешевше — спершу
картинку, потім хвіст тексту.

**`tag` — це `listing:<id>`.** Два сповіщення про одне оголошення (наприклад,
після повторної доставки) склеюються в одне, а не засипають шторку. Разом із
`renotify: false` це означає «нове оголошення дзвонить один раз».
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from app.core.config import settings
from app.models import NotificationSourceKind, NotificationType
from app.notifications import (
    ARROW,
    ListingView,
    Price,
    PriceShift,
    cheap_price_notice,
    event_title,
    format_amount,
    format_percent,
    removal_notice,
    shorten,
)
from app.webpush.crypto import MAX_PLAINTEXT_BYTES

# ⚠️ Тільки для типів. Справжній імпорт `app.services.*` звідси замикає коло:
# `app.services.__init__` тягне `app.services.channels`, а той імпортує з
# `app.webpush` — тобто з пакета, який на той момент ініціалізований лише
# наполовину. Та й напрямок залежності тут зворотний: складання push не має
# знати сервісів. Той самий капкан і те саме рішення, що в
# `app/telegram/messages.py` і `app/mail/messages.py`.
if TYPE_CHECKING:
    from app.services.cheap_price import CheapPrice
    from app.services.price_drop import PriceDrop

#: Розмір фото з CDN OLX. Менший за поштовий (600): у шторці картинка
#: показується смугою, а кожен зайвий байт URL — це байт із бюджету.
PHOTO_SIZE: Final = 400

#: Скільки символів опису лишати. Нуль: опис у push не показуємо взагалі —
#: див. докстрінг модуля. Константа існує, щоб виклик `build_listing_view`
#: залишався однаковим у всіх каналів.
DESCRIPTION_LIMIT: Final = 0

#: Скільки символів заголовка лишати в сповіщенні. Android показує один рядок,
#: десктоп — два; далі однаково «…».
TITLE_LIMIT: Final = 90

#: Іконки з `apps/web/public/icons`. Шляхи відносні: service worker
#: розгортає їх від свого origin, і домен у бюджет не потрапляє.
ICON_PATH: Final = "/icons/icon-192.png"
BADGE_PATH: Final = "/icons/badge-96.png"

#: Коротше за це різати текст немає сенсу — лишиться саме «…».
_MIN_TEXT_CHARS: Final = 16


@dataclass(frozen=True, slots=True)
class PushMessage:
    """Готове навантаження: те, що ляже в зашифроване тіло запиту."""

    payload: bytes

    def as_dict(self) -> dict[str, Any]:
        """Розібраний назад JSON — потрібен тестам і логам."""
        parsed: dict[str, Any] = json.loads(self.payload)
        return parsed

    def __len__(self) -> int:
        return len(self.payload)


def build_listing_push(
    view: ListingView,
    *,
    event_type: NotificationType = NotificationType.NEW_LISTING,
    price_drop: PriceDrop | None = None,
    price_shift: PriceShift | None = None,
    cheap_price: CheapPrice | None = None,
) -> PushMessage:
    """Сповіщення про одне оголошення — знайдене або те, з яким щось сталося.

    Подія міняє два перші факти в тілі: підпис («Оголошення знято») і ціновий
    факт («29 500 грн → 27 800 грн»). Решта — місце й джерело — не змінюється.

    ⚠️ Підпис іде **в тіло, а не в заголовок**: заголовок push — це назва
    оголошення, і замінити її на «Оголошення знято» означало б сховати те, про
    яке саме оголошення йдеться. Дублювати ж заголовок у тілі не можна —
    бюджет у 4 КБ на те саме двічі не витрачається (це вже враховано в
    `_source_fact()`).

    `price_drop` — падіння у фільтра, `price_shift` — зміна у стеження (там
    напрямок буває будь-який). Це **різні події**, тому й поля різні
    (`app/channels/base.py`), а ціни обидва несуть з події, а не з оголошення:
    воно могло змінитися ще раз, поки подія стояла в черзі. `cheap_price` —
    третє таке поле: «дешевше за типову для сегмента», теж із самої події.
    """
    title = event_title(event_type, price_shift)
    facts = [
        value
        for value in (title, _price_fact(view, price_drop, price_shift), view.location)
        if value
    ]
    body = " · ".join([*facts, _source_fact(view)])
    notice = _notice(event_type, cheap_price)
    if notice is not None:
        # Окремим реченням, а не ще одним фактом через «·»: це не властивість
        # оголошення, а обіцянка сервісу, і читатися вона має як речення.
        body = f"{body}. {notice}"
    return _fit(
        {
            "title": shorten(view.title, TITLE_LIMIT),
            "body": body,
            "url": view.url,
            "tag": f"listing:{_listing_key(view.url)}",
            "icon": ICON_PATH,
            "badge": BADGE_PATH,
            **({"image": view.photo_url} if view.photo_url else {}),
        }
    )


def _price_fact(view: ListingView, drop: PriceDrop | None, shift: PriceShift | None) -> str:
    """Ціна в тілі: поточна для новинки, «було → стало» з різницею для зміни.

    Джерел зміни два, бо подій дві: `drop` — «ціна впала» у фільтра (напрямок
    там один і гарантований), `shift` — «ціна змінилася» у стеження, де
    напрямок буває будь-який. Факт при цьому один навмисно — рівно як у
    `_price_lines()` (`app/telegram/messages.py`) і `_price_row()`
    (`app/mail/messages.py`): три канали розходяться лише в розмітці.

    ⚠️ **Різниця в грошах і відсотках — факт події, а не прикраса.** Раніше
    push її не показував, посилаючись на бюджет, і саме через це був єдиним
    каналом, який мовчав про те, наскільки подешевшало. Числа цього не
    підтверджують: «(дешевше на 1 700 грн, 5,8%)» разом із пробілом коштує
    43 байти, тоді як ціле сповіщення про падіння важить 405 при стелі в
    3993 (`MAX_PLAINTEXT_BYTES`) — десяту частину бюджету. Місця коштує не
    бюджет, а сама шторка, і це вже вибір розмітки, якого критерій М3 не
    дозволяє: відсутній факт розміткою не є (`tests/test_channels_agree.py`).
    """
    if shift is not None:
        return _shift_fact(shift)
    if drop is None:
        return view.price
    was = format_amount(drop.was, drop.currency)
    now = format_amount(drop.now, drop.currency)
    difference = _difference(drop.amount, drop.percent, drop.currency, rise=False)
    return f"{was} {ARROW} {now} {difference}"


def _shift_fact(shift: PriceShift) -> str:
    """«Було → стало» зі стеження — з різницею, коли її є з чого рахувати.

    Дужки з різницею з'являються лише для порівнянних цін: при зміні валюти
    або коли ціни з одного боку не було, будь-яке число там було б вигаданим
    (те саме правило, що в `_shift_line()` — `app/mail/messages.py`).
    """
    fact = f"{_amount(shift.was)} {ARROW} {_amount(shift.now)}"
    amount = shift.amount
    percent = shift.percent
    if amount is None or percent is None or amount == 0:
        return fact
    return f"{fact} {_difference(amount, percent, shift.now.currency, rise=shift.is_rise)}"


def _difference(amount: Decimal, percent: Decimal, currency: str | None, *, rise: bool) -> str:
    """«(дешевше на 1 700 грн, 5,8%)» — наскільки саме змінилася ціна.

    Напрямок несе слово, а не знак: «−1 700 грн» у шторці читається як
    від'ємна ціна, а «дорожче»/«дешевше» — з одного погляду. Дужки, а не ще
    один факт через «·»: це уточнення до самих цін, а не окремий рядок.
    """
    word = "дорожче" if rise else "дешевше"
    money = format_amount(amount, currency)
    return f"({word} на {money}, {format_percent(percent)}%)"


def _amount(price: Price) -> str:
    """Одна сторона «було → стало». Ціни не було — так і кажемо."""
    if price.amount is None:
        return "ціни не було"
    return format_amount(price.amount, price.currency)


def _notice(event_type: NotificationType, cheap: CheapPrice | None) -> str | None:
    """Рядок, який людина не вгадає сама: відстрочка або порівняння з ринком.

    Твердження «дешевше за типову» складається спільним `cheap_price_notice()`,
    а не тут: три канали мусять сказати про це однаково — зі зрізом і **обома**
    межами кошика, які зводити в одне число не можна.
    """
    if event_type is NotificationType.LISTING_REMOVED:
        return removal_notice()
    if cheap is not None:
        return cheap_price_notice(
            cheap.price,
            median_low=cheap.median_low,
            median_high=cheap.median_high,
            currency=cheap.currency,
            scope=cheap.scope.value,
            percent=cheap.percent,
        )
    return None


def build_test_push() -> PushMessage:
    """Те, що надсилає `POST /channels/{id}/test`."""
    return _fit(
        {
            "title": f"{settings.brand_name}: перевірка зв'язку",
            "body": "Бачите це сповіщення — отже, нові оголошення приходитимуть сюди.",
            "url": "/channels",
            "tag": "test",
            "icon": ICON_PATH,
            "badge": BADGE_PATH,
        }
    )


def _source_fact(view: ListingView) -> str:
    """Останній факт у тілі — звідки прийшло сповіщення.

    Для фільтра це його назва в лапках, для стеження — слово «Стеження»: назва
    джерела там дорівнює заголовку оголошення, який стоїть рядком вище в
    `title`, і повторювати його в тілі означало б витратити бюджет у 4 КБ на
    те саме двічі. Розрізняє випадки `source_kind`, а не здогад за текстом.
    """
    if view.source_kind is NotificationSourceKind.WATCH:
        return "Стеження"
    return f"«{view.source_name}»"


def _fit(fields: dict[str, Any]) -> PushMessage:
    """JSON у межах бюджету: спершу картинка, потім хвіст тексту.

    Порядок жертв не випадковий. Картинка — прикраса, без неї сповіщення
    лишається повним. Опис ми й так не шлемо. А от посилання й заголовок —
    це сам сенс сповіщення, і різати їх можна лише в останню чергу.
    """
    payload = _dump(fields)
    if len(payload) <= MAX_PLAINTEXT_BYTES:
        return PushMessage(payload)

    without_image = {key: value for key, value in fields.items() if key != "image"}
    payload = _dump(without_image)
    if len(payload) <= MAX_PLAINTEXT_BYTES:
        return PushMessage(payload)

    # Лишилися рядки, які самі по собі не влазять, — таке буває хіба що на
    # оголошенні з екстремально довгим заголовком. Ріжемо текст, а не
    # посилання: обрізаний URL веде в нікуди. Довжину зменшуємо вдвічі за крок,
    # бо міряти доводиться в байтах, а різати — по символах: кирилиця в UTF-8
    # важить два байти, і «відняти overflow символів» промахнулося б.
    trimmed = dict(without_image)
    for key in ("body", "title"):
        while len(_dump(trimmed)) > MAX_PLAINTEXT_BYTES:
            value = str(trimmed.get(key, ""))
            if len(value) <= _MIN_TEXT_CHARS:
                break
            trimmed[key] = shorten(value, max(len(value) // 2, _MIN_TEXT_CHARS))
    return PushMessage(_dump(trimmed))


def _dump(fields: dict[str, Any]) -> bytes:
    """JSON без зайвих пробілів і без `\\uXXXX`: кирилиця в UTF-8 дешевша."""
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _listing_key(url: str) -> str:
    """Ключ склеювання сповіщень — стабільна частина URL оголошення.

    Береться саме хвіст (`…-ID123abc.html`), а не весь URL: у `tag` важлива
    лише однаковість, а довгий рядок з'їдає бюджет.
    """
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    return tail.removesuffix(".html")[-32:] or url[-32:]
