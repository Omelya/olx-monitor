"""Розбір CSV набору МВС «Відомості про ТЗ та їх власників» — два формати заголовка.

Усе в цьому модулі — наслідок виміру §2.5.6 на живих файлах, а не припущення.
Три факти, кожен із яких ламає наївну реалізацію:

**1. Кодування — `UTF-8`, не `cp1251`.** Спроба cp1251 падає на `0x98` уже в
першому рядку даних (§2.5.6 п. 2). Роздільник `;`, лапки `"`, переноси `CRLF`.
Однаково в усіх роках — це єдине, що в наборі стабільне.

**2. 🔴 Заголовків два, і одним парсером усі роки не залити.**

*2021–2025, 20 колонок:*

```
PERSON
REG_ADDR_KOATUU
OPER_CODE
OPER_NAME
D_REG
DEP_CODE
DEP
BRAND
MODEL
VIN
MAKE_YEAR
COLOR
KIND
BODY
PURPOSE
FUEL
CAPACITY
OWN_WEIGHT
TOTAL_WEIGHT
N_REG_NEW
```

*2026, 17 колонок:*

```
PERSON;CD.OPER_CODE||'-'||CD.OPERAS;D_REG;DEP;BRAND;MODEL;VIN;MAKE_YEAR;COLOR;
KIND;PURPOSE;BODY;FUEL;CAPACITY;POWER_KWT;OWN_WEIGHT;TOTAL_WEIGHT
```

Що зламалося у 2026: у заголовок **протік SQL-вираз вивантаження**, і код
операції склеївся з назвою в одне значення (`"50 - ВТОРИННА РЕЄСТРАЦІЯ…"`);
зникли `REG_ADDR_KOATUU`, `DEP_CODE`, `N_REG_NEW`; з'явилася `POWER_KWT`;
`PURPOSE` і `BODY` помінялися місцями.

🔴 **Через цю зміну місцями позиційне читання тут не просто крихке — воно
зламається мовчки.** `BODY` і `PURPOSE` обидві непорожні рядки українською, і
жодна перевірка типу не помітить, що в «тип кузова» поїхало «ЗАГАЛЬНИЙ».
Звідси правило: **колонки відображаються за іменем**, а набір імен вирішує,
який це формат. Формат не вгадується з року — рік у назві ресурсу, а не в
даних, і саме розходження між ними ми й ловимо.

**3. Двоє форматів дати.** 2021–2022 — `%d.%m.%Y` (`12.11.2021`), 2023+ —
`%d.%m.%y` (`28.04.23`). Наївний `strptime('%d.%m.%Y')` тихо впаде на 100 %
рядків 2023 і пізніших. У межах одного файла формат однорідний (перевірено: у
2026 всі 1 221 092 значення завдовжки рівно 8 символів), але покладатися на це
не варто — пробуємо обидва на кожному рядку, це дешево.

Чого тут немає
──────────────
🔴 **`PERSON`, `REG_ADDR_KOATUU`, `DEP`, `DEP_CODE` і `N_REG_NEW` читаються з
рядка і викидаються.** Вони навмисно відсутні і в `RegistrationRow`, і в
таблиці: критерій 4 місії, §2.5.6 п. 7. `N_REG_NEW` — держномер, а
`REG_ADDR_KOATUU` — населений пункт реєстрації власника з точністю до села,
тобто найближча до особи колонка набору. Того, чого ми не зберігаємо, немає в
жодному проміжному об'єкті — не «відфільтруємо перед записом», а не існує.
Стереже це `tests/test_vehicle_registry_privacy.py`.

Ані HTTP, ані БД у цьому модулі немає: на вході — рядки, на виході — датаклас.
Завдяки цьому вся логіка перевіряється на фікстурах у десятки рядків, без
мережі й без бази (`tests/mvs/`).
"""

from __future__ import annotations

import csv
import io
import logging
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import IO, Final

from app.core.vin import normalize_vin
from app.mvs.errors import MvsDateFormatError, MvsParseError, MvsUnknownHeaderError

logger = logging.getLogger(__name__)

#: Кодування, роздільник і лапки — виміряні, однакові в усіх роках (§2.5.6 п. 2).
ENCODING: Final = "utf-8"
DELIMITER: Final = ";"
QUOTECHAR: Final = '"'

#: 🔴 Максимальна довжина поля для `csv`. Дефолт stdlib — 128 КБ, і цього тут
#: вистачає з величезним запасом, але розвідка §2.5.6 ганяла розбір саме з
#: піднятою межею, і повторювати її умови дешевше, ніж дізнатися про різницю на
#: 11-мільйонному рядку. Ставиться в `iter_registrations`, не на імпорті
#: модуля: `csv.field_size_limit` — глобальний стан процесу, і смикати його
#: самим фактом імпорту означало б міняти поведінку чужих парсерів.
FIELD_SIZE_LIMIT: Final = 10**7

#: Заголовок 2021–2025 — дослівно, у тому порядку, як у файлі.
HEADER_2021: Final[tuple[str, ...]] = (
    "PERSON",
    "REG_ADDR_KOATUU",
    "OPER_CODE",
    "OPER_NAME",
    "D_REG",
    "DEP_CODE",
    "DEP",
    "BRAND",
    "MODEL",
    "VIN",
    "MAKE_YEAR",
    "COLOR",
    "KIND",
    "BODY",
    "PURPOSE",
    "FUEL",
    "CAPACITY",
    "OWN_WEIGHT",
    "TOTAL_WEIGHT",
    "N_REG_NEW",
)

#: Ім'я склеєної колонки 2026 — той самий SQL-вираз, що протік у заголовок.
#: Дослівно, включно з апострофами й подвійною рискою.
GLUED_OPER_COLUMN: Final = "CD.OPER_CODE||'-'||CD.OPERAS"

#: Заголовок 2026 — дослівно.
HEADER_2026: Final[tuple[str, ...]] = (
    "PERSON",
    GLUED_OPER_COLUMN,
    "D_REG",
    "DEP",
    "BRAND",
    "MODEL",
    "VIN",
    "MAKE_YEAR",
    "COLOR",
    "KIND",
    "PURPOSE",
    "BODY",
    "FUEL",
    "CAPACITY",
    "POWER_KWT",
    "OWN_WEIGHT",
    "TOTAL_WEIGHT",
)

#: Роздільник у склеєному значенні `"50 - ВТОРИННА РЕЄСТРАЦІЯ…"`.
#: З пробілами з обох боків — перевірено суцільним проходом по всіх 1 221 092
#: рядках файла 2026: жодного значення, яке б не розбилося цим роздільником.
GLUED_SEPARATOR: Final = " - "

#: Формати `D_REG` у порядку спроби. Чотиризначний рік першим: він однозначний,
#: а `%d.%m.%y` радо з'їв би й `12.11.2021`, віддавши 20-й рік.
DATE_FORMATS: Final[tuple[str, ...]] = ("%d.%m.%Y", "%d.%m.%y")


@dataclass(frozen=True, slots=True)
class RegistrationRow:
    """Одна реєстраційна дія — рівно ті поля, які ми зберігаємо, і ні на одне більше.

    `oper_name` тут є, хоч у `vehicle_registrations` його немає: назва операції
    їде **в довідник** `vehicle_oper_codes`, один раз на код, а не копією в
    кожен із 11,87 млн рядків (§2.5.6, рекомендація 1).
    """

    vin: str
    registered_on: date
    oper_code: int
    oper_name: str
    brand: str | None
    model: str | None
    make_year: int | None
    color: str | None
    body: str | None
    fuel: str | None
    capacity: int | None


@dataclass(slots=True)
class ParseCounters:
    """Скільки рядків пройшло й скільки не пройшло — і чому саме.

    Лічильники ведуться окремо, бо означають різне: `skipped_vin` — це нормальні
    1,6–2,1 % набору (короткі номери кузова старої техніки), а `skipped_broken`
    — рядки, яких у вивантаженні бути не мусить. Перше в логах не варте навіть
    попередження, друге варте.
    """

    read: int = 0
    #: Рядків, відкинутих через VIN, що не є VIN-ом за формою. Штатна втрата.
    skipped_vin: int = 0
    #: Рядків, відкинутих через поламану структуру: короткий рядок, код операції
    #: не число, склеєне значення без роздільника.
    skipped_broken: int = 0


def detect_layout(header: Iterable[str]) -> tuple[str, ...]:
    """Звірити заголовок із відомими форматами й повернути той, що збігся.

    🔴 **Порівняння за НАБОРОМ імен, а не за порядком.** Порядок колонок уже
    мінявся в межах одного набору (`PURPOSE`/`BODY` у 2026), і наступний реліз
    цілком може переставити ще щось, лишивши сам склад. Це вже не «незнайомий
    формат», який треба лагодити руками, — відображення за іменем з таким
    справляється само. А от новий або зниклий **склад** — це справді інші дані.

    ⚠️ Порівнюється саме `frozenset`, не `sorted`: дубль імені в заголовку
    зробив би множину коротшою і не збігся б ні з чим — тобто впало б голосно,
    що тут і потрібно.
    """
    columns = tuple(name.strip() for name in header)
    wanted = frozenset(columns)
    for layout in (HEADER_2021, HEADER_2026):
        if wanted == frozenset(layout):
            return layout
    raise MvsUnknownHeaderError(columns)


def parse_registration_date(value: str) -> date:
    """`D_REG` → `date`, пробуючи обидва виміряні формати.

    Обидва, а не «за роком файла»: рік у назві ресурсу, а вміст файла живе
    своїм життям, і саме розходження між ними ми ловимо. Не розібралось ні
    одним — `MvsDateFormatError`, бо дата тут не декоративна: це вісь, на якій
    тримається вся історія перереєстрацій.
    """
    text = value.strip()
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise MvsDateFormatError(text)


def split_glued_operation(value: str) -> tuple[int, str]:
    """Розібрати склеєне `"50 - ВТОРИННА РЕЄСТРАЦІЯ ТЗ…"` на код і назву.

    `partition`, а не `split(' - ')`: назви операцій самі містять « - » усередині
    (напр. «…(TRADE-IN)» з дефісом, а в деяких — і з пробілами), і розрізати
    треба **лише на першому** роздільнику. `split` без `maxsplit` порубав би
    назву на шматки, а `split(..., 1)` зробив би те саме, що `partition`, тільки
    менш очевидно.

    ValueError на нечисловому коді — навмисно: код операції, який не число, це
    зламаний рядок, а не операція з дивною назвою.
    """
    head, separator, tail = value.partition(GLUED_SEPARATOR)
    if not separator:
        raise ValueError(f"склеєне значення без роздільника {GLUED_SEPARATOR!r}: {value!r}")
    return int(head.strip()), tail.strip()


def _text(value: str | None) -> str | None:
    """Порожній рядок — це `NULL`, а не значення. У наборі порожніх полів багато."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _integer(value: str | None) -> int | None:
    """Числова колонка → `int | None`, і **без винятку** на сміття.

    ⚠️ Свідомо м'якша за дату й код операції. `MAKE_YEAR` і `CAPACITY` — це
    довідкові поля для звірки «те саме авто чи ні» (§2.5.6, рекомендація 1);
    порожній рік випуску псує звірку, але не робить рядок непридатним. Падати
    через нього означало б втратити справжню реєстраційну дію заради колонки,
    без якої історія читається.
    """
    cleaned = _text(value)
    if cleaned is None:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _row_to_registration(row: dict[str, str], layout: tuple[str, ...]) -> RegistrationRow | None:
    """Один рядок CSV → `RegistrationRow`, або `None`, якщо рядок нам не годиться.

    `None` тут означає «пропустити», і це штатна відповідь: §2.5.6 п. 3 виміряла
    1,6–2,1 % рядків, де в колонці `VIN` лежить не VIN. Викликач рахує їх
    лічильником, а не падає — інакше один причіп 1987 року зривав би імпорт
    двох мільйонів дій.
    """
    vin = normalize_vin(row.get("VIN"))
    if vin is None:
        return None

    if layout is HEADER_2026:
        glued = row.get(GLUED_OPER_COLUMN) or ""
        oper_code, oper_name = split_glued_operation(glued)
    else:
        oper_code = int((row.get("OPER_CODE") or "").strip())
        oper_name = (row.get("OPER_NAME") or "").strip()

    return RegistrationRow(
        vin=vin,
        registered_on=parse_registration_date(row.get("D_REG") or ""),
        oper_code=oper_code,
        oper_name=oper_name,
        brand=_text(row.get("BRAND")),
        model=_text(row.get("MODEL")),
        make_year=_integer(row.get("MAKE_YEAR")),
        color=_text(row.get("COLOR")),
        body=_text(row.get("BODY")),
        fuel=_text(row.get("FUEL")),
        capacity=_integer(row.get("CAPACITY")),
    )


@contextmanager
def open_registry_csv(archive: Path) -> Iterator[IO[bytes]]:
    """Відкрити єдиний CSV усередині ZIP **не розпаковуючи його на диск**.

    🔴 `zipfile.open()`, а не `extractall()`. Розпакований рік — 415–817 МБ
    (§2.5.6 п. 3); `extractall` подвоїв би зайняте місце й додав би прохід по
    диску заради файла, який ми все одно читаємо один раз потоково. `zipfile`
    розпаковує на льоту, у пам'яті живе його власний буфер, і не більше.

    Імена файлів усередині архівів **різні в різних роках** —
    `tz_opendata_z01012021_po01012022.csv` у 2021 проти
    `reestrtz31.08.2026.csv` у 2026 (обидва перевірені наживо), причому друге
    містить дату вивантаження. Тому член архіву шукається як «єдиний `.csv`
    усередині», а не за іменем: будь-який шаблон імені тут зламався б на
    наступному ж році.
    """
    with zipfile.ZipFile(archive) as bundle:
        members = [
            entry
            for entry in bundle.infolist()
            if not entry.is_dir() and entry.filename.casefold().endswith(".csv")
        ]
        if len(members) != 1:
            raise MvsParseError(
                f"В архіві {archive.name} очікувався рівно один CSV, а знайдено "
                f"{len(members)}: {[entry.filename for entry in members]}"
            )
        with bundle.open(members[0]) as stream:
            yield stream


def iter_registrations(
    stream: IO[bytes],
    *,
    counters: ParseCounters | None = None,
) -> Iterator[RegistrationRow]:
    """Потоково читати CSV із бінарного потоку й віддавати реєстраційні дії.

    🔴 **Генератор, і це не стиль, а вимога.** Розпакований CSV — 415–817 МБ на
    рік, 11,87 млн рядків разом (§2.5.6 п. 3). `read()` цілком, `list(...)` чи
    `csv.reader(fh.read().splitlines())` з'їдають цю пам'ять повністю; тут же в
    пам'яті живе рівно один рядок. На вхід іде те, що віддає `zipfile.open()`,
    тобто ZIP навіть не розпаковується на диск.

    Заголовок читається **першим рядком і вирішує все**: він обирає формат
    (`detect_layout`), а незнайомий — валить прохід одразу, до першого рядка
    даних, а не на півдорозі.

    `counters` передається знадвору, щоб викликач бачив числа навіть тоді, коли
    обхід зупинили на півдорозі (виняток, `break`, ліміт у тесті). Свій власний
    лічильник генератор віддати не може — `return` у генераторі в результат не
    потрапляє.
    """
    csv.field_size_limit(FIELD_SIZE_LIMIT)
    tally = counters if counters is not None else ParseCounters()

    text = io.TextIOWrapper(stream, encoding=ENCODING, newline="")
    reader = csv.reader(text, delimiter=DELIMITER, quotechar=QUOTECHAR)

    try:
        header = next(reader)
    except StopIteration:
        logger.warning("Набір МВС: файл порожній, жодного рядка, навіть заголовка")
        return

    layout = detect_layout(header)
    names = tuple(name.strip() for name in header)
    logger.info(
        "Набір МВС: заголовок розпізнано, %s колонок, формат %s",
        len(names),
        "2026" if layout is HEADER_2026 else "2021–2025",
    )

    for values in reader:
        # Порожній хвостовий рядок після останнього CRLF — не дані.
        if not values or values == [""]:
            continue
        tally.read += 1
        if len(values) != len(names):
            tally.skipped_broken += 1
            continue
        row = dict(zip(names, values, strict=True))
        try:
            parsed = _row_to_registration(row, layout)
        except ValueError:
            # Сюди падає лише зламана структура рядка: нечисловий код операції
            # чи склеєне значення без роздільника. `MvsDateFormatError` —
            # підклас `MvsParseError`, не `ValueError`, і навмисно летить далі:
            # незрозуміла дата означає незрозумілий формат файла, а не один
            # кривий рядок.
            tally.skipped_broken += 1
            continue
        if parsed is None:
            tally.skipped_vin += 1
            continue
        yield parsed
