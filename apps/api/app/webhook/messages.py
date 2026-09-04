"""Тіло вебхука — те саме, що бачать інші канали, але для машини.

**Головна відмінність від решти каналів.** Telegram, пошта і push складають
текст для людини: `12 500 ₴`, `−15 %`, «Київ, Оболонський». Вебхук приймає не
людина, а чужий код, і форматування там — це шкода, а не користь: щоб
порахувати «дешевше за 10 000», отримувачу довелося б розбирати рядок із
нерозривними пробілами й знаком валюти назад у число. Тому тут — сирі
значення: `price` числом, `currency` кодом ISO, час у ISO-8601 з таймзоною,
`event.type` тим самим рядком, що лежить у `notifications.type`.

Із цього випливає, що `build_listing_view()` (`app/notifications/content.py`)
тут навмисно **не** використовується: він робить рівно те, що нам не треба.
Ціна цього рішення — трохи дублювання полів, і вона свідома.

**Числа — рядками, не float.** `price` в базі — `Decimal`, і `json.dumps`
перетворив би його на `float`, тобто на `12500.000000000001` у першому ж
незручному випадку. Гроші через float не передають; отримувач розбере рядок
у свій десятковий тип без втрат. З тієї ж причини `amount` і `percent` у
зміні ціни — теж рядки.

**Ключі стабільні, конверт версійований.** `version` у корені — щоб додавання
поля не виглядало для отримувача як поломка, а зміна значення колись мала як
про себе сказати. Поля, яких немає, приходять як `null`, а не зникають:
відсутній ключ і `null` — це в чужому коді дві різні гілки, і мовчазне
зникнення ключа ламає більше, ніж передбачений `null`.

**`event.id` — ключ ідемпотентності.** Це `notifications.id`, і за ним
отримувач відсіє повтор: доставка може повторити запит після таймауту, коли
насправді все дійшло, і подвійне замовлення на тому боці — наша провина.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    # ⚠️ Тільки для анотацій — і це не стиль, а необхідність. `app/core/errors.py`
    # реєструє обробник `WebhookUrlError`, тобто імпортує цей пакет; а
    # `app.services.price_drop` тягне за собою весь `app/services/__init__.py`,
    # який імпортує `app.core.errors` назад. Справжній імпорт замикав би це
    # коло. Анотації тут однаково рядки (`from __future__ import annotations`),
    # а значення цих типів модулю не потрібні: `str(event_type)` працює зі
    # значенням, а не з класом.
    from app.models import Listing, NotificationSourceKind, NotificationType
    from app.notifications import PriceShift
    from app.services.cheap_price import CheapPrice
    from app.services.price_drop import PriceDrop

#: Версія конверта. Змінюється, лише коли ключ змінює **значення**; додавання
#: нового поля версії не змінює — саме тому воно й версійоване.
PAYLOAD_VERSION: Final = 1

#: `Content-Type` тіла. Виділено, бо той самий рядок потрібен і транспорту,
#: і документації для отримувача.
CONTENT_TYPE: Final = "application/json"


def build_listing_webhook(
    listing: Listing,
    *,
    event_id: int | None,
    event_type: NotificationType,
    source_name: str,
    source_kind: NotificationSourceKind,
    photo_url: str | None = None,
    price_drop: PriceDrop | None = None,
    price_shift: PriceShift | None = None,
    cheap_price: CheapPrice | None = None,
) -> bytes:
    """Готове тіло запиту.

    Повертає саме `bytes`, а не `dict`: підписувати треба ті самі байти, що
    поїдуть у сокет (`app/webhook/signing.py`). Якби серіалізація сталася
    двічі — тут і в транспорті — різні пробіли дали б різний підпис, і
    отримувач відкидав би все з бездоганним «signature mismatch».
    """
    body: dict[str, Any] = {
        "version": PAYLOAD_VERSION,
        "event": {
            "id": event_id,
            "type": str(event_type),
            "occurred_at": datetime.now(UTC).isoformat(),
        },
        "source": {"kind": str(source_kind), "name": source_name},
        "listing": _listing(listing, photo_url=photo_url),
        "price_change": _price_change(price_drop, price_shift),
        "price_benchmark": _price_benchmark(cheap_price),
    }
    # `ensure_ascii=False` — кирилиця в заголовку оголошення має лишитися
    # кирилицею: `Київ` формально коректний, але читати
    # такий лог на боці отримувача неможливо. `separators` без пробілів —
    # менше байтів і, головне, стабільна форма для підпису.
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _listing(listing: Listing, *, photo_url: str | None) -> dict[str, Any]:
    """Оголошення сирими значеннями.

    ⚠️ Імені продавця тут немає навмисно. Оголошення разом з іменем
    продавця-фізособи — персональні дані (§12.1 `docs/competitors.md`, та сама
    причина, що в міграції `f5a3c8e0d217`), а вебхук — це **вивезення** їх у
    чужу систему, за яку ми вже не відповідаємо. `seller.is_business` віддаємо:
    воно машиночитне, не персональне і потрібне для найчастішого фільтра
    «тільки від власників».
    """
    return {
        "id": listing.id,
        "olx_id": listing.olx_id,
        "url": listing.url,
        "title": listing.title,
        "description": listing.description,
        "price": _decimal(listing.price),
        "currency": listing.currency,
        "status": str(listing.status),
        "photo_url": photo_url,
        "published_at": _moment(listing.published_at),
        "first_seen_at": _moment(listing.first_seen_at),
        "removed_at": _moment(listing.removed_at),
        "location": {
            "region": listing.region_name,
            "city": listing.city_name,
            "district": listing.district_name,
            "latitude": listing.latitude,
            "longitude": listing.longitude,
        },
        "seller": {"is_business": listing.seller_is_business},
    }


def _price_change(drop: PriceDrop | None, shift: PriceShift | None) -> dict[str, Any] | None:
    """Зміна ціни в одному вигляді для обох типів подій.

    `price_drop` (подія фільтра) і `price_shift` (подія стеження) — різні
    дані в нас, але для отримувача це одне питання «було → стало». Тому
    конверт спільний, а `direction` каже, куди саме, замість того щоб
    змушувати чужий код порівнювати два рядкові числа.
    """
    if drop is not None:
        return {
            "direction": "drop",
            "was": _decimal(drop.was),
            "now": _decimal(drop.now),
            "currency": drop.currency,
            "amount": _decimal(drop.amount),
            "percent": _decimal(drop.percent),
        }
    if shift is not None:
        return {
            # Валюту перевиставили — напрямку немає, і вигадувати його не
            # можна: 500 USD проти 500 UAH не порівнюються (`PriceShift`).
            "direction": None if shift.currency_changed else ("drop" if shift.is_drop else "rise"),
            "was": _decimal(shift.was.amount),
            "now": _decimal(shift.now.amount),
            "currency": shift.now.currency,
            "previous_currency": shift.was.currency,
            "amount": _decimal(shift.amount),
            "percent": _decimal(shift.percent),
        }
    return None


def _price_benchmark(cheap: CheapPrice | None) -> dict[str, Any] | None:
    """Ціна проти типової для сегмента — окремим конвертом, а не в `price_change`.

    Твердження тут інше: `price_change` про те, як ціна змінилася **в часі**, а
    це — про те, як вона стоїть **проти ринку**. Склеїти їх в один конверт
    означало б змусити отримувача розрізняти їх за тим, які поля заповнені.

    🔴 **Межі кошика їдуть обома числами.** `median_high: null` означає «і
    вище» (останній кошик шкали не має стелі), а не «даних немає»: події без
    даних не буває взагалі. Зводити межі в одне число не можна — кошик і є та
    точність, з якою медіана відома (`app/services/cheap_price.py`).

    `scope` (`city`/`region`/`country`) — обов'язкова частина твердження, а не
    метадані: «дешевше за типову в місті» й «по країні» різні за вагою.
    """
    if cheap is None:
        return None
    return {
        "verdict": "below",
        "price": _decimal(cheap.price),
        "median_low": _decimal(cheap.median_low),
        "median_high": _decimal(cheap.median_high),
        "currency": cheap.currency,
        "scope": str(cheap.scope),
        "percent": _decimal(cheap.percent),
    }


def _decimal(value: Decimal | None) -> str | None:
    """`Decimal` → рядок. Про те, чому не число, — у докстрінгу модуля."""
    return None if value is None else str(value)


def _moment(value: datetime | None) -> str | None:
    """Час → ISO-8601. Наївний вважаємо UTC — саме так він лежить у базі."""
    if value is None:
        return None
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return moment.isoformat()


def build_test_webhook() -> bytes:
    """Тіло перевірочного запиту (`POST /channels/{id}/test`).

    Той самий конверт, що й у справжньої події, — інакше перевірка доводила б
    менше, ніж обіцяє: підпис, `Content-Type` і форма тіла мають бути ті самі,
    щоб приймач, який пройшов тест, прийняв і реальне сповіщення.

    Відрізняє його `event.type = "test"` — значення, якого немає в
    `NotificationType` і не може бути: воно існує рівно для того, щоб приймач
    міг не заводити перевірку в свою бізнес-логіку. `listing` тут `null`, і це
    друга причина того, що ключі не зникають, а стають `null` (див. докстрінг
    модуля): гілка «оголошення немає» в отримувача вже написана.
    """
    body: dict[str, Any] = {
        "version": PAYLOAD_VERSION,
        "event": {"id": None, "type": "test", "occurred_at": datetime.now(UTC).isoformat()},
        "source": None,
        "listing": None,
        "price_change": None,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
