"""Що дедуплікація робить із двома джерелами: нічого не схлопує між ними.

Роадмап §2.5.2, крок 3. Файл закріплює **рішення**, а не деталь реалізації:
дедуплікація працює в межах одного `listings.source`, і те саме авто на OLX і
на AUTO.RIA лишається двома оголошеннями. Розгорнуте обґрунтування —
в докстрінгу `app/dedup/detector.py`; коротко: половина ознак (`same_seller`,
`same_category`, `same_location`) порівнює непрозорі id з нумерації самого
сайта, тож між джерелами вони кажуть «числа збіглися», а не «той самий
продавець», а пороги фото й тексту ніхто на міжджерельній вибірці не міряв.

🔴 **Головний тест файлу — `test_dedup_inside_one_source_still_works`.** Він
доводить не нове, а те, що **старе не зламалося**: звуження джерелом торкнулося
всіх трьох вибірок кандидатів, і помилка в ньому вимкнула б дедуплікацію
всередині OLX цілком — тихо, бо «дублікатів не знайдено» виглядає точно як
справна робота. Решта наявних тестів дедупу (`test_dedup.py`) — та сама
перевірка ширшим фронтом; тут вона зведена в одне читне твердження.

Пари нижче навмисно зроблені **максимально схожими** — той самий заголовок,
той самий опис, та сама ціна, ті самі хеші фото й навіть той самий числовий
`seller_id`. Тобто це не «схожі оголошення, які не злиплися», а найгірший
можливий вхід: усе, що детектор уміє порівнювати, збігається. Не збігається
рівно одне — джерело.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dedup import DuplicateDetector
from app.models import Listing, ListingSource
from app.services.polling import FilterPoller
from tests.delivery_helpers import make_notification
from tests.test_dedup import (
    HASH_A,
    HASH_B,
    PRO_DESCRIPTION,
    PRO_TITLE,
    duplicate_of,
    listing_payload,
    set_hashes,
)
from tests.test_polling import FakeOlx, make_filter, make_user, search_payload

#: Той самий продавець за номером — і в цьому вся суть перевірки. На OLX це
#: `user.id` конкретної людини, на AUTO.RIA — число з чужого лічильника, яке
#: нічого про неї не каже. Детектор не має права прийняти їх за одне.
SELLER_ID = 4242


def car(olx_id: int, **overrides: Any) -> dict[str, Any]:
    """Оголошення про одне й те саме авто — усе однакове, крім `olx_id`.

    Заголовок і опис узяті ті самі, що в `test_dedup.py`: вони довші за
    `dedup_min_description_length`, тобто текстова ознака працює на повну.
    """
    content: dict[str, Any] = {
        "seller_id": SELLER_ID,
        "title": PRO_TITLE,
        "description": PRO_DESCRIPTION,
        "price": 27000,
    }
    return listing_payload(olx_id, **(content | overrides))


async def store_from(
    session: AsyncSession,
    source: ListingSource,
    *payloads: dict[str, Any],
) -> list[Listing]:
    """Зберегти оголошення як видачу вказаного джерела.

    Шлях запису справжній — `FilterPoller` із `source`, той самий, яким піде
    другий поллер, коли він з'явиться. Голого INSERT тут навмисно немає: у
    `source` має потрапити те саме значення, що потрапить у проді, разом із
    ціллю конфлікту upsert-а.
    """
    user = await make_user(session, f"src-{source.value}-{payloads[0]['id']}@example.com")
    instance = await make_filter(session, user)
    poller = FilterPoller(session, FakeOlx(search_payload(list(payloads))), source)
    await poller.poll(instance.id)
    olx_ids = [payload["id"] for payload in payloads]
    rows = list(
        await session.scalars(
            select(Listing).where(Listing.source == source, Listing.olx_id.in_(olx_ids))
        )
    )
    return sorted(rows, key=lambda row: olx_ids.index(row.olx_id))


async def candidate_ids(session: AsyncSession, listing: Listing) -> set[int]:
    """Кого детектор узагалі розглянув — включно з відхиленими.

    `evidence()` віддає всіх кандидатів разом з ознаками, тож за ним видно
    різницю між «розглянули й відхилили» і «навіть не подивилися». Для рішення
    про джерела важливий саме другий випадок.
    """
    return {item.listing_id for item in await DuplicateDetector(session).evidence(listing.id)}


# ────────────────── межа між джерелами: не схлопуємо ──────────────────


async def test_the_same_car_on_two_sources_is_not_a_duplicate(db_session: AsyncSession) -> None:
    """🔴 Найгірший вхід: збігається все, крім джерела. Дублікатом не стає.

    Заголовок, опис, ціна, номер продавця, категорія, місто **і обидва хеші
    фото** — однакові. Усередині одного джерела така пара злиплася б за
    правилом `photos+title` (це доводить `test_dedup.py`). Між джерелами не
    злипається, і саме це рішення закріплює файл.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    (on_olx,) = await store_from(
        db_session, ListingSource.OLX, car(9101, created=old, photos=("one", "two"))
    )
    (on_ria,) = await store_from(
        db_session, ListingSource.AUTO_RIA, car(9102, photos=("three", "four"))
    )
    await set_hashes(db_session, on_olx, HASH_A, HASH_B)
    await set_hashes(db_session, on_ria, HASH_A, HASH_B)

    match = await DuplicateDetector(db_session).resolve(on_ria.id)
    await db_session.commit()

    assert match is None
    assert await duplicate_of(db_session, on_ria) is None
    # І в зворотний бік: старіше оголошення теж не має перецілитися на новіше.
    assert await duplicate_of(db_session, on_olx) is None


async def test_a_cross_source_pair_never_becomes_a_candidate(db_session: AsyncSession) -> None:
    """Пара з різних джерел не доходить навіть до підрахунку ознак.

    Це сильніше за попередній тест і перевіряє інше: не «правила сказали ні»,
    а «правил не питали». Різниця жива — вердикт залежить від порогів у
    конфігу, а відсів джерелом від них не залежить, тож зсув будь-якого порога
    не може міжджерельну пару воскресити.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    (on_olx,) = await store_from(
        db_session, ListingSource.OLX, car(9111, created=old, photos=("one", "two"))
    )
    (on_ria,) = await store_from(
        db_session, ListingSource.AUTO_RIA, car(9112, photos=("three", "four"))
    )
    await set_hashes(db_session, on_olx, HASH_A, HASH_B)
    await set_hashes(db_session, on_ria, HASH_A, HASH_B)

    # Усі три вибірки кандидатів мали б спрацювати: збігаються і хеші фото
    # (`_by_photo`), і номер продавця (`_by_seller`), і опис (`_by_description`).
    assert await candidate_ids(db_session, on_ria) == set()
    assert await candidate_ids(db_session, on_olx) == set()


async def test_cross_source_notification_is_not_muffled(db_session: AsyncSession) -> None:
    """Ціна рішення, названа прямо: користувач отримає **два** сповіщення.

    Глушіння повторів (`already_notified`) збирає групу обходом
    `duplicate_of_id`, а такого посилання між джерелами не виникає — тобто
    заглушити міжджерельне сповіщення нічим. Це не побічний ефект, а те, за що
    ми заплатили: тест закріплює ціну, щоб її не «полагодили» ненароком і щоб
    вона була видима тому, хто колись вирішить схлопування ввімкнути.

    Для контрасту в тому ж тесті перевіряється, що **всередині** OLX глушіння
    працює: клон мовчить, бо про оригінал цьому фільтру вже писали.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    user = await make_user(db_session, "muffle@example.com")
    instance = await make_filter(db_session, user)

    original, clone = await store_from(
        db_session,
        ListingSource.OLX,
        car(9121, created=old, photos=("one", "two")),
        car(9122, photos=("three", "four")),
    )
    (on_ria,) = await store_from(db_session, ListingSource.AUTO_RIA, car(9123, photos=("five",)))
    await set_hashes(db_session, original, HASH_A, HASH_B)
    await set_hashes(db_session, clone, HASH_A, HASH_B)

    detector = DuplicateDetector(db_session)
    assert await detector.resolve(clone.id) is not None
    assert await detector.resolve(on_ria.id) is None
    await db_session.commit()

    # Про оригінал цьому фільтру вже писали.
    await make_notification(db_session, user, instance, original)

    muffled = await detector.already_notified(instance.id, [clone.id, on_ria.id])
    assert clone.id in muffled, "перепост усередині OLX має мовчати"
    assert on_ria.id not in muffled, "міжджерельний двійник має прийти окремим сповіщенням"


# ────────────────── регресія: всередині OLX усе як було ──────────────────


async def test_dedup_inside_one_source_still_works(db_session: AsyncSession) -> None:
    """🔴 Головний тест файлу: звуження джерелом не вимкнуло дедуплікацію.

    Та сама пара, що й у першому тесті, але обидва оголошення з OLX. Якби
    `source` потрапив у запити кандидатів неправильно — скажімо, порівнювався
    з рядком замість enum або втратився в джойні `_by_photo`, — тут було б
    `None`, і жодне інше твердження про джерела цього не показало б.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    original, clone = await store_from(
        db_session,
        ListingSource.OLX,
        car(9201, created=old, photos=("one", "two")),
        car(9202, photos=("three", "four")),
    )
    await set_hashes(db_session, original, HASH_A, HASH_B)
    await set_hashes(db_session, clone, HASH_A, HASH_B)

    match = await DuplicateDetector(db_session).resolve(clone.id)
    await db_session.commit()

    assert match is not None
    assert match.rule == "photos+title"
    assert match.original_id == original.id
    assert await duplicate_of(db_session, clone) == original.id


async def test_dedup_inside_the_second_source_works_too(db_session: AsyncSession) -> None:
    """Правило симетричне: всередині AUTO.RIA дедуплікація теж працює.

    Звуження зроблено «тим самим джерелом, що у вхідного», а не «тільки OLX».
    Перепост усередині другого сайта — така ж реальність, як усередині
    першого, і вимикати для нього дедуплікацію ніхто не вирішував.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    original, clone = await store_from(
        db_session,
        ListingSource.AUTO_RIA,
        car(9211, created=old, photos=("one", "two")),
        car(9212, photos=("three", "four")),
    )
    await set_hashes(db_session, original, HASH_A, HASH_B)
    await set_hashes(db_session, clone, HASH_A, HASH_B)

    match = await DuplicateDetector(db_session).resolve(clone.id)

    assert match is not None
    assert match.rule == "photos+title"
    assert match.original_id == original.id


async def test_a_third_listing_from_another_source_does_not_disturb_the_group(
    db_session: AsyncSession,
) -> None:
    """Сусід з іншого джерела не потрапляє ні в кандидати, ні в групу.

    Перевірка на те, що звуження стоїть у пошуку, а не «десь наприкінці»:
    міжджерельний двійник не має ані ставати оригіналом, ані відтягувати на
    себе вибір найстарішого. Він тут ще й **найстаріший з трьох** — саме той
    порядок, у якому помилка була б видима.
    """
    oldest = datetime.now(UTC) - timedelta(days=40)
    old = datetime.now(UTC) - timedelta(days=20)
    (foreign,) = await store_from(
        db_session, ListingSource.AUTO_RIA, car(9301, created=oldest, photos=("zero",))
    )
    original, clone = await store_from(
        db_session,
        ListingSource.OLX,
        car(9302, created=old, photos=("one", "two")),
        car(9303, photos=("three", "four")),
    )
    for listing in (foreign, original, clone):
        await set_hashes(db_session, listing, HASH_A, HASH_B)

    seen: Sequence[int] = sorted(await candidate_ids(db_session, clone))
    match = await DuplicateDetector(db_session).resolve(clone.id)
    await db_session.commit()

    assert foreign.id not in seen
    assert seen == [original.id]
    assert match is not None
    # Оригінал — старіше оголошення **свого** джерела, а не найстаріше взагалі.
    assert match.original_id == original.id
    assert await duplicate_of(db_session, foreign) is None
