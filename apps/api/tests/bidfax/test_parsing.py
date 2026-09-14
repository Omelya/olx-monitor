"""Розбір сторінки лоту bidfax: одиниця пробігу, адреса як дане, і жодного фото.

🔴 **Що ці тести доводять, а що ні.** Більшість фікстур тут **синтетичні** —
реконструйовані за форматом адреси (§2.5.8 п. 3) та переліком полів, які
показують агрегатори (§2.5.8 п. 1), бо доти живої розмітки не бачив ніхто.
Подробиці — `fixtures/README.md`.

✅ **Одна фікстура жива** — `lot-real-39160062` (задача #936): справжня сторінка,
знята патченим браузером. Саме вона доводить **сумісність із bidfax**; синтетика
доводить лише те, що парсер розбирає нашу реконструкцію, зате покриває крайні
випадки, яких на живій сторінці немає. Обидва набори потрібні, і жоден не
замінює другий.

Тому головна вага тут не на «поле `make` дорівнює TESLA», а на рішеннях, які
лишаються чинними за будь-якої розмітки:

1. **одиниця пробігу не губиться** — милі, кілометри й відсутня одиниця
   розрізняються, і остання не підмінюється здогадом;
2. **адреса лоту — дане, а не обчислення** (§2.5.8 п. 3);
3. **фото не витікають** у структуру, хоч у фікстурі `<img>` і є;
4. **не-лот дає гучну помилку**, а не мовчазний порожній результат;
5. **невалідний VIN — окремий діагноз**, і рядок у сховище не йде.
"""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.bidfax import AuctionLotData, BidfaxParseError, BidfaxVinError, parse_lot_page, parsing
from app.models import OdometerUnit

#: Той самий лот, на якому §2.5.8 п. 3 виміряла формат адреси.
TESLA_VIN = "5YJSA1E47LF415653"
TESLA_URL = (
    "https://bidfax.info/tesla/model-s/25493205-tesla-model-s-2020-blue-vin-5yjsa1e47lf415653.html"
)

#: Audi Q5 з §2.5.8 п. 5 — німецький WMI `W` і лот на аукціоні США.
AUDI_VIN = "WA1CFAFP9DA070855"


# ───────────────── 1. 🔴 одиниця пробігу не губиться ──────────────────


def test_miles_stay_miles(lot_full: str) -> None:
    """🔴 Головний тест файла: милі прочитані саме як милі.

    Ціна помилки виміряна в докстрінгу `OdometerUnit`: 45 000 миль, показані
    як кілометри, — це брехня в 1,6 раза (насправді 72 400 км), і побачити її
    в самих даних неможливо, бо обидва числа однаково правдоподібні.
    """
    data = parse_lot_page(lot_full)
    assert data.odometer_value == 45_000
    assert data.odometer_unit is OdometerUnit.MI


def test_kilometres_stay_kilometres(lot_km: str) -> None:
    """Канадський лот: 180 000 км лишаються кілометрами.

    Пара до попереднього тесту — і разом вони показують, що одиниця справді
    **читається**, а не проставляється однаковою константою.
    """
    data = parse_lot_page(lot_km)
    assert data.odometer_value == 180_000
    assert data.odometer_unit is OdometerUnit.KM


def test_odometer_without_a_unit_is_not_guessed(lot_no_unit: str) -> None:
    """🔴 Число без одиниці → `None`, а **не** «мабуть милі».

    Аукціони американські, тож здогад «милі» був би правильним здебільшого — і
    саме тому небезпечним: домислена одиниця виглядає в базі точно так само, як
    прочитана, і перевірити її потім уже нічим.
    """
    data = parse_lot_page(lot_no_unit)
    assert data.odometer_value == 93_212
    assert data.odometer_unit is None


def test_missing_odometer_is_none_and_not_zero(lot_no_odometer: str) -> None:
    """Одометра немає — `None` в обох полях. Нуль тут був би іншим твердженням.

    Нуль на аукціоні означає «одометр не крутився» (нове авто, підміна щитка), і
    сплутати його з «невідомо» означало б показати розбите авто як нульове.
    """
    data = parse_lot_page(lot_no_odometer)
    assert data.odometer_value is None
    assert data.odometer_unit is None


# ──────────────── 2. 🔴 адреса — дане, а не обчислення ────────────────


def test_url_comes_from_the_canonical_link(lot_full: str) -> None:
    """Адресу беремо з `rel="canonical"`, коли її не передали ззовні."""
    assert parse_lot_page(lot_full).source_url == TESLA_URL


def test_explicit_url_wins_over_canonical(lot_full: str) -> None:
    """Передана ззовні адреса важливіша: людина знає, звідки зберігала файл."""
    given = "https://bidfax.info/tesla/model-s/999-tesla-model-s-vin-5yjsa1e47lf415653.html"
    assert parse_lot_page(lot_full, source_url=given).source_url == given


def test_a_page_without_any_url_is_an_error(lot_no_canonical: str) -> None:
    """🔴 Ні canonical, ні `--url` → помилка, а не зібрана з частин адреса.

    §2.5.8 п. 3: `bid.cars` на здогадану адресу віддав сторінку, мовчки
    проігнорував VIN і показав загальний каталог. Кнопка «подивитись історію»
    вела б туди, де авто користувача немає, — інтерфейс, який так бреше, гірший
    за відсутній. Тому адреси немає → рядка немає.
    """
    with pytest.raises(BidfaxParseError, match="адресу"):
        parse_lot_page(lot_no_canonical)


def test_the_same_page_parses_once_the_url_is_given(lot_no_canonical: str) -> None:
    """Той самий файл із явною адресою розбирається повністю."""
    url = "https://bidfax.info/chevrolet/malibu/99887766-chevrolet-malibu-2015-white-vin-1g11c5sl2ff123456.html"
    data = parse_lot_page(lot_no_canonical, source_url=url)
    assert data.source_url == url
    assert data.vin == "1G11C5SL2FF123456"
    assert data.lot_number == "99887766"


def test_lot_number_is_read_and_not_invented(lot_full: str) -> None:
    """Номер лоту приходить із адреси — там він стоїть завжди (§2.5.8 п. 3)."""
    assert parse_lot_page(lot_full).lot_number == "25493205"


# ───────────────────── 3. 🔴 фото не витікають ────────────────────────


def test_no_photo_urls_anywhere_in_the_result(lot_full: str) -> None:
    """🔴 Рішення власника продукту: фото не зберігаємо — ні файлів, ні URL-ів.

    У фікстурі `<img>` є навмисно, і саме тому цей тест щось означає: він
    перевіряє не «парсер не знайшов фото», а «парсер їх не взяв». Сторож на той
    випадок, коли комусь здасться, що одне поле «на майбутнє» нікому не
    зашкодить.
    """
    html = lot_full
    assert "<img" in html, "фікстура зіпсована: без <img> цей тест нічого не доводить"

    data = parse_lot_page(html)

    assert not hasattr(data, "photos")
    assert not hasattr(data, "image_urls")
    # Жодне зі значень структури не містить ані адреси картинки, ані розширення.
    for value in vars(data).values() if hasattr(data, "__dict__") else _slot_values(data):
        assert ".jpg" not in str(value)
        assert "uploads/posts" not in str(value)


def _slot_values(data: AuctionLotData) -> list[object]:
    """Значення полів `slots`-датакласу — у нього немає `__dict__`."""
    return [getattr(data, name) for name in data.__slots__]


def test_the_structure_has_no_room_for_photos() -> None:
    """Сторож на набір полів: колонки під фото не з'явилось і в структурі.

    Парний до `test_auction_lots.py::…` сторожа на колонки таблиці. Падає, якщо
    хтось додасть поле, назва якого натякає на зображення.
    """
    forbidden = {"photo", "photos", "image", "images", "image_urls", "thumbnail"}
    assert forbidden.isdisjoint(AuctionLotData.__dataclass_fields__)


# ─────────────── 4. 🔴 не-лот падає, а не мовчить ────────────────────


def test_a_cloudflare_stub_is_a_loud_error(not_a_lot: str) -> None:
    """🔴 Заглушка «Трохи зачекайте…» має дати помилку, а не порожній результат.

    Саме її §2.5.8 п. 5 бачила наживо **за правильною адресою лоту**, тобто це
    найімовірніший «не той файл» з усіх. Мовчазний порожній результат тут був би
    найгіршим наслідком: людина прочитала б «імпортовано 0 лотів» і вирішила, що
    авто просто немає в базі аукціонів.
    """
    with pytest.raises(BidfaxParseError) as exc:
        parse_lot_page(not_a_lot)

    # Повідомлення мусить називати причину, а не просто «помилка розбору».
    assert "не схоже на сторінку" in str(exc.value)


def test_an_empty_file_is_an_error() -> None:
    """Порожній файл — теж помилка, і теж названа своїм словом."""
    with pytest.raises(BidfaxParseError, match="Порожній"):
        parse_lot_page("   \n  ")


def test_a_stub_with_a_valid_url_vin_is_not_saved_by_it(not_a_lot: str) -> None:
    """⚠️ Заглушка з **правильною** адресою лоту розбирається — і це навмисно.

    Адреса справжня, VIN у ній валідний, отже ключ зчеплення є: рядок можна
    завести, просто картка вийде майже порожньою. Падати тут було б гірше —
    саме так виглядає сторінка, яку bidfax віддав автомату замість даних
    (§2.5.8 п. 5), і людина, що перезбереже її з браузера, отримає ті самі поля
    заповненими.
    """
    data = parse_lot_page(not_a_lot, source_url=TESLA_URL)
    assert data.vin == TESLA_VIN
    assert data.make is None and data.sale_price is None


def test_a_stub_without_a_usable_vin_anywhere_fails(not_a_lot: str) -> None:
    """🔴 А ось коли VIN немає ні в тілі, ні в адресі — це помилка.

    Адреса тут у форматі лоту, але на місці VIN у ній стоїть `O` — знак, якого
    за ISO 3779 у VIN не буває (`app.core.vin`). Тобто обидва рубежі пройдено
    до кінця й зчепити лот нічим.
    """
    broken = TESLA_URL.replace(TESLA_VIN.lower(), "5yjsa1e47lf41565o")
    with pytest.raises(BidfaxVinError):
        parse_lot_page(not_a_lot, source_url=broken)


# ─────────────── 5. 🔴 невалідний VIN — окремий діагноз ───────────────


def test_a_broken_vin_is_its_own_error(lot_broken_vin: str) -> None:
    """🔴 VIN на 16 знаків → `BidfaxVinError`, і рядок у сховище не йде.

    Окремий тип від `BidfaxParseError` навмисно: розмітку ми зрозуміли, сторінка
    справді лот — але зчепити його з оголошенням нічим. Колонка `vin` NOT NULL
    за побудовою (задача 1), а ціна відмови від валідації виміряна: 140 VIN без
    неї дали 2 збіги, **обидва хибні** (§2.5.5 п. 4).
    """
    with pytest.raises(BidfaxVinError) as exc:
        parse_lot_page(lot_broken_vin)

    assert "не VIN за формою" in str(exc.value)


def test_the_vin_is_normalised_not_just_copied(lot_full: str) -> None:
    """VIN у результаті — канонічний, а не той, що трапився в розмітці.

    В адресі лоту він у нижньому регістрі (§2.5.8 п. 3), у тілі — у верхньому.
    Нормалізує обидва один валідатор на проєкт — `app.core.vin.normalize_vin`.
    """
    data = parse_lot_page(lot_full)
    assert data.vin == TESLA_VIN
    assert data.vin.isupper()


def test_the_vin_can_be_recovered_from_the_url_alone() -> None:
    """Якщо VIN є лише в адресі — беремо звідти, і теж нормалізованим.

    Сторінка тут навмисно без підпису `VIN`: так виглядає збережений файл, з
    якого браузер викинув таблицю, лишивши заголовок.
    """
    html = "<html><body><h1>TESLA MODEL S</h1><p>lot 25493205</p></body></html>"
    assert parse_lot_page(html, source_url=TESLA_URL).vin == TESLA_VIN


def test_a_german_wmi_is_parsed_like_any_other(lot_no_price: str) -> None:
    """⚠️ Гейта за WMI немає: `WA1CFAFP9DA070855` — реальний лот (§2.5.8 п. 5).

    Спокуса «аукціони американські, отже лише `1`/`4`/`5`/`2`» хибна, і ця Audi
    Q5 її спростувала. Тест падає, якщо колись такий фільтр з'явиться в парсері.
    """
    assert parse_lot_page(lot_no_price).vin == AUDI_VIN


# ────────────────────── 6. решта полів картки ─────────────────────────


def test_a_full_card_yields_everything_the_page_showed(lot_full: str) -> None:
    """Повна картка: усі поля на місці й нічого зайвого."""
    data = parse_lot_page(lot_full)

    assert data.make == "TESLA"
    assert data.model == "MODEL S"
    assert data.year == 2020
    assert data.color == "BLUE"
    assert data.auction == "Copart"
    assert data.primary_damage == "FRONT END"
    assert data.secondary_damage == "SIDE"
    assert data.title_status == "SALVAGE"
    assert data.sold_at == date(2023, 4, 18)
    assert data.sale_price == Decimal("11750")
    assert data.currency == "USD"


def test_a_card_without_a_price_is_not_broken(lot_no_price: str) -> None:
    """🔴 Лот без ціни — звичайний лот, а не збій.

    Так виглядає авто, яке ще не продали або в якого фінальну ставку не
    показують. Решта картки при цьому мусить розібратися повністю — інакше одне
    порожнє поле знецінювало б увесь рядок.
    """
    data = parse_lot_page(lot_no_price)

    assert data.sale_price is None
    assert data.currency is None
    # А решта — на місці.
    assert data.make == "AUDI"
    assert data.odometer_value == 112_430
    assert data.title_status == "CLEAN"
    assert data.sold_at == date(2024, 2, 9)


def test_the_currency_is_read_and_never_assumed(lot_km: str) -> None:
    """🔴 `C$9 800` — це CAD, а не USD.

    Найтонше місце розбору ціни: `C$` містить у собі `$`, тож пошук «першого
    знака, що трапився» оголосив би канадський лот американським. Різниця в
    курсі — приблизно 1,4 раза, і в самому числі її не видно. Саме проти цього
    припущення схема тримає окрему колонку `currency`.
    """
    data = parse_lot_page(lot_km)
    assert data.sale_price == Decimal("9800")
    assert data.currency == "CAD"


def test_an_american_date_is_read_month_first(lot_full: str) -> None:
    """🔴 `04/18/2023` — це 18 квітня, бо аукціони американські.

    Переплутати `%m/%d` з `%d/%m` можна лише мовчки: обидва формати розберуть
    рядок без помилки, просто різними датами. Тут це видно, бо 18 не буває
    місяцем; у `02/09/2024` (сусідня фікстура) не було б видно нічого.
    """
    assert parse_lot_page(lot_full).sold_at == date(2023, 4, 18)


def test_an_iso_date_is_read_too(lot_km: str) -> None:
    """ISO-формат у розмітці теж розбирається — це той самий день."""
    assert parse_lot_page(lot_km).sold_at == date(2024, 6, 14)


def test_a_missing_date_stays_none(lot_no_unit: str) -> None:
    """Дати продажу немає — `None`, а не сьогоднішнє число."""
    assert parse_lot_page(lot_no_unit).sold_at is None


# ──────────── 7. розмітка, яка видає себе за дані ─────────────────────


def test_the_page_title_is_not_mistaken_for_the_title_status(lot_full: str) -> None:
    """🔴 `<title>` вкладки — не тип тайтлу, хоч підпис поля й той самий.

    Без зачистки `<head>` поле `title_status` на кожній сторінці дорівнювало б
    заголовку вкладки, а `model` — шматку «MODEL S 2020 blue vin …». Виглядало б
    це в базі цілком правдоподібно, тому помилку ніхто б і не шукав.
    """
    data = parse_lot_page(lot_full)
    assert data.title_status == "SALVAGE"
    assert data.model == "MODEL S"
    assert "vin" not in (data.model or "").lower()


def test_prose_in_an_html_comment_is_not_data(lot_no_odometer: str) -> None:
    """⚠️ Слово «аукціоні» в коментарі не має ставати значенням поля `auction`.

    На живих сторінках коментарі є завжди (SEO-обв'язка, залишки шаблону), а в
    наших фікстурах — поготів: у них коментарем записано, що вони синтетичні.
    """
    html = lot_no_odometer
    assert "<!--" in html, "фікстура зіпсована: без коментаря цей тест нічого не доводить"
    assert parse_lot_page(html).auction == "Copart"


def test_the_autoria_caption_does_not_override_the_damage_field(lot_full: str) -> None:
    """Підпис із картки AUTO.RIA у тексті сторінки не підмінює дані таблиці.

    «Основні ушкодження: Пошкодження передньої частини» — це переклад-переказ
    (§2.5.8 п. 5), а `FRONT END` — цитата аукціону. Зберігати треба цитату:
    класифікація — це вже наш висновок (докстрінг `primary_damage`).
    """
    assert "Основні ушкодження" in lot_full
    assert parse_lot_page(lot_full).primary_damage == "FRONT END"


# ───────────────── 8. чистота: жодного I/O в модулі ───────────────────


def test_the_parser_module_does_no_io() -> None:
    """🔴 Сторож на головну обіцянку: парсер — чиста функція, без мережі.

    §2.5.8 п. 2 і рішення задачі: `bidfax.info` віддає нашому серверу 403 на
    все, а обхід захисту — окремий напрям (М12), який не ухвалюють мовчки в
    межах правки парсера. Тест падає, щойно в модулі з'явиться імпорт клієнта,
    браузера чи навіть `open()` — тобто рівно тоді, коли межу переступлять.
    """
    # 🔴 Розбираємо **дерево**, а не текст: докстрінг модуля згадує і `httpx`, і
    # Playwright, і `open()` — саме щоб пояснити, чому їх тут немає. Пошук по
    # рядках ловив би цю прозу й падав на правильному коді, тобто сторож
    # довелося б вимкнути рівно тоді, коли він потрібен.
    tree = ast.parse(Path(parsing.__file__).read_text(encoding="utf-8"))

    imported: set[str] = set()
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.add(node.func.id)

    forbidden = {"httpx", "requests", "urllib", "socket", "playwright", "selenium", "aiohttp"}
    assert forbidden.isdisjoint(imported), f"у парсері з'явився мережевий імпорт: {imported}"
    assert "open" not in called, "парсер не читає файлів — HTML йому передають рядком"


# ─────────── 9. жива сторінка bidfax: сумісність, а не реконструкція ───────────
#
# 🔴 Цей блок — єдине місце в наборі, яке звіряється зі **справжнім** bidfax
# (#936). Усе, що він перевіряє, колись уже було зламане на живій сторінці при
# повністю зелених синтетичних тестах, тож кожне твердження тут — сторож на
# конкретну пастку живої розмітки, а не переказ полів.

_REAL_LOT_URL = (
    "https://bidfax.info/tesla/model-s/"
    "39160062-tesla-model-s-60d-70d-75d-85d-90d-2016-gray-vin-5yjsa1e25gf130731.html"
)


def test_the_real_page_parses_into_every_field(lot_real: str) -> None:
    """Жива сторінка розбирається повністю — усі 15 полів, жодного `None`.

    🔴 До правок #936 із цієї ж сторінки читалися лише 4 поля: `&nbsp;` між
    підписом і значенням не пускав патерни («підпис → значення поруч» бачив
    шість звичайних знаків замість пробілу). Тест тримає саме це.
    """
    lot = parse_lot_page(lot_real, source_url=_REAL_LOT_URL)

    assert lot == AuctionLotData(
        vin="5YJSA1E25GF130731",
        source_url=_REAL_LOT_URL,
        lot_number="39160062",
        auction="IAAI",
        sold_at=date(2026, 9, 12),
        sale_price=Decimal("4250"),
        currency="USD",
        odometer_value=136267,
        odometer_unit=OdometerUnit.MI,
        primary_damage="Front End",
        secondary_damage="Left Rear",
        title_status="SALVAGE (Virginia)",
        make="Tesla",
        model="Model S",
        year=2016,
        color="Gray",
    )


def test_the_real_price_comes_from_the_description_not_the_card(lot_real: str) -> None:
    """🔴 Ціна продажу — $4250 з опису, а не $17450 з картки.

    Найдорожча пастка живої сторінки: видимі суми в картці — це `Оціночна
    вартість` (оцінка до аварії) і `Ціна ремонту`. Жодна з них не є ціною, за
    яку лот пішов з молотка; вона стоїть тільки в `<meta name="description">`.
    Переплутати їх означало б записати в базу суму, завищену вчетверо, — і
    виглядала б вона цілком правдоподібно.
    """
    assert "17450" in lot_real, "фікстура більше не містить оціночної вартості"
    assert parse_lot_page(lot_real, source_url=_REAL_LOT_URL).sale_price == Decimal("4250")


def test_the_real_color_is_not_inline_css(lot_real: str) -> None:
    """🔴 `color` — це «Gray», а не уламок CSS рекламного блоку.

    На живій сторінці є інлайновий CSS із `border-color:` і `color:`, і підпис
    поля `Color` знаходився саме там: до правки #936 `color` дорівнював
    `currentcolor; border-image: none; height: 280px; …`.
    """
    assert "border-color:" in lot_real, "фікстура більше не містить інлайнового CSS"
    assert parse_lot_page(lot_real, source_url=_REAL_LOT_URL).color == "Gray"


def test_a_field_the_site_filled_with_a_placeholder_is_none() -> None:
    """«Не вказано» — це відсутність значення, а не значення.

    Живий bidfax заповнює порожні поля словами («Другорядне пошкодження: Не
    вказано»). У сховищі це мусить бути `NULL`: інакше «пошкодження не вказано»
    не відрізнити від пошкодження з такою назвою.
    """
    assert parsing._text("Не вказано") is None
    assert parsing._text("відсутня") is None
    assert parsing._text("Left Rear") == "Left Rear"
