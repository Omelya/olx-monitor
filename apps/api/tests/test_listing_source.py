"""Складений ключ `(source, olx_id)` — те, заради чого робився фундамент М10.

Роадмап §2.5.2, кроки 1–2. До міграції `f9a2c47b8e13` унікальним був голий
`olx_id`, і цим схема стверджувала, що джерело рівно одне. Лічильники id на
OLX і на AUTO.RIA незалежні, тож збіг числа між сайтами — питання часу: перше
оголошення записалося б, друге впало б на `uq_listings_olx_id`.

Головне твердження файла — **два оголошення з однаковим зовнішнім id, але
різними `source`, співіснують; два з однаковим `source` і однаковим id — ні**.
Обидві половини потрібні: сама по собі перша виконується й тоді, коли
унікальність зникла зовсім, а це було б гірше за початкову схему.

Друга половина файла — **зворотна сумісність**: поллер OLX різниці не помічає.
Це критерій приймання задачі, і перевіряється він не «тести зелені», а
дослівно: код, який про `source` не знає нічого, кладе рядок із `source='olx'`
і бачить своє оголошення там само, де бачив раніше.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing, ListingSource
from app.olx import Offer
from app.services.listings import ListingStore
from tests.test_polling import offer_payload

#: Одне й те саме число в двох джерелах — рівно той випадок, який стара схема
#: обробити не могла.
SHARED_ID = 900811


async def _row_count(session: AsyncSession, olx_id: int) -> int:
    result = await session.execute(select(Listing.id).where(Listing.olx_id == olx_id))
    return len(result.all())


# ─────────────────────────── сам складений ключ ────────────────────────────


async def test_same_external_id_from_different_sources_coexist(db_session: AsyncSession) -> None:
    """🔴 Те саме число з різних джерел — два різні оголошення.

    Це і є та причина, через яку `Listing` довелося чіпати взагалі. Пишемо
    через `ListingStore`, а не голим INSERT: перевіряти треба шлях, яким
    справді піде другий поллер, разом з upsert-ом і його ціллю конфлікту.
    """
    olx_store = ListingStore(db_session, ListingSource.OLX)
    ria_store = ListingStore(db_session, ListingSource.AUTO_RIA)

    stored_olx = await olx_store.save_many([Offer.from_api(offer_payload(SHARED_ID))])
    stored_ria = await ria_store.save_many(
        [Offer.from_api(offer_payload(SHARED_ID, title="Skoda Octavia"))]
    )
    await db_session.commit()

    # Два різні рядки, а не один перезаписаний: якби ціллю конфлікту лишався
    # голий `olx_id`, другий запис затер би перший і id був би той самий.
    assert stored_olx[0].listing_id != stored_ria[0].listing_id
    assert await _row_count(db_session, SHARED_ID) == 2

    rows = (
        await db_session.execute(
            select(Listing.source, Listing.title).where(Listing.olx_id == SHARED_ID)
        )
    ).all()
    assert {(row.source, row.title) for row in rows} == {
        (ListingSource.OLX, "iPhone 15 Pro 256GB"),
        (ListingSource.AUTO_RIA, "Skoda Octavia"),
    }


async def test_same_external_id_within_one_source_is_rejected(db_session: AsyncSession) -> None:
    """🔴 Усередині одного джерела число лишається унікальним.

    Друга половина твердження, і без неї перша нічого не варта: ключ мав
    розширитися, а не зникнути. Перевіряється голим INSERT-ом, бо `ListingStore`
    сюди не дійде за побудовою — його upsert конфлікт саме й гасить.
    """
    await ListingStore(db_session, ListingSource.OLX).save_many(
        [Offer.from_api(offer_payload(SHARED_ID))]
    )
    await db_session.commit()

    db_session.add(
        Listing(source=ListingSource.OLX, olx_id=SHARED_ID, url="https://olx.ua/x", title="дубль")
    )
    with pytest.raises(IntegrityError) as excinfo:
        await db_session.flush()
    # Ім'я обмеження в тексті — щоб тест ловив саме складений ключ, а не
    # будь-яке інше порушення цілісності, яке колись може тут з'явитися.
    assert "uq_listings_source_olx_id" in str(excinfo.value.orig)
    await db_session.rollback()


async def test_upsert_within_source_still_updates_the_same_row(db_session: AsyncSession) -> None:
    """Повторна зустріч того самого оголошення — це той самий рядок.

    Перевірка з протилежного боку: розширення ключа не мало перетворити
    щопрохідний upsert на вставку нового рядка. Інакше кожен прохід поллера
    плодив би копії, а `first_seen_at` втратив би сенс.
    """
    store = ListingStore(db_session, ListingSource.OLX)
    first = await store.save_many([Offer.from_api(offer_payload(SHARED_ID, price=25000))])
    await db_session.commit()
    second = await store.save_many([Offer.from_api(offer_payload(SHARED_ID, price=21000))])
    await db_session.commit()

    assert first[0].listing_id == second[0].listing_id
    assert second[0].created is False
    assert await _row_count(db_session, SHARED_ID) == 1


async def test_previous_state_is_scoped_to_source(db_session: AsyncSession) -> None:
    """🔴 Оголошення чужого джерела не вважається «вже відомим».

    `created` рахується з вибірки попереднього стану (`_load_previous`), і саме
    вона вирішує, чи писати людині «нове оголошення». Без умови по `source`
    збіг чисел між сайтами мовчки гасив би сповіщення про справді нове — і
    помилка була б не в схемі, а в тому, чого користувач не отримав.
    """
    await ListingStore(db_session, ListingSource.OLX).save_many(
        [Offer.from_api(offer_payload(SHARED_ID))]
    )
    await db_session.commit()

    stored = await ListingStore(db_session, ListingSource.AUTO_RIA).save_many(
        [Offer.from_api(offer_payload(SHARED_ID))]
    )
    await db_session.commit()

    assert stored[0].created is True


# ──────────────────────── зворотна сумісність OLX ──────────────────────────


async def test_olx_poller_does_not_know_about_source(db_session: AsyncSession) -> None:
    """🔴 Критерій приймання: поллер OLX різниці не помічає.

    `ListingStore(session)` — рівно той виклик, яким користуються прохід
    фільтра, трекінг і перевірка стеження (`polling.py`, `tracking.py`,
    `watches.py`). Про `source` він не знає нічого, і рядок усе одно виходить
    правильним.
    """
    stored = await ListingStore(db_session).save_many([Offer.from_api(offer_payload(900812))])
    await db_session.commit()

    source = await db_session.scalar(
        select(Listing.source).where(Listing.id == stored[0].listing_id)
    )
    assert source is ListingSource.OLX


async def test_source_defaults_to_olx_at_the_database_level(db_session: AsyncSession) -> None:
    """Рядок, вставлений повз застосунок, теж стає OLX.

    Це не дублювання попереднього тесту: там дефолт ставить Python, тут — сама
    БД. Саме на `server_default` тримається міграція наявних рядків (їх ніхто
    не переписував `UPDATE`-ом), тож якщо дефолт колись зникне зі схеми,
    зламатися має тест, а не наступний `alembic upgrade` на проді.
    """
    db_session.add(Listing(olx_id=900813, url="https://olx.ua/y", title="без джерела"))
    await db_session.flush()

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 900813))
    assert listing is not None
    await db_session.refresh(listing)
    assert listing.source is ListingSource.OLX
