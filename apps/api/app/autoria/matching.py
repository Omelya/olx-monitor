"""Відсів карток AUTO.RIA на нашому боці — друга лінія після пошуку.

🔴 **Історія, без якої цей модуль не зрозуміти.** Донедавна друге джерело
читало «класичну» стрічку `/uk/car/used/`, яка не приймала **жодного** фільтра
(вимір #980: 12 кандидатів на 32 запитах, ігнорувався навіть `q`), і цей модуль
був єдиним фільтром. Він знав ціну, рік, пробіг і текст запиту — але **не марку
й модель**: у фільтрах із `category_id` марки й `filter_enum_model` тексту
запиту немає, тож фільтр «Audi A3» пропускав будь-яке авто потрібного року.
Саме з цієї скарги й почалась задача 16.12.2026.

**Тепер основний фільтр — на боці джерела.** Клієнт ходить у `/uk/search/` з
id марки й моделі, роком, ціною в USD, пробігом і розмитненням
(`app/autoria/client.py`, `build_query`; id — `app/autoria/catalog.py`). Цей
модуль лишився страховкою:

* **марка й модель** — за посиланням картки (`catalog_matches`): ловить чуже,
  якщо джерело колись проігнорує параметр;
* **те, чого пошук не приймає**: ціна не в USD, текст запиту;
* **те саме, що вже звужено**, — рік, пробіг, ціна в USD — перевіряється
  вдруге свідомо: перевірка дешева, а розходження з пошуком означає зміну на
  боці джерела, і краще відсіяти, ніж надіслати.

──────────────────── 🔴 напрямок помилки: немає ознаки → не збіг ────────────────────

**Якщо в картці немає ознаки, за якою ми фільтруємо, картка відсівається.**
Немає ціни, а у фільтрі є `price_to` — не збіг. Немає року, а у фільтрі є рік
від — не збіг. Не «пропустимо про всяк випадок».

Причина та сама, що в решті проєкту (`_is_fresh`, `parse_kyiv_datetime`,
`_autoria_suits_filter`): **ціна помилки несиметрична.** Не надіслане
сповіщення — це затримка; надіслане чуже — це саме той біль, від якого продукт
позбавляє, і саме та скарга, з якої почалась ця задача. Тож із двох способів
помилитися обираємо той, що дешевший, і обираємо його однаково всюди.

⚠️ **Валюти не конвертуються — і це лишилось правдою.** Порівнювати 57000 EUR
із межею 60000 USD як числа не можна; курсу в клієнта немає й заводити його тут
не можна: курс — це зовнішні дані з власним часом життя, а не константа.
Зіставляються лише **однойменні** числа.

📌 **Але саме джерело оцінює картку двічі, і це не курс.** У блоці ціни
AUTO.RIA друкує ту саму суму у валюті продавця й у гривні
(«52 900 $ • 2 379 442 грн»); обидві доїжджають у `raw["params"]` під
`price_<КОД>` (`app/autoria/parsing.py`). Тому фільтр у гривні питає картку про
її гривневу ціну — це читання надрукованого, а не наш перерахунок. Немає в
картці потрібної валюти — не збіг, як і було.

🔴 **Валюта «будь-яка» у фільтрі — це намір, а не брак відомостей** (задача
#1057). У формі це типовий і найчастіший стан, і читати його як «не можу
порівняти» означало відсівати геть усе: вимір на живій стрічці давав 0/70 за
будь-якої межі, зокрема й за завідомо нескінченної. Тепер це «підходить, якщо
сума вкладається хоч в одній із валют, у яких картка сама себе оцінила».

──────────────────── що зіставляється, а що ні ────────────────────

Зіставляється рівно те, що є **і** в `FilterParams`, **і** в картці, без
вгадування посередині:

* марка й модель (`category_id` + `filter_enum_model`) ← ім'я файла посилання
  картки (`catalog_matches`);
* `price_from` / `price_to` + `currency` ← `price` картки (`{"USD": …,
  "UAH": …}`): основна валюта в `Offer.price`, усі — у `raw["params"]` під
  `price_<КОД>`;
* `filter_float_motor_year:from` / `:to` ← рік із назви картки («Audi A3
  2016»), тобто `raw["params"]` під ключем `motor_year`;
* `filter_float_motor_mileage_thou:from` / `:to` ← рядок характеристик
  («88 тис. км»), тобто `raw["params"]` під `motor_mileage_thou`;
* `query` ← `Offer.title`: у назві картки стоять марка, модель і рік.

**І більше нічого.** `region_id` / `city_id` — це id **таксономії OLX**, а в
картці стоїть назва міста українською; зіставити їх можна тільки через
довідник відповідностей, якого в нас немає, і вгадане місто гірше за
невідфільтроване. `filter_enum_*` (`fuel_type`, `transmission_type`, `car_body`)
— чужа номенклатура з чужими ключами: у картці «Дизель, 2.3 л.» прозою, у
фільтрі — enum-ключ OLX, і таблиці перекладу між ними ніхто не вимірював.
`state` («новий/вживаний») теж ні — пошук і так ведеться по вживаних
(`search_type=1`).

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

from app.autoria.catalog import CatalogIds
from app.autoria.parsing import ALT_PRICE_PARAM_PREFIX, YEAR_PARAM_KEY
from app.olx.models import MILEAGE_PARAM_KEY, Offer
from app.schemas.filter import FilterParams
from app.services.listings import normalize_text

logger = logging.getLogger(__name__)

#: Імена категорійних фільтрів OLX, які ми вміємо зіставити з карткою.
#: `FilterParams` тримає їх у `model_extra` (схема дозволяє `extra`), бо це
#: фільтри конкретної категорії, і перелічити їх у схемі неможливо —
#: див. докстрінг `app/schemas/filter.py`.
YEAR_FILTER_KEY: Final = "filter_float_motor_year"
MILEAGE_FILTER_KEY: Final = "filter_float_motor_mileage_thou"


def apply_filter(
    offers: Sequence[Offer], params: FilterParams, *, catalog: CatalogIds | None = None
) -> list[Offer]:
    """Лишити з видачі пошуку те, що справді підходить під умови фільтра.

    Порядок зберігається — він у видачі змістовний (найсвіжіше згори), і
    `FilterPoller._fetch` на ньому стоїть (`page.oldest_offer`).

    `catalog` — розв'язані марка й моделі фільтра; `None` — не перевіряти їх
    (так поводиться виклик без каталогу, наприклад у тестах ціни).
    """
    kept = [offer for offer in offers if catalog_matches(offer, catalog) and matches(offer, params)]
    if len(kept) != len(offers):
        logger.debug(
            "AUTO.RIA: з видачі лишилось %s з %s карток — решта не підходить під фільтр",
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


def catalog_matches(offer: Offer, catalog: CatalogIds | None) -> bool:
    """Чи картка тієї марки й моделі, яку шукає фільтр, — за її посиланням.

    Пошук уже звужений id-шниками (`app/autoria/client.py`), тож це **друга
    лінія**, а не основний фільтр: вона ловить ситуацію, коли джерело віддало
    чуже (зміна параметрів, промо-вставка іншої марки). Перевіряється ім'я
    файла посилання — AUTO.RIA пише туди ті самі slug-и, що й у каталозі:
    `/uk/auto_audi_a3_40507397.html`.

    ⚠️ Як slug із дефісом (`mercedes-benz`) потрапляє в посилання, не виміряно,
    тож приймаються обидва написання — з дефісом і з підкресленням.

    Без марки у фільтрі (корінь «Легкові») — завжди `True`.
    """
    if catalog is None or catalog.brand is None:
        return True
    name = offer.url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1].lower()
    brands = _slug_variants(catalog.brand.brand_slug)
    if not catalog.models:
        return any(name.startswith(f"auto_{brand}_") for brand in brands)
    return any(
        name.startswith(f"auto_{brand}_{model}_")
        for brand in brands
        for entry in catalog.models
        if entry.model_slug
        for model in _slug_variants(entry.model_slug)
    )


def _slug_variants(slug: str) -> tuple[str, ...]:
    slug = slug.lower()
    return tuple(dict.fromkeys((slug, slug.replace("-", "_"))))


def _price_matches(offer: Offer, params: FilterParams) -> bool:
    """Ціна картки проти `price_from` / `price_to` — і обов'язково проти валюти.

    🔴 Три причини сказати «не збіг», і кожна з них — саме «не збіг», а не
    «пропустити»:

    * ціни в картці немає взагалі («договірна» — у стрічці таке буває);
    * у ціни немає валюти — порівнювати число невідомо в чому не можна;
    * валюта картки не та, що у фільтрі, — конвертації тут немає й не буде
      (докстрінг модуля).

    ⚠️ Валюта фільтра, якої немає, — це **«будь-яка», а не «не можу
    порівняти»**, і це виправлення задачі #1057. У формі фільтра валюта — це
    список, у якому **першим і типовим** стоїть пункт «будь-яка», а порожнє
    значення форма з `params` просто прибирає (`apps/web/src/lib/filters/
    params.ts`, `formFieldsToParams`). Тобто «немає валюти» — це не брак
    відомостей, а **прямо висловлений намір людини**, і найчастіший стан
    фільтра взагалі.

    Попередня редакція читала цей стан як «не можу порівняти» й відсівала
    **всі** картки до одної: вимір на живій стрічці (70 карток, 3 сторінки)
    давав 0/70 за будь-якої межі — навіть за `price_to=1 000 000`, де
    правильна відповідь «усі 70». Це й було причиною «джерело ввімкнене, а
    оголошень немає»: перше джерело валюту ігнорує (`app/olx/params.py`), тож
    той самий фільтр в OLX працював, а в AUTO.RIA мовчав.

    🔴 **Конвертації тут як не було, так і немає.** Коли валюта у фільтрі
    задана, а в картці інша, ми не перераховуємо — ми питаємо картку про ціну
    **саме в цій валюті**: AUTO.RIA друкує суму і в валюті продавця, і в
    гривні, і обидві доїжджають у `raw["params"]`
    (`ALT_PRICE_PARAM_PREFIX`). Немає там потрібної валюти — не збіг, як і
    раніше.
    """
    low, high = params.price_from, params.price_to
    if low is None and high is None:
        return True

    bounds = (_as_decimal(low), _as_decimal(high))
    wanted = str(params.currency).upper() if params.currency else None

    if wanted is None:
        # «Будь-яка»: збіг, якщо сума підходить хоч в одній із валют, у яких
        # картка сама себе оцінила. Порівнюємо лише однойменні числа — саме
        # тому це не конвертація.
        return any(_range_matches(value, bounds) for value in _offer_prices(offer).values())

    value = _offer_prices(offer).get(wanted)
    return _range_matches(value, bounds) if value is not None else False


def _offer_prices(offer: Offer) -> dict[str, Decimal]:
    """Усі ціни картки за валютами: `{"USD": …, "UAH": …}`.

    Дві криниці, і обидві — з самої картки, без жодного перерахунку з нашого
    боку: основна ціна (`Offer.price`, тобто `data-main-*`) і ті самі гроші в
    інших валютах, надруковані поряд і розібрані в `raw["params"]` під
    `price_<КОД>` (`app/autoria/parsing.py`).

    Основна має перевагу при збігу кодів: вона й є те число, яке джерело
    вважає ціною.

    Порожній словник — картка без ціни («договірна»). Для фільтра з межею це
    «не збіг», за напрямком помилки з докстрінга модуля.
    """
    prices: dict[str, Decimal] = {}

    params = offer.raw.get("params")
    if isinstance(params, Sequence) and not isinstance(params, (str, bytes)):
        for param in params:
            if not isinstance(param, dict):
                continue
            key = param.get("key")
            if not isinstance(key, str) or not key.startswith(ALT_PRICE_PARAM_PREFIX):
                continue
            value = _as_decimal(param.get("value"))
            if value is not None:
                prices[key[len(ALT_PRICE_PARAM_PREFIX) :].upper()] = value

    price = offer.price
    if price is not None and price.value is not None and price.currency:
        prices[price.currency.upper()] = price.value
    return prices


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
