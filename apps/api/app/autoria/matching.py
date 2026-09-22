"""Відсів карток AUTO.RIA на нашому боці — бо на своєму джерело його не робить.

🔴 **Навіщо цей модуль узагалі існує.** Стрічка `/uk/car/used/` **не приймає
жодного фільтра через query-параметри.** Це не здогад і не обережність: вимір
задачі #980 пройшов 32 запити диференційним методом із двома контролями й
перевірив 12 кандидатів — ціна від/до, рік від/до, пробіг, марка, категорія,
сортування. Усі до одного віддали **ту саму вибірку**, що й базова стрічка без
параметрів. Єдиний параметр, який справді щось змінює, — `page`.

Найдорожче з того виміру: **`q` ігнорується теж.** Саме той `q`, який клієнт
слав до цієї задачі. `q=skoda octavia` не повертав жодної Skoda і давав
результат, ідентичний запиту `q=zzzqqq неіснуючий запит`. Тобто друге джерело
приносило фільтру «Skoda до $5000» **загальну стрічку вживаних авто** — будь-яке
свіже авто будь-якої марки за будь-які гроші. Людина отримувала сповіщення про
чужий товар, і це рівно те, від чого продукт має рятувати.

Полагодити це на боці джерела неможливо — воно так влаштоване. Лишається
єдиний чесний шлях: **брати те, що дала стрічка, і відсівати самим.** Жодного
зайвого запиту це не коштує: усе, за чим ми фільтруємо, уже лежить у картці й
уже розібране в `Offer` (`app/autoria/parsing.py`).

──────────────────────── чесна ціна цього відсіву ────────────────────────

⚠️ **Це фільтр по верхівці стрічки, а не пошук по всій базі AUTO.RIA.** Різниця
принципова, і ховати її не можна. Стрічка віддає найсвіжіші оголошення **всіх**
марок підряд; ми читаємо з неї кілька перших сторінок (`DEFAULT_MAX_PAGES`) і
лишаємо ті, що підходять. Якщо за прохід у верхівку не потрапило жодної Skoda —
власник фільтра «Skoda» не отримає нічого, і це **правильна** відповідь, а не
збій. Але означає вона «серед найсвіжіших Skoda не було», а не «Skoda на
AUTO.RIA немає».

Для того, заради чого друге джерело й заводилось, — упіймати свіже оголошення
швидко (§12.2) — цього досить: у верхівці стрічки лежить рівно те, що щойно
з'явилось. Для «знайти все» — ні, і сюди це ніколи не треба дописувати: «все»
живе за `/uk/search/`, а там немає точного часу публікації (§2.5.2), тобто немає
відсічки свіжості, тобто немає продукту.

──────────────────── 🔴 напрямок помилки: немає ознаки → не збіг ────────────────────

**Якщо в картці немає ознаки, за якою ми фільтруємо, картка відсівається.**
Немає ціни, а у фільтрі є `price_to` — не збіг. Немає року, а у фільтрі є рік
від — не збіг. Не «пропустимо про всяк випадок».

Причина та сама, що в решті проєкту (`_is_fresh`, `parse_kyiv_datetime`,
`_autoria_suits_filter`): **ціна помилки несиметрична.** Не надіслане
сповіщення — це затримка; надіслане чуже — це саме той біль, від якого продукт
позбавляє, і саме та скарга, з якої почалась ця задача. Тож із двох способів
помилитися обираємо той, що дешевший, і обираємо його однаково всюди.

⚠️ **Валюти не конвертуються.** `OfferPrice` несе `currency`, стрічка дає
`data-main-currency`, і в тій самій стрічці поряд лежать USD, EUR і UAH.
Порівнювати 57000 EUR із межею 60000 USD як числа не можна — це не «приблизно
те саме», це інша відповідь. Курсу в клієнта немає й заводити його тут не
можна: курс — це зовнішні дані з власним часом життя, а не константа. Тому
різні валюти — **не збіг**, за тим самим правилом напрямку помилки.

──────────────────── що зіставляється, а що ні ────────────────────

Зіставляється рівно те, що є **і** в `FilterParams`, **і** в картці, без
вгадування посередині:

* `price_from` / `price_to` + `currency` ← `data-main-price` і
  `data-main-currency` картки, тобто `Offer.price`;
* `filter_float_motor_year:from` / `:to` ← `data-year`, тобто
  `raw["params"]` під ключем `motor_year`;
* `filter_float_motor_mileage_thou:from` / `:to` ← рядок характеристик
  `<li class="js-race">`, тобто `raw["params"]` під `motor_mileage_thou`;
* `query` ← `Offer.title`: у назві картки стоять марка, модель і рік.

**І більше нічого.** `region_id` / `city_id` — це id **таксономії OLX**, а в
картці стоїть назва міста українською; зіставити їх можна тільки через
довідник відповідностей, якого в нас немає, і вгадане місто гірше за
невідфільтроване. `filter_enum_*` (`fuel_type`, `transmission_type`, `car_body`)
— чужа номенклатура з чужими ключами: у картці «Дизель, 2.3 л.» прозою, у
фільтрі — enum-ключ OLX, і таблиці перекладу між ними ніхто не вимірював.
`state` («новий/вживаний») теж ні: стрічка `/uk/car/used/` уже вживана за
визначенням, але промо-слоти нових авто в ній трапляються, а `data-state-id`
означає область, а не стан.

📌 Три надійні умови краще за десять припущених. Додавати сюди нову умову можна
**лише** з виміром під нею — тим самим способом, яким #980 виміряла параметри.

📌 **Виключних слів тут немає, і це не пропуск.** Їх застосовує
`FilterPoller._drop_excluded` — один раз, для обох джерел
(`app/services/polling.py`). Другий відсів тими самими словами тут був би
дублем, який рано чи пізно розійдеться з першим.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from app.autoria.parsing import MILEAGE_PARAM_KEY, YEAR_PARAM_KEY
from app.olx.models import Offer
from app.schemas.filter import FilterParams
from app.services.listings import normalize_text

logger = logging.getLogger(__name__)

#: Імена категорійних фільтрів OLX, які ми вміємо зіставити з карткою.
#: `FilterParams` тримає їх у `model_extra` (схема дозволяє `extra`), бо це
#: фільтри конкретної категорії, і перелічити їх у схемі неможливо —
#: див. докстрінг `app/schemas/filter.py`.
YEAR_FILTER_KEY: Final = "filter_float_motor_year"
MILEAGE_FILTER_KEY: Final = "filter_float_motor_mileage_thou"


def apply_filter(offers: Sequence[Offer], params: FilterParams) -> list[Offer]:
    """Лишити з видачі стрічки те, що справді підходить під умови фільтра.

    Порядок зберігається — він у стрічці змістовний (найсвіжіше згори), і
    `FilterPoller._fetch` на ньому стоїть (`page.oldest_offer`).

    Лог на рівні `debug`: прохід другого джерела відсіває більшість карток
    **завжди** — стрічка одна на всі марки, — тож `info` тут перетворив би лог
    воркера на суцільний шум. Це нормальна робота, а не подія.
    """
    kept = [offer for offer in offers if matches(offer, params)]
    if len(kept) != len(offers):
        logger.debug(
            "AUTO.RIA: зі стрічки лишилось %s з %s карток — решта не підходить під фільтр",
            len(kept),
            len(offers),
        )
    return kept


def matches(offer: Offer, params: FilterParams) -> bool:
    """Чи підходить картка стрічки під умови фільтра.

    `True` для фільтра без жодної зіставної умови — і це не діра. Фільтр
    «категорія 108, без тексту й без цін» означає «усі легкові авто», і саме
    їх стрічка й віддає; вирізати за цим усе підряд означало б зламати
    правильний фільтр. Ворота за категорією при цьому вже пройдені раніше й не
    тут (`_autoria_suits_filter`, `app/tasks/polling.py`) — сюди не-авто просто
    не доходить.
    """
    return (
        _price_matches(offer, params)
        and _range_matches(_param_decimal(offer, YEAR_PARAM_KEY), _range(params, YEAR_FILTER_KEY))
        and _range_matches(
            _param_decimal(offer, MILEAGE_PARAM_KEY), _range(params, MILEAGE_FILTER_KEY)
        )
        and _query_matches(offer, params.query)
    )


def _price_matches(offer: Offer, params: FilterParams) -> bool:
    """Ціна картки проти `price_from` / `price_to` — і обов'язково проти валюти.

    🔴 Три причини сказати «не збіг», і кожна з них — саме «не збіг», а не
    «пропустити»:

    * ціни в картці немає взагалі («договірна» — у стрічці таке буває);
    * у ціни немає валюти — порівнювати число невідомо в чому не можна;
    * валюта картки не та, що у фільтрі, — конвертації тут немає й не буде
      (докстрінг модуля).

    ⚠️ Валюта фільтра, якої немає (`currency=None`), — це **не** «будь-яка».
    Але й вимагати її, коли межі не задані, безглуздо: без `price_from`/
    `price_to` порівнювати нічого, тож і валюта ні до чого. Тому валюта
    звіряється рівно тоді, коли є хоч одна межа, і тоді її відсутність у
    фільтрі означає «не можу порівняти» → не збіг.
    """
    low, high = params.price_from, params.price_to
    if low is None and high is None:
        return True

    price = offer.price
    if price is None or price.value is None or not price.currency:
        return False
    if not params.currency or price.currency.upper() != str(params.currency).upper():
        return False
    return _range_matches(price.value, (_as_decimal(low), _as_decimal(high)))


def _query_matches(offer: Offer, query: str | None) -> bool:
    """Усі слова запиту мають бути в назві картки — як цілі токени.

    Нормалізація та сама, що в `matched_exclusion` і в
    `listings.description_normalized` (`normalize_text`): другий діалект
    порівняння тексту в проєкті був би не спрощенням, а тихим розходженням.
    Обгортка пробілами й дає межу токена — «skoda» не має збігатися зі «skodas»
    так само, як «ігри» не збігаються з «тигри».

    Шукаємо **лише в назві**, і це навмисно: у назві картки AUTO.RIA стоять
    рівно марка, модель і рік («Iveco Daily 2021 в Тернополі»), тобто те, за
    чим людина й шукає авто. Опис у картці обрізаний самим сайтом і повен
    продавецької прози — «продам як у BMW» зробило б із запиту «bmw» збіг,
    якого немає.

    ⚠️ `and`, а не `or`: «skoda octavia» означає Skoda Octavia, а не «будь-яка
    Skoda або будь-яка Octavia». Напрямок помилки той самий — вужче краще.

    Порожній запит не звужує нічого: це фільтр за категорією, і він законний.
    """
    needles = normalize_text(query)
    if needles is None:
        return True
    haystack = normalize_text(offer.title)
    if haystack is None:
        return False
    padded = f" {haystack} "
    return all(f" {word} " in padded for word in needles.split())


def _range(params: FilterParams, name: str) -> tuple[Decimal | None, Decimal | None]:
    """Межі категорійного фільтра OLX `name:from` / `name:to` з `model_extra`.

    Ключі саме з двокрапкою — це сирий діалект OLX, і в `FilterParams` вони
    лежать як є (`extra="allow"`), бо як поля схеми їх не опишеш: набір
    фільтрів залежить від категорії. Значення може прийти і числом, і рядком
    (JSONB не зобов'язаний тримати тип) — обидва приймаються, сміття дає `None`,
    тобто «межі немає».
    """
    extra = params.model_extra or {}
    return _as_decimal(extra.get(f"{name}:from")), _as_decimal(extra.get(f"{name}:to"))


def _range_matches(value: Decimal | None, bounds: tuple[Decimal | None, Decimal | None]) -> bool:
    """Число проти пари меж; межі включні, як і в OLX.

    🔴 `value is None` при заданій межі — **не збіг** (напрямок помилки,
    докстрінг модуля). Без меж повертається `True` навіть для `None`: якщо ми
    цим не фільтруємо, відсутність ознаки нікого не обходить.
    """
    low, high = bounds
    if low is None and high is None:
        return True
    if value is None:
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def _param_decimal(offer: Offer, key: str) -> Decimal | None:
    """Числове значення з `offer.raw["params"]` за коротким ключем OLX.

    Читається саме звідти, бо саме туди `app/autoria/parsing.py` кладе рік і
    пробіг — у діалекті OLX, тим самим шляхом, що й VIN. Власних полів під них
    в `Offer` немає й заводити їх заради одного джерела не можна: `Offer` — це
    словник контракту, спільний для обох.
    """
    params = offer.raw.get("params")
    if not isinstance(params, Sequence) or isinstance(params, (str, bytes)):
        return None
    for param in params:
        if isinstance(param, dict) and param.get("key") == key:
            return _as_decimal(param.get("value"))
    return None


def _as_decimal(value: Any) -> Decimal | None:
    """Будь-що → `Decimal`, або `None`, якщо це не число.

    `bool` відсікається окремо: у Python він підклас `int`, і `Decimal(True)`
    дало б одиницю замість чесного «це не число».
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, ArithmeticError):
        return None
