"""Імпорт лоту з файла: ідемпотентність, чесний звіт і невалідний VIN.

Тут уже є база: перевіряються не патерни, а те, що обіцяла задача — **повторний
імпорт того самого файла не плодить дублікатів**, і що команда каже людині
правду про те, що саме зробила.

⚠️ Фікстури ті самі синтетичні, що й у `test_parsing.py` (`fixtures/README.md`),
але для цього файла це майже неважливо: ідемпотентність тримається на
`uq_auction_lots_source_url`, а не на розмітці. Зміниться розмітка — зміняться
значення полів, а поведінка повторного запуску лишиться тією самою.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bidfax import BidfaxVinError, parse_lot_page
from app.models import AuctionLot, OdometerUnit
from app.services.bidfax_import import import_lot

TESLA_VIN = "5YJSA1E47LF415653"


async def _count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(AuctionLot)) or 0


# ──────────────────── 1. 🔴 ідемпотентність ──────────────────────────


async def test_importing_the_same_file_twice_creates_one_row(
    db_session: AsyncSession, lot_full: str
) -> None:
    """🔴 Головна обіцянка команди: другий запуск не дає другого рядка.

    Носій ідемпотентності — `uq_auction_lots_source_url` (задача 1 хвилі), і
    саме тому унікальність там за адресою, а не за VIN: одне авто може мати
    кілька лотів, але одна сторінка описує рівно один.
    """
    data = parse_lot_page(lot_full)

    first = await import_lot(db_session, data)
    assert first.created is True
    assert await _count(db_session) == 1

    second = await import_lot(db_session, data)
    # 🔴 Обидва твердження потрібні: рядок один — і команда це **каже**.
    assert second.created is False
    assert await _count(db_session) == 1
    assert second.lot.id == first.lot.id


async def test_a_repeated_import_refreshes_the_snapshot_time(
    db_session: AsyncSession, lot_full: str
) -> None:
    """`fetched_at` оновлюється на повторному імпорті — це мітка про **дані**.

    Вона відповідає на питання «наскільки це свіже», яке тут неминуче: джерело
    ми свідомо не перепитуємо, тож UI мусить могти сказати, знімок якої дати він
    показує (докстрінг моделі). Людина, що перезберегла сторінку, зробила її
    свіжішою — і це має бути видно.
    """
    data = parse_lot_page(lot_full)
    old = datetime(2026, 1, 1, tzinfo=UTC)
    new = datetime(2026, 9, 13, tzinfo=UTC)

    await import_lot(db_session, data, fetched_at=old)
    result = await import_lot(db_session, data, fetched_at=new)

    assert result.created is False
    assert result.lot.fetched_at == new


async def test_a_second_lot_of_the_same_car_is_a_second_row(
    db_session: AsyncSession, lot_full: str, lot_km: str
) -> None:
    """🔴 Той самий VIN на іншій сторінці — це **другий** рядок, а не оновлення.

    Авто продавали двічі (розбили → відновили → розбили знову), і саме ця
    послідовність і є аукціонною історією. Якби ідемпотентність спиралася на
    VIN, другий лот затер би перший і сховав від користувача найцікавіше.
    """
    first = parse_lot_page(lot_full)
    # Та сама машина, інша сторінка: беремо адресу іншого лоту, а VIN лишаємо.
    second_html = lot_km.replace("2hgfc2f69kh512345", TESLA_VIN.lower()).replace(
        "2HGFC2F69KH512345", TESLA_VIN
    )
    second = parse_lot_page(second_html)

    assert first.vin == second.vin
    assert first.source_url != second.source_url

    await import_lot(db_session, first)
    await import_lot(db_session, second)

    assert await _count(db_session) == 2
    vins = (await db_session.scalars(select(AuctionLot.vin))).all()
    assert vins == [TESLA_VIN, TESLA_VIN]


# ──────────────── 2. те, що записалось, — те, що прочитали ───────────


async def test_everything_the_card_showed_lands_in_the_row(
    db_session: AsyncSession, lot_full: str
) -> None:
    """Повна картка лягає цілою — разом з одиницею пробігу й валютою."""
    result = await import_lot(db_session, parse_lot_page(lot_full))
    lot = result.lot

    assert lot.vin == TESLA_VIN
    assert lot.lot_number == "25493205"
    assert lot.auction == "Copart"
    assert lot.sale_price == Decimal("11750")
    assert lot.currency == "USD"
    assert lot.odometer_value == 45_000
    assert lot.odometer_unit is OdometerUnit.MI
    assert lot.primary_damage == "FRONT END"
    assert lot.title_status == "SALVAGE"
    assert lot.make == "TESLA"
    assert lot.year == 2020


async def test_a_lot_without_a_price_is_stored_all_the_same(
    db_session: AsyncSession, lot_no_price: str
) -> None:
    """Лот без ціни записується — з `None` у ціні, а не з нулем.

    Нуль означав би «продано за $0», а це інше твердження, ніж «ціни не було».
    """
    lot = (await import_lot(db_session, parse_lot_page(lot_no_price))).lot
    assert lot.sale_price is None
    assert lot.currency is None
    assert lot.vin == "WA1CFAFP9DA070855"


async def test_an_odometer_without_a_unit_is_stored_without_one(
    db_session: AsyncSession, lot_no_unit: str
) -> None:
    """🔴 Число без одиниці лягає в базу **без** одиниці.

    Останній рубіж того самого рішення: якби одиницю домислили тут, у базі вона
    була б нерозрізненна від прочитаної. `odometer_unit` nullable саме для цього.
    """
    lot = (await import_lot(db_session, parse_lot_page(lot_no_unit))).lot
    assert lot.odometer_value == 93_212
    assert lot.odometer_unit is None


# ─────────────── 3. 🔴 невалідний VIN у сховище не йде ────────────────


async def test_a_broken_vin_never_reaches_the_storage(
    db_session: AsyncSession, lot_broken_vin: str
) -> None:
    """🔴 Рядок із невалідним VIN не потрапляє в базу — падає раніше.

    Межа стоїть у парсері (`BidfaxVinError`), тобто до сесії справа не доходить
    узагалі. Це те саме правило, що в `stolen_vehicles` і в задачі 1: зчепити
    такий рядок з оголошенням нічим, а спроба зчепити «як є» вже дала 1,7 %
    хибних спрацювань (§2.5.5 п. 4).
    """
    with pytest.raises(BidfaxVinError):
        parse_lot_page(lot_broken_vin)

    assert await _count(db_session) == 0


# ─────────────────── 4. звіт, який читає людина ───────────────────────


async def test_the_report_says_what_happened(db_session: AsyncSession, lot_full: str) -> None:
    """Команда друкує, що саме записано, — і різними словами для двох випадків."""
    data = parse_lot_page(lot_full)

    added = (await import_lot(db_session, data)).as_line()
    assert added.startswith("додано:")
    assert TESLA_VIN in added
    assert "25493205" in added
    # 🔴 Одометр друкується **з одиницею** — інакше людина прочитає милі як км.
    assert "45000 mi" in added
    assert data.source_url in added

    repeated = (await import_lot(db_session, data)).as_line()
    assert repeated.startswith("оновлено")
    assert "вже була" in repeated


async def test_the_report_never_prints_a_bare_odometer_number(
    db_session: AsyncSession, lot_no_unit: str
) -> None:
    """🔴 Одометр без розпізнаної одиниці друкується з явним застереженням.

    Голе «93212» у виводі прочиталося б як кілометри — те саме, від чого
    захищає окрема колонка, тільки на рівні тексту в терміналі.
    """
    line = (await import_lot(db_session, parse_lot_page(lot_no_unit))).as_line()
    assert "93212 (одиниця невідома)" in line
