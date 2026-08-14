"""Дедуплікація на справжній базі: пошук перепостів і глушіння сповіщень.

БД справжня, OLX підставний (той самий `FakeOlx`, що й у `test_polling.py`),
CDN підставний (`httpx.MockTransport` під справжнім `PhotoFetcher`). Тобто
перевіряється весь ланцюг «відповідь OLX → `listings` → хеші фото →
`duplicate_of_id` → сповіщення», а не його середина.

🔴 Головний тест файлу — `test_two_different_phones_are_not_duplicates`. Він
узятий із живих даних: два справжні оголошення про iPhone 15 Pro від різних
продавців, у яких схожість заголовків 0.90. Якщо вони колись злипнуться,
користувач перестане бачити половину того, заради чого прийшов.

**Про порядок подій.** У живому проході хешів у щойно знайденого оголошення ще
немає — картинку треба завантажити, а це окрема задача (`app/dedup/photos.py`).
Тому тести поділені так само, як поділена реальність: перепости, які видно
одразу (текст + назва + ціна + продавець), і перепости, які знаходяться вже
після того, як хешування наздогнало.

Чотири рубежі новизни із задачі 430 тут не перевіряються — вони своє тримають у
`test_polling.py`. Тут перевіряється **п'ятий**, який кладеться поверх них.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.dedup import DuplicateDetector, PhotoFetcher, PhotoHasher, to_signed, to_unsigned
from app.models import Filter, FilterMatch, Listing, ListingPhoto, Notification, User
from app.services.polling import FilterPoller
from tests.test_polling import FakeOlx, count, make_filter, make_user, offer_payload, search_payload

# ────────────────────────────── дані з живої бази ──────────────────────────────
# Два справжні оголошення з бази хвилі 2 (olx-id 926666278 і 931349471): один і
# той самий колір, одне місто, схожі описи, схожість заголовків 0.90 — і це
# РІЗНІ телефони (Pro Max проти Pro) від РІЗНИХ продавців за різну ціну.

PRO_MAX_TITLE = "iPhone 15 Pro Max 256 Gb Blue Titanium"
PRO_MAX_DESCRIPTION = (
    "iphone 15 Pro Max 256 ГБ у синьому титані. Чудовий смартфон від Apple в гарному стані.\n"
    "Екран не царапаний, без сколів\nФункціонал повністю робочий, без нюансів\n"
    "Мережа працює добре.\nАйклауд чистий\nВ копмлекті є коробка та кабель\n"
    "Відправка по олх доставці"
)
PRO_TITLE = "iPhone 15 Pro 256 Gb Blue Titanium"
PRO_DESCRIPTION = (
    "iPhone 15 Pro 256 ГБ у синьому титановому кольорі.\nПовністю робочий, без нюансів\n"
    "Стан корпусу 9,5/10\nЕкран без царапин, без сколів\niCloud чистий\n"
    "Мережа працює добре (видно на фото)\nФункціонал робочий (Face ID, True Tone)\n"
    "Батарея 89% тримає дуже гарно.\nВ комплекті є коробка, кабель та телефон.\n"
    "Відправка олх доставкою"
)


def listing_payload(
    olx_id: int,
    *,
    seller_id: int = 1529422445,
    district_id: int = 17,
    category_id: int = 85,
    **overrides: Any,
) -> dict[str, Any]:
    """`offer_payload` з керованим продавцем, районом і категорією."""
    payload = offer_payload(olx_id, **overrides)
    payload["user"] = {"id": seller_id, "name": f"Продавець {seller_id}"}
    payload["location"] = {**payload["location"], "district": {"id": district_id, "name": "Район"}}
    payload["category"] = {"id": category_id, "type": "electronics"}
    return payload


def twin(olx_id: int, **overrides: Any) -> dict[str, Any]:
    """Оголошення про **той самий** товар: назва, опис, продавець і ціна однакові.

    Різняться лише `olx_id` і фотографії — рівно так, як виглядає перевиставлене
    оголошення: файли на CDN нові, картинки в них ті самі.
    """
    content: dict[str, Any] = {
        "seller_id": 901,
        "title": PRO_TITLE,
        "description": PRO_DESCRIPTION,
        "price": 27000,
    }
    return listing_payload(olx_id, **(content | overrides))


# ─────────────────────────────── хелпери ───────────────────────────────


async def store(session: AsyncSession, *payloads: dict[str, Any]) -> list[Listing]:
    """Зберегти оголошення через справжній шлях запису й повернути рядки."""
    user = await make_user(session, f"store-{payloads[0]['id']}@example.com")
    instance = await make_filter(session, user)
    poller = FilterPoller(session, FakeOlx(search_payload(list(payloads))))
    await poller.poll(instance.id)
    olx_ids = [payload["id"] for payload in payloads]
    rows = list(await session.scalars(select(Listing).where(Listing.olx_id.in_(olx_ids))))
    return sorted(rows, key=lambda row: olx_ids.index(row.olx_id))


async def set_hashes(session: AsyncSession, listing: Listing, *hashes: int) -> None:
    """Проставити фотографіям оголошення задані (беззнакові) хеші."""
    photo_ids = list(
        await session.scalars(
            select(ListingPhoto.id)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )
    for photo_id, value in zip(photo_ids, hashes, strict=False):
        await session.execute(
            update(ListingPhoto).where(ListingPhoto.id == photo_id).values(phash=to_signed(value))
        )
    await session.commit()


async def duplicate_of(session: AsyncSession, listing: Listing) -> int | None:
    return await session.scalar(select(Listing.duplicate_of_id).where(Listing.id == listing.id))


#: Два різні, але правдоподібні хеші фотографій. У старшому біті одиниця —
#: саме той випадок, який не влазить у знаковий BIGINT без перетворення.
HASH_A = 0xC3A5F17B92E04D68
HASH_B = 0x1F2E3D4C5B6A7988
#: Той самий кадр, перестиснутий: відстань Гемінга 2.
HASH_A_RECOMPRESSED = HASH_A ^ 0b11
#: Фото зовсім іншого товару. Усі пари наведених тут хешів розведені
#: щонайменше на 13 бітів — удвічі далі за поріг.
HASH_X = 0x0102030405060708
HASH_Y = 0x1122334455667788
#: Чотири явно різні картинки — для перевірки покриття набору.
HASH_P1 = 0x0F0F0F0F0F0F0F0F
HASH_P2 = 0xF0F0F0F0F0F0F0F0
HASH_P3 = 0x00FF00FF00FF00FF
HASH_P4 = 0xFF00FF00FF00FF00


# ───────────────────────── хеш проходить через BIGINT ─────────────────────────


@pytest.mark.parametrize("value", [0, 1, (1 << 63), (1 << 64) - 1, HASH_A, HASH_B])
async def test_hash_round_trips_through_the_bigint_column(
    db_session: AsyncSession, value: int
) -> None:
    """Найважливіша перевірка колонки: хеш зі старшим бітом має вціліти в базі.

    Це не дублювання `test_dedup_hashing.py`: там перевіряється арифметика, тут —
    що вона доживає до Postgres і назад через справжній `bigint`.
    """
    (listing,) = await store(db_session, listing_payload(7001))
    await set_hashes(db_session, listing, value)

    stored = await db_session.scalar(
        select(ListingPhoto.phash).where(ListingPhoto.listing_id == listing.id)
    )
    assert stored is not None
    assert to_unsigned(stored) == value


# ──────────────────────────── це дублікат ────────────────────────────


async def test_the_same_photo_set_and_title_make_a_duplicate(db_session: AsyncSession) -> None:
    """Реальна знахідка з бази: магазин перезалив ті самі фото під новою ціною.

    Файли на CDN отримали нові імена, але картинки ті самі — а це рівно те, що
    ловить перцептивний хеш і не зловив би збіг URL.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    stored_original, stored_clone = await store(
        db_session,
        twin(8001, created=old, photos=("one", "two"), price=27800),
        # Ціна змінилася — саме заради цього оголошення й перевиставляють.
        twin(8002, photos=("three", "four"), price=29500),
    )
    await set_hashes(db_session, stored_original, HASH_A, HASH_B)
    await set_hashes(db_session, stored_clone, HASH_A, HASH_B)

    match = await DuplicateDetector(db_session).resolve(stored_clone.id)
    await db_session.commit()

    assert match is not None
    assert match.rule == "photos+title"
    assert match.original_id == stored_original.id
    assert await duplicate_of(db_session, stored_clone) == stored_original.id
    # Оригінал перепостом не стає — інакше група посилалася б сама на себе.
    assert await duplicate_of(db_session, stored_original) is None


async def test_recompressed_photos_still_match(db_session: AsyncSession) -> None:
    """Хеш зсунувся на два біти — це те саме фото, а не інше."""
    old = datetime.now(UTC) - timedelta(days=20)
    stored_original, stored_clone = await store(
        db_session,
        twin(8011, created=old, photos=("one", "two")),
        twin(8012, photos=("three", "four")),
    )
    await set_hashes(db_session, stored_original, HASH_A, HASH_B)
    await set_hashes(db_session, stored_clone, HASH_A_RECOMPRESSED, HASH_B ^ 0b1)

    match = await DuplicateDetector(db_session).resolve(stored_clone.id)

    assert match is not None
    assert match.signals.photo_distance is not None
    assert 0 < match.signals.photo_distance <= settings.dedup_phash_max_distance


async def test_same_description_and_title_make_a_duplicate_without_hashes(
    db_session: AsyncSession,
) -> None:
    """Хешів ще немає — рятує повний збіг довгого опису й заголовка.

    Це головний шлях **живого** проходу: коли оголошення щойно знайшли, його
    картинки ще не завантажені.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    stored_original, stored_clone = await store(
        db_session, twin(8021, created=old, photos=("one",)), twin(8022, photos=("two",))
    )
    assert (
        await db_session.scalar(
            select(ListingPhoto.phash).where(ListingPhoto.listing_id == stored_clone.id)
        )
        is None
    )

    match = await DuplicateDetector(db_session).resolve(stored_clone.id)

    assert match is not None
    assert match.rule == "text+title+seller+price"
    assert await duplicate_of(db_session, stored_clone) == stored_original.id


async def test_reseller_with_stolen_photos_is_a_duplicate(db_session: AsyncSession) -> None:
    """Інший продавець, але той самий набір фото й та сама назва — теж перепост."""
    old = datetime.now(UTC) - timedelta(days=20)
    original, clone = await store(
        db_session,
        listing_payload(
            8031,
            seller_id=111,
            created=old,
            title=PRO_TITLE,
            description=PRO_DESCRIPTION,
            photos=("one", "two"),
        ),
        listing_payload(
            8032,
            seller_id=222,
            title=PRO_TITLE,
            description="Зовсім інший текст, написаний перекупником власноруч, довший за поріг.",
            photos=("three", "four"),
        ),
    )
    await set_hashes(db_session, original, HASH_A, HASH_B)
    await set_hashes(db_session, clone, HASH_A, HASH_B)

    match = await DuplicateDetector(db_session).resolve(clone.id)

    assert match is not None
    assert match.signals.same_seller is False
    assert match.rule == "photos+title"
    assert await duplicate_of(db_session, clone) == original.id


async def test_the_oldest_listing_becomes_the_original(db_session: AsyncSession) -> None:
    """Оригінал — найстаріше оголошення, а не те, яке ми побачили першим."""
    older = datetime.now(UTC) - timedelta(days=30)
    newer = datetime.now(UTC) - timedelta(days=1)
    first, later = await store(
        db_session,
        twin(8041, created=newer, photos=("a", "b")),
        twin(8042, created=older, photos=("c", "d")),
    )
    await set_hashes(db_session, first, HASH_A, HASH_B)
    await set_hashes(db_session, later, HASH_A, HASH_B)

    detector = DuplicateDetector(db_session)
    await detector.resolve(first.id)
    await detector.resolve(later.id)
    await db_session.commit()

    assert await duplicate_of(db_session, later) is None
    assert await duplicate_of(db_session, first) == later.id


# ──────────────────────────── це НЕ дублікат ────────────────────────────
# 🔴 Найважливіша частина файлу.


async def test_two_different_phones_are_not_duplicates(db_session: AsyncSession) -> None:
    """Два справжні оголошення з бази: iPhone 15 Pro Max і iPhone 15 Pro.

    Один колір, одне місто, схожість заголовків 0.90, схожість описів 0.55 —
    і це різні телефони від різних продавців за різну ціну. Якщо цей тест
    почервоніє, користувач перестане бачити половину видачі.
    """
    pro_max, pro = await store(
        db_session,
        listing_payload(
            926666278,
            seller_id=2092449730,
            district_id=7,
            title=PRO_MAX_TITLE,
            description=PRO_MAX_DESCRIPTION,
            price=27500,
            photos=("promax-1", "promax-2"),
        ),
        listing_payload(
            931349471,
            seller_id=2095057017,
            district_id=1,
            title=PRO_TITLE,
            description=PRO_DESCRIPTION,
            price=27000,
            photos=("pro-1", "pro-2"),
        ),
    )
    await set_hashes(db_session, pro_max, HASH_A, HASH_B)
    await set_hashes(db_session, pro, HASH_X, HASH_Y)

    detector = DuplicateDetector(db_session)
    assert await detector.find(pro.id) is None
    assert await detector.find(pro_max.id) is None
    assert await duplicate_of(db_session, pro) is None
    assert await duplicate_of(db_session, pro_max) is None


async def test_two_different_phones_are_not_duplicates_before_hashing(
    db_session: AsyncSession,
) -> None:
    """Та сама пара, поки хешів ще немає, — і теж не дублікат."""
    pro_max, pro = await store(
        db_session,
        listing_payload(
            926666278,
            seller_id=2092449730,
            title=PRO_MAX_TITLE,
            description=PRO_MAX_DESCRIPTION,
            price=27500,
        ),
        listing_payload(
            931349471,
            seller_id=2095057017,
            title=PRO_TITLE,
            description=PRO_DESCRIPTION,
            price=27000,
        ),
    )

    assert await DuplicateDetector(db_session).find(pro.id) is None
    assert await duplicate_of(db_session, pro_max) is None


async def test_a_pair_of_shop_banners_is_not_enough(db_session: AsyncSession) -> None:
    """Два збіги з шести фото — банери магазину серед чотирьох різних картинок."""
    banner_one, banner_two = 0xAA00FF0011223344, 0xBB11EE0055667788
    old = datetime.now(UTC) - timedelta(days=20)
    first, second = await store(
        db_session,
        listing_payload(
            8051,
            created=old,
            title="iPhone 15 Pro Max 256 GB Neverlock | Магазин | Гарантія",
            photos=("a1", "a2", "a3", "a4", "banner1", "banner2"),
            price=27800,
        ),
        listing_payload(
            8052,
            title="iPhone 15 Pro Max 256 GB Neverlock | Магазин | Гарантія",
            photos=("b1", "b2", "b3", "b4", "banner1", "banner2"),
            price=27800,
        ),
    )
    await set_hashes(db_session, first, HASH_A, HASH_B, HASH_X, HASH_Y, banner_one, banner_two)
    await set_hashes(db_session, second, HASH_P1, HASH_P2, HASH_P3, HASH_P4, banner_one, banner_two)

    assert await DuplicateDetector(db_session).find(second.id) is None


async def test_one_shared_stock_photo_is_not_enough(db_session: AsyncSession) -> None:
    """Двоє продавців із тією самою картинкою виробника — це не перепост."""
    pro_max, pro = await store(
        db_session,
        listing_payload(
            8061, seller_id=333, title=PRO_MAX_TITLE, description=PRO_MAX_DESCRIPTION, price=27500
        ),
        listing_payload(
            8062, seller_id=444, title=PRO_TITLE, description=PRO_DESCRIPTION, price=27000
        ),
    )
    await set_hashes(db_session, pro_max, HASH_A)
    await set_hashes(db_session, pro, HASH_A)

    assert await DuplicateDetector(db_session).find(pro.id) is None


async def test_shop_boilerplate_does_not_glue_different_products(
    db_session: AsyncSession,
) -> None:
    """Реальний випадок із бази: однаковий шаблонний опис до різних товарів.

    Магазин захисного скла пише один текст усьому асортименту; `similarity`
    опису = 1.00, ціна однакова, продавець той самий. Різні товари розрізняє
    рівно заголовок.
    """
    boilerplate = (
        "Захисне скло преміум якості. Доставка Новою поштою по всій Україні. "
        "Гарантія на товар. Оплата при отриманні. Пишіть у повідомлення, "
        "відповідаємо швидко. Великий вибір аксесуарів у нашому магазині."
    )
    glass_xiaomi, glass_iphone = await store(
        db_session,
        listing_payload(
            8071,
            seller_id=555,
            title="Захисне скло Xiaomi Poco X3 Pro NFC",
            description=boilerplate,
            price=149,
        ),
        listing_payload(
            8072,
            seller_id=555,
            title="Захисне скло iPhone 13 13 Pro 14",
            description=boilerplate,
            price=149,
        ),
    )
    assert glass_xiaomi.description_normalized == glass_iphone.description_normalized

    assert await DuplicateDetector(db_session).find(glass_iphone.id) is None


async def test_different_photos_beat_identical_text(db_session: AsyncSession) -> None:
    """Хеші є, фото геть різні — це доказ ПРОТИ дублікату.

    Заміряно на базі: у магазину є пари з однаковою назвою, однаковою ціною й
    описом 0.96 — і відстанню між фото 17–24. Це два різні апарати.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    first, second = await store(
        db_session, twin(8081, created=old, photos=("a1", "a2")), twin(8082, photos=("b1", "b2"))
    )
    await set_hashes(db_session, first, HASH_A, HASH_B)
    await set_hashes(db_session, second, HASH_X, HASH_Y)

    assert await DuplicateDetector(db_session).find(second.id) is None


async def test_short_identical_descriptions_do_not_glue_listings(
    db_session: AsyncSession,
) -> None:
    """«Продам» проти «Продам» — це не доказ, хай там які однакові все решта."""
    first, second = await store(
        db_session,
        listing_payload(8091, seller_id=666, title="Ноутбук Lenovo", description="Продам"),
        listing_payload(8092, seller_id=666, title="Ноутбук Lenovo", description="Продам"),
    )
    assert first.description_normalized == second.description_normalized

    assert await DuplicateDetector(db_session).find(second.id) is None


# ──────────────────────── сповіщення про дублікати ────────────────────────


def repost_scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Наповнювач, оригінал і його перепост — спільний пролог трьох тестів."""
    filler = listing_payload(8100, seller_id=900, title="Зарядний кабель USB-C")
    return (
        filler,
        twin(8101, photos=("one", "two")),
        twin(8102, photos=("three", "four")),
    )


async def test_duplicate_is_matched_but_not_notified(db_session: AsyncSession) -> None:
    """Перепост уже надісланого: `filter_matches` пишеться, сповіщення — ні."""
    filler, original, clone = repost_scenario()
    user = await make_user(db_session, "dup-notify@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([filler]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # тихе засіяння
    olx.set_pages(search_payload([original, filler]))
    await poller.poll(instance.id)  # сповіщення про оригінал
    assert await count(db_session, Notification) == 1

    olx.set_pages(search_payload([clone, original, filler]))
    result = await poller.poll(instance.id)

    assert result.matches == 1, "збіг має бути записаний як завжди"
    assert result.duplicates == 1
    assert result.suppressed == 1
    assert result.notifications == 0
    assert await count(db_session, Notification) == 1
    assert await count(db_session, FilterMatch) == 3
    by_olx_id = {row.olx_id: row for row in await db_session.scalars(select(Listing))}
    assert await duplicate_of(db_session, by_olx_id[8102]) == by_olx_id[8101].id


async def test_duplicate_does_not_mute_another_user(db_session: AsyncSession) -> None:
    """Другий користувач цього оголошення ще не бачив — і має його отримати.

    Глушіння пофільтрове: те, що комусь іншому вже надіслали близнюка, до цього
    фільтра стосунку не має.
    """
    filler, original, clone = repost_scenario()
    seen = await make_user(db_session, "seen@example.com")
    unseen = await make_user(db_session, "unseen@example.com")
    seen_filter = await make_filter(db_session, seen, name="той, хто бачив")
    unseen_filter = await make_filter(db_session, unseen, name="той, хто не бачив")

    olx = FakeOlx(search_payload([filler]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(seen_filter.id)
    olx.set_pages(search_payload([original, filler]))
    await poller.poll(seen_filter.id)  # перший отримав сповіщення про оригінал
    await poller.poll(unseen_filter.id)  # другий тихо засіявся, сповіщень не мав
    assert await count(db_session, Notification) == 1

    olx.set_pages(search_payload([clone, original, filler]))
    first = await poller.poll(seen_filter.id)
    second = await poller.poll(unseen_filter.id)

    assert first.suppressed == 1 and first.notifications == 0
    assert second.suppressed == 0 and second.notifications == 1
    notifications = list(await db_session.scalars(select(Notification)))
    assert {item.user_id for item in notifications} == {seen.id, unseen.id}


async def test_duplicate_of_something_never_sent_still_notifies(
    db_session: AsyncSession,
) -> None:
    """Оригінал сповіщення не спричинив — значить, клон має його спричинити.

    Інакше «дублікат» перетворився б на спосіб мовчки з'їсти оголошення, якого
    користувач ніколи не бачив.
    """
    _filler, original, clone = repost_scenario()
    user = await make_user(db_session, "never-sent@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([original]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння: оригінал записаний мовчки

    olx.set_pages(search_payload([clone, original]))
    result = await poller.poll(instance.id)

    assert result.duplicates == 1, "перепост має бути позначений"
    assert result.suppressed == 0
    assert result.notifications == 1


# ──────────────────────── синхронізація фотографій ────────────────────────


async def test_unchanged_url_keeps_its_hash(db_session: AsyncSession) -> None:
    """Повторне опитування не має знецінювати вже пораховані хеші."""
    user = await make_user(db_session, "keep-hash@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([listing_payload(8401, photos=("one", "two"))]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)
    (listing,) = list(await db_session.scalars(select(Listing)))
    await set_hashes(db_session, listing, HASH_A, HASH_B)

    # Набір фото змінився лише в хвості — перші два рядки чіпати не можна.
    olx.set_pages(search_payload([listing_payload(8401, photos=("one", "two", "three"))]))
    await poller.poll(instance.id)

    hashes = list(
        await db_session.scalars(
            select(ListingPhoto.phash)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )
    assert [None if item is None else to_unsigned(item) for item in hashes] == [
        HASH_A,
        HASH_B,
        None,
    ]


async def test_changed_url_resets_the_hash(db_session: AsyncSession) -> None:
    """Інша картинка на тій самій позиції — старий хеш більше не її."""
    user = await make_user(db_session, "reset-hash@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([listing_payload(8501, photos=("one", "two"))]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)
    (listing,) = list(await db_session.scalars(select(Listing)))
    await set_hashes(db_session, listing, HASH_A, HASH_B)
    await db_session.execute(
        update(ListingPhoto)
        .where(ListingPhoto.listing_id == listing.id)
        .values(phash_attempts=2, phash_error="таймаут")
    )
    await db_session.commit()

    olx.set_pages(search_payload([listing_payload(8501, photos=("one", "zovsim-insha"))]))
    await poller.poll(instance.id)

    rows = list(
        await db_session.execute(
            select(ListingPhoto.phash, ListingPhoto.phash_attempts, ListingPhoto.phash_error)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )
    unchanged, replaced = rows
    assert unchanged.phash is not None and to_unsigned(unchanged.phash) == HASH_A
    assert unchanged.phash_attempts == 2
    # Позиція 1 отримала інший URL — хеш, лічильник і причина скинуті.
    assert replaced.phash is None
    assert replaced.phash_attempts == 0
    assert replaced.phash_error is None


# ──────────────────────────── прохід хешування ────────────────────────────


def jpeg(seed: int) -> bytes:
    """Детермінована картинка — те, що віддав би CDN."""
    raw = bytes(
        channel
        for y in range(60)
        for x in range(80)
        for channel in ((x * 7 + seed) % 256, (y * 5 + seed * 3) % 256, (x + y + seed) % 256)
    )
    buffer = io.BytesIO()
    Image.frombytes("RGB", (80, 60), raw).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def cdn(responses: dict[str, httpx.Response] | None = None) -> PhotoFetcher:
    """`PhotoFetcher` поверх підставного CDN — справжній клієнт, фальшива мережа.

    Ключ словника — фрагмент імені файлу в шаблоні посилання. Усе інше віддає
    картинку, однозначно виведену з імені файлу: однакові імена — однакові
    картинки, різні — різні. Саме так поводиться справжній CDN.
    """
    overrides = responses or {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for marker, response in overrides.items():
            if marker in url:
                return response
        name = url.split("/files/")[-1].split("-UA")[0]
        seed = sum((index + 1) * byte for index, byte in enumerate(name.encode())) % 200
        return httpx.Response(200, content=jpeg(seed), headers={"Content-Type": "image/jpeg"})

    return PhotoFetcher(transport=httpx.MockTransport(handler), min_request_interval=0)


async def photos_of(session: AsyncSession, listing: Listing) -> Sequence[Any]:
    return list(
        await session.execute(
            select(ListingPhoto.url, ListingPhoto.phash, ListingPhoto.phash_attempts)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )


async def test_hashing_pass_fills_the_column(db_session: AsyncSession) -> None:
    """Прохід рахує хеші й просить у CDN саме маленьку картинку."""
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=jpeg(7), headers={"Content-Type": "image/jpeg"})

    (listing,) = await store(db_session, listing_payload(8601, photos=("one", "two")))
    fetcher = PhotoFetcher(transport=httpx.MockTransport(handler), min_request_interval=0)

    report = await PhotoHasher(db_session, fetcher).run()
    await fetcher.aclose()

    assert report.taken == 2
    assert report.hashed == 2
    assert report.listing_ids == [listing.id]
    size = f"s={settings.photo_hash_size}x{settings.photo_hash_size}"
    assert all(size in url for url in requested)
    assert "{width}" not in "".join(requested)
    hashes = [row.phash for row in await photos_of(db_session, listing)]
    assert all(value is not None for value in hashes)


async def test_broken_photo_does_not_break_the_pass(db_session: AsyncSession) -> None:
    """Одне бите фото не має забирати з собою решту пачки.

    Три різні способи зіпсуватися — і всі троє мають лише позначитися.
    """
    (listing,) = await store(
        db_session, listing_payload(8701, photos=("ok", "gone", "garbage", "boom"))
    )
    fetcher = cdn(
        {
            "gone": httpx.Response(404, text="not found"),
            "garbage": httpx.Response(200, content=b"<html>oops</html>"),
            "boom": httpx.Response(500, text="server error"),
        }
    )

    report = await PhotoHasher(db_session, fetcher).run()
    await fetcher.aclose()

    assert report.taken == 4
    assert report.hashed == 1, "нормальне фото має похешуватися попри сусідів"
    # 404 і битий файл — остаточні; 500 варто повторити.
    assert report.gave_up == 2
    assert report.failed == 1

    rows = {
        row.url.split("/files/")[-1].split("-UA")[0]: row
        for row in await photos_of(db_session, listing)
    }
    assert rows["ok"].phash is not None
    assert rows["gone"].phash_attempts == settings.photo_hash_max_attempts
    assert rows["garbage"].phash_attempts == settings.photo_hash_max_attempts
    assert rows["boom"].phash_attempts == 1


async def test_photos_that_gave_up_are_not_taken_again(db_session: AsyncSession) -> None:
    """Вичерпаний лічильник спроб виводить фото з черги назавжди."""
    await store(db_session, listing_payload(8801, photos=("gone",)))
    fetcher = cdn({"gone": httpx.Response(404, text="not found")})

    first = await PhotoHasher(db_session, fetcher).run()
    second = await PhotoHasher(db_session, fetcher).run()
    await fetcher.aclose()

    assert first.taken == 1 and first.gave_up == 1
    assert second.taken == 0, "друга спроба тієї самої відповіді нічого не дає"


async def test_oversized_photo_is_refused_without_reading_it_all(
    db_session: AsyncSession,
) -> None:
    """Стеля на розмір відповіді — захист пам'яті воркера, а не мікрооптимізація."""
    (listing,) = await store(db_session, listing_payload(8901, photos=("huge",)))
    fetcher = cdn({"huge": httpx.Response(200, content=b"\xff" * (settings.photo_max_bytes + 10))})

    report = await PhotoHasher(db_session, fetcher).run()
    await fetcher.aclose()

    assert report.hashed == 0
    assert report.gave_up == 1
    (row,) = await photos_of(db_session, listing)
    assert row.phash is None


async def test_hashing_finds_duplicates_that_polling_missed(db_session: AsyncSession) -> None:
    """Хеші наздогнали опитування — і перепост знайшовся вже після нього.

    Це штатний режим: коли оголошення тільки з'явилося, хешів у нього ще немає,
    тому вирішувати доводиться без найсильнішої ознаки. Опис у перекупника свій,
    тож до хешування зачепитися не було за що.
    """
    old = datetime.now(UTC) - timedelta(days=20)
    original, clone = await store(
        db_session,
        listing_payload(
            9001,
            seller_id=777,
            created=old,
            title=PRO_TITLE,
            description=PRO_DESCRIPTION,
            photos=("same-one", "same-two"),
        ),
        listing_payload(
            9002,
            seller_id=888,
            title=PRO_TITLE,
            description="Перекупник переписав опис своїми словами, і цей текст геть інший.",
            photos=("same-one", "same-two"),
        ),
    )
    assert await DuplicateDetector(db_session).find(clone.id) is None

    fetcher = cdn()
    report = await PhotoHasher(db_session, fetcher).run()
    await fetcher.aclose()
    assert report.listing_ids == sorted([original.id, clone.id])

    found = await DuplicateDetector(db_session).resolve_many(report.listing_ids)
    await db_session.commit()

    assert len(found) == 1
    assert found[0].rule == "photos+title"
    assert await duplicate_of(db_session, clone) == original.id


# ──────────────────────────── стійкість до збоїв ────────────────────────────


async def test_poll_survives_a_broken_duplicate_search(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Дедуплікація впала на рівні SQL — прохід має дійти до кінця й сповістити.

    Зайве сповіщення дратує; мовчання через збій у необов'язковій ознаці
    забирає те, заради чого користувач прийшов.
    """
    from sqlalchemy.exc import OperationalError

    user = await make_user(db_session, "dedup-broken@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([listing_payload(9101)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    async def explode(*_args: object, **_kwargs: object) -> list[Any]:
        raise OperationalError("SELECT 1", {}, Exception("база не відповіла"))

    monkeypatch.setattr(DuplicateDetector, "resolve_many", explode)
    olx.set_pages(search_payload([listing_payload(9102), listing_payload(9101)]))

    result = await poller.poll(instance.id)

    assert result.status.value == "ok"
    assert result.duplicates == 0
    assert result.notifications == 1, "сповіщення має піти попри збій дедуплікації"


async def test_filter_without_matches_is_untouched_by_dedup(db_session: AsyncSession) -> None:
    """Чотири рубежі новизни з задачі 430 дедуплікація не змінює."""
    user = await make_user(db_session, "untouched@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([listing_payload(9201), listing_payload(9202)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.seeding is True
    assert result.matches == 2
    assert result.notifications == 0
    assert result.suppressed == 0
    assert await count(db_session, User) == 1
    assert await count(db_session, Filter) == 1
