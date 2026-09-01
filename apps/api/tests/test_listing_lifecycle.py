"""Життєвий цикл оголошення: архів через два тижні, видалення через три місяці.

БД справжня, час — мітками в базі й параметром `now=`, а не очікуванням: та
сама конвенція, що в `test_watch_checks.py` і `test_polling.py`.

Головне, що тут доводиться:

* 🔴 **після архівування в рядку немає ні `seller_name`, ні залишків `raw`** —
  це і є відповідь на §12.1, і саме заради цього кроку існує весь модуль;
* 🔴 **`unknown` не архівується ніколи** — бан або 5xx на два тижні не сміють
  стерти дані живих оголошень;
* оголошення повертається в `active` з **обох** станів — і з `removed`, і з
  `archived`, — усіма трьома шляхами, якими воно стає живим;
* видалення забирає історію каскадом, і бюджет проходу дотримується.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    FilterMatch,
    Listing,
    ListingPhoto,
    ListingSnapshot,
    ListingStatus,
    ListingWatch,
    Notification,
)
from app.olx.models import Offer
from app.services.lifecycle import (
    archive_removed_listings,
    delete_archived_listings,
    run_listing_lifecycle,
)
from app.services.listings import ListingStore
from app.services.tracking import select_tracking_candidates
from tests.test_polling import make_filter, make_user, offer_payload
from tests.test_tracking import seed_listing

#: Свідомо більший за строк архіву, щоб не залежати від дефолту в конфізі.
LONG_AGO = timedelta(days=365)

#: «Бюджет не обмежує» — для помічника, який готує дані, а не перевіряє бюджет.
_ARCHIVE_ALL = 1000


async def backdate(
    session: AsyncSession,
    listing: Listing,
    *,
    removed_ago: timedelta | None = None,
    archived_ago: timedelta | None = None,
) -> Listing:
    """Зсунути дати життєвого циклу — міткою в БД, а не очікуванням."""
    now = datetime.now(UTC)
    if removed_ago is not None:
        listing.removed_at = now - removed_ago
    if archived_ago is not None:
        listing.archived_at = now - archived_ago
    await session.commit()
    return listing


async def seed_removed(
    session: AsyncSession, olx_id: int, *, removed_ago: timedelta = LONG_AGO, **fields: Any
) -> Listing:
    """Зняте оголошення, яке зникло з OLX `removed_ago` тому.

    `seller_name` тут уже заповнений — його кладе `Offer.from_api` зі зразка
    (`offer_payload`), тобто рівно тим кодом, що й у житті.
    """
    listing = await seed_listing(session, olx_id, status=ListingStatus.REMOVED, **fields)
    return await backdate(session, listing, removed_ago=removed_ago)


async def seed_archived(
    session: AsyncSession, olx_id: int, *, archived_ago: timedelta = LONG_AGO, **fields: Any
) -> Listing:
    """Архівне оголошення, яке лежить в архіві `archived_ago` тому.

    Свідомо **через справжнє архівування**, а не вставкою `status=archived`:
    інакше рядок лишився б із `seller_name` і `raw`, тобто «архівним» лише за
    назвою, і тести другого кроку працювали б не з тим, що буває в житті.

    ⚠️ Прохід архівування тут бачить **усі** дозрілі зняті рядки, не лише наш.
    Тому в тесті, якому потрібен ще й рядок, що лишається `removed`, цей
    помічник треба кликати **першим** — інакше він забере й той рядок теж.
    """
    listing = await seed_removed(session, olx_id, **fields)
    await archive_removed_listings(session, limit=_ARCHIVE_ALL)
    await session.refresh(listing)
    return await backdate(session, listing, archived_ago=archived_ago)


async def count(session: AsyncSession, model: Any) -> int:
    total = await session.scalar(select(func.count()).select_from(model))
    return int(total or 0)


# ──────────────────────── §12.1: персональні дані ────────────────────────


async def test_archiving_scrubs_personal_data(db_session: AsyncSession) -> None:
    """🔴 Після архівування в рядку немає ні `seller_name`, ні залишків `raw`.

    Це і є відповідь на §12.1: ім'я продавця-фізособи живе в базі два тижні
    після зняття оголошення, а не вічно. Саме цей тест робить видалення через
    три місяці питанням місця на диску, а не права.
    """
    listing = await seed_removed(db_session, 900001)
    # Передумова: до архівування ім'я справді лежить у базі — інакше тест
    # доводив би лише те, що його там ніколи й не було. Через змінні, а не
    # `assert` по полю: інакше mypy звузить тип і вважатиме перевірку після
    # архівування недосяжною.
    seller_name_before, raw_before = listing.seller_name, listing.raw
    assert seller_name_before is not None
    assert raw_before != {}

    archived = await archive_removed_listings(db_session, limit=10)

    assert archived == 1
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.ARCHIVED
    assert listing.seller_name is None
    assert listing.raw == {}
    assert listing.archived_at is not None


async def test_archiving_keeps_the_listing_readable(db_session: AsyncSession) -> None:
    """Архів — не забуття: назва, ціна й історія змін лишаються на місці."""
    listing = await seed_removed(db_session, 900002, title="Велосипед", price=4500)
    snapshots_before = await count(db_session, ListingSnapshot)

    await archive_removed_listings(db_session, limit=10)

    await db_session.refresh(listing)
    assert listing.title == "Велосипед"
    assert listing.price == 4500
    assert listing.url
    # Історія змін переживає архівування — інакше з бази не видно, що сталося.
    assert await count(db_session, ListingSnapshot) == snapshots_before


async def test_seller_id_survives_archiving(db_session: AsyncSession) -> None:
    """`seller_id` лишається: це числовий ключ пошуку перепостів, не ім'я."""
    listing = await seed_removed(db_session, 900003)
    seller_id = listing.seller_id
    assert seller_id is not None

    await archive_removed_listings(db_session, limit=10)

    await db_session.refresh(listing)
    assert listing.seller_id == seller_id
    assert listing.seller_name is None


# ────────────────────────── `unknown` в архів не веде ──────────────────────


async def test_unknown_is_never_archived(db_session: AsyncSession) -> None:
    """🔴 `unknown` не архівується ніколи, хай і скільки б він так пролежав.

    `unknown` — це «перевірку зробити не вдалося» (бан, 5xx, мережа), а не
    «зникло». Бан, що протривав два тижні, інакше стер би персональні дані
    **живих** оголошень і поховав би їх у архіві.
    """
    listing = await seed_listing(db_session, 900010, status=ListingStatus.UNKNOWN)
    # Навіть якщо дата зникнення чомусь заповнена — статус вирішує все.
    await backdate(db_session, listing, removed_ago=LONG_AGO)

    archived = await archive_removed_listings(db_session, limit=10)

    assert archived == 0
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.UNKNOWN
    assert listing.seller_name is not None


async def test_active_is_never_archived(db_session: AsyncSession) -> None:
    """Живе оголошення прибиральник не чіпає навіть зі старим `removed_at`."""
    listing = await seed_listing(db_session, 900011, status=ListingStatus.ACTIVE)
    await backdate(db_session, listing, removed_ago=LONG_AGO)

    assert await archive_removed_listings(db_session, limit=10) == 0
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.ACTIVE


async def test_fresh_removal_waits_for_its_term(db_session: AsyncSession) -> None:
    """Зняте вчора не архівується: строк — два тижні, і він рахується чесно."""
    listing = await seed_removed(db_session, 900012, removed_ago=timedelta(days=1))

    assert await archive_removed_listings(db_session, limit=10) == 0
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.REMOVED


async def test_removal_without_a_date_is_not_archived(db_session: AsyncSession) -> None:
    """Без `removed_at` строку нема від чого рахувати — рядок лишається."""
    listing = await seed_listing(db_session, 900013, status=ListingStatus.REMOVED)
    listing.removed_at = None
    await db_session.commit()

    assert await archive_removed_listings(db_session, limit=10) == 0


# ─────────────────────────────── видалення ────────────────────────────────


async def test_expired_archive_is_deleted(db_session: AsyncSession) -> None:
    """Через три місяці в архіві рядок зникає з бази назавжди."""
    listing = await seed_archived(db_session, 900020)
    listing_id = listing.id

    deleted = await delete_archived_listings(db_session, limit=10)

    assert deleted == 1
    assert await db_session.get(Listing, listing_id) is None


async def test_fresh_archive_survives(db_session: AsyncSession) -> None:
    """Заархівоване вчора не видаляється: строк рахується від `archived_at`."""
    listing = await seed_archived(db_session, 900021, archived_ago=timedelta(days=1))

    assert await delete_archived_listings(db_session, limit=10) == 0
    assert await db_session.get(Listing, listing.id) is not None


async def test_removed_is_not_deleted_directly(db_session: AsyncSession) -> None:
    """Зняте йде в архів, а не одразу під `DELETE` — навіть дуже старе.

    Порядок кроків не декоративний: видалення без архівування пропустило б
    вичищення персональних даних, тобто §12.1.
    """
    listing = await seed_removed(db_session, 900022, removed_ago=LONG_AGO)

    assert await delete_archived_listings(db_session, limit=10) == 0
    assert await db_session.get(Listing, listing.id) is not None


async def test_archive_without_a_date_is_not_deleted(db_session: AsyncSession) -> None:
    """Без `archived_at` строку нема від чого рахувати — краще зайвий рядок."""
    listing = await seed_listing(db_session, 900023, status=ListingStatus.ARCHIVED)
    listing.archived_at = None
    await db_session.commit()

    assert await delete_archived_listings(db_session, limit=10) == 0


async def test_deletion_takes_the_history_with_it(db_session: AsyncSession) -> None:
    """🔴 Разом із рядком зникає його історія — це свідоме рішення людини.

    Перелік каскадів у докстрінгу `app/services/lifecycle.py`; тут він
    перевіряється на всіх таблицях, що ведуть на `listings`.
    """
    listing = await seed_archived(db_session, 900030)
    user = await make_user(db_session, "lifecycle-cascade@example.com")
    instance = await make_filter(db_session, user)
    db_session.add_all(
        [
            FilterMatch(filter_id=instance.id, listing_id=listing.id),
            Notification(user_id=user.id, filter_id=instance.id, listing_id=listing.id),
            ListingWatch(user_id=user.id, listing_id=listing.id),
            # Позиція 1, а не 0: фото на нульовій уже поклав `seed_listing`
            # тим самим кодом, що й опитування (`uq_listing_photos_listing_position`).
            ListingPhoto(listing_id=listing.id, url="https://example.com/1.jpg", position=1),
        ]
    )
    await db_session.commit()
    assert await count(db_session, FilterMatch) == 1
    assert await count(db_session, ListingPhoto) == 2

    assert await delete_archived_listings(db_session, limit=10) == 1

    assert await db_session.get(Listing, listing.id) is None
    for model in (FilterMatch, Notification, ListingWatch, ListingPhoto, ListingSnapshot):
        assert await count(db_session, model) == 0, model.__name__


# ──────────────────────────── бюджет проходу ──────────────────────────────


async def test_archiving_respects_the_budget(db_session: AsyncSession) -> None:
    """Бюджет дотримується: решта поїде наступного проходу, і це нормально.

    Без нього перший прохід на живій базі взяв би все накопичене за весь час
    однією транзакцією.
    """
    for olx_id in range(900040, 900045):
        await seed_removed(db_session, olx_id)

    assert await archive_removed_listings(db_session, limit=2) == 2
    assert await archive_removed_listings(db_session, limit=2) == 2
    assert await archive_removed_listings(db_session, limit=2) == 1
    assert await archive_removed_listings(db_session, limit=2) == 0


async def test_deletion_respects_the_budget(db_session: AsyncSession) -> None:
    """Те саме для другого кроку — бюджети в кроків окремі."""
    for olx_id in range(900050, 900053):
        await seed_archived(db_session, olx_id)

    assert await delete_archived_listings(db_session, limit=2) == 2
    assert await delete_archived_listings(db_session, limit=2) == 1


async def test_oldest_go_first(db_session: AsyncSession) -> None:
    """Коли бюджету на всіх не вистачає, першим їде те, що чекає найдовше."""
    recent = await seed_removed(db_session, 900060, removed_ago=timedelta(days=20))
    oldest = await seed_removed(db_session, 900061, removed_ago=timedelta(days=400))

    assert await archive_removed_listings(db_session, limit=1) == 1

    await db_session.refresh(oldest)
    await db_session.refresh(recent)
    assert oldest.status is ListingStatus.ARCHIVED
    assert recent.status is ListingStatus.REMOVED


# ─────────────────────── прохід цілком і настройки ────────────────────────


async def test_full_pass_does_both_steps(db_session: AsyncSession) -> None:
    """Один прохід: дозріле — в архів, прострочене — під `DELETE`."""
    # ⚠️ Порядок навмисний: `seed_archived` архівує все дозріле, тож рядок,
    # який має лишитися `removed`, створюємо ПІСЛЯ нього.
    expiring = await seed_archived(db_session, 900071)
    maturing = await seed_removed(db_session, 900070)

    report = await run_listing_lifecycle(db_session, limit=10)

    assert report.as_dict() == {"archived": 1, "deleted": 1}
    await db_session.refresh(maturing)
    assert maturing.status is ListingStatus.ARCHIVED
    assert await db_session.get(Listing, expiring.id) is None


async def test_archived_in_this_pass_is_not_deleted_in_it(db_session: AsyncSession) -> None:
    """Щойно заархівоване не видаляється тим самим проходом.

    Строк видалення рахується від `archived_at`, який щойно проставлено, — тож
    рядок чекає свої три місяці, а не зникає за одну добу.
    """
    listing = await seed_removed(db_session, 900075)

    report = await run_listing_lifecycle(db_session, limit=10)

    assert report.archived == 1
    assert report.deleted == 0
    assert await db_session.get(Listing, listing.id) is not None


@pytest.mark.parametrize("days", [0, -1])
async def test_zero_term_skips_instead_of_wiping(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, days: int
) -> None:
    """Нуль у конфізі — це помилка, а не «архівувати все негайно».

    Та сама стриманість, що в `purge_poll_runs`: від помилки в змінній
    оточення це не відрізнити, а ціна помилки — стерті персональні дані щойно
    знятих оголошень.
    """
    monkeypatch.setattr(settings, "listing_archive_after_days", days)
    monkeypatch.setattr(settings, "listing_delete_after_days", days)
    listing = await seed_archived(db_session, 900080)

    report = await run_listing_lifecycle(db_session, limit=10)

    assert report.as_dict() == {"archived": 0, "deleted": 0}
    assert await db_session.get(Listing, listing.id) is not None


async def test_terms_are_settings_not_constants(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Строки читаються з конфіга — інакше їх не змінити без правки коду."""
    monkeypatch.setattr(settings, "listing_archive_after_days", 300)
    await seed_removed(db_session, 900085, removed_ago=timedelta(days=100))

    assert await archive_removed_listings(db_session, limit=10) == 0

    monkeypatch.setattr(settings, "listing_archive_after_days", 30)
    assert await archive_removed_listings(db_session, limit=10) == 1


# ───────────────────────────── повернення ─────────────────────────────────


async def test_listing_returns_to_active_from_archived(db_session: AsyncSession) -> None:
    """🔴 Оголошення, яке знову з'явилось в OLX, повертається з архіву.

    Шлях тут той самий, яким користуються всі три джерела (прохід фільтра,
    трекінг, перевірка стеження): `ListingStore.save_many()`.
    """
    listing = await seed_archived(db_session, 900090)
    assert listing.seller_name is None  # архівування своє зробило

    offer = Offer.from_api(offer_payload(900090))
    await ListingStore(db_session).save_many([offer])
    await db_session.commit()

    # Читаємо стан окремим запитом, а не з об'єкта в пам'яті: так перевірка
    # дивиться на те, що справді лежить у базі після upsert'а.
    row = (
        await db_session.execute(
            select(
                Listing.status, Listing.seller_name, Listing.removed_at, Listing.archived_at
            ).where(Listing.id == listing.id)
        )
    ).one()
    assert row.status is ListingStatus.ACTIVE
    # ⚠️ Персональні дані заповнюються знову — оголошення знову публічне.
    assert row.seller_name is not None
    # Обидві дати зняті: інакше прибиральник заархівував би його живим.
    assert row.removed_at is None
    assert row.archived_at is None


async def test_listing_returns_to_active_from_removed(db_session: AsyncSession) -> None:
    """Те саме з `removed` — стан до архіву теж повертається."""
    listing = await seed_removed(db_session, 900091, removed_ago=timedelta(days=1))

    offer = Offer.from_api(offer_payload(900091))
    await ListingStore(db_session).save_many([offer])
    await db_session.commit()

    await db_session.refresh(listing)
    assert listing.status is ListingStatus.ACTIVE
    assert listing.removed_at is None


async def test_returned_listing_is_not_archived_again(db_session: AsyncSession) -> None:
    """Повернене оголошення не їде в архів наступним же проходом.

    Саме заради цього `_listing_values` занулює обидві дати: інакше живий
    рядок лишався б зі старим `removed_at` і прибиральник забрав би його.
    """
    await seed_archived(db_session, 900092)
    await ListingStore(db_session).save_many([Offer.from_api(offer_payload(900092))])
    await db_session.commit()

    report = await run_listing_lifecycle(db_session, limit=10)

    assert report.as_dict() == {"archived": 0, "deleted": 0}


async def test_archived_listing_is_not_tracked(db_session: AsyncSession) -> None:
    """Архівне не потрапляє у вибірку трекінгу — і не коштує запиту в OLX.

    Друга, важливіша причина: `mark_status` пише стан без огляду на
    попередній, тож `unknown` від невдалої перевірки затер би `archived` і
    забрав би рядок із черги на видалення назавжди.
    """
    await seed_archived(db_session, 900095)

    targets = await select_tracking_candidates(db_session, limit=10)

    assert [target.olx_id for target in targets] == []
