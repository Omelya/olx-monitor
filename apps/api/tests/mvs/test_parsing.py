"""Парсер набору МВС тримає всі три виміряні пастки формату — на фікстурах.

Кожен тест тут відповідає одному факту з §2.5.6, який ламає наївну реалізацію
**тихо**: без падіння, без червоного, з порожніми або переставленими полями.
Саме тому перевіряються не «функція викликалась», а конкретні значення.

Мережі й бази тут немає: на вході — файл у десятки рядків, на виході — датаклас.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import IO

import pytest

from app.mvs.errors import MvsDateFormatError, MvsParseError, MvsUnknownHeaderError
from app.mvs.parsing import (
    HEADER_2021,
    HEADER_2026,
    ParseCounters,
    RegistrationRow,
    detect_layout,
    iter_registrations,
    open_registry_csv,
    parse_registration_date,
    split_glued_operation,
)
from tests.mvs.conftest import load_csv, zip_csv

CALIBER_VIN = "1B3HBG8B38D598442"
OCTAVIA_VIN = "TMBJX41U098840190"
AVENGER_VIN = "1B3ACB6K78N172462"

StreamFactory = Callable[[str], io.BytesIO]


def _parse(stream: IO[bytes], counters: ParseCounters | None = None) -> list[RegistrationRow]:
    return list(iter_registrations(stream, counters=counters))


# ───────────────────── пастка 1: два заголовки ─────────────────────


def test_2021_header_is_recognised_and_mapped_by_name(csv_stream: StreamFactory) -> None:
    """20 колонок 2021–2025 читаються, і кожне поле лежить там, де має."""
    rows = _parse(csv_stream("reestr-2021"))

    first = rows[0]
    assert first.vin == CALIBER_VIN
    assert first.registered_on == date(2021, 3, 6)
    assert first.oper_code == 315
    assert first.oper_name == "ПЕРЕРЕЄСТРАЦІЯ ТЗ НА НОВ. ВЛАСН. ПО ДОГОВОРУ УКЛАДЕНОМУ В ТСЦ"
    assert first.brand == "DODGE"
    assert first.model == "CALIBER"
    assert first.make_year == 2008
    assert first.body == "ХЕТЧБЕК"
    assert first.capacity == 1998


def test_2026_header_is_recognised_despite_the_leaked_sql(csv_stream: StreamFactory) -> None:
    """17 колонок 2026 читаються, хоч у заголовку й стоїть SQL-вираз."""
    rows = _parse(csv_stream("reestr-2026"))

    first = rows[0]
    assert first.vin == CALIBER_VIN
    assert first.registered_on == date(2026, 10, 30)
    assert first.oper_code == 308
    assert first.oper_name.startswith("ПЕРЕРЕЄСТРАЦІЯ НА НОВОГО ВЛАСНИКА")


def test_2026_purpose_and_body_swap_does_not_put_purpose_into_body(
    csv_stream: StreamFactory,
) -> None:
    """🔴 Головний тест проти позиційного читання.

    У 2026 `PURPOSE` і `BODY` **помінялися місцями** (§2.5.6 п. 2). Обидві —
    непорожні рядки українською, тому позиційний парсер не впав би, а тихо
    записав би в «тип кузова» значення «ЗАГАЛЬНИЙ». Тут перевіряється, що в
    `body` лежить саме кузов.
    """
    rows = _parse(csv_stream("reestr-2026"))

    bodies = {row.body for row in rows}
    assert bodies == {"ХЕТЧБЕК", "УНІВЕРСАЛ"}
    assert "ЗАГАЛЬНИЙ" not in bodies


def test_unknown_header_fails_loudly(csv_stream: StreamFactory) -> None:
    """🔴 Незнайомий заголовок валить прохід, а не вгадується.

    Причина — у докстрінгу `app/mvs/errors.py`: мовчазне вгадування дало б
    «успішний» імпорт із порожніми полями, а порожня історія в цьому продукті
    виглядає **точно так само**, як «авто не перереєстровували».
    """
    with pytest.raises(MvsUnknownHeaderError) as raised:
        _parse(csv_stream("reestr-unknown-header"))

    # Помилка мусить показати сам заголовок — інакше черговий не зрозуміє, що
    # саме змінилось, і полізе завантажувати 50 МБ руками.
    assert "BODY_NUMBER" in str(raised.value)
    assert raised.value.columns[0] == "PERSON"


def test_unknown_header_fails_before_the_first_data_row(csv_stream: StreamFactory) -> None:
    """Падіння настає на заголовку, а не після мільйона рядків.

    Лічильник `read` мусить лишитись нульовим: інакше ми б дізналися про
    незнайомий формат уже **після** того, як залили половину файла.
    """
    counters = ParseCounters()
    with pytest.raises(MvsUnknownHeaderError):
        _parse(csv_stream("reestr-unknown-header"), counters)

    assert counters.read == 0


def test_layout_is_matched_by_the_set_of_names_not_their_order() -> None:
    """Переставлені колонки — це той самий формат, а не незнайомий.

    Порядок у наборі вже мінявся в межах одного формату; відображення за іменем
    з таким справляється само, і падати тут було б хибним спрацюванням.
    """
    shuffled = tuple(reversed(HEADER_2021))

    assert detect_layout(shuffled) is HEADER_2021


def test_layout_with_one_column_missing_is_unknown() -> None:
    """А от зниклий склад — це вже інші дані, і тут падати треба."""
    with pytest.raises(MvsUnknownHeaderError):
        detect_layout(HEADER_2026[:-1])


def test_header_whitespace_does_not_break_detection() -> None:
    """Пробіли навколо імен колонок не роблять заголовок незнайомим."""
    padded = tuple(f" {name} " for name in HEADER_2026)

    assert detect_layout(padded) is HEADER_2026


# ────────────────── пастка 2: два формати дати ──────────────────


def test_four_digit_year_is_parsed(csv_stream: StreamFactory) -> None:
    """2021–2022: `%d.%m.%Y`."""
    rows = _parse(csv_stream("reestr-2021"))

    assert rows[0].registered_on == date(2021, 3, 6)


def test_two_digit_year_is_parsed_with_the_same_header(csv_stream: StreamFactory) -> None:
    """🔴 2023+: `%d.%m.%y` при тому самому заголовку 20 колонок.

    Це та пастка, на якій наївний `strptime('%d.%m.%Y')` губить **100 %**
    рядків 2023 і пізніших: заголовок той самий, формат дати інший.
    """
    rows = _parse(csv_stream("reestr-2023"))

    assert [row.registered_on for row in rows] == [date(2023, 5, 27), date(2023, 4, 28)]


def test_four_digit_year_is_not_eaten_by_the_two_digit_pattern() -> None:
    """Порядок спроб має значення: `%d.%m.%y` з'їв би `12.11.2021` як 20-й рік."""
    assert parse_registration_date("12.11.2021") == date(2021, 11, 12)
    assert parse_registration_date("28.04.23") == date(2023, 4, 28)


def test_unparseable_date_fails_loudly() -> None:
    """Третій формат дати — це втрата осі, на якій тримається історія."""
    with pytest.raises(MvsDateFormatError):
        parse_registration_date("2023-04-28")


# ─────────── пастка 3: склеєний код операції у 2026 ───────────


def test_glued_operation_is_split_into_code_and_name() -> None:
    """`"50 - ВТОРИННА РЕЄСТРАЦІЯ…"` → `(50, "ВТОРИННА РЕЄСТРАЦІЯ…")`."""
    code, name = split_glued_operation("308 - ПЕРЕРЕЄСТРАЦІЯ НА НОВОГО ВЛАСНИКА")

    assert code == 308
    assert name == "ПЕРЕРЕЄСТРАЦІЯ НА НОВОГО ВЛАСНИКА"


def test_glued_name_keeps_its_own_separators(csv_stream: StreamFactory) -> None:
    """🔴 Різати треба лише на ПЕРШОМУ роздільнику.

    У справжніх назвах є і дефіси, і « - » усередині: `(TRADE-IN)` приїхав із
    живого файла 2026. `split(' - ')` без `maxsplit` порубав би назву.
    """
    rows = _parse(csv_stream("reestr-2026"))
    trade_in = next(row for row in rows if row.oper_code == 50)

    assert trade_in.oper_name.endswith("(TRADE-IN)")
    assert trade_in.oper_name.startswith("ВТОРИННА РЕЄСТРАЦІЯ ТЗ")


def test_glued_value_without_a_separator_is_a_broken_row() -> None:
    """Склеєне значення без роздільника — зламаний рядок, а не дивна назва."""
    with pytest.raises(ValueError):
        split_glued_operation("308 ПЕРЕРЕЄСТРАЦІЯ БЕЗ РОЗДІЛЬНИКА")


# ───────────────────── VIN: пропускати, не падати ─────────────────────


def test_rows_with_garbage_vin_are_skipped_not_fatal(csv_stream: StreamFactory) -> None:
    """🔴 Невалідний VIN — це 1,6–2,1 % набору, і рядок пропускається.

    Падати через них означало б, що один причіп 1987 року зриває імпорт двох
    мільйонів реєстраційних дій.
    """
    counters = ParseCounters()
    rows = _parse(csv_stream("reestr-2021"), counters)

    # Три сміттєвих: короткий номер кузова, порожній VIN і VIN із літерою `I`.
    assert counters.skipped_vin == 3
    assert counters.read == 10
    assert len(rows) == 7
    assert all(len(row.vin) == 17 for row in rows)


def test_vin_is_normalised_by_the_shared_function(csv_stream: StreamFactory) -> None:
    """VIN із пробілами й у нижньому регістрі доїжджає нормалізованим.

    Нормалізація — спільна `app.core.vin.normalize_vin`, та сама, якою
    зіставляються оголошення: дві копії правила, що розійшлися на один символ,
    дають хибні збіги (§2.5.5 п. 4).
    """
    rows = _parse(csv_stream("reestr-2021"))
    normalised = [row for row in rows if row.vin == OCTAVIA_VIN and row.oper_code == 105]

    assert len(normalised) == 1


def test_empty_numeric_columns_do_not_drop_the_row(csv_stream: StreamFactory) -> None:
    """Порожній `MAKE_YEAR`/`CAPACITY` — це `None`, а не причина втратити дію.

    Свідомо м'якше за дату й код: без року випуску історія читається, без дати
    — ні.
    """
    rows = _parse(csv_stream("reestr-2021"))
    bmw = next(row for row in rows if row.oper_code == 410)

    assert bmw.make_year is None
    assert bmw.capacity is None
    assert bmw.registered_on == date(2021, 8, 8)


def test_the_chain_of_one_car_survives_the_whole_file(csv_stream: StreamFactory) -> None:
    """Ланцюжок §2.5.6 п. 5 складається і з фікстур — обома форматами.

    Технічні дії AVENGER (`254` → `440`) теж видно: рахувати їх як зміну
    власника не можна, і саме тому вони мусять доїхати до бази, а не бути
    відфільтровані парсером.
    """
    early = _parse(csv_stream("reestr-2021"))
    late = _parse(csv_stream("reestr-2023"))
    newest = _parse(csv_stream("reestr-2026"))

    caliber = [
        (row.registered_on, row.oper_code)
        for row in (*early, *late, *newest)
        if row.vin == CALIBER_VIN
    ]
    assert caliber == [
        (date(2021, 3, 6), 315),
        (date(2021, 12, 8), 308),
        (date(2023, 5, 27), 315),
        (date(2026, 10, 30), 308),
    ]

    avenger = [row.oper_code for row in early if row.vin == AVENGER_VIN]
    assert avenger == [254, 440]


# ─────────────── те, чого парсер НЕ віддає нікому ───────────────


def test_person_and_plate_are_read_and_thrown_away(csv_stream: StreamFactory) -> None:
    """🔴 `PERSON`, `REG_ADDR_KOATUU`, `DEP`, `N_REG_NEW` не існують на виході.

    Критерій 4 місії. Перевіряється не «не записали в базу», а що цих полів
    **немає в проміжному об'єкті взагалі**: те, чого не існує, неможливо
    випадково зберегти.

    ⚠️ Тест звіряє набір полів цілком, а не перелічує заборонені: інакше нове
    поле `dep` проскочило б, бо його ніхто не додав до списку.
    """
    rows = _parse(csv_stream("reestr-2021"))

    assert set(RegistrationRow.__slots__) == {
        "vin",
        "registered_on",
        "oper_code",
        "oper_name",
        "brand",
        "model",
        "make_year",
        "color",
        "body",
        "fuel",
        "capacity",
    }
    # І в самому файлі держномер таки є — тобто його справді викинули, а не
    # «його там і не було».
    assert b"N_REG_NEW" in load_csv("reestr-2021")
    assert not any("8036100000" in str(row) for row in rows)


# ───────────────────── ZIP і потоковість ─────────────────────


def test_csv_is_read_from_the_zip_without_unpacking(tmp_path: Path) -> None:
    """Член архіву знаходиться як «єдиний `.csv`», а не за шаблоном імені.

    Імена всередині архівів різні в різних роках
    (`tz_opendata_z01012021_po01012022.csv` проти `reestrtz31.08.2026.csv`,
    обидва перевірені наживо), і шаблон зламався б на наступному році.
    """
    archive = tmp_path / "reestrtz2026.zip"
    archive.write_bytes(zip_csv("reestr-2026", member="reestrtz31.08.2026.csv"))

    with open_registry_csv(archive) as stream:
        rows = _parse(stream)

    assert len(rows) == 4


def test_archive_without_a_single_csv_is_a_parse_error(tmp_path: Path) -> None:
    """Нуль або два CSV в архіві — ми більше не знаємо, що читати."""
    archive = tmp_path / "empty.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("readme.txt", "нічого корисного")

    with pytest.raises(MvsParseError), open_registry_csv(archive) as stream:
        _parse(stream)


def test_parsing_is_lazy_and_does_not_read_the_whole_file(csv_stream: StreamFactory) -> None:
    """🔴 `iter_registrations` — генератор, і це вимога, а не стиль.

    Розпакований рік — 415–817 МБ. Перевіряється прямо: беремо перший рядок і
    дивимось, що далі файла парсер не пішов. `counters` передається знадвору
    саме для таких випадків — щоб числа були видні й на обірваному обході.
    """
    counters = ParseCounters()
    stream = csv_stream("reestr-2021")

    first = next(iter_registrations(stream, counters=counters))

    assert first.vin == CALIBER_VIN
    # Прочитано рівно один рядок даних із десяти — решта файла не торкана.
    assert counters.read == 1


# ──────────────── кодування й переноси: властивість фікстур ────────────────


@pytest.mark.parametrize(
    "name",
    ["reestr-2021", "reestr-2023", "reestr-2026", "reestr-unknown-header"],
)
def test_fixtures_really_are_utf8_with_crlf(name: str) -> None:
    """🔴 Сторож самих фікстур: CRLF і UTF-8 мусять дожити до сховища.

    Обидві властивості виміряні на живому наборі (§2.5.6, пастка 2): файл
    приходить у `UTF-8` (не `cp1251` — на `0x98` у першому ж рядку даних
    `cp1251` падає) і з `CRLF`. Саме тому фікстури такі, і саме тому це
    перевіряється прямо.

    ⚠️ Без цього тесту втратити покриття можна **нічого не зламавши в коді**:
    git за замовчуванням нормалізує переноси при `git add`, і фікстура тихо
    стає LF-файлом. Тести лишаються зелені, а CRLF уже ніхто не перевіряє.
    Тримає це `fixtures/.gitattributes` (`*.csv -text`), а тест ловить випадок,
    коли той файл загубили або переписали.
    """
    blob = load_csv(name)

    assert b"\r\n" in blob, "фікстура втратила CRLF — див. fixtures/.gitattributes"
    # Жодного самотнього LF: усі переноси мусять бути саме CRLF.
    assert blob.count(b"\n") == blob.count(b"\r\n")
    # Декодування мусить пройти в UTF-8 і впасти в cp1251 — це різні файли.
    assert blob.decode("utf-8")
