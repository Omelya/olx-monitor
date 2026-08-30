"""Сторож колонки `listings.raw`: туди не має потрапляти нічого поза списком.

Місія М1. §12.1 `docs/competitors.md`: оголошення разом з ім'ям і телефоном
продавця-фізособи — персональні дані, а ст. 14 GDPR вимагає повідомити
суб'єкта, коли дані зібрані не від нього. При масовому зборі це нездійсненно,
тож єдина робоча стратегія — таких даних не тримати. `Offer.from_api` донедавна
клав у модель увесь item OLX, тобто відповідь на питання «чи осідає десь ім'я
продавця» була «так, у JSONB».

Три рішення, які варто пояснити.

**Перевіряється справжній зразок, а не вигаданий словник.**
`offer-single-active` — це відповідь, збережена під час розвідки
(`docs/olx-api/samples/`): у ній живе `contact.name = "Олександр"` і
`user.uuid`. Тест на власноруч складеному JSON ловив би лише власну фантазію
про схему; цей падає й тоді, коли OLX додасть новий ключ із персональними
даними, про який ми ще не знаємо.

**Перевіряються обидві межі — модель і рядок у БД.** `Offer.raw` і
`listings.raw` — різні речі: між ними `_listing_values`, і саме туди колись
можуть додати «а ще збережімо ось це». Тому головний тест іде через справжній
`ListingStore` у справжню базу й читає колонку назад.

**Тут же перевіряється й міграція.** `SCRUB_SQL` винесено в константу саме для
цього: тест кладе брудний рядок повз `Offer.from_api` (як його поклала б
попередня версія коду) і переконується, що прибиральник його дочистив.
"""

from __future__ import annotations

import importlib.util
import json
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import TextClause, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing
from app.notifications.content import format_price
from app.olx import RAW_KEPT_KEYS, Offer
from app.services.listings import ListingStore
from tests.conftest import API_ROOT
from tests.olx.conftest import load_sample

#: Міграція, яка чистить наявні рядки. Шукається за id ревізії, а не за іменем
#: файла: перейменування файла не має ламати тест.
SCRUB_REVISION = "f5a3c8e0d217"


def _migration_module() -> ModuleType:
    """Модуль міграції як звичайний Python — заради `SCRUB_SQL` і `KEPT_KEYS`.

    Через `importlib`, а не `import`: `alembic/versions` — не пакет, та й імена
    файлів там починаються з дати.
    """
    versions = API_ROOT / "alembic" / "versions"
    matches = sorted(versions.glob(f"*-{SCRUB_REVISION}_*.py"))
    if not matches:
        raise AssertionError(f"міграції {SCRUB_REVISION} немає в {versions}")
    spec = importlib.util.spec_from_file_location(f"scrub_{SCRUB_REVISION}", matches[0])
    if spec is None or spec.loader is None:  # pragma: no cover — файл існує
        raise AssertionError(f"не вдалося завантажити {matches[0]}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MIGRATION = _migration_module()


def _scrub() -> TextClause:
    """Той самий `UPDATE`, який виконує міграція, — без контексту Alembic."""
    sql: str = _MIGRATION.SCRUB_SQL
    return text(sql)


@pytest.fixture
def offer_payload() -> dict[str, Any]:
    """Справжня відповідь `/offers/{id}/` — з `user`, `contact` і `safedeal`."""
    payload: dict[str, Any] = load_sample("offer-single-active")["data"]
    return payload


# ──────────────────────── межа перша: `Offer.from_api` ────────────────────────


def test_sample_still_carries_personal_data(offer_payload: dict[str, Any]) -> None:
    """Запобіжник для решти файла: без нього вони перевіряли б порожнечу.

    Якщо зразок колись переберуть і виріжуть з нього `user`/`contact`, усі
    тести нижче лишаться зеленими, нічого насправді не доводячи. Хай падає
    тут і зрозуміло.
    """
    assert offer_payload["contact"]["name"], "у зразку має бути ім'я з `contact`"
    assert offer_payload["user"]["name"], "у зразку має бути ім'я з `user`"
    assert len(offer_payload) > len(RAW_KEPT_KEYS) + 5, "зразок має бути помітно ширшим за список"


def test_from_api_keeps_only_allowlisted_keys(offer_payload: dict[str, Any]) -> None:
    """Дослівний критерій М1, перша межа: у модель не входить нічого зайвого."""
    raw = Offer.from_api(offer_payload).raw

    extra = set(raw) - RAW_KEPT_KEYS
    assert not extra, f"у `Offer.raw` протекли ключі поза списком: {sorted(extra)}"


def test_from_api_keeps_the_allowlisted_keys_intact(offer_payload: dict[str, Any]) -> None:
    """Відсів — це відсів, а не переписування: що лишилось, лишилось як було."""
    raw = Offer.from_api(offer_payload).raw

    assert set(raw) == RAW_KEPT_KEYS, "жоден дозволений ключ не має губитися"
    assert raw["id"] == offer_payload["id"]
    assert raw["params"] == offer_payload["params"]


def test_sellers_personal_data_does_not_survive(offer_payload: dict[str, Any]) -> None:
    """Ім'я продавця не має лишитися в `raw` **ніде** — навіть углибині.

    Перевірка за вмістом, а не за ключами: `user` чи `contact` могли б поїхати
    всередині чогось третього, і тест «немає ключа `user`» цього не побачив би.
    """
    raw = Offer.from_api(offer_payload).raw

    dumped = json.dumps(raw, ensure_ascii=False)
    for secret in (offer_payload["contact"]["name"], offer_payload["user"]["uuid"]):
        assert secret not in dumped, f"{secret!r} лишилося в `raw`"


def test_offer_without_extra_keys_survives_the_cut() -> None:
    """Мінімальний item (`id`/`url`/`title`) — відсів не має його зламати."""
    offer = Offer.from_api({"id": 42, "url": "https://olx.ua/d/x-ID42.html", "title": "Стіл"})

    assert offer.raw == {"id": 42}


# ─────────────────────── межа друга: колонка `listings.raw` ───────────────────


async def test_stored_row_carries_nothing_outside_the_list(
    db_session: AsyncSession, offer_payload: dict[str, Any]
) -> None:
    """Головний сторож: те саме, але після справжнього запису в базу.

    Між `Offer.raw` і колонкою є `_listing_values`, тож перевіряти лише модель
    недостатньо — межа проходить по рядку в БД.
    """
    await ListingStore(db_session).save_many([Offer.from_api(offer_payload)])
    await db_session.flush()

    listing = (await db_session.scalars(select(Listing))).one()

    extra = set(listing.raw) - RAW_KEPT_KEYS
    assert not extra, f"у `listings.raw` протекли ключі поза списком: {sorted(extra)}"
    assert offer_payload["contact"]["name"] not in json.dumps(listing.raw, ensure_ascii=False)


async def test_negotiable_mark_still_works_after_the_cut(
    db_session: AsyncSession, offer_payload: dict[str, Any]
) -> None:
    """`params` лишили саме заради цього — позначки «договірна» в сповіщеннях.

    Це єдиний продакшн-читач `listings.raw` (`app/notifications/content.py`), і
    перевіряється він через свою публічну точку входу, а не через приватний
    `_is_negotiable`.
    """
    assert any(
        param["key"] == "price" and param["value"]["negotiable"]
        for param in offer_payload["params"]
    ), "зразок має бути з договірною ціною, інакше тест нічого не доводить"

    await ListingStore(db_session).save_many([Offer.from_api(offer_payload)])
    await db_session.flush()

    listing = (await db_session.scalars(select(Listing))).one()

    assert format_price(listing).endswith("договірна")


# ─────────────────────────── межа третя: міграція ─────────────────────────────


def test_migration_snapshot_stays_within_the_current_list() -> None:
    """Міграція не могла лишити те, що список уже забороняє.

    Список у міграції продубльовано навмисно — це застиглий знімок, і
    підганяти його під код заборонено. Але в один бік звірка потрібна: якщо
    ключ **прибрали** з `RAW_KEPT_KEYS`, наявні рядки досі його тримають, і
    треба нова міграція, а не правка старої.
    """
    frozen = set(_MIGRATION.KEPT_KEYS)

    assert frozen <= RAW_KEPT_KEYS, (
        f"міграція {SCRUB_REVISION} лишає {sorted(frozen - RAW_KEPT_KEYS)}, "
        "чого список уже не дозволяє — потрібна ще одна міграція даних"
    )


async def test_migration_scrubs_rows_written_before_the_cut(db_session: AsyncSession) -> None:
    """Рядок, покладений старим кодом, після прибиральника чистий.

    Пишеться повз `Offer.from_api` навмисно: саме так виглядає те, що вже
    лежить у проді.
    """
    params = [{"key": "price", "value": {"negotiable": True}}]
    dirty = {
        "id": 930202706,
        "params": params,
        "user": {"id": 1529422445, "name": "Lesk", "uuid": "e2e4cc2f"},
        "contact": {"name": "Олександр", "phone": False},
        "safedeal": {"status": "active"},
    }
    db_session.add(
        Listing(olx_id=930202706, url="https://olx.ua/d/x-ID1.html", title="Було", raw=dirty)
    )
    await db_session.flush()

    await db_session.execute(_scrub())
    db_session.expire_all()

    listing = (await db_session.scalars(select(Listing))).one()
    assert set(listing.raw) == {"id", "params"}
    assert listing.raw["params"] == params, "дозволене має вціліти незмінним"


async def test_migration_does_not_rewrite_clean_rows(db_session: AsyncSession) -> None:
    """`UPDATE` точковий за задумом: повторний прогін рядка не торкається.

    Доказ — `ctid`, фізичне розташування версії рядка: будь-який `UPDATE`
    створює нову версію й змінює його. Порівняння вмісту тут нічого не
    доводило б — воно збіглося б і після зайвого перезапису.
    """
    db_session.add(
        Listing(
            olx_id=7,
            url="https://olx.ua/d/x-ID7.html",
            title="Уже чисте",
            raw={"id": 7, "params": []},
        )
    )
    await db_session.flush()
    where = text("SELECT ctid::text FROM listings WHERE olx_id = 7")
    before = await db_session.scalar(where)

    await db_session.execute(_scrub())

    assert await db_session.scalar(where) == before


async def test_migration_does_not_choke_on_non_object_raw(db_session: AsyncSession) -> None:
    """`jsonb_each` падає на масиві — тому в міграції є `jsonb_typeof`.

    Колонка типізована лише як JSONB, тобто список чи скаляр туди технічно
    покласти можна (сидкою, ручним `INSERT`, відновленням із дампа), і
    прибиральник не має на цьому зупинити всю міграцію.
    """
    await db_session.execute(
        text(
            "INSERT INTO listings (olx_id, url, title, raw) "
            "VALUES (8, 'https://olx.ua/d/x-ID8.html', 'Не об''єкт', '[1, 2]'::jsonb)"
        )
    )

    await db_session.execute(_scrub())

    kept = await db_session.scalar(text("SELECT raw::text FROM listings WHERE olx_id = 8"))
    assert kept == "[1, 2]", "непридатний рядок лишається як був, але не валить міграцію"
