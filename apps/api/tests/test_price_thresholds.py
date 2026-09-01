"""Пороги ціни як налаштування: цільова ціна стеження і пороги фільтра.

Дві половини однієї місії, і в них спільний інваріант, заради якого цей файл і
написаний окремо:

🔴 **Дефолти лишаються нинішніми.** Фільтр, у якому людина нічого не
налаштовувала, і стеження без цільової ціни мають поводитися **біт у біт** так
само, як до появи цих полів. Це не побажання, а умова сумісності: у базі вже
лежать чужі фільтри й чужі стеження, і жодне з них не просило змінити свою
поведінку. Тому кожна половина має тут окремий тест «без налаштування», і саме
він, а не решта, найдорожчий: усі інші перевіряють нову фічу, а цей —
що стару не зачепили.

Далі половини розходяться, і розходяться навмисно.

**Фільтр — поріг проти спаму.** `NULL` у колонці означає «як у всіх», а не
«нуль»; два пороги, спрацьовує будь-який; помилка йде **в бік мовчання**.
Перевіряються обидва шляхи, якими пороги читаються: join у
`_announce_to_watchers()` (падіння у вже відомому оголошенні) і окремий запит
`_thresholds()` (дешевший перепост). Тест лише на один із них лишив би другий
непокритим — а це два різні SQL-и, які легко розійтися.

**Стеження — поріг проти шуму.** Він **глушить** події, а не породжує їх, і
помилка тут іде навпаки — **в бік повідомлення**: непорівнянне (ціну прибрали,
валюту перевиставили) поріг пропускає. Правило порівнянності при цьому спільне
на весь сервіс — `prices_comparable()` з `app/notifications/events.py`, те саме,
яким три канали вирішують, чи показувати різницю.

⚠️ **Про час.** Як і в `test_price_drop.py`: тест живе в одній транзакції, а
`now()` у Postgres — це час її початку. Тому історія зсувається назад руками
(`a_day_passes()`), інакше «ціна на момент сповіщення» злилася б із «ціна
зараз».
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_watch_service
from app.core.config import settings
from app.main import app
from app.models import Filter, ListingWatch, NotificationType
from app.notifications import Price
from app.services.price_drop import DropThresholds, PriceDrop
from app.services.tracking import ListingTracker
from app.services.watches import WatchService, price_event_key, within_target
from tests.conftest import auth_headers, create_user_with_tokens, error_code, filter_payload
from tests.test_polling import make_user, offer_payload, search_payload
from tests.test_price_drop import (
    AGE,
    a_day_passes,
    notified_about_the_original,
    offer_at,
    price_drops,
    repost_appears,
    repost_payload,
)
from tests.test_tracking import FakeOfferApi, notify, seed_listing
from tests.test_watch_checks import events, make_watch, run_check
from tests.test_watches import OLX_ID as WATCH_OLX_ID
from tests.test_watches import offer_url

#: Оголошення, на якому їдуть тести фільтра, і те, на якому їдуть тести стеження.
#: Різні, щоб два набори не ділили жодного рядка в базі.
FILTER_OLX_ID = 3001
WATCH_LISTING_OLX_ID = 3002


@pytest.fixture
def olx() -> FakeOfferApi:
    """Підставний `GET /offers/{id}/` — той самий, що в тестах трекінгу."""
    return FakeOfferApi()


# ─────────────────────────────── хелпери ───────────────────────────────


async def set_thresholds(
    session: AsyncSession,
    filter_id: int,
    *,
    percent: str | None = None,
    amount: str | None = None,
) -> None:
    """Власні пороги фільтра. `None` лишає колонку порожньою — «як у всіх».

    UPDATE-ом, а не через `make_filter()`: хелпер створення живе в
    `tests/test_polling.py` і про пороги не знає, а розширювати його заради
    двох колонок означало б чіпати чужий файл (і чужу задачу).
    """
    await session.execute(
        update(Filter)
        .where(Filter.id == filter_id)
        .values(
            price_drop_min_percent=None if percent is None else Decimal(percent),
            price_drop_min_amount=None if amount is None else Decimal(amount),
        )
    )
    await session.commit()


async def already_notified(session: AsyncSession, *, price: float, email: str) -> int:
    """Фільтр уже сповіщав про це оголошення за ціною `price`. Повертає `filter_id`.

    Id потрібен, щоб тест поставив порогів **до** самого падіння: вони читаються
    в момент створення події, а не в момент сповіщення.
    """
    listing = await seed_listing(session, FILTER_OLX_ID, price=price, published_ago=AGE)
    notification = await notify(session, listing, email=email)
    return int(notification.filter_id or 0)


async def track(session: AsyncSession, olx: FakeOfferApi, *, price: float) -> Any:
    """Один прохід трекінгу з новою ціною — той самий шлях, що в проді."""
    await a_day_passes(session)
    olx.set_active(FILTER_OLX_ID, offer_at(FILTER_OLX_ID, price))
    async with olx.client() as client:
        return await ListingTracker(session, client).run(budget=10)


async def seed_target_watch(
    session: AsyncSession,
    *,
    email: str,
    price: float | None = 25_000,
    target: str | None = None,
    target_currency: str = "UAH",
    **watch_fields: Any,
) -> ListingWatch:
    """Стеження за оголошенням із цільовою ціною (або без неї).

    Власний хелпер, а не `seed_watch()` із `tests/test_watch_checks.py`: той
    розкладає kwargs за фіксованим переліком полів стеження, і два нових поля
    поїхали б у тіло оголошення. Розширювати його — знову чіпати чужий файл.
    """
    listing = await seed_listing(session, WATCH_LISTING_OLX_ID, price=price, published_ago=AGE)
    user = await make_user(session, email)
    return await make_watch(
        session,
        user,
        listing,
        target_price=None if target is None else Decimal(target),
        target_currency=None if target is None else target_currency,
        **watch_fields,
    )


async def watch_check(session: AsyncSession, olx: FakeOfferApi, offer: dict[str, Any]) -> Any:
    """Прохід перевірки стежень із наперед заданою новою версією оголошення."""
    olx.set_active(WATCH_LISTING_OLX_ID, offer)
    return await run_check(session, olx)


def new_price(price: float | None, **overrides: Any) -> dict[str, Any]:
    """Те саме оголошення за іншою ціною — вік і текст не міняються."""
    return offer_at(WATCH_LISTING_OLX_ID, price, **overrides)  # type: ignore[arg-type]


# ═══════════════════════ 1. Пороги фільтра: саме правило ═══════════════════════


def test_empty_thresholds_are_exactly_the_service_defaults() -> None:
    """🔴 Порожній `resolve()` — це рівно ті числа, що діяли до появи колонок."""
    assert DropThresholds.resolve() == DropThresholds(
        min_percent=settings.price_drop_min_percent,
        min_amount=settings.price_drop_min_amount,
    )


def test_one_own_threshold_does_not_drag_the_other_along() -> None:
    """Фільтр міняє відсотки — гривні лишаються сервісними, і навпаки.

    Пороги незалежні: «мене цікавлять падіння від 10 %» не означає «а скільки
    це в гривнях, вирішуй сам».
    """
    percent_only = DropThresholds.resolve(min_percent=Decimal("10"))
    assert percent_only.min_percent == Decimal("10")
    assert percent_only.min_amount == settings.price_drop_min_amount

    amount_only = DropThresholds.resolve(min_amount=Decimal("2000"))
    assert amount_only.min_percent == settings.price_drop_min_percent
    assert amount_only.min_amount == Decimal("2000")


@pytest.mark.parametrize(
    ("was", "now", "percent", "amount", "expected", "why"),
    [
        # 200 → 190 — рівно 5 %: дефолт пропускає, поріг «від 10 %» глушить.
        (200, 190, None, None, True, "дефолт: 5 % набралося"),
        (200, 190, "10", None, False, "власні 10 % — 5 % замало"),
        # 10 000 → 9 800 — 2 % і 200 ₴: дефолт мовчить за обома порогами.
        (10_000, 9_800, None, None, False, "дефолт: ні відсотків, ні грошей"),
        (10_000, 9_800, "2", None, True, "власні 2 % — рівно набралося"),
        (10_000, 9_800, None, "200", True, "власні 200 ₴ — рівно набралося"),
        # 33 500 → 32 000 — 4.5 % і 1500 ₴: диз'юнкція, і піднімати треба обидва.
        (33_500, 32_000, "10", None, True, "гроші пройшли, хоч відсотки — ні"),
        (33_500, 32_000, "10", "2000", False, "підняті обидва — тиша"),
    ],
)
def test_own_thresholds_decide_worth_sending(
    was: int, now: int, percent: str | None, amount: str | None, expected: bool, why: str
) -> None:
    """Диз'юнкція лишається диз'юнкцією — просто числа тепер чиїсь."""
    drop = PriceDrop(was=Decimal(was), now=Decimal(now), currency="UAH")
    thresholds = DropThresholds.resolve(
        min_percent=None if percent is None else Decimal(percent),
        min_amount=None if amount is None else Decimal(amount),
    )

    assert drop.worth_sending(thresholds) is expected, why


# ═══════════════ 2. Пороги фільтра: падіння у відомому оголошенні ═══════════════


async def test_filter_without_own_thresholds_behaves_exactly_as_before(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Сумісність: фільтр, якого не налаштовували, сповіщає як сповіщав.

    Найдорожчий тест файлу. Перевіряє не нову фічу, а те, що стару не зачепили:
    колонки порожні, і 800 → 550 (справжнє зниження з бази хвилі 3) дає рівно
    ту саму подію з тим самим ключем, що й до появи налаштування.
    """
    filter_id = await already_notified(db_session, price=800, email="asbefore@e.com")
    stored = (
        await db_session.execute(
            select(Filter.price_drop_min_percent, Filter.price_drop_min_amount).where(
                Filter.id == filter_id
            )
        )
    ).one()
    assert stored == (None, None), "новий фільтр не має власних порогів — це і є «як у всіх»"

    report = await track(db_session, olx, price=550)

    assert report.price_drops == 1
    (event,) = await price_drops(db_session)
    assert event.filter_id == filter_id
    assert event.event_key == "800.00→550.00 UAH"


async def test_filter_without_own_thresholds_still_ignores_noise(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Друга половина тієї ж сумісності: шум лишається шумом."""
    await already_notified(db_session, price=30_000, email="noise@e.com")

    report = await track(db_session, olx, price=29_990)

    assert report.changed == 1, "зліпок пишеться як завжди — це історія, а не сповіщення"
    assert report.price_drops == 0
    assert await price_drops(db_session) == []


async def test_own_percent_threshold_silences_what_the_default_would_send(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """«Мене цікавлять падіння від 10 %» — і 5 % більше не приходять."""
    filter_id = await already_notified(db_session, price=200, email="strict@e.com")
    await set_thresholds(db_session, filter_id, percent="10")

    report = await track(db_session, olx, price=190)

    assert report.changed == 1
    assert report.price_drops == 0
    assert await price_drops(db_session) == []


async def test_own_percent_threshold_lets_through_what_the_default_would_silence(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Поріг налаштовний в обидва боки: «пиши мені й про 2 %» теж працює."""
    filter_id = await already_notified(db_session, price=10_000, email="keen@e.com")
    await set_thresholds(db_session, filter_id, percent="2")

    report = await track(db_session, olx, price=9_800)

    assert report.price_drops == 1
    (event,) = await price_drops(db_session)
    assert event.filter_id == filter_id
    assert event.event_key == "10000.00→9800.00 UAH"


async def test_thresholds_are_per_filter_and_not_global(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Головне в цій половині: два фільтри — два різні рішення за один прохід.

    Обидва вже сповіщали про це оголошення, обидва бачать те саме падіння
    (33 500 → 32 000: 4.5 % і 1500 ₴). Суворий підняв обидва пороги й мовчить,
    звичайний лишився з дефолтами й отримує подію. Якби пороги читалися з
    конфіга, як раніше, результат був би однаковий — і цей тест червоний.
    """
    listing = await seed_listing(db_session, FILTER_OLX_ID, price=33_500, published_ago=AGE)
    strict = await notify(db_session, listing, email="strict-pair@e.com")
    usual = await notify(db_session, listing, email="usual-pair@e.com")
    await set_thresholds(db_session, int(strict.filter_id or 0), percent="10", amount="2000")

    report = await track(db_session, olx, price=32_000)

    assert report.price_drops == 1, "подія рівно одна — у того, хто нічого не піднімав"
    (event,) = await price_drops(db_session)
    assert event.filter_id == usual.filter_id
    assert event.user_id == usual.user_id


# ═══════════════ 3. Пороги фільтра: другий шлях — дешевший перепост ═══════════════


async def test_own_thresholds_apply_to_cheaper_reposts_too(db_session: AsyncSession) -> None:
    """🔴 Другий читач порогів — `announce_cheaper_reposts()`, і в нього свій SQL.

    Пороги там беруться окремим запитом (`_thresholds()`), а не join-ом, тож
    покриття лише «падіння у відомому оголошенні» лишило б цю гілку на
    глобальних числах — тобто налаштування діяло б у половині випадків.

    29 500 → 27 800 — це 5.76 % і 1700 ₴: дефолт пише, підняті пороги мовчать.
    """
    instance, poller, olx, original = await notified_about_the_original(
        db_session, "repost-strict@e.com", price=29_500
    )
    await set_thresholds(db_session, instance.id, percent="10", amount="2000")
    await a_day_passes(db_session)
    repost = repost_payload(8102, price=27_800)
    await repost_appears(db_session, repost)

    olx.set_pages(search_payload([repost, original]))
    result = await poller.poll(instance.id)

    assert result.suppressed == 1, "дедуп спрацював як завжди"
    assert result.price_drops == 0, "а от подія про дешевший перепост не набрала порога"
    assert await price_drops(db_session) == []


async def test_default_thresholds_still_break_through_the_dedup_silence(
    db_session: AsyncSession,
) -> None:
    """Сумісність тієї ж гілки: без власних порогів усе як було."""
    instance, poller, olx, original = await notified_about_the_original(
        db_session, "repost-usual@e.com", price=29_500
    )
    await a_day_passes(db_session)
    repost = repost_payload(8102, price=27_800)
    await repost_appears(db_session, repost)

    olx.set_pages(search_payload([repost, original]))
    result = await poller.poll(instance.id)

    assert result.price_drops == 1
    (event,) = await price_drops(db_session)
    assert event.event_key == "29500.00→27800.00 UAH"


# ═══════════════════ 4. Цільова ціна стеження: саме правило ═══════════════════


@pytest.mark.parametrize(
    ("price", "currency", "target", "target_currency", "expected", "why"),
    [
        (Decimal("24000"), "UAH", None, None, True, "порога немає — не глушить нічого"),
        (Decimal("24000"), "UAH", Decimal("20000"), "UAH", False, "24 000 вище за 20 000"),
        (Decimal("19000"), "UAH", Decimal("20000"), "UAH", True, "нижче порога"),
        (Decimal("20000"), "UAH", Decimal("20000"), "UAH", True, "рівно поріг — теж «купую»"),
        (Decimal("700"), "USD", Decimal("20000"), "UAH", True, "інша валюта — порівнювати нічого"),
        (None, None, Decimal("20000"), "UAH", True, "ціну прибрали — це подія, а не тиша"),
    ],
)
def test_within_target_only_speaks_about_comparable_prices(
    price: Decimal | None,
    currency: str | None,
    target: Decimal | None,
    target_currency: str | None,
    expected: bool,
    why: str,
) -> None:
    """Правило порівнянності — те саме, що ділять три канали.

    Непорівнянне поріг **пропускає**, а не глушить: помилка тут іде в бік
    повідомлення. Це протилежно до порогів фільтра — і навмисно: там людина
    дивиться видачу, тут вона обрала одне оголошення руками.
    """
    assert within_target(Price(price, currency), Price(target, target_currency)) is expected, why


# ═════════════════ 5. Цільова ціна стеження: прохід перевірки ═════════════════


async def test_watch_without_a_target_notifies_any_change(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Сумісність: стеження без порога поводиться рівно як до появи поля."""
    watch = await seed_target_watch(db_session, email="no-target@e.com")

    await watch_check(db_session, olx, new_price(24_000))

    assert await events(db_session, watch) == [
        (NotificationType.PRICE_CHANGE.value, "25000.00→24000.00 UAH")
    ]


async def test_watch_without_a_target_notifies_a_rise_too(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Друга половина тієї ж сумісності: підвищення для стеження — теж подія."""
    watch = await seed_target_watch(db_session, email="no-target-up@e.com")

    await watch_check(db_session, olx, new_price(27_000))

    assert await events(db_session, watch) == [
        (NotificationType.PRICE_CHANGE.value, "25000.00→27000.00 UAH")
    ]


async def test_target_mutes_a_change_that_stays_above_it(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """«Скажи, коли впаде нижче 20 000» — 25 000 → 24 000 ще не воно."""
    watch = await seed_target_watch(db_session, email="above@e.com", target="20000")

    await watch_check(db_session, olx, new_price(24_000))

    assert await events(db_session, watch) == []


async def test_target_lets_through_a_price_that_reached_it(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Ціна дійшла до порога — рівно те, заради чого його й задавали."""
    watch = await seed_target_watch(db_session, email="reached@e.com", target="20000")

    await watch_check(db_session, olx, new_price(19_000))

    assert await events(db_session, watch) == [
        (NotificationType.PRICE_CHANGE.value, "25000.00→19000.00 UAH")
    ]


async def test_target_is_inclusive(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """Рівно поріг — це «дійшло»: за 20 000 людина купує, а не проходить повз."""
    watch = await seed_target_watch(db_session, email="exactly@e.com", target="20000")

    await watch_check(db_session, olx, new_price(20_000))

    assert await events(db_session, watch) == [
        (NotificationType.PRICE_CHANGE.value, "25000.00→20000.00 UAH")
    ]


async def test_currency_change_is_never_muted_by_a_target(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 «Нижче 20 000 ₴» не має сенсу для ціни в доларах — і не глушить її.

    Продавець перевиставив оголошення в іншій валюті. Порівняти поріг із новою
    ціною неможливо, і саме тому подія їде: мовчання тут означало б, що фіча
    зламалася рівно в той момент, коли з оголошенням сталося найцікавіше.
    """
    watch = await seed_target_watch(db_session, email="fx@e.com", target="20000")

    await watch_check(db_session, olx, new_price(700, currency="USD"))

    assert await events(db_session, watch) == [
        (
            NotificationType.PRICE_CHANGE.value,
            price_event_key(Decimal("25000"), Decimal("700"), was_currency="UAH", currency="USD"),
        )
    ]


async def test_removing_the_price_is_never_muted_by_a_target(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Ціну прибрали («договірна») — порівнювати нема з чим, тож пишемо."""
    watch = await seed_target_watch(db_session, email="gone-price@e.com", target="20000")

    await watch_check(db_session, olx, new_price(None))

    assert await events(db_session, watch) == [
        (
            NotificationType.PRICE_CHANGE.value,
            price_event_key(Decimal("25000"), None, was_currency="UAH", currency=None),
        )
    ]


async def test_target_does_not_revive_a_switched_off_price_flag(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Поріг глушить, а не вмикає: `notify_price=False` головніший за нього.

    Два поля про ціну не мають сперечатися, і головніше з них те, яким людина
    сказала «про ціну не пиши».
    """
    watch = await seed_target_watch(
        db_session, email="muted-flag@e.com", target="20000", notify_price=False
    )

    await watch_check(db_session, olx, new_price(19_000))

    assert await events(db_session, watch) == []


# ══════════════════════════ 6. Контракт HTTP ══════════════════════════


@pytest.fixture
def watch_olx() -> FakeOfferApi:
    """Підставний OLX із живим оголошенням за 25 000 ₴."""
    api = FakeOfferApi()
    api.set_active(WATCH_OLX_ID, offer_payload(WATCH_OLX_ID))
    return api


@pytest.fixture
async def watch_client(
    client: AsyncClient, db_session: AsyncSession, watch_olx: FakeOfferApi
) -> AsyncIterator[AsyncClient]:
    """HTTP-клієнт зі стеженнями поверх підставного OLX — як у `test_watches.py`."""
    olx_client = watch_olx.client()
    app.dependency_overrides[get_watch_service] = lambda: WatchService(db_session, olx_client)
    yield client
    await olx_client.aclose()
    app.dependency_overrides.pop(get_watch_service, None)


async def test_watch_target_price_takes_the_currency_of_the_listing(
    watch_client: AsyncClient,
) -> None:
    """Валюту порога ставить сервіс: у формі її взяти нізвідки, крім оголошення."""
    tokens = await create_user_with_tokens(watch_client, "target-post@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await watch_client.post(
        "/watches", json={"url": offer_url(WATCH_OLX_ID), "target_price": "20000"}, headers=headers
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["target_price"] == "20000.00"
    assert body["target_currency"] == "UAH"


async def test_watch_without_a_target_price_reads_back_as_null(watch_client: AsyncClient) -> None:
    """Не передане поле — `null` в обох колонках, тобто стеження як раніше."""
    tokens = await create_user_with_tokens(watch_client, "target-absent@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await watch_client.post(
        "/watches", json={"url": offer_url(WATCH_OLX_ID)}, headers=headers
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["target_price"] is None
    assert body["target_currency"] is None


async def test_patching_a_target_price_null_clears_it(watch_client: AsyncClient) -> None:
    """🔴 `null` у PATCH — «прибрати поріг», єдине поле, де це щось означає.

    Без цього налаштування було б однобічним: поставити можна, а зняти — ні,
    і людині лишалося б видалити стеження разом з історією.
    """
    tokens = await create_user_with_tokens(watch_client, "target-clear@example.com")
    headers = auth_headers(tokens["access_token"])
    created = (
        await watch_client.post(
            "/watches",
            json={"url": offer_url(WATCH_OLX_ID), "target_price": "20000"},
            headers=headers,
        )
    ).json()

    response = await watch_client.patch(
        f"/watches/{created['id']}", json={"target_price": None}, headers=headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["target_price"] is None
    assert body["target_currency"] is None, "валюта йде разом із числом, а не лишається сиротою"


async def test_patching_other_fields_does_not_touch_the_target(
    watch_client: AsyncClient,
) -> None:
    """Не передане поле лишається як було — інакше PATCH збивав би налаштування."""
    tokens = await create_user_with_tokens(watch_client, "target-keep@example.com")
    headers = auth_headers(tokens["access_token"])
    created = (
        await watch_client.post(
            "/watches",
            json={"url": offer_url(WATCH_OLX_ID), "target_price": "20000"},
            headers=headers,
        )
    ).json()

    response = await watch_client.patch(
        f"/watches/{created['id']}", json={"check_interval_seconds": 21600}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["target_price"] == "20000.00"


async def test_target_price_on_a_listing_without_a_price_is_refused(
    watch_client: AsyncClient, watch_olx: FakeOfferApi
) -> None:
    """Вакансія й «віддам даром»: поріг нема з чим порівняти — 422, а не тиша.

    Мовчазно зберегти таке налаштування означало б показати людині фічу, яка
    ніколи не спрацює, — і вона дізналася б про це через тиждень мовчання.
    """
    watch_olx.set_active(WATCH_OLX_ID, offer_payload(WATCH_OLX_ID, price=None))
    tokens = await create_user_with_tokens(watch_client, "target-free@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await watch_client.post(
        "/watches", json={"url": offer_url(WATCH_OLX_ID), "target_price": "20000"}, headers=headers
    )

    assert response.status_code == 422, response.text
    assert error_code(response) == "watch_target_price_no_currency"


@pytest.mark.parametrize("value", ["0", "-1", "20000.123"])
async def test_invalid_target_price_is_422(watch_client: AsyncClient, value: str) -> None:
    """Нуль — не «вимкнути поріг»: для цього є відсутнє поле й `null`."""
    tokens = await create_user_with_tokens(watch_client, f"target-bad-{value}@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await watch_client.post(
        "/watches", json={"url": offer_url(WATCH_OLX_ID), "target_price": value}, headers=headers
    )

    assert response.status_code == 422, response.text


async def test_filter_thresholds_round_trip_through_the_api(client: AsyncClient) -> None:
    """Створити з власним порогом, прочитати, зняти — усе через `/filters`."""
    tokens = await create_user_with_tokens(client, "filter-thresholds@example.com")
    headers = auth_headers(tokens["access_token"])

    created = await client.post(
        "/filters",
        json=filter_payload(price_drop_min_percent="10", price_drop_min_amount="1000"),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["price_drop_min_percent"] == "10.00"
    assert body["price_drop_min_amount"] == "1000.00"

    # PUT: не передане поле повертається до `null`, тобто до дефолту сервісу.
    updated = await client.put(
        f"/filters/{body['id']}", json=filter_payload(name=body["name"]), headers=headers
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["price_drop_min_percent"] is None
    assert updated.json()["price_drop_min_amount"] is None


async def test_filter_created_without_thresholds_reads_back_as_null(client: AsyncClient) -> None:
    """Сумісність контракту: нічого не передали — у відповіді два `null`."""
    tokens = await create_user_with_tokens(client, "filter-defaults@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.post("/filters", json=filter_payload(), headers=headers)

    assert response.status_code == 201, response.text
    assert response.json()["price_drop_min_percent"] is None
    assert response.json()["price_drop_min_amount"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price_drop_min_percent", "0"),
        ("price_drop_min_percent", "101"),
        ("price_drop_min_amount", "0"),
        ("price_drop_min_amount", "-5"),
    ],
)
async def test_invalid_filter_thresholds_are_422(
    client: AsyncClient, field: str, value: str
) -> None:
    """Нуль і від'ємне — не налаштування, а сміття: «як у всіх» пишеться `null`."""
    tokens = await create_user_with_tokens(client, f"filter-bad-{field}-{value}@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.post("/filters", json=filter_payload(**{field: value}), headers=headers)

    assert response.status_code == 422, response.text


# ══════════════════════════ 7. Інваріанти БД ══════════════════════════


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"target_price": Decimal("20000")}, "target_price_currency_together"),
        ({"target_currency": "UAH"}, "target_price_currency_together"),
        (
            {"target_price": Decimal("0"), "target_currency": "UAH"},
            "target_price_positive",
        ),
    ],
)
async def test_the_database_refuses_a_half_written_target(
    db_session: AsyncSession, values: dict[str, Any], constraint: str
) -> None:
    """`CHECK` тримає пару й знак: у базу такі рядки не потрапляють жодним шляхом.

    Валідація API — перший рубіж, але єдине місце, де це справді неможливо, —
    сама база: рядки в неї пишуть ще сидки, міграції й руки. Число без валюти
    змусило б кожного читача порога вирішувати, що з ним робити; нуль читався б
    як «поріг, до якого ціна не дійде ніколи», тобто як вимкнене стеження.

    Савпоінт навколо — щоб відкат зіпсованої вставки не забрав із собою решту
    транзакції тесту (той самий прийом, що в `PriceDropNotifier._insert()`).
    """
    listing = await seed_listing(db_session, WATCH_LISTING_OLX_ID, price=25_000)
    user = await make_user(db_session, f"broken-target-{constraint}-{len(values)}@e.com")

    with pytest.raises(IntegrityError, match=constraint):
        async with db_session.begin_nested():
            db_session.add(ListingWatch(user_id=user.id, listing_id=listing.id, **values))
            await db_session.flush()

    assert await db_session.scalar(select(func.count()).select_from(ListingWatch)) == 0
