"""Ряд пробігу: чи потрапляє пробіг у зліпок і чи не вигадується там, де його немає.

Місія М8, пункт 7. До міграції `b8e2d4a71f39` `listing_snapshots` тримав лише
ціну, валюту, заголовок, опис і стан, а пробіг жив у `listings.raw->'params'` —
тобто **тільки в останньому стані**: нова відповідь OLX затирала попередню.
Сказати «було 258 тис., стало 261 тис.» не було з чого.

Головне твердження файла — **зміна самого лише пробігу породжує новий зліпок**.
Це свідоме рішення (див. докстрінг `_content_changed`), і саме воно тут
перевіряється дослівно: якби пробіг записувався лише попутно зі зміною ціни,
ряд мовчав би рівно там, де має сказати головне — на скрученому одометрі, де
більше не міняється нічого.

🔴 **Друга половина файла — про те, що нуль не вигадується.** `None` і `0` —
різні відповіді на всьому шляху: `None` означає «пробігу в оголошенні немає»
(не-авто, нове авто з формою «без пробігу»), `0` — «продавець вказав нульовий
пробіг». Підставити нуль замість `None` означало б намалювати падіння в
підлогу там, де продавець просто не заповнив поле.

⚠️ **Значення — у тисячах кілометрів**, і жодного переведення ніде немає: так
його тримають обидва джерела («116 тис.км.» в OLX, «258 тис. км» у картці
AUTO.RIA). Помилка тут коштує рівно тисячу разів.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ListingSnapshot, ListingStatus
from app.olx import Offer
from app.olx.models import MILEAGE_PARAM_KEY, parse_mileage_thou
from app.services.listings import ListingStore
from tests.test_polling import offer_payload

#: Одне оголошення на весь файл — історія ведеться саме по ньому.
CAR_ID = 934152737


def car_payload(olx_id: int = CAR_ID, *, mileage: Any = 258, **kwargs: Any) -> dict[str, Any]:
    """Авто-оголошення з пробігом у `params[]`.

    `mileage=None` прибирає ключ зовсім — це саме той стан, який означає
    «пробігу в оголошенні немає», і підміняти його нулем не можна.
    """
    payload = offer_payload(olx_id, **kwargs)
    if mileage is not None:
        payload["params"].append(
            {"key": MILEAGE_PARAM_KEY, "name": "Пробіг", "type": "input", "value": mileage}
        )
    return payload


async def _snapshots(session: AsyncSession, listing_id: int) -> list[ListingSnapshot]:
    """Уся історія оголошення від найстарішого зліпка.

    `flush` перед вибіркою обов'язковий: `ListingStore` додає зліпок у сесію
    (`session.add`), а не пише його одразу, тож без злиття запит побачив би
    порожню таблицю й тест був би вічно червоним із неправильної причини.
    """
    await session.flush()
    rows = await session.execute(
        select(ListingSnapshot)
        .where(ListingSnapshot.listing_id == listing_id)
        .order_by(ListingSnapshot.captured_at, ListingSnapshot.id)
    )
    return list(rows.scalars())


# ──────────────────────── розбір значення з `params[]` ────────────────────────


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # Картка AUTO.RIA кладе число (`app/autoria/parsing.py`).
        (258, 258),
        # OLX пише прозою — одиниця тут суфікс, а не множник.
        ("116 тис.км.", 116),
        # Сусідній `motor_year` приходить із хвостовим пробілом — тут те саме.
        ("370 ", 370),
        # Форма `select`, яку поле типу `input` теж може прийняти.
        ({"label": "261"}, 261),
        ({"key": "94"}, 94),
        # Розряди через нерозривний пробіл трапляються в розмітці.
        ("1\xa0052", 1052),
        # 🔴 Нуль — законне значення, а не «немає».
        (0, 0),
        # `bool` — підклас `int`; `int(True)` дав би одиницю замість чесного `None`.
        (True, None),
        # Форма «без пробігу» числа не містить навмисно.
        ("без пробігу", None),
        ("", None),
    ],
)
def test_mileage_is_read_from_every_dialect(value: Any, expected: int | None) -> None:
    """Обидва джерела пишуть той самий ключ по-різному — читач має знати всі форми."""
    params = [{"key": MILEAGE_PARAM_KEY, "value": value}]

    assert parse_mileage_thou(params) == expected


def test_missing_key_is_none_and_never_zero() -> None:
    """🔴 «Пробігу немає» — це `None`. Нуль стверджував би виміряний нульовий пробіг."""
    assert parse_mileage_thou([{"key": "car_body", "value": "Седан"}]) is None
    assert parse_mileage_thou([]) is None
    # `raw` архівного оголошення витерте, а не-OLX джерела можуть не дати `params` зовсім.
    assert parse_mileage_thou(None) is None


# ───────────────────────────── запис у зліпок ─────────────────────────────


async def test_first_snapshot_carries_mileage(db_session: AsyncSession) -> None:
    """Перший зліпок пишеться разом з оголошенням — пробіг має бути вже в ньому."""
    stored = await ListingStore(db_session).save_many([Offer.from_api(car_payload())])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert [snapshot.mileage_thou for snapshot in snapshots] == [258]


async def test_mileage_change_alone_writes_a_new_snapshot(db_session: AsyncSession) -> None:
    """🔴 Головне твердження файла: пробіг змінився — ряд отримав точку.

    Усе інше в оголошенні лишається тим самим: ні ціна, ні заголовок, ні опис
    не рухаються. Якби пробіг не входив у `_content_changed`, другий зліпок не
    з'явився б зовсім, і ряд мовчав би саме в тому випадку, заради якого
    існує.
    """
    store = ListingStore(db_session)
    first = await store.save_many([Offer.from_api(car_payload(mileage=258))])
    second = await store.save_many([Offer.from_api(car_payload(mileage=261))])

    assert second[0].changed is True, "зміна пробігу — це зміна змісту"
    snapshots = await _snapshots(db_session, first[0].listing_id)
    assert [snapshot.mileage_thou for snapshot in snapshots] == [258, 261]
    # Ціна при цьому не рухалася — точка ряду з'явилася саме через пробіг.
    assert {snapshot.price for snapshot in snapshots} == {snapshots[0].price}


async def test_unchanged_mileage_does_not_multiply_snapshots(db_session: AsyncSession) -> None:
    """Той самий пробіг у наступному проході — не подія.

    Дзеркало попереднього тесту: без нього «пробіг у зліпку» можна було б
    «полагодити», записуючи зліпок щопроходу, і таблиця росла б на десятки
    рядків за годину на кожне оголошення.
    """
    store = ListingStore(db_session)
    stored = await store.save_many([Offer.from_api(car_payload(mileage=258))])
    await store.save_many([Offer.from_api(car_payload(mileage=258))])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert len(snapshots) == 1, "однаковий пробіг не має породжувати другий зліпок"


async def test_listing_without_mileage_is_saved_with_none(db_session: AsyncSession) -> None:
    """Оголошення без пробігу (квартира, телефон) пишеться й не ламається.

    🔴 Саме `None`, а не `0`: нуль тут означав би авто з нульовим пробігом.
    """
    stored = await ListingStore(db_session).save_many([Offer.from_api(car_payload(mileage=None))])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert len(snapshots) == 1
    assert snapshots[0].mileage_thou is None


async def test_zero_mileage_is_kept_as_zero(db_session: AsyncSession) -> None:
    """Нове авто з нульовим пробігом — це нуль, а не «немає».

    Дзеркало попереднього тесту. Обидві помилки — «нуль замість None» і «None
    замість нуля» — однаково перетворюють ряд на вигадку.
    """
    stored = await ListingStore(db_session).save_many([Offer.from_api(car_payload(mileage=0))])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert snapshots[0].mileage_thou == 0


async def test_disappearing_mileage_is_a_gap_not_a_drop(db_session: AsyncSession) -> None:
    """Продавець прибрав поле — це розрив у ряді, а не падіння до нуля.

    ⚠️ Найтихіша з можливих помилок фічі: нуль на цьому місці виглядав би як
    скручений одометр, тобто як звинувачення, зібране з відсутніх даних.
    """
    store = ListingStore(db_session)
    stored = await store.save_many([Offer.from_api(car_payload(mileage=258))])
    await store.save_many([Offer.from_api(car_payload(mileage=None))])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert [snapshot.mileage_thou for snapshot in snapshots] == [258, None]


async def test_falling_mileage_is_recorded_as_is(db_session: AsyncSession) -> None:
    """Скручений одометр — рівно той випадок, заради якого ряд і ведеться.

    Сервіс не робить із цього висновку: він зберігає факт. Що це означає,
    вирішує людина на сторінці історії.
    """
    store = ListingStore(db_session)
    stored = await store.save_many([Offer.from_api(car_payload(mileage=258))])
    await store.save_many([Offer.from_api(car_payload(mileage=216))])

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert [snapshot.mileage_thou for snapshot in snapshots] == [258, 216]


async def test_status_change_carries_mileage_forward(db_session: AsyncSession) -> None:
    """410 тіла оголошення не повертає — пробіг має перенестися, а не зникнути.

    🔴 `mark_status` складає свій словник без `raw`, тож найпростіша реалізація
    («узяти пробіг із того, що прийшло») записала б сюди `None` — тобто
    «продавець прибрав пробіг» на події, де продавець не робив нічого.
    """
    store = ListingStore(db_session)
    stored = await store.save_many([Offer.from_api(car_payload(mileage=258))])

    assert await store.mark_status(stored[0].listing_id, ListingStatus.REMOVED) is True

    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert [snapshot.status for snapshot in snapshots] == [
        ListingStatus.ACTIVE,
        ListingStatus.REMOVED,
    ]
    assert [snapshot.mileage_thou for snapshot in snapshots] == [258, 258]


async def test_mileage_survives_the_jsonb_round_trip(db_session: AsyncSession) -> None:
    """Пробіг читається з `listings.raw` уже після запису в базу, а не лише з пам'яті.

    ⚠️ Урок задачі #1057: JSONB не ковтає `Decimal`, і видно це лише в тестах
    із реальною базою. Тут перевіряється той самий стик — значення, що
    проїхало крізь JSONB і повернулося, має лишитися тим самим числом.
    """
    store = ListingStore(db_session)
    stored = await store.save_many([Offer.from_api(car_payload(mileage="116 тис.км."))])
    # Другий прохід читає попередній стан уже з бази (`_load_previous`), тобто
    # саме крізь JSONB. Незмінний пробіг не має виглядати як зміна.
    again = await store.save_many([Offer.from_api(car_payload(mileage="116 тис.км."))])

    assert again[0].changed is False, "те саме значення з бази не є зміною"
    snapshots = await _snapshots(db_session, stored[0].listing_id)
    assert [snapshot.mileage_thou for snapshot in snapshots] == [116]
