"""Заливання реєстру розшуку Нацполіції (`CarsWanted.json`) у `stolen_vehicles`.

Місія М99, задача 1 хвилі. Форму таблиці й те, чому в ній немає держномера,
пояснює `app/models/stolen_vehicle.py`; тут — як вона наповнюється.

Прохід складається з чотирьох кроків, і порядок між ними — не стилістика:

1. **CKAN → URL ресурсу** (`app/datagovua/client.py`), бо на порталі два
   різні набори з однаковою назвою й однаковим іменем файла.
2. **Завантажити у тимчасовий файл цілком.** База не бачить жодного байта,
   поки тіло не дочитане до кінця.
3. **Розібрати й відфільтрувати за VIN** — ще без бази.
4. **Замінити знімок в одній транзакції** — і тільки тоді, коли з кроку 3
   вийшло правдоподібне число рядків.

🔴 Валідація VIN з обох боків — виміряна необхідність, а не гігієна
──────────────────────────────────────────────────────────────────
До таблиці потрапляють **лише** ті `bodynumber`/`chassisnumber`, що пройшли
`app.core.vin.normalize_vin`. Решта відкидається й не зберігається взагалі.

Ціна відмови від цього правила порахована живим прогоном (§2.5.5 п. 4): 140
VIN-ів з OLX проти 79 365 записів розшуку **без** валідації дали 2 збіги зі
120 — і **обидва хибні** (`1111111` і `123456789`), тобто **1,7 % хибних
звинувачень «це авто в розшуку»**. Після валідації з обох боків — 0 збігів.
Сміття лежить з обох боків (у самому реєстрі 26 628 значень не є VIN), і воно
зустрічається.

⚠️ І ніякого зіставлення підрядком чи `LIKE` — ні тут, ні в майбутньому
маршруті. Саме підрядок ≥ 6 знаків і дав ті два хибні збіги; точна рівність
повного 17-знакового VIN їх не дає.

🔴 Повна заміна знімка, а не доливання
──────────────────────────────────────
Розшук — це стан **на зараз**, а не журнал: авто знаходять і знімають з
розшуку. Долитий знімок лишив би зняті з розшуку авто в таблиці назавжди, а
**застарілий запис тут — це хибне звинувачення невинного продавця**, і воно не
самовиправляється: наступний прохід його теж не прибере.

Тому `DELETE` і `INSERT` стоять в **одній транзакції**. Не заради швидкості —
заради того, щоб не існувало моменту, в який таблиця порожня або залита
наполовину, а маршрут у цю мить відповідає «не в розшуку» на авто, яке в
розшуку. Читач у PostgreSQL до `COMMIT` бачить старий знімок цілим, після —
новий цілим, і жодного стану між ними.

🔴 Збій НЕ спорожнює таблицю
────────────────────────────
Ліпше старий знімок, ніж порожній: порожня таблиця читається як «жодне авто не
в розшуку», а це неправда (§2.5.5, вимога 5). Тому:

* збій качання або розбору відбувається **до** першого запиту в базу — там
  падати нічим;
* збій усередині транзакції відкочує `DELETE` разом із недовставленими
  рядками, і попередній знімок лишається цілим;
* обрізаний файл, який формально розібрався, відсікає поріг
  `settings.carswanted_min_rows` — **до** `DELETE`, а не після.

Разом із даними та ж транзакція оновлює мітку в `registry_imports`
(`app/models/registry_import.py`) — щоб «на яку дату дані» не могло розійтися
з самими даними.

Чому `json.load`, а не потоковий парсер
───────────────────────────────────────
Файл — 35 МБ і один суцільний JSON-масив. Потоковий розбір без нових
залежностей означав би власний інкрементальний парсер (у стандартній
бібліотеці такого немає: `json` віддає лише готове дерево), тобто сотню рядків
коду, який легко зробити майже правильним. Ціна відмови — пік пам'яті
порядку 300–400 МБ на час розбору, який тримається секунди й звільняється
одразу, щойно з дерева відібрані потрібні поля.

Обмін свідомий: **розібране дерево живе рівно один прохід по ньому**. З нього
одразу будується список кортежів (VIN + чотири короткі поля), решта —
`vehiclenumber`, `enginenumber`, `cartype`, `insertdate` — не переживає
парсинг. Якщо набір колись виросте на порядок, міняти доведеться саме це
місце, і межа відома: зростання пам'яті лінійне від розміру файла.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.vin import normalize_vin
from app.datagovua import DataGovUaClient
from app.models import RegistryImport, StolenVehicle
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES

logger = logging.getLogger(__name__)

#: Скільки рядків вставляється одним `INSERT`. Усередині однієї транзакції це
#: питання лише пам'яті під параметри запиту, а не видимості: 54 тис. рядків
#: одним оператором роздували б список bind-параметрів до сотень тисяч.
_INSERT_CHUNK = 5_000


class StolenVehicleImportError(Exception):
    """Прохід не відбувся; попередній знімок і його мітка лишились цілими."""


@dataclass(frozen=True, slots=True)
class StolenVehicleRow:
    """Один придатний до збереження запис — уже з нормалізованим VIN."""

    vin: str
    seized_on: date | None
    brand: str | None
    model: str | None
    color: str | None
    organ_unit: str | None


@dataclass(slots=True)
class StolenVehicleImportReport:
    """Що зробив прохід — і чим він може бути неправдою.

    `skipped` тут не діагностика, а показник здоров'я джерела: на живому
    знімку 12.09.2026 це 24 647 записів із 79 365, тобто **31 %**. Якщо частка
    різко поїде в будь-який бік — змінилося джерело, і це видно лише тому, що
    число потрапляє у звіт, а не тоне в логах.
    """

    #: Скільки записів було у файлі.
    records: int = 0
    #: Скільки рядків лягло в таблицю (записи без валідного VIN не лягають).
    stored: int = 0
    #: Скільки записів відкинуто через невалідний VIN в обох полях.
    skipped: int = 0
    #: `last_modified` ресурсу за версією порталу — щоб у звіті було видно не
    #: лише «коли ми качали», а й «яким числом джерело позначило файл».
    resource_modified: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "records": self.records,
            "stored": self.stored,
            "skipped": self.skipped,
            "resource_modified": self.resource_modified,
        }


def _parse_seized_on(raw: object) -> date | None:
    """`illegalseizuredate` → `date`, або `None`, якщо там не дата.

    Джерело віддає **timestamp**, а не дату (`"2022-08-05T15:00:00"`), хоча
    змістовно це доба; колонка в нас `DATE` (`app/models/stolen_vehicle.py`),
    тож час відкидається тут, а не в базі. Порожньою дата приходить у 2 787
    записів із 79 365 — це нормальний стан, а не збій: вердикт «у розшуку» від
    дати не залежить, вона потрібна показу.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip()).date()
    except ValueError:
        # Невідома форма дати не має валити прохід: авто в розшуку лишається
        # в розшуку й без дати, а зчеплення йде за VIN.
        return None


def _clean_text(raw: object) -> str | None:
    """Коротке текстове поле джерела → рядок або `None` (порожнє = немає)."""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    return value or None


def parse_records(records: Iterable[Any]) -> tuple[list[StolenVehicleRow], int, int]:
    """Відібрати записи з валідним VIN. Повертає (рядки, всього, відкинуто).

    🔴 VIN шукається спершу в `bodynumber`, потім у `chassisnumber` — саме в
    цьому порядку. `bodynumber` заповнений частіше (76,1 % проти 36,1 %) і
    частіше містить справжній VIN; `chassisnumber` — запасний бік, який на
    живому знімку рятує 7 897 записів, де номер кузова не VIN, а номер шасі —
    VIN. Обидва проходять **ту саму** `normalize_vin`, що й VIN з оголошення:
    правило працює лише тоді, коли обидва боки нормалізовані однаково.

    Запис, у якому VIN-а немає в жодному з полів, просто не повертається — він
    незчепний з оголошенням будь-яким способом, і в таблиці був би мертвою
    вагою, яка вміє лише помилково спрацювати.
    """
    rows: list[StolenVehicleRow] = []
    total = 0
    skipped = 0

    for record in records:
        total += 1
        if not isinstance(record, Mapping):
            skipped += 1
            continue

        vin = normalize_vin(_clean_text(record.get("bodynumber"))) or normalize_vin(
            _clean_text(record.get("chassisnumber"))
        )
        if vin is None:
            skipped += 1
            continue

        rows.append(
            StolenVehicleRow(
                vin=vin,
                seized_on=_parse_seized_on(record.get("illegalseizuredate")),
                brand=_clean_text(record.get("brand")),
                model=_clean_text(record.get("model")),
                color=_clean_text(record.get("color")),
                organ_unit=_clean_text(record.get("organunit")),
                # ⚠️ `vehiclenumber` і `enginenumber` не читаються навіть у
                # проміжний кортеж — не тому, що це дорого, а щоб їх не було
                # звідки випадково дописати в модель пізніше (§2.5.5 п. 6).
            )
        )

    return rows, total, skipped


def load_records(path: Path) -> list[Any]:
    """Прочитати файл ресурсу. Очікується суцільний JSON-масив об'єктів."""
    with path.open("rb") as handle:
        payload = json.load(handle)

    if not isinstance(payload, list):
        raise StolenVehicleImportError(
            f"очікувався JSON-масив записів, а прийшов {type(payload).__name__}"
        )
    return payload


async def replace_snapshot(
    session: AsyncSession,
    rows: Sequence[StolenVehicleRow],
    *,
    skipped: int = 0,
    now: datetime | None = None,
) -> int:
    """Замінити знімок цілком в одній транзакції. Повертає кількість рядків.

    🔴 Транзакція тут — і є суть функції. `DELETE` без наступного `INSERT`,
    видимий читачеві, означає «жодне авто не в розшуку»; тому обидва оператори
    й мітка свіжості комітяться разом або не комітяться зовсім.

    Викликач **не має** робити `commit()` до повернення звідси — і не має
    ловити виняток так, щоб транзакція лишилася наполовину застосованою:
    відкат мусить повернути попередній знімок цілим.
    """
    moment = now or datetime.now(UTC)

    await session.execute(delete(StolenVehicle))

    for start in range(0, len(rows), _INSERT_CHUNK):
        chunk = rows[start : start + _INSERT_CHUNK]
        await session.execute(
            insert(StolenVehicle),
            [
                {
                    "vin": row.vin,
                    "seized_on": row.seized_on,
                    "brand": row.brand,
                    "model": row.model,
                    "color": row.color,
                    "organ_unit": row.organ_unit,
                }
                for row in chunk
            ],
        )

    # Мітка свіжості — у тій самій транзакції, що й дані. Розійтися вони не
    # можуть у жодному напрямку: або є новий знімок і нова мітка, або старі
    # обидва.
    await session.execute(
        insert(RegistryImport)
        .values(
            dataset=REGISTRY_STOLEN_VEHICLES,
            imported_at=moment,
            rows=len(rows),
            skipped=skipped,
        )
        .on_conflict_do_update(
            index_elements=[RegistryImport.dataset],
            set_={"imported_at": moment, "rows": len(rows), "skipped": skipped},
        )
    )

    return len(rows)


def _read_and_parse(path: Path) -> tuple[list[StolenVehicleRow], int, int]:
    """Прочитати й одразу відфільтрувати — все, що робиться в чужому потоці.

    Разом, а не двома викликами, навмисно: між ними живе розібране дерево на
    79 365 словників, і повертати його в цикл подій означало б тримати цей пік
    пам'яті довше, ніж він потрібен. Сюди заходить шлях, звідси виходять уже
    відібрані рядки.
    """
    return parse_records(load_records(path))


async def import_stolen_vehicles(
    session: AsyncSession,
    *,
    client: DataGovUaClient | None = None,
    min_rows: int | None = None,
) -> StolenVehicleImportReport:
    """Повний прохід: CKAN → завантаження → фільтр за VIN → заміна знімка.

    Клієнта можна передати ззовні — тоді його час життя не наш; якщо не
    передали, створюємо власний і закриваємо. Так тест підставляє
    `httpx.MockTransport` і не ходить у портал.
    """
    floor = settings.carswanted_min_rows if min_rows is None else min_rows
    owned = client is None
    datagovua = client or DataGovUaClient()

    try:
        resource = await datagovua.find_resource(
            settings.carswanted_dataset_id,
            resource_id=settings.carswanted_resource_id or None,
            file_name=settings.carswanted_resource_file or None,
        )
        logger.info(
            "реєстр розшуку: ресурс %s (%s), джерело оновлене %s",
            resource.id,
            resource.name,
            resource.last_modified,
        )

        async with datagovua.download(resource.url) as path:
            # ⚠️ І читання файла, і розбір 35 МБ JSON — блокуючі й на секунди.
            # У потік їх разом, одним викликом: цикл подій воркера в цей час
            # обслуговує решту задач, а не стоїть (`app/mail/transport.py`).
            rows, total, skipped = await asyncio.to_thread(_read_and_parse, path)
    finally:
        if owned:
            await datagovua.aclose()

    # 🔴 Поріг перевіряється ДО `DELETE`. Після нього було б пізно: таблиця вже
    # порожня, і єдине, що лишається, — відкат, тобто той самий результат
    # дорожчою ціною. Обрізаний файл від джерела — це не підстава оголосити,
    # що розшук скінчився.
    if floor and len(rows) < floor:
        raise StolenVehicleImportError(
            f"у знімку лише {len(rows)} рядків із валідним VIN (поріг {floor}); "
            f"попередній знімок лишено без змін"
        )

    stored = await replace_snapshot(session, rows, skipped=skipped)
    logger.info(
        "реєстр розшуку залито: %d записів у файлі, %d збережено, %d відкинуто без VIN",
        total,
        stored,
        skipped,
    )

    return StolenVehicleImportReport(
        records=total,
        stored=stored,
        skipped=skipped,
        resource_modified=resource.last_modified,
    )


async def last_import_at(session: AsyncSession) -> datetime | None:
    """Коли реєстр розшуку востаннє вдало залили, або `None`, якщо ніколи.

    🔴 `None` тут означає «ми не знаємо», а не «розшуку немає», і споживач
    зобов'язаний розрізняти ці два стани: вердикт «не в розшуку» без свіжого
    знімка — це не відповідь, а вигадка (`app/models/stolen_vehicle.py`).
    """
    record = await session.get(RegistryImport, REGISTRY_STOLEN_VEHICLES)
    return record.imported_at if record is not None else None
