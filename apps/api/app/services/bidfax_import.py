"""Запис розібраного лоту bidfax у сховище — по одному файлу, руками.

Місія М100, задача 2 хвилі. Сервіс між чистим парсером (`app/bidfax/parsing.py`)
і таблицею `auction_lots`: бере вже розібрану структуру й кладе її рядком.
Викликає його `scripts/import_bidfax_lot.py`.

Чому імпорт поштучний, а не проходом
────────────────────────────────────
🔴 Тому що джерела немає. `bidfax.info` віддає нашому серверу 403 на все,
включно з `/robots.txt` (§2.5.8 п. 2), тож автоматичного наповнення тут не буде
доти, доки не з'явиться транспорт (напрям М12) або домовленість. Наповнення
йде так: людина відкриває сторінку лоту у **своєму** браузері, зберігає HTML і
згодовує файл команді.

Наслідок, про який мусить знати кожен, хто читатиме цю таблицю:
⚠️ **порожня вибірка означає «ми ще не дивилися цей VIN», а не «лотів немає»** —
те саме попередження, що в докстрінгу моделі, і тут воно гостріше за все.

Ідемпотентність
───────────────
`INSERT … ON CONFLICT DO UPDATE` за `uq_auction_lots_source_url` — тією самою
унікальністю, яку задача 1 завела саме під це. Повторний імпорт того самого
файла **не** плодить дублікатів: він оновлює наявний рядок.

🔴 Чому `DO UPDATE`, а не `DO NOTHING` (як у `vehicle_registry_import`): там
джерело — місячний реєстр, де рядок про минулу дію більше не змінюється, і
повторне заливання того самого року має бути дешевим no-op. Тут навпаки —
людина перезберігає сторінку саме тоді, коли на ній щось з'явилося (ціна
продажу після завершення торгів, уточнений одометр). `DO NOTHING` означав би,
що виправити один раз криво збережений лот можна лише руками в SQL.

⚠️ Ціна цього рішення названа чесно: повторний імпорт **затирає** попередні
значення полів, включно з тими, що стали `None`. Тобто гірший файл перезаписує
кращий. Це свідомий обмін — остання збережена сторінка вважається найближчою до
правди, бо аукціонна картка з часом доповнюється, а не порожніє.

`fetched_at` при цьому оновлюється завжди: мітка про **дані**, а не про рядок
(докстрінг моделі), і після перезбереження сторінки вона мусить показувати
свіжий знімок.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.bidfax import AuctionLotData
from app.models import AuctionLot

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LotImportResult:
    """Що саме сталося з одним файлом — щоб команда могла це чесно надрукувати.

    Форма та сама, що в `RegistryImportReport`: датаклас, який знає, як показати
    себе людині. Різниця лише в масштабі — там прохід по мільйонах рядків, тут
    один лот, тому й полів рівно стільки, щоб відповісти на два питання:
    «записалося?» і «це новий рядок чи оновлення наявного?».
    """

    #: Рядок у базі після імпорту — уже з `id`.
    lot: AuctionLot
    #: 🔴 `False` означає, що спрацювала ідемпотентність: цю сторінку вже
    #: імпортували, і другого рядка не з'явилось. Саме це число має бачити
    #: людина, щоб повторний запуск не виглядав як успішне додавання дубліката.
    created: bool

    def as_line(self) -> str:
        """Один рядок звіту для терміналу."""
        action = "додано" if self.created else "оновлено (ця сторінка вже була)"
        lot = self.lot
        car = " ".join(part for part in (str(lot.year or ""), lot.make, lot.model) if part)
        odometer = (
            f"{lot.odometer_value} {lot.odometer_unit.value}"
            if lot.odometer_value is not None and lot.odometer_unit is not None
            # 🔴 Число без одиниці показуємо саме так — з явним «одиниця
            # невідома», а не голим числом: мовчазне «45000» читалося б як
            # кілометри, а на американських аукціонах це милі (різниця в 1,6
            # раза). Той самий принцип, що й у колонці `odometer_unit`.
            else f"{lot.odometer_value} (одиниця невідома)"
            if lot.odometer_value is not None
            else "—"
        )
        price = f"{lot.sale_price} {lot.currency or ''}".strip() if lot.sale_price else "—"
        return (
            f"{action}: лот {lot.lot_number or '?'} • VIN {lot.vin} • {car or '?'}\n"
            f"  аукціон: {lot.auction or '—'} • продано: {lot.sold_at or '—'} • ціна: {price}\n"
            f"  одометр: {odometer} • тайтл: {lot.title_status or '—'}\n"
            f"  пошкодження: {lot.primary_damage or '—'}"
            + (f" + {lot.secondary_damage}" if lot.secondary_damage else "")
            + f"\n  {lot.source_url}"
        )


def _as_values(data: AuctionLotData, fetched_at: datetime) -> dict[str, Any]:
    """`AuctionLotData` → словник під колонки `auction_lots`.

    🔴 Перелічено поіменно, а не `asdict()`: структура парсера й рядок таблиці
    збігаються сьогодні, але це різні речі, і мовчазне розповзання «нове поле в
    парсері само поїхало в базу» тут небажане. Фото серед полів немає — ні тут,
    ні там (рішення власника продукту).
    """
    return {
        "vin": data.vin,
        "source_url": data.source_url,
        "lot_number": data.lot_number,
        "auction": data.auction,
        "sold_at": data.sold_at,
        "sale_price": data.sale_price,
        "currency": data.currency,
        "odometer_value": data.odometer_value,
        "odometer_unit": data.odometer_unit,
        "primary_damage": data.primary_damage,
        "secondary_damage": data.secondary_damage,
        "title_status": data.title_status,
        "make": data.make,
        "model": data.model,
        "year": data.year,
        "color": data.color,
        "fetched_at": fetched_at,
    }


async def import_lot(
    session: AsyncSession,
    data: AuctionLotData,
    *,
    fetched_at: datetime | None = None,
) -> LotImportResult:
    """Записати один розібраний лот. Повторний виклик не створює дубліката.

    `fetched_at` — коли ці дані до нас потрапили. Типово «зараз»: людина щойно
    зберегла сторінку. Параметром він є заради тестів і заради випадку, коли
    файл лежав на диску давно й це відомо.

    🔴 VIN тут уже нормалізований — це зробив парсер (`_require_vin`), і рядок
    з невалідним VIN до цієї функції не доходить взагалі: `parse_lot_page`
    падає з `BidfaxVinError` раніше. Другої перевірки тут немає навмисно —
    валідатор на проєкт один (`app.core.vin.normalize_vin`), і дві копії того
    самого правила, що розійшлися, вже коштували 1,7 % хибних збігів
    (§2.5.5 п. 4).
    """
    values = _as_values(data, fetched_at or datetime.now(UTC))

    # 🔴 Чи вже існує рядок із цією адресою — питаємо **до** вставки, бо саме це
    # число людина побачить у звіті («додано» проти «оновлено»), і збрехати в
    # ньому означало б показати повторний імпорт як успішне додавання, тобто
    # приховати рівно ту ідемпотентність, заради якої все й робилося.
    #
    # ⚠️ Гонка тут теоретично можлива (хтось вставив той самий URL між SELECT і
    # INSERT), але наслідок її — неточне слово у звіті, а не дублікат: від
    # дубліката стереже `uq_auction_lots_source_url` у базі, а не ця перевірка.
    # Наповнення поштучне й ручне, тож двох одночасних імпортів того самого
    # файла тут не буває.
    existed = await session.scalar(
        select(AuctionLot.id).where(AuctionLot.source_url == data.source_url)
    )

    statement = (
        pg_insert(AuctionLot)
        .values(values)
        .on_conflict_do_update(
            constraint="uq_auction_lots_source_url",
            # `source_url` не оновлюємо: він і є ключем конфлікту, тобто вже
            # дорівнює тому, що ми записуємо.
            set_={key: value for key, value in values.items() if key != "source_url"},
        )
        .returning(AuctionLot)
    )
    result = await session.execute(statement, execution_options={"populate_existing": True})
    lot = result.scalar_one()
    await session.flush()

    logger.info(
        "Імпортовано лот bidfax %s (VIN %s): %s",
        lot.lot_number,
        lot.vin,
        "новий рядок" if existed is None else "оновлено наявний",
    )
    return LotImportResult(lot=lot, created=existed is None)
