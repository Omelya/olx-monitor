"""Розбір стрічки AUTO.RIA — і насамперед часу публікації.

Джерело — «класичний» шаблон стрічки `https://auto.ria.com/uk/car/used/`. Чому
саме він, а не сусідні два, вирішено не тут: роадмап §2.5.2 звів дві розвідки
й обрав шлях A. Коротко, щоб не ходити:

* `/uk/search/` (новий React-шаблон) віддає **відносний рядок** («17 годин
  тому»), найдрібніша поділка — години. Для відсічки свіжості це непридатне;
* сторінка самого оголошення не має дати **взагалі** — ні атрибутів, ні
  `datePublished` у JSON-LD. Тобто збагачення деталями дату не поверне: якщо
  її не забрали зі стрічки, її вже нізвідки взяти;
* `/bff/*` закритий `robots.txt` і не чіпається.

──────────────────────────── головне рішення ────────────────────────────

🔴 **`data-add-date` → `published_at`, `data-update-date` → `refreshed_at`.**
У кожній картці лежать два окремі атрибути:

```html
<span data-add-date="2026-09-03 18:10:07" data-update-date="2026-09-03 18:10:07">
```

Це рівно та сама пара, що `created_time` / `last_refresh_time` у OLX, і
розкладається вона так само (`app/services/listings.py`). Переплутати їх —
найдорожча помилка цього модуля, і вона **не ламає збірку**: вимір #774 знайшов
**71 картку з 99 (72 %)** з різницею `update - add > 60 с`, тобто взявши
`data-update-date` за час публікації, продукт слав би шквал сповіщень про
«нове», яке новим не є. Тест на це розрізнення —
`tests/autoria/test_parsing.py::test_published_at_comes_from_add_date`.

──────────────────────────── часовий пояс ────────────────────────────

⚠️ **Зсуву в рядку немає.** `2026-09-03 18:10:07` — це київський місцевий час,
і пояс доводиться проставляти самим. Роадмап (§2.5.2, крок 5) називає це
«місцем для помилки на годину двічі на рік», і саме так воно й є: наївний
`datetime` + `timedelta(hours=3)` дає рік правильних дат і два зіпсовані дні.

Тому — `ZoneInfo("Europe/Kyiv")` і `.astimezone(UTC)`: у БД, як і для OLX,
лягає UTC. Обидва переходи перевірені тестами
(`tests/autoria/test_parsing.py`, березень і жовтень).

🔴 **Неоднозначну годину жовтневого переходу читаємо як `fold=0` — літній
час**, тобто **ранішу** з двох можливих UTC-міток. Це не «як вийшло», а вибір:
із двох прочитань свіжішого не буває, і помилитися в бік «оголошення старше,
ніж насправді» безпечніше, ніж навпаки — старіше оголошення щонайбільше не
дасть сповіщення, молодше дало б фальшиве. Ціна помилки та сама, що в
`_is_fresh`, і напрямок обрано той самий.

──────────────────────────── чого тут немає ────────────────────────────

**Фото віддаються — і жодної розвилки в `photos.py` для цього не знадобилось.**
Перша версія модуля лишала їх порожніми, посилаючись на те, що `PhotoFetcher`
нібито знає рівно шаблон CDN OLX (`;s={width}x{height}`). Перевірка кодом цього
не підтвердила: `render_photo_url` (`app/dedup/fetcher.py:55`) — чиста заміна
підрядків, і URL без плейсхолдерів проходить наскрізь **незміненим**; ні
`PhotoFetcher.__init__`, ні `build_ssl_context()`, ні `_sync_photos`
(`app/services/listings.py:276`) не мають обмеження за хостом — у
`listing_photos` лягає сам рядок URL, а `id`/`filename` фото ніхто не читає.
Тобто ціна була названа завищено, і `cdn*.riastatic.com` доходить до хешування
тим самим шляхом, що й OLX.

⚠️ **Беремо рівно те, що стоїть у розмітці.** Розміри рядком не добудовуємо й
URL за шаблоном не вигадуємо: `380x250` у картці — це атрибути `<img>`, а не
частина посилання, і жодного `{width}` у ньому немає. Із `<picture>` береться
`<source srcset>` (webp) або `src` самого `<img>` — що є, у порядку розмітки, з
відсівом повторів після нормалізації протоколу.

🔴 **Плейсхолдери до бази не долітають.** У тій самій шаблонній картці, що й
`data-advertisement-id="{id}"`, картинки стоять як `src="{webpSrc}"` /
`srcset="{webpSrcset}"`; крім них відсіюються `data:`-URI та все, що не є
абсолютним `http(s)`-посиланням. Записаний у `listing_photos` плейсхолдер
означав би вічні спроби хешування з `phash_error` на кожному проході.

──────────────────────────── VIN ────────────────────────────

**VIN у стрічці є, і він кладеться в `raw["params"]` — у діалекті OLX.** Не
тому, що AUTO.RIA має якийсь `params`, а тому, що VIN у продукті читають рівно
одним шляхом: `parse_vin(listing.raw["params"])` (`app/services/vehicle_report.py`),
і ключ там — `VIN_PARAM_KEY` (`app/olx/models.py`). Другого шляху заводити не
можна, тож другому джерелу лишається говорити першою мовою. `raw` це терпить:
`RAW_KEPT_KEYS` — саме `{"id", "params"}`.

🔴 **Маскований VIN — це не VIN.** У картці зустрічаються дві різні позначки:
`<span class="vin-code">` із повним номером і `<span class="label-vin">` із
затертим (`WVGZZZCRxTDxxxx50`). Другий відсіює сам `normalize_vin`
(`app/core/vin.py` — єдиний валідатор на проєкт, другого тут не заводимо), бо
`x` не проходить `^[A-HJ-NPR-Z0-9]{17}$`. «Дочищати» його не можна ні за яких
обставин: звіт за вгаданим VIN гірший за відсутність звіту — ціна хибного збігу
виміряна в §2.5.5 п. 4 (2 хибні «збіги» зі 120 на невалідованих даних). Якщо в
картці лише маскований VIN, ключа `vin_number` у `params` просто немає — це
той самий стан «продавець не вказав», який `parse_vin` уже вміє розрізняти.

**Опис береться зі стрічки як є.** У картці він уже обрізаний самим сайтом, і
повного тексту без походу на сторінку оголошення не буде — а туди клієнт не
ходить (див. вище: дати там однаково немає).

⚠️ **`data-advertisement-id` мусить бути числом.** На кожній сторінці стрічки є
рівно одна секція `ticket-item`, у якої в атрибутах стоять **плейсхолдери**
(`data-advertisement-id="{id}"`) — це клієнтський шаблон, який сайт заповнює
джаваскриптом. Дати в ньому немає ніколи. Якби парсер віддавав його як
оголошення, кожен прохід приносив би одну картку без часу публікації — тобто
рівно те, чого шукає сторож `_undated_breakdown`, тільки завжди. Тому нечислові
id відсіюються мовчки, і на цьому стоїть окремий тест.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html import unescape
from typing import Final
from zoneinfo import ZoneInfo

from app.autoria.errors import AutoRiaParseError
from app.core.vin import normalize_vin
from app.olx.models import (
    MILEAGE_PARAM_KEY,
    VIN_PARAM_KEY,
    Offer,
    OfferLocation,
    OfferPhoto,
    OfferPrice,
)

logger = logging.getLogger(__name__)

#: Пояс, у якому AUTO.RIA пише свої дати. Зсуву в рядку немає — див. докстрінг.
KYIV: Final = ZoneInfo("Europe/Kyiv")

#: Формат обох атрибутів дати: `YYYY-MM-DD HH:MM:SS`, точність до секунди.
_DATE_FORMAT: Final = "%Y-%m-%d %H:%M:%S"

#: Початок картки оголошення. Клас має пробіл на кінці не завжди (`ticket-item `
#: у звичайних, `ticket-item new__ticket t paid` у промо нових авто), тому
#: межа — саме `ticket-item` як окреме слово в атрибуті класу.
_CARD_RE: Final = re.compile(r'<section\s+class="[^"]*\bticket-item\b[^"]*"[^>]*>')

_ID_RE: Final = re.compile(r'data-advertisement-id="(\d+)"')
_ADD_DATE_RE: Final = re.compile(r'data-add-date="([^"]*)"')
_UPDATE_DATE_RE: Final = re.compile(r'data-update-date="([^"]*)"')
_LINK_RE: Final = re.compile(r'<a\s+class="m-link-ticket"\s+href="([^"]+)"')
_TITLE_RE: Final = re.compile(r'<a\b[^>]*\bclass="address"[^>]*\btitle="([^"]*)"')
_PRICE_RE: Final = re.compile(r'data-main-currency="([^"]*)"\s+data-main-price="([^"]*)"')
#: Ціна картки **в інших валютах** — та сама сума, перерахована самим
#: AUTO.RIA і надрукована поряд у блоці ціни («52 900 $ • 2 379 442 грн»).
#:
#: 🔴 **Це не курс і не наша конвертація.** `data-main-currency` — лише та
#: валюта, яку обрав продавець; у виміряній стрічці це USD у 70 карток із 70,
#: тоді як `data-currency="UAH"` стоїть теж у всіх 70. Тобто гривнева сума вже
#: є в розмітці, і брати її — це читання, а не перерахунок. Саме тому заборона
#: з докстрінга `matching.py` («курсу в клієнта немає й заводити його тут не
#: можна») цим **не** порушується: зовнішніх даних із власним часом життя ми не
#: заводимо, а беремо число, яке джерело надрукувало само.
#:
#: ⚠️ Роздільник тисяч — нерозривний пробіл (`\xa0`), а не звичайний.
_ALT_PRICE_RE: Final = re.compile(r'data-currency="([A-Z]{3})"[^>]*>\s*([\d\s ]+?)\s*<')
_SELLER_RE: Final = re.compile(r'data-user-id="(\d+)"')
_LOCATION_RE: Final = re.compile(
    r'<li class="item-char view-location js-location">.*?</i>\s*([^<]+?)\s*<', re.DOTALL
)
_DESCRIPTION_RE: Final = re.compile(
    r'<p class="descriptions-ticket">\s*<span>(.*?)</span>', re.DOTALL
)
_TAG_RE: Final = re.compile(r"<[^>]+>")
#: Блок фото картки. Межа звужується до `ticket-photo` навмисно: у картці є й
#: інші картинки (іконки, значки рівня продавця), і брати `<img>` по всій
#: секції означало б класти в базу логотипи.
_PHOTO_BLOCK_RE: Final = re.compile(
    r'<div\s+class="[^"]*\bticket-photo\b[^"]*">(.*?)</div>', re.DOTALL
)
#: Посилання на картинку всередині блока: `srcset` у `<source>` (webp) або
#: `src` у `<img>`. Обидва беруться в порядку розмітки — першим іде той формат,
#: який сайт сам вважає кращим.
_PHOTO_URL_RE: Final = re.compile(r'<(?:source|img)\b[^>]*?\bsrc(?:set)?="([^"]+)"[^>]*>')

#: Повний VIN у картці — окрема позначка `vin-code`.
#: ⚠️ **Не `label-vin`**: там лежить **затертий** номер (`WVGZZZCRxTDxxxx50`), і
#: тягнути його сюди безглуздо — `normalize_vin` його все одно відкине, як і має.
_VIN_RE: Final = re.compile(r'<span\s+class="[^"]*\bvin-code\b[^"]*">\s*([^<]+?)\s*</span>')

#: Ключ у `params[]` оголошення, під яким лежить рік випуску — діалект OLX.
#: Короткий, як `VIN_PARAM_KEY`: у тілі оголошення OLX ключі короткі
#: (`motor_year`), а `filter_float_motor_year` — це ім'я *фільтра пошуку*.
#: Переплутати їх означає мовчки не знайти рік ніколи.
YEAR_PARAM_KEY: Final = "motor_year"

#: Те саме для пробігу — ⚠️ **значення в тисячах кілометрів** (див. сам ключ у
#: `app/olx/models.py`). Ім'я реекспортується звідси, бо ним користуються і
#: `app/autoria/matching.py`, і тести цього модуля, а **визначене** воно в
#: діалекті OLX: той самий ключ читає зліпок оголошення (`parse_mileage_thou`),
#: і двох джерел істини для одного рядка бути не має.

#: Префікс ключа, під яким у `params[]` лежить та сама ціна в іншій валюті:
#: `price_UAH`, `price_USD`. Значення — число, як і в решти ключів тут.
#:
#: Навіщо окремий ключ, а не поле в `OfferPrice`: `Offer` — словник контракту,
#: спільний з OLX, і друга ціна є властивістю **цього** джерела. Той самий
#: аргумент, що для року й пробігу (див. `_raw`).
ALT_PRICE_PARAM_PREFIX: Final = "price_"

#: Рік випуску. Лежить окремим атрибутом у службовому `<div class="hide">`
#: картки — звідти, а не з назви: у назві він стоїть після міста й марки
#: («Iveco Daily 2021 в Тернополі»), і виколупувати його звідти регуляркою
#: означало б наткнутися на «Mercedes-Benz 210» чи «JCB 531-70».
_YEAR_RE: Final = re.compile(r'data-year="(\d{4})"')

#: Пробіг. Атрибута під нього немає — лише рядок характеристик
#: `<li class="item-char js-race">…258 тис. км</li>`. Беремо саме число перед
#: «тис», бо воно і є значенням у тих одиницях, у яких пробіг тримає OLX
#: (`motor_mileage_thou`), — переводити нікуди не треба.
#:
#: ⚠️ Форм рівно дві, і обидві є у фікстурі: «258 тис. км» і «1 тис. км».
#: Третя — «без пробігу» (нові авто) — числа не містить **навмисно**: писати
#: замість неї нуль означало б стверджувати виміряний нульовий пробіг там, де
#: сайт сказав лише «пробігу немає», і такий запис проходив би фільтр
#: «пробіг до 50 тис.» як справжній.
_MILEAGE_RE: Final = re.compile(
    r'<li[^>]*\bclass="[^"]*\bjs-race\b[^"]*"[^>]*>.*?([\d\s ]+?)\s*тис', re.DOTALL
)

#: Ознака того, що наступна сторінка існує. Стрічка малює її посиланням
#: «Вперед →» з класом `js-next`; на останній сторінці елемента немає.
_NEXT_RE: Final = re.compile(r'class="page-link js-next\b')

#: Хост, від якого добудовуються відносні посилання карток.
BASE_URL: Final = "https://auto.ria.com"


def parse_feed(html: str) -> tuple[list[Offer], bool]:
    """Сторінка стрічки → оголошення й ознака «є наступна».

    Кидає `AutoRiaParseError`, лише коли це **не стрічка взагалі**: сторінка без
    жодної секції `ticket-item` і без блока пагінації — це або капча, або
    редизайн, або чужий URL. Стрічка з нулем оголошень при цьому помилкою
    **не** є: «нічого не знайдено» — нормальна відповідь, і плутати її зі зламом
    не можна (та сама межа, що в `_undated_breakdown`).

    ⚠️ Картка **без дати** теж не помилка на цьому рівні: вона віддається з
    `created_time=None`, і рішення про те, чи це злам, ухвалює прохід. Тут ми
    лише чесно кажемо, що знайшли.
    """
    starts = [match.start() for match in _CARD_RE.finditer(html)]
    if not starts and 'id="pagination"' not in html and "searchResults" not in html:
        raise AutoRiaParseError(
            "Сторінка не схожа на стрічку AUTO.RIA: немає ані карток `ticket-item`, "
            f"ані блока результатів (перші 200 символів: {html[:200]!r})"
        )

    offers: list[Offer] = []
    bounds = [*starts, len(html)]
    for index, start in enumerate(starts):
        offer = _parse_card(html[start : bounds[index + 1]])
        if offer is not None:
            offers.append(offer)
    return offers, bool(_NEXT_RE.search(html))


def _parse_card(card: str) -> Offer | None:
    """Одна секція `ticket-item` → `Offer`, або `None`, якщо це не оголошення.

    `None` повертається мовчки рівно у двох випадках: id не числовий
    (клієнтський шаблон — див. докстрінг модуля) або немає посилання й назви,
    без яких оголошення безглузде. Обидва — не привід валити весь прохід.
    """
    id_match = _ID_RE.search(card)
    if id_match is None:
        # Шаблон-порожняк із `data-advertisement-id="{id}"`. Він є на кожній
        # сторінці, і сказати про нього в лог означало б попередження щопрохід.
        return None
    offer_id = int(id_match.group(1))

    url = _absolute(_first(_LINK_RE, card))
    title = _first(_TITLE_RE, card)
    if url is None or title is None:
        logger.warning("Картка AUTO.RIA %s без посилання або назви — пропущено", offer_id)
        return None

    price_match = _PRICE_RE.search(card)
    price = None
    if price_match is not None:
        price = _price(currency=price_match.group(1), amount=price_match.group(2))

    seller_match = _SELLER_RE.search(card)
    city = _first(_LOCATION_RE, card)
    description = _text(_first(_DESCRIPTION_RE, card) or "")

    return Offer(
        id=offer_id,
        url=url,
        title=unescape(title),
        description_html=description,
        description=description,
        # 🔴 Порядок цих двох рядків — усе, заради чого написаний модуль.
        created_time=parse_kyiv_datetime(_first(_ADD_DATE_RE, card)),
        last_refresh_time=parse_kyiv_datetime(_first(_UPDATE_DATE_RE, card)),
        status="active",
        seller_id=int(seller_match.group(1)) if seller_match is not None else None,
        location=_location(city),
        photos=_photos(card),
        price=price,
        raw=_raw(offer_id, card),
    )


def _photos(card: str) -> tuple[OfferPhoto, ...]:
    """Картинки картки → `OfferPhoto`, у порядку розмітки й без повторів.

    URL кладеться **як є**: у посиланнях AUTO.RIA плейсхолдерів розміру немає,
    а `render_photo_url` (`app/dedup/fetcher.py`) — чиста заміна підрядків, тож
    рядок без `{width}` доїжджає до CDN незміненим. Добудовувати розмір самим
    означало б вигадати URL, якого сайт не давав.

    🔴 Відсівається все, що не є абсолютним `http(s)`-посиланням: шаблонні
    `{webpSrc}` із клієнтської картки, `data:`-URI та порожнеча. Записаний у
    `listing_photos` плейсхолдер не «не спрацював би» — він крутився б у черзі
    хешування до вичерпання спроб, щоразу пишучи `phash_error`.

    Повтори прибираються за тим самим рядком URL: `<picture>` часто несе ту
    саму картинку двічі (webp у `<source>`, jpg у `<img>`) — це два різні
    посилання й два законні фото, а от однакові дублікати позицію займати не
    мають (`_sync_photos` тримає `position` унікальним).
    """
    block = _PHOTO_BLOCK_RE.search(card)
    if block is None:
        return ()

    photos: list[OfferPhoto] = []
    seen: set[str] = set()
    for match in _PHOTO_URL_RE.finditer(block.group(1)):
        # `srcset` може нести список «URL дескриптор, URL дескриптор» — беремо
        # перший кандидат, решта відрізняються лише щільністю пікселів.
        url = unescape(match.group(1)).split(",")[0].strip().split(" ")[0]
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        photos.append(OfferPhoto(link_template=url))
    return tuple(photos)


def _raw(offer_id: int, card: str) -> dict[str, object]:
    """`Offer.raw` для картки AUTO.RIA — id, VIN, рік і пробіг у діалекті OLX.

    Форма `params` тут не примха, а єдиний спосіб дійти до читача: звіт про авто
    бере VIN рівно як `parse_vin(listing.raw["params"])`, і заводити другий шлях
    заборонено (докстрінг модуля). Тому список записів із ключами діалекту OLX —
    рівно те, що вміє розібрати `app/olx/models.py`.

    Ключа немає взагалі, коли VIN у картці відсутній **або** затертий: обидва
    випадки означають «повного VIN у нас немає», і `parse_vin` читає це як
    «продавець не вказав». Підставляти замість нього маску не можна — `raw_vin`
    віддав би її звіту як «вказано сміття», а це вже інше твердження.

    🔴 **Рік і пробіг тут — через те саме вушко, і з тієї ж причини.** Їх читає
    відсів `app/autoria/matching.py`: стрічка не вміє фільтрувати сама, тож рік
    і пробіг доводиться звіряти в нас, а звіряти їх нема з чим, якщо вони не
    доїхали з картки. Власних полів в `Offer` під них не заводимо — `Offer` це
    словник контракту, спільний з OLX, і роздувати його заради одного джерела
    означало б платити другому джерелу першим. Ключі короткі (`motor_year`,
    `motor_mileage_thou`) — саме такі вони в тілі оголошення OLX; довгі
    `filter_float_*` належать простору **фільтрів пошуку**, і переплутати їх
    означає мовчки не знайти ознаку ніколи (та сама пастка, що з
    `VIN_PARAM_KEY`).

    ⚠️ **Пробіг лягає в тисячах кілометрів, без переведення.** Так його тримає
    і OLX (`motor_mileage_thou`, «116 тис.км.»), і сама картка («258 тис. км»).
    Помилка тут коштує рівно тисячу разів.

    📌 Значення — **числа, а не рядки з одиницями.** OLX у власних `params`
    пише прозою («116 тис.км.», «2007 » із хвостовим пробілом), але ми пишемо
    сюди самі, і віддавати читачеві рядок, який йому однаково доведеться
    розбирати, немає жодної причини.
    """
    raw: dict[str, object] = {"id": offer_id}
    params: list[dict[str, object]] = []

    vin = normalize_vin(_first(_VIN_RE, card))
    if vin is not None:
        params.append({"key": VIN_PARAM_KEY, "value": vin})

    year = _int(_first(_YEAR_RE, card))
    if year is not None:
        params.append({"key": YEAR_PARAM_KEY, "value": year})

    mileage = _int(_first(_MILEAGE_RE, card))
    if mileage is not None:
        params.append({"key": MILEAGE_PARAM_KEY, "value": mileage})

    for currency, amount in _alt_prices(card).items():
        params.append({"key": f"{ALT_PRICE_PARAM_PREFIX}{currency}", "value": amount})

    if params:
        raw["params"] = params
    return raw


def _int(value: str | None) -> int | None:
    """Число з розмітки, де розряди розділені пробілами («1 052 095»).

    Нерозривний пробіл (`\\xa0`) у стрічці трапляється так само часто, як
    звичайний, тож чистимо обидва. Усе, що після цього не є цілим числом, —
    `None`: це «ознаки немає», і саме так її прочитає відсів.
    """
    if value is None:
        return None
    digits = value.replace("\xa0", "").replace(" ", "").strip()
    return int(digits) if digits.isdigit() else None


def parse_kyiv_datetime(value: str | None) -> datetime | None:
    """`"2026-09-03 18:10:07"` (київський місцевий) → aware `datetime` в UTC.

    Пояс проставляється тут і ніде більше. Повертає `None` на всьому, що не
    розібралося, — саме `None` доносить до `_is_fresh` і `_undated_breakdown`
    правду «часу публікації немає», і підміняти його `datetime.now()` не можна
    ні за яких обставин: це перетворило б тиху сліпоту на шквал фальшивих
    сповіщень.
    """
    if not value:
        return None
    try:
        # Наївний навмисно: пояс проставляється рядком нижче, і зробити це
        # мусить саме цей модуль — у джерелі зсуву немає.
        naive = datetime.strptime(value.strip(), _DATE_FORMAT)
    except ValueError:
        logger.warning("Не вдалося розібрати дату AUTO.RIA: %r", value[:40])
        return None
    # `fold=0` явно: у неоднозначну годину жовтневого переходу це літній час,
    # тобто **раніша** з двох UTC-міток. Обґрунтування — докстрінг модуля.
    return naive.replace(tzinfo=KYIV, fold=0).astimezone(UTC)


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return match.group(1) if match is not None else None


def _absolute(href: str | None) -> str | None:
    if not href:
        return None
    return href if href.startswith("http") else f"{BASE_URL}{href}"


def _text(html: str) -> str:
    """Обрізаний опис із картки → плаский текст."""
    return unescape(_TAG_RE.sub(" ", html)).strip()


def _alt_prices(card: str) -> dict[str, int]:
    """Ціни картки в усіх валютах, які джерело надрукувало само: `{"UAH": …}`.

    Блок ціни AUTO.RIA показує одну й ту саму суму двічі — у валюті продавця й
    у гривні («52 900 $ • 2 379 442 грн»), кожну у своєму
    `<span data-currency="…">`. Беремо всі, включно з основною: так відсіву не
    треба знати, яка з них «головна», — він просто питає про потрібну йому.

    ⚠️ Числа у розмітці розділені **нерозривним** пробілом, тому чистимо і
    його, і звичайний. Нечислове значення пропускаємо мовчки: друга ціна —
    зручність, а не контракт, і картку через неї втрачати не можна.

    📌 При повторі валюти лишається **перше** входження: воно й стоїть у
    видимому блоці ціни, а далі в картці трапляються службові повтори.

    ⚠️ **`int`, а не `Decimal`** — як рік і пробіг поруч. Ці числа їдуть у
    `listings.raw`, тобто в JSONB, а `Decimal` туди не серіалізується
    (`TypeError: Object of type Decimal is not JSON serializable`). Копійок у
    цінниках стрічки немає — вони цілі до гривні.
    """
    prices: dict[str, int] = {}
    for match in _ALT_PRICE_RE.finditer(card):
        currency = match.group(1).upper()
        if currency in prices:
            continue
        digits = match.group(2).replace("\xa0", "").replace(" ", "")
        try:
            prices[currency] = int(digits)
        except ValueError:
            continue
    return prices


def _price(*, currency: str, amount: str) -> OfferPrice | None:
    try:
        value = Decimal(amount)
    except (InvalidOperation, ValueError):
        return None
    return OfferPrice(value=value, currency=currency.upper()[:3] or None)


def _location(city: str | None) -> OfferLocation:
    # Гео-id AUTO.RIA у стрічці немає, а чужі id тут були б гірші за їх
    # відсутність: дедуплікація порівнює саме id (`app/dedup/signals.py`), і
    # число з нумерації іншого сайта означало б «збіглися лічильники», а не «те
    # саме місто». Лишається сама назва — її досить і для сповіщення, і для
    # нормалізованої адреси.
    return OfferLocation(city_name=unescape(city) if city else None)
