"""Імпорт року реєстру МВС у `vehicle_registrations` — качає, парсить, пише пачками.

Це та функція, яку викличе місячна Celery-задача (окрема задача хвилі). Тут
самого Celery немає й `beat_schedule` не чіпається: сервіс приймає сесію і рік,
робить один прохід і повертає звіт — так само, як `run_price_aggregation`.

Стратегія оновлення
───────────────────
🔴 **Роки 2021–2025 закриті й незмінні — качаються ОДИН раз.** Щомісяця
перезаливається **лише поточний рік** (~50 МБ проти 580 МБ за всі, §2.5.6
рекомендація 3). Перевірка «цей рік уже залитий і закритий» стоїть **до**
завантаження, не після: інакше вона економила б лише запис у базу, а трафік і
415–817 МБ розбору витрачались би дарма.

Рік вважається закритим, коли він `<= settings.mvs_last_closed_year` **і** в
`vehicle_registry_imports` уже є рядок про його успішне заливання. Двох умов, а
не однієї, бо вони означають різне: перша — «МВС його більше не міняє», друга —
«ми його вже взяли». Закритий рік, якого ми ще не бачили, качається (це
початкове наповнення), а незакритий перезаливається завжди.

Ідемпотентність
───────────────
`INSERT … ON CONFLICT DO NOTHING` за натуральним ключем
`(vin, registered_on, oper_code)` — рішення задачі 0, разом із його чесно
записаною ціною (дві дії з однаковим кодом того самого дня злипаються). Через
це прохід **перезапускний із будь-якого місця**: обірвався на півдорозі —
запусти ще раз, дублів не буде.

⚠️ **Пачки комітяться по ходу, а не одною транзакцією на рік.** Це свідомий
обмін: одна транзакція на 2,3 млн рядків дала б атомарність «або весь рік, або
нічого», але тримала б відкритою транзакцію на десятки хвилин і виросла б у
WAL. Замість атомарності тут перезапускність — і вона можлива саме завдяки
`ON CONFLICT DO NOTHING`. Наслідок, про який треба знати: після обриву в базі
лежить **частина** року, і `vehicle_registry_imports` про цей рік ще не знає,
тобто наступний прохід дозаллє решту.

Пам'ять
───────
🔴 **Жодного `read()`, жодного `list(...)` на весь файл і жодного ORM-об'єкта на
рядок.** У пам'яті живуть рівно: один кусок завантаження (1 МБ), один рядок
CSV і одна пачка словників (`mvs_import_batch_rows`, типово 5 000). Тримати
11,87 млн об'єктів у сесії — це кілька гігабайтів RSS і смерть воркера, тому
сесія тут використовується для `execute`, а не як `identity map`.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    VehicleOperCode,
    VehicleOperGroup,
    VehicleRegistration,
    VehicleRegistryImport,
)
from app.mvs import (
    MIN_YEAR,
    CkanClient,
    ParseCounters,
    RegistrationRow,
    RegistryResource,
    iter_registrations,
    open_registry_csv,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class RegistryImportReport:
    """Що зробив один прохід імпорту — у лог, у result backend і в таблицю стану.

    Форма та сама, що в `PollResult` і `PriceAggregateReport`: датаклас із
    `as_dict()`, щоб Celery міг покласти його в result backend без окремого
    серіалізатора.
    """

    year: int
    #: Рядків прочитано з CSV, включно з відкинутими.
    rows_read: int = 0
    #: Рядків **реально доданих** у `vehicle_registrations`. На повторному
    #: заливанні того самого року близьке до нуля — це нормально й означає, що
    #: ідемпотентність працює.
    rows_written: int = 0
    #: Відкинуто через VIN, який не є VIN-ом за формою. Очікувані 1,6–2,1 %.
    rows_skipped_vin: int = 0
    #: Відкинуто через зламану структуру рядка. Очікується нуль.
    rows_skipped_broken: int = 0
    #: Скільки кодів операцій уперше побачено й додано в довідник як `unknown`.
    oper_codes_added: int = 0
    #: `resource_id` ресурсу, з якого залито, — його ж видно в таблиці стану.
    resource_id: str | None = None
    #: `last_modified` ресурсу: **дата, на яку дані**. `None` — свіжість невідома.
    resource_modified_at: datetime | None = None
    #: Прохід не качав нічого, бо рік закритий і вже залитий.
    skipped_closed: bool = False

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        moment = self.resource_modified_at
        payload["resource_modified_at"] = moment.isoformat() if moment else None
        return payload


@dataclass(slots=True)
class _OperCodeSink:
    """Накопичувач нових кодів операцій, побачених за прохід.

    🔴 **Невідомий код — це група `unknown`, а не помилка.** §2.5.6 п. 4:
    трапляється 129 кодів, і перелік **не стабільний між роками** — у 2026
    з'явилося п'ять нових, 22 старих не трапилось жодного разу. Тому довідник
    живе даними, `oper_code` навмисно не FK, і новий код МВС не має права
    валити місячний імпорт.

    Назва операції пишеться **та, що приїхала в файлі**, а група лишається
    `unknown` доти, доки людина не розкласифікує код. Гадати групу за текстом
    назви («є слово ПЕРЕРЕЄСТРАЦІЯ → зміна власника») тут не можна: серед
    технічних дій є `410` «ПЕРЕРЕЄСТРАЦІЯ ПРИ ЗАМІНІ НОМЕРНОГО ЗНАКУ», і така
    евристика зарахувала б заміну номера як зміну власника, тобто **збрехала б
    у головному числі продукту**.
    """

    #: Код → назва. `dict`, а не `set`, бо назву теж треба донести до довідника.
    seen: dict[int, str] = field(default_factory=dict)

    def note(self, row: RegistrationRow) -> None:
        self.seen.setdefault(row.oper_code, row.oper_name)


#: 🔴 Стеля числа bind-параметрів в одному запиті на боці PostgreSQL: розмір
#: поля в протоколі — `int16`, тобто 32 767, і це межа СЕРВЕРА, а не наша.
#: Перевищення — не повільний запит, а `InterfaceError: the number of query
#: arguments cannot exceed 32767`, тобто імпорт, який падає завжди.
_MAX_QUERY_PARAMS: Final = 32_767

#: Скільки колонок пише `_as_values` на рядок. Саме на це число множиться пачка,
#: перетворюючись на параметри запиту.
_COLUMNS_PER_ROW: Final = 11


def _effective_batch_rows() -> int:
    """Скільки рядків реально класти в один `INSERT`.

    ⚠️ **`MVS_IMPORT_BATCH_ROWS` — це побажання, а не остаточне число.** Пачка
    на 5 000 рядків — це 5 000 × 11 = 55 000 bind-параметрів, тобто вдвічі
    більше за те, що PostgreSQL узагалі здатен прийняти в одному запиті. Тому
    межа рахується тут і стоїть **між** налаштуванням і запитом: людина не має
    ні знати про `int16` у протоколі, ні ділити подумки на кількість колонок,
    а помилитися в цьому числі так, щоб імпорт падав, — не має бути можливості.

    Обрізання мовчазне навмисно: це не збій конфігурації, а фізична межа, і
    єдина осмислена реакція на неї — взяти найбільше з можливого.
    """
    wanted = max(settings.mvs_import_batch_rows, 1)
    return min(wanted, _MAX_QUERY_PARAMS // _COLUMNS_PER_ROW)


def _as_values(row: RegistrationRow, year: int) -> dict[str, Any]:
    """`RegistrationRow` → словник для `INSERT`.

    Словники, а не ORM-об'єкти: 11,87 млн `VehicleRegistration()` у сесії — це
    саме той спосіб з'їсти всю пам'ять, від якого застерігає задача.
    """
    return {
        "vin": row.vin,
        "registered_on": row.registered_on,
        "oper_code": row.oper_code,
        "brand": row.brand,
        "model": row.model,
        "make_year": row.make_year,
        "color": row.color,
        "body": row.body,
        "fuel": row.fuel,
        "capacity": row.capacity,
        "source_year": year,
    }


async def _flush(session: AsyncSession, batch: list[dict[str, Any]]) -> int:
    """Записати пачку й повернути, скільки рядків справді додалося.

    `RETURNING id` разом із `ON CONFLICT DO NOTHING` — це і є відповідь «скільки
    з них були новими»: конфліктні рядки в `RETURNING` не потрапляють. Тому
    `rows_written` — виміряне число, а не `len(batch)`.
    """
    if not batch:
        return 0
    statement = (
        pg_insert(VehicleRegistration)
        .values(batch)
        .on_conflict_do_nothing(constraint="uq_vehicle_registrations_key")
        .returning(VehicleRegistration.id)
    )
    written = len((await session.scalars(statement)).all())
    await session.commit()
    return written


async def _merge_oper_codes(session: AsyncSession, sink: _OperCodeSink) -> int:
    """Долити в довідник коди, яких там ще немає, з групою `unknown`.

    `ON CONFLICT DO NOTHING`, а **не** `DO UPDATE`: якщо код у довіднику вже є,
    там може лежати рука людини — уточнена назва й справжня група замість
    `unknown`. `DO UPDATE` затирав би цю роботу щомісяця й повертав би групу в
    `unknown`, тобто ламав би рахунок власників раз на місяць.

    Повертає кількість справді доданих кодів — знову через `RETURNING`.
    """
    if not sink.seen:
        return 0
    statement = (
        pg_insert(VehicleOperCode)
        .values(
            [
                {"code": code, "name": name, "group": VehicleOperGroup.UNKNOWN}
                for code, name in sorted(sink.seen.items())
            ]
        )
        .on_conflict_do_nothing(index_elements=[VehicleOperCode.code])
        .returning(VehicleOperCode.code)
    )
    added = (await session.scalars(statement)).all()
    await session.commit()
    if added:
        logger.info(
            "Реєстр МВС: у довідник додано %s нових кодів операцій як `unknown`: %s",
            len(added),
            ", ".join(str(code) for code in sorted(added)),
        )
    return len(added)


async def _remember_import(
    session: AsyncSession,
    *,
    report: RegistryImportReport,
    resource: RegistryResource,
    closed: bool,
) -> None:
    """Записати стан імпорту року — один рядок на рік, `DO UPDATE`.

    `DO UPDATE`, на відміну від решти записів тут: це не дані набору, а **наш
    поточний стан**, і у нього рівно одне актуальне значення на рік. Місячний
    прохід по 2026 має оновити той самий рядок, а не додати другий.
    """
    statement = pg_insert(VehicleRegistryImport).values(
        source_year=report.year,
        resource_id=resource.resource_id,
        resource_modified_at=resource.modified_at,
        imported_at=datetime.now(UTC),
        is_closed=closed,
        rows_read=report.rows_read,
        rows_written=report.rows_written,
        rows_skipped_vin=report.rows_skipped_vin,
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[VehicleRegistryImport.source_year],
            set_={
                "resource_id": statement.excluded.resource_id,
                "resource_modified_at": statement.excluded.resource_modified_at,
                "imported_at": statement.excluded.imported_at,
                "is_closed": statement.excluded.is_closed,
                "rows_read": statement.excluded.rows_read,
                "rows_written": statement.excluded.rows_written,
                "rows_skipped_vin": statement.excluded.rows_skipped_vin,
            },
        )
    )
    await session.commit()


async def is_year_closed(session: AsyncSession, year: int) -> bool:
    """Чи цей рік уже залитий і більше не перекачується.

    Дві умови разом, і кожна означає своє:

    * `year <= settings.mvs_last_closed_year` — **МВС його більше не міняє**;
    * рядок у `vehicle_registry_imports` — **ми його вже взяли**.

    Закритий рік, якого ми ще не бачили, качається (початкове наповнення);
    поточний рік перезаливається завжди, скільки б разів його не брали.
    """
    if year > settings.mvs_last_closed_year:
        return False
    stored = await session.scalar(
        select(func.count())
        .select_from(VehicleRegistryImport)
        .where(VehicleRegistryImport.source_year == year)
    )
    return bool(stored)


async def select_pending_year(session: AsyncSession, *, today: date | None = None) -> int | None:
    """Який рік брати цим тіком — або `None`, якщо брати нічого.

    🔴 **Один рік за тік, а не всі шість в одному виклику.** Перше наповнення —
    це 580 МБ і 11,87 млн рядків, тобто години роботи. Однією задачею це
    неможливо: `task_time_limit=600` у `app/worker.py` уб'є її на десятій
    хвилині, і вбиватиме щоразу, тобто ранні роки не заллються ніколи. Тому
    задача бере рівно один рік, виходить, і наступний тік бере наступний
    незалитий — імпорт **продовжуваний за побудовою**, а не завдяки тому, що
    хтось згадав його доштовхнути.

    Порядок вибору — від найдавнішого незалитого до поточного:

    1. **найраніший рік у діапазоні `MIN_YEAR…поточний`, про який у
       `vehicle_registry_imports` ще немає рядка** — це початкове наповнення;
    2. якщо всі роки вже бачені — **поточний рік**: він єдиний, що
       перезаливається (`is_year_closed` пускає його завжди);
    3. `None` — поточний рік іще не настав у межах `MIN_YEAR` (можливо лише при
       зсунутому годиннику або хибному `MIN_YEAR`).

    ⚠️ Рядок у `vehicle_registry_imports` з'являється **лише після повного**
    проходу по року (`_remember_import` у самому кінці). Тож обірваний на
    півдорозі рік лишається «не баченим» і буде взятий наступним тіком ще раз —
    і дозаллє решту, бо `ON CONFLICT DO NOTHING` не дає дублів. Це і є
    відповідь на «перезапуск після падіння не має починати все з нуля»: з нуля
    він почне **читання файла**, але не запис у базу.
    """
    current_year = (today or datetime.now(UTC).date()).year
    if current_year < MIN_YEAR:
        return None

    seen = set(
        (
            await session.scalars(
                select(VehicleRegistryImport.source_year).where(
                    VehicleRegistryImport.source_year.between(MIN_YEAR, current_year)
                )
            )
        ).all()
    )
    for year in range(MIN_YEAR, current_year + 1):
        if year not in seen:
            return year
    return current_year


async def import_registry_year(
    session: AsyncSession,
    year: int,
    *,
    ckan: CkanClient | None = None,
    force: bool = False,
) -> RegistryImportReport:
    """Залити один рік набору МВС у `vehicle_registrations`.

    Прохід: `package_show` → вибір ресурсу за `resource_id` → потокове
    завантаження ZIP у тимчасовий файл → потокове читання CSV із ZIP → пачки по
    `mvs_import_batch_rows` → злиття довідника кодів → запис стану.

    `force=True` качає рік навіть закритим — для ручного перезаливання, коли МВС
    таки перезалило старий рік. Автоматичний виклик його не ставить: сенс
    закритих років саме в тому, щоб щомісяця не качати 580 МБ.

    `ckan` передається знадвору лише в тестах (там у нього підставлений
    `httpx.MockTransport`); у бойовому виклику сервіс створює клієнта сам і
    сам його закриває.
    """
    report = RegistryImportReport(year=year)

    if not force and await is_year_closed(session, year):
        report.skipped_closed = True
        logger.info("Реєстр МВС: %s рік закритий і вже залитий — пропускаю", year)
        return report

    if ckan is not None:
        return await _run_import(session, year, ckan, report)
    async with CkanClient() as client:
        return await _run_import(session, year, client, report)


async def _run_import(
    session: AsyncSession,
    year: int,
    ckan: CkanClient,
    report: RegistryImportReport,
) -> RegistryImportReport:
    """Тіло проходу — окремо, щоб не дублювати його в двох гілках `ckan`."""
    resource = await ckan.find_resource(year)
    report.resource_id = resource.resource_id
    report.resource_modified_at = resource.modified_at
    logger.info(
        "Реєстр МВС: беру %s рік, ресурс %s, дані станом на %s",
        year,
        resource.resource_id,
        resource.modified_at.isoformat() if resource.modified_at else "невідомо",
    )

    counters = ParseCounters()
    sink = _OperCodeSink()
    batch: list[dict[str, Any]] = []
    batch_size = _effective_batch_rows()

    async with ckan.download(resource) as archive:
        with open_registry_csv(archive) as stream:
            for row in iter_registrations(stream, counters=counters):
                sink.note(row)
                batch.append(_as_values(row, year))
                if len(batch) >= batch_size:
                    report.rows_written += await _flush(session, batch)
                    batch.clear()
            report.rows_written += await _flush(session, batch)
            batch.clear()

    report.rows_read = counters.read
    report.rows_skipped_vin = counters.skipped_vin
    report.rows_skipped_broken = counters.skipped_broken
    report.oper_codes_added = await _merge_oper_codes(session, sink)

    closed = year <= settings.mvs_last_closed_year
    await _remember_import(session, report=report, resource=resource, closed=closed)

    logger.info(
        "Реєстр МВС: %s рік залито — прочитано %s, додано %s, "
        "пропущено через VIN %s, зламаних %s, нових кодів %s",
        year,
        report.rows_read,
        report.rows_written,
        report.rows_skipped_vin,
        report.rows_skipped_broken,
        report.oper_codes_added,
    )
    return report
