"""CRUD стежень: `/watches/*` — від посилання до рядка в базі.

БД справжня, а OLX підставний **на рівні транспорту**: у справжній `OlxClient`
віддається `httpx.MockTransport` (`FakeOfferApi` з `tests/test_tracking.py`),
який відповідає 200/410/404 за id оголошення. Тобто перевіряється весь ланцюг
«посилання → id → статус відповіді OLX → виняток клієнта → `OfferCheck` →
рядок і код відповіді», а не його середина: різниця між 410 і 404 — це рівно
те, на чому тут тримається продуктова поведінка, і заглушити її означало б не
перевірити нічого.

Що доводиться нижче:

* **три наслідки `check_offer`** — живе оголошення дає 201, 410 і 404 дають
  **різні** коди відмови, а мовчання OLX — 503, а не 500;
* **п'ять помилок розбору посилання, кожна зі своїм `code`** — саме тому, що
  найлегша й найгірша можлива регресія тут — злити їх у спільне «невірне
  посилання»;
* ліміт, дубль (з id наявного стеження в `details`), чуже стеження → 404;
* непресетний період → 422, і на створенні, і на оновленні.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_watch_service
from app.core.config import settings
from app.core.rate_limit import RateLimitRule
from app.main import app
from app.models import (
    REMOVED_GRACE_PERIOD,
    Listing,
    ListingPhoto,
    ListingWatch,
    WatchStatus,
)
from app.olx.links import encode_offer_id
from app.schemas.watch import CHECK_INTERVAL_PRESETS, DEFAULT_CHECK_INTERVAL
from app.services.plans import FREE_MAX_ACTIVE_WATCHES
from app.services.watches import WatchService
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.delivery_helpers import make_listing, make_user
from tests.test_polling import offer_payload
from tests.test_tracking import FakeOfferApi

#: Оголошення, навколо якого крутиться більшість тестів.
OLX_ID = 930202706

#: Цей id справді віддавав 410 під час розвідки (`docs/olx-api/README.md`, §7).
GONE_OLX_ID = 893603830


def offer_url(olx_id: int) -> str:
    """Публічне посилання на оголошення — рівно те, що копіює людина.

    Код рахується `encode_offer_id`, а не пишеться руками: так тест перевіряє
    справжній ланцюг «URL → base62 → id», а не заздалегідь підігнану пару.
    """
    return f"https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID{encode_offer_id(olx_id)}.html"


def watch_payload(olx_id: int = OLX_ID, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"url": offer_url(olx_id)}
    payload.update(overrides)
    return payload


@pytest.fixture
def olx() -> FakeOfferApi:
    """Підставний OLX, у якому за замовчуванням живе одне оголошення."""
    api = FakeOfferApi()
    api.set_active(OLX_ID, offer_payload(OLX_ID))
    return api


@pytest.fixture
async def watch_client(
    client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> AsyncIterator[AsyncClient]:
    """Той самий HTTP-клієнт, але зі стеженнями поверх підставного OLX.

    Підміняється **сервіс цілком**, а не сам клієнт: `get_watch_service` — це
    єдине місце, де `OlxClient` створюється для HTTP-шару, і підміна тут
    лишає весь інший ланцюг (сесія, транзакція тесту, маршрути) справжнім.
    """
    olx_client = olx.client()
    app.dependency_overrides[get_watch_service] = lambda: WatchService(db_session, olx_client)
    yield client
    await olx_client.aclose()
    app.dependency_overrides.pop(get_watch_service, None)


async def create_watch(
    watch_client: AsyncClient, headers: dict[str, str], **overrides: Any
) -> dict[str, Any]:
    response = await watch_client.post("/watches", json=watch_payload(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def set_watch_plan(session: AsyncSession, email: str, plan: str) -> None:
    """Переставити полицю повз HTTP — «адміністратор зробив `UPDATE` руками».

    Копія `tests/test_plans.py::set_plan` разом з її головним рядком:
    `expire_all()` наприкінці не косметика. Тест ділить одну сесію із
    застосунком, тож користувач, прочитаний під час реєстрації, лишається в
    identity map, і сервіс узяв би стару полицю з пам'яті, не сходивши в базу.
    """
    await session.execute(
        text("UPDATE users SET plan = :plan WHERE email = :email"),
        {"plan": plan, "email": email},
    )
    await session.commit()
    session.expire_all()


# ────────────────────────────── доступ ──────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/watches"),
        ("POST", "/watches"),
        ("GET", "/watches/1"),
        ("PATCH", "/watches/1"),
        ("DELETE", "/watches/1"),
    ],
)
async def test_watches_require_authentication(
    watch_client: AsyncClient, method: str, path: str
) -> None:
    response = await watch_client.request(method, path, json=watch_payload())

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_create_requires_verified_email(watch_client: AsyncClient) -> None:
    """Гейт підтвердженої пошти — той самий, що на створенні фільтра."""
    tokens = await create_user_with_tokens(watch_client, "unverified@example.com", verified=False)

    response = await watch_client.post(
        "/watches", json=watch_payload(), headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403
    assert error_code(response) == "email_not_verified"


# ─────────────────────── три наслідки check_offer ───────────────────────


async def test_create_saves_listing_and_watch(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """ACTIVE: оголошення записується, стеження створюється, картка повна."""
    tokens = await create_user_with_tokens(watch_client, "active@example.com")
    headers = auth_headers(tokens["access_token"])

    body = await create_watch(watch_client, headers)

    assert olx.asked == [OLX_ID], "в OLX мали сходити рівно один раз"
    assert body["check_interval_seconds"] == DEFAULT_CHECK_INTERVAL
    assert body["notify_price"] is True
    assert body["is_active"] is True
    assert body["status"] == WatchStatus.ACTIVE
    assert body["last_checked_at"] is None
    # Зріз оголошення приїжджає одразу — сторінку можна намалювати без
    # другого запиту.
    assert body["listing"]["olx_id"] == OLX_ID
    assert body["listing"]["title"] == "iPhone 15 Pro 256GB"
    assert body["listing"]["price"] == "25000.00"
    assert body["listing"]["currency"] == "UAH"
    assert body["listing"]["status"] == "active"
    assert body["listing"]["photo_url"] is not None
    assert ";s=400x400" in body["listing"]["photo_url"], "розмір має бути підставлений у шаблон"

    # Оголошення справді лягло в спільну таблицю, а не лише у відповідь.
    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == OLX_ID))
    assert listing is not None
    watch = await db_session.scalar(select(ListingWatch).where(ListingWatch.id == body["id"]))
    assert watch is not None
    assert watch.listing_id == listing.id


async def test_grace_period_comes_from_the_response_not_from_a_copy(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Тривалість відстрочки їде у відповіді — і саме з `REMOVED_GRACE_PERIOD`.

    Це поле існує заради одного рядка тексту: без нього клієнт, який хоче
    написати «перевіряємо ще 24 години», мусить тримати власну копію константи
    бекенда — а копія розсинхронізується мовчки, і побачить це лише
    користувач. Тому звіряємося з самою `REMOVED_GRACE_PERIOD`, а не з числом
    `86400`: зміна відстрочки не має вимагати правки тесту.

    Поле не залежить від статусу — це правило сервісу, а не властивість рядка,
    тож воно є і в щойно створеному `active`, і в списку.
    """
    tokens = await create_user_with_tokens(watch_client, "grace@example.com")
    headers = auth_headers(tokens["access_token"])

    body = await create_watch(watch_client, headers)

    assert body["removed_grace_period_seconds"] == REMOVED_GRACE_PERIOD.total_seconds()

    listed = await watch_client.get("/watches", headers=headers)
    assert [item["removed_grace_period_seconds"] for item in listed.json()] == [
        REMOVED_GRACE_PERIOD.total_seconds()
    ]


async def test_create_rejects_gone_listing(watch_client: AsyncClient, olx: FakeOfferApi) -> None:
    """410: оголошення було і зникло — стежити немає за чим."""
    olx.set_gone(GONE_OLX_ID)
    tokens = await create_user_with_tokens(watch_client, "gone@example.com")

    response = await watch_client.post(
        "/watches",
        json=watch_payload(GONE_OLX_ID),
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 409
    assert error_code(response) == "watch_listing_gone"


async def test_create_rejects_unknown_listing(watch_client: AsyncClient) -> None:
    """404: id не резолвиться — це **інша** відмова, з іншим кодом.

    🔴 Головне в цьому тесті — саме те, що код не збігається з попереднім.
    410 і 404 — різні події (наскрізна доктрина репозиторію), і людині вони
    кажуть різне: «вже зняли» проти «перевірте посилання».
    """
    tokens = await create_user_with_tokens(watch_client, "unknown@example.com")

    response = await watch_client.post(
        "/watches",
        json=watch_payload(123456789),
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 409
    assert error_code(response) == "watch_listing_not_found"


async def test_create_returns_503_when_olx_is_silent(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Мережа впала: 503 і «спробуйте пізніше», а не 500 «щось зламалося».

    Файл-оупен, який рятує довідники, тут неможливий: без відповіді OLX ми не
    знаємо ні `listing_id` (NOT NULL), ні того, чи оголошення існує.
    """
    olx.set_broken(OLX_ID)
    tokens = await create_user_with_tokens(watch_client, "silent@example.com")

    response = await watch_client.post(
        "/watches", json=watch_payload(), headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 503
    assert error_code(response) == "watch_olx_unavailable"


# ─────────────────── п'ять помилок розбору посилання ───────────────────


@pytest.mark.parametrize(
    ("url", "code"),
    [
        pytest.param("   ", "olx_link_empty", id="empty"),
        pytest.param("https://ria.com/uk/auto/123", "olx_link_not_olx", id="not-olx"),
        pytest.param(
            "https://www.olx.pl/d/oferta/iphone-ID10X2ds.html",
            "olx_link_foreign_country",
            id="foreign-country",
        ),
        pytest.param(
            "https://www.olx.ua/uk/elektronika/telefony/kiev/",
            "olx_link_not_an_offer",
            id="search-page",
        ),
        # Сегмент `ID…` на місці й складається з алфавіту — але декодується в
        # число, яке не влазить у `bigint`. Символ поза алфавітом (`$`) сюди
        # не годиться: він ламає сам шаблон `-ID….html`, і помилка була б уже
        # `olx_link_not_an_offer`.
        pytest.param(
            "https://www.olx.ua/d/uk/obyavlenie/iphone-IDzzzzzzzzzzzzzzzz.html",
            "olx_link_bad_code",
            id="bad-code",
        ),
    ],
)
async def test_link_errors_keep_their_own_codes(
    watch_client: AsyncClient, olx: FakeOfferApi, url: str, code: str
) -> None:
    """🔴 Кожна причина відмови має **власний** код, а не спільний.

    «Ти скопіював сторінку пошуку» і «це польський OLX» — різні помилки з
    різними порадами. Злити їх у спільне «невірне посилання» — найлегша
    регресія в усьому цьому ендпоінті, і саме її ловить параметризація.
    """
    tokens = await create_user_with_tokens(watch_client, f"link-{code}@example.com")

    response = await watch_client.post(
        "/watches", json={"url": url}, headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 422, response.text
    assert error_code(response) == code
    # Розбір офлайновий: у чужий API за завідомо зіпсованим посиланням не ходимо.
    assert olx.asked == []


async def test_link_error_codes_are_all_distinct() -> None:
    """Той самий інваріант, але як твердження про самі класи помилок.

    Тест вище зловив би злипання кодів у HTTP-шарі; цей — злипання в самій
    ієрархії винятків, куди HTTP-шар уже не дивиться.
    """
    from app.olx.errors import (
        OlxLinkBadCodeError,
        OlxLinkEmptyError,
        OlxLinkForeignCountryError,
        OlxLinkForeignHostError,
        OlxLinkNotAnOfferError,
    )

    codes = {
        error.code
        for error in (
            OlxLinkEmptyError,
            OlxLinkForeignHostError,
            OlxLinkForeignCountryError,
            OlxLinkNotAnOfferError,
            OlxLinkBadCodeError,
        )
    }
    assert len(codes) == 5, f"коди помилок розбору злиплися: {codes}"


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("olx.ua/d/uk/obyavlenie/iphone-ID10X2ds.html", id="no-scheme"),
        pytest.param("https://m.olx.ua/d/obyavlenie/iphone-ID10X2ds.html", id="mobile-host"),
        pytest.param(
            "https://www.olx.ua/d/uk/obyavlenie/iphone-ID10X2ds.html?utm_source=share",
            id="share-tail",
        ),
        pytest.param("ID10X2ds", id="bare-code"),
        pytest.param("930202706", id="bare-id"),
    ],
)
async def test_accepts_the_shapes_people_actually_paste(
    watch_client: AsyncClient, olx: FakeOfferApi, url: str
) -> None:
    """Усі ці форми — те саме оголошення `930202706`, і всі мають працювати."""
    tokens = await create_user_with_tokens(watch_client, "shapes@example.com")

    response = await watch_client.post(
        "/watches", json={"url": url}, headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 201, response.text
    assert response.json()["listing"]["olx_id"] == OLX_ID


# ────────────────────────── пресети періоду ──────────────────────────


@pytest.mark.parametrize("preset", CHECK_INTERVAL_PRESETS)
async def test_presets_are_accepted(
    watch_client: AsyncClient, olx: FakeOfferApi, preset: int
) -> None:
    tokens = await create_user_with_tokens(watch_client, f"preset-{preset}@example.com")

    body = await create_watch(
        watch_client, auth_headers(tokens["access_token"]), check_interval_seconds=preset
    )

    assert body["check_interval_seconds"] == preset


@pytest.mark.parametrize("interval", [1800, 300, 60, 100000, 0, -1])
async def test_non_preset_interval_is_rejected(
    watch_client: AsyncClient, olx: FakeOfferApi, interval: int
) -> None:
    """Непресетний період — 422.

    1800 у списку не випадково: саме воно було дефолтом моделі до міграції
    `e1c2a97f4b30`. Якщо колись хтось поверне його дефолтом, цей тест впаде
    рівно там, де треба.
    """
    tokens = await create_user_with_tokens(watch_client, f"bad-{abs(interval)}@example.com")

    response = await watch_client.post(
        "/watches",
        json=watch_payload(check_interval_seconds=interval),
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_database_default_is_a_preset(db_session: AsyncSession) -> None:
    """Дефолт у БД — пресет, а не «розумне значення поза формою».

    Перевіряється рядком, вставленим **в обхід API** — рівно тим шляхом, на
    якому дефолт і спрацьовує: сидка, ручний INSERT, імпорт.
    """
    user = await make_user(db_session, "db-default@example.com")
    listing = await make_listing(db_session, 555000111)
    watch = ListingWatch(user_id=user.id, listing_id=listing.id)
    db_session.add(watch)
    await db_session.commit()
    await db_session.refresh(watch)

    assert watch.check_interval_seconds in CHECK_INTERVAL_PRESETS


# ──────────────────────── ліміт і дублювання ────────────────────────


async def test_duplicate_watch_returns_existing_id(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Друга спроба — 409, і id наявного стеження їде в `details`.

    Без нього UI лишався б із глухим кутом «409, розбирайтеся самі»; з ним він
    може запропонувати «відкрити наявне».
    """
    tokens = await create_user_with_tokens(watch_client, "dupe@example.com")
    headers = auth_headers(tokens["access_token"])
    first = await create_watch(watch_client, headers)

    response = await watch_client.post("/watches", json=watch_payload(), headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "watch_already_exists"
    details = response.json()["error"]["details"]
    assert details is not None
    assert details[0]["message"] == str(first["id"])


async def test_two_users_watch_the_same_listing(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Оголошення спільне: дубль обмежений парою `(user_id, listing_id)`."""
    first = await create_user_with_tokens(watch_client, "shared-a@example.com")
    second = await create_user_with_tokens(watch_client, "shared-b@example.com")

    await create_watch(watch_client, auth_headers(first["access_token"]))
    await create_watch(watch_client, auth_headers(second["access_token"]))

    # В OLX сходили двічі — але оголошення в базі одне.
    assert olx.asked == [OLX_ID, OLX_ID]


async def test_active_watch_limit(
    watch_client: AsyncClient, olx: FakeOfferApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Перевищення ліміту — 409, і **без запиту в OLX**.

    Порядок кроків тут — частина поведінки: спершу безкоштовні перевірки,
    потім похід у чужий API. Інакше вичерпаний ліміт усе одно коштував би
    запиту, тобто ендпоінт лишався б способом ганяти OLX і після відмови.
    """
    monkeypatch.setattr(settings, "max_active_watches_per_user", 2)
    tokens = await create_user_with_tokens(watch_client, "limit@example.com")
    headers = auth_headers(tokens["access_token"])
    for olx_id in (OLX_ID, OLX_ID + 1):
        olx.set_active(olx_id, offer_payload(olx_id))
        await create_watch(watch_client, headers, olx_id=olx_id)
    asked_before = list(olx.asked)

    olx.set_active(OLX_ID + 2, offer_payload(OLX_ID + 2))
    response = await watch_client.post("/watches", json=watch_payload(OLX_ID + 2), headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "watch_limit_reached"
    assert olx.asked == asked_before, "відмова за лімітом не має коштувати запиту в OLX"


async def test_watch_limit_is_the_paid_ceiling_not_a_copy_of_it(
    watch_client: AsyncClient, olx: FakeOfferApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Платна полиця **читає** стелю з конфіга, а не тримає власної копії 50.

    Пара до `test_paid_plan_follows_the_ceiling_when_it_moves`, тільки крізь
    HTTP. Зсунули стелю — зсунувся й ліміт наявного (платного) користувача.
    Копія числа в `plans.py` розійшлася б зі стелею при першій же її зміні —
    мовчки, і в бік частіших походів в OLX.
    """
    monkeypatch.setattr(settings, "max_active_watches_per_user", 1)
    tokens = await create_user_with_tokens(watch_client, "watch-ceiling@example.com")
    headers = auth_headers(tokens["access_token"])
    await create_watch(watch_client, headers, olx_id=OLX_ID)

    olx.set_active(OLX_ID + 1, offer_payload(OLX_ID + 1))
    response = await watch_client.post("/watches", json=watch_payload(OLX_ID + 1), headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "watch_limit_reached"
    assert "(1)" in response.json()["error"]["message"], "у тексті — число цієї людини"


async def test_paid_user_still_gets_fifty_watches(watch_client: AsyncClient) -> None:
    """🔴 Наявні нічого не втратили: полиця за замовчуванням — платна, ліміт — 50.

    Найдорожчий тест цієї пари. Усі наявні користувачі мають `plan='paid'`
    (міграція `a2f6b91d7c48`, `server_default='paid'`), і жоден із них не
    просив змінити свій ліміт. Перевіряємо саме число, а не «більше за
    безкоштовне»: помилка тут була б найтихішою з можливих — усе зелене, а
    людина зі сімнадцятьма стеженнями наступного ранку впирається в четверте.

    ⚠️ Саме число після §7.9 п. 36 — 20, а не 50: сітку переглянув власник
    продукту 04.09.2026. Наявні при цьому нічого не втратили — межа діє на
    створення й увімкнення (`tests/test_plans.py`, розділ 7).
    """
    tokens = await create_user_with_tokens(watch_client, "watch-intact@example.com")

    body = (await watch_client.get("/me", headers=auth_headers(tokens["access_token"]))).json()

    assert body["plan"] == "paid"
    assert body["max_active_watches"] == settings.max_active_watches_per_user == 20


async def test_free_plan_stops_at_the_fourth_watch(
    watch_client: AsyncClient,
    db_session: AsyncSession,
    olx: FakeOfferApi,
) -> None:
    """Безкоштовна полиця — три стеження, четверте впирається.

    Число тут справжнє (`FREE_MAX_ACTIVE_WATCHES`), а не підставлене
    `monkeypatch`-ом, як у сусідніх тестах ліміту: сенс саме в тому, що
    константа полиці діє сама по собі. Кількість POST-ів вкладається в ліміт
    частоти (30 на годину) із запасом, тож підміняти ще й його не треба.
    """
    email = "watch-free@example.com"
    tokens = await create_user_with_tokens(watch_client, email)
    headers = auth_headers(tokens["access_token"])
    await set_watch_plan(db_session, email, "free")

    for offset in range(FREE_MAX_ACTIVE_WATCHES):
        olx.set_active(OLX_ID + offset, offer_payload(OLX_ID + offset))
        await create_watch(watch_client, headers, olx_id=OLX_ID + offset)

    extra = OLX_ID + FREE_MAX_ACTIVE_WATCHES
    olx.set_active(extra, offer_payload(extra))
    response = await watch_client.post("/watches", json=watch_payload(extra), headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "watch_limit_reached"
    assert f"({FREE_MAX_ACTIVE_WATCHES})" in response.json()["error"]["message"], (
        "у тексті — число цієї полиці, а не стеля"
    )
    assert str(settings.max_active_watches_per_user) not in response.json()["error"]["message"]


async def test_pausing_does_not_free_a_slot_forever(
    watch_client: AsyncClient, olx: FakeOfferApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ввімкнення призупиненого займає слот — інакше ліміт обходиться в три кроки.

    «Призупинити → створити нове → ввімкнути назад» дало б на одне активне
    стеження більше, ніж дозволяє полиця, і повторюваним. Той самий доказ, що
    у фільтрів (`FilterService.update()`), і саме тому перевірка стоїть в
    `update()`, а не лише в `create()`.
    """
    monkeypatch.setattr(settings, "max_active_watches_per_user", 1)
    tokens = await create_user_with_tokens(watch_client, "watch-reactivate@example.com")
    headers = auth_headers(tokens["access_token"])
    first = await create_watch(watch_client, headers, olx_id=OLX_ID)

    paused = await watch_client.patch(
        f"/watches/{first['id']}", json={"is_active": False}, headers=headers
    )
    assert paused.status_code == 200, paused.text

    olx.set_active(OLX_ID + 1, offer_payload(OLX_ID + 1))
    await create_watch(watch_client, headers, olx_id=OLX_ID + 1)

    back = await watch_client.patch(
        f"/watches/{first['id']}", json={"is_active": True}, headers=headers
    )

    assert back.status_code == 409, "слот уже зайнятий новим стеженням"
    assert error_code(back) == "watch_limit_reached"


async def test_editing_an_active_watch_does_not_hit_its_own_slot(
    watch_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Зворотний бік попереднього: редагування активного не впирається в себе.

    Умова перевірки — «було вимкнене → стає ввімкненим», а не просто
    `is_active`. Інакше `PATCH {"is_active": true}` на вже активному стеженні
    єдиного користувача з лімітом 1 давав би 409 на порожньому місці.
    """
    monkeypatch.setattr(settings, "max_active_watches_per_user", 1)
    tokens = await create_user_with_tokens(watch_client, "watch-self-slot@example.com")
    headers = auth_headers(tokens["access_token"])
    watch = await create_watch(watch_client, headers, olx_id=OLX_ID)

    response = await watch_client.patch(
        f"/watches/{watch['id']}", json={"is_active": True}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is True


async def test_paused_watch_does_not_use_a_slot(
    watch_client: AsyncClient, olx: FakeOfferApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Призупинене стеження в ліміт не входить — воно нічого не коштує."""
    monkeypatch.setattr(settings, "max_active_watches_per_user", 1)
    tokens = await create_user_with_tokens(watch_client, "paused-limit@example.com")
    headers = auth_headers(tokens["access_token"])
    first = await create_watch(watch_client, headers)
    paused = await watch_client.patch(
        f"/watches/{first['id']}", json={"is_active": False}, headers=headers
    )
    assert paused.status_code == 200

    olx.set_active(OLX_ID + 5, offer_payload(OLX_ID + 5))
    response = await watch_client.post("/watches", json=watch_payload(OLX_ID + 5), headers=headers)

    assert response.status_code == 201, response.text


# ─────────────────────────── читання й ізоляція ───────────────────────────


async def test_list_returns_snippet_without_a_second_query(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Список несе зріз оголошення — заголовок, ціну, стан, url і фото."""
    tokens = await create_user_with_tokens(watch_client, "list@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)

    listed = await watch_client.get("/watches", headers=headers)

    assert listed.status_code == 200
    items = listed.json()
    assert [item["id"] for item in items] == [created["id"]]
    listing = items[0]["listing"]
    assert listing["title"] == "iPhone 15 Pro 256GB"
    assert listing["url"].startswith("https://www.olx.ua/")
    assert listing["status"] == "active"
    assert listing["photo_url"] is not None


async def test_listing_without_photos_reports_null(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Оголошення без фото — це `null`, а не зникла картка.

    `LEFT JOIN LATERAL` тут не декоративний: внутрішнє з'єднання викинуло б
    такий рядок зі списку мовчки.
    """
    olx.set_active(OLX_ID + 9, offer_payload(OLX_ID + 9, photos=()))
    tokens = await create_user_with_tokens(watch_client, "nophoto@example.com")
    headers = auth_headers(tokens["access_token"])

    body = await create_watch(watch_client, headers, olx_id=OLX_ID + 9)

    assert body["listing"]["photo_url"] is None
    listed = await watch_client.get("/watches", headers=headers)
    assert [item["id"] for item in listed.json()] == [body["id"]]


async def test_many_photos_do_not_duplicate_rows(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Кілька фото — один рядок у списку, і фото саме перше за позицією."""
    olx.set_active(OLX_ID, offer_payload(OLX_ID, photos=("first", "second", "third")))
    tokens = await create_user_with_tokens(watch_client, "photos@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)

    listed = await watch_client.get("/watches", headers=headers)

    assert len(listed.json()) == 1, "LATERAL не має розмножувати рядок на кількість фото"
    first = await db_session.scalar(
        select(ListingPhoto.url)
        .where(ListingPhoto.listing_id == created["listing"]["id"])
        .order_by(ListingPhoto.position)
        .limit(1)
    )
    assert first is not None
    assert listed.json()[0]["listing"]["photo_url"].startswith(first.split("{")[0])


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
async def test_other_users_watch_is_404(
    watch_client: AsyncClient, olx: FakeOfferApi, method: str
) -> None:
    """🔴 Чуже стеження — 404, а не 403.

    403 підтверджував би, що об'єкт існує, і перебором id можна було б
    дізнатися, за чим стежить сусід.
    """
    owner = await create_user_with_tokens(watch_client, f"owner-{method}@example.com")
    created = await create_watch(watch_client, auth_headers(owner["access_token"]))
    stranger = await create_user_with_tokens(watch_client, f"stranger-{method}@example.com")

    response = await watch_client.request(
        method,
        f"/watches/{created['id']}",
        json={"is_active": False},
        headers=auth_headers(stranger["access_token"]),
    )

    assert response.status_code == 404
    assert error_code(response) == "watch_not_found"


async def test_list_shows_only_own_watches(watch_client: AsyncClient, olx: FakeOfferApi) -> None:
    owner = await create_user_with_tokens(watch_client, "mine@example.com")
    await create_watch(watch_client, auth_headers(owner["access_token"]))
    stranger = await create_user_with_tokens(watch_client, "theirs@example.com")

    listed = await watch_client.get("/watches", headers=auth_headers(stranger["access_token"]))

    assert listed.status_code == 200
    assert listed.json() == []


# ─────────────────────────── зміна й видалення ───────────────────────────


async def test_patch_changes_only_what_was_sent(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Не передане поле лишається як було — інакше PATCH збивав би прапорці."""
    tokens = await create_user_with_tokens(watch_client, "patch@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers, notify_content=False)

    response = await watch_client.patch(
        f"/watches/{created['id']}", json={"check_interval_seconds": 21600}, headers=headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["check_interval_seconds"] == 21600
    assert body["notify_content"] is False, "прапорець, якого не чіпали, не має мінятися"
    assert body["notify_price"] is True
    assert body["is_active"] is True


async def test_patch_rejects_non_preset_interval(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    tokens = await create_user_with_tokens(watch_client, "patch-preset@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)

    response = await watch_client.patch(
        f"/watches/{created['id']}", json={"check_interval_seconds": 1800}, headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_cannot_silence_a_watch_completely(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Зняти всі три прапорці не можна — ні на створенні, ні на оновленні."""
    tokens = await create_user_with_tokens(watch_client, "silent@example.com")
    headers = auth_headers(tokens["access_token"])

    created = await watch_client.post(
        "/watches",
        json=watch_payload(notify_price=False, notify_content=False, notify_removed=False),
        headers=headers,
    )
    assert created.status_code == 422

    watch = await create_watch(watch_client, headers)
    patched = await watch_client.patch(
        f"/watches/{watch['id']}",
        json={"notify_price": False, "notify_content": False, "notify_removed": False},
        headers=headers,
    )
    assert patched.status_code == 409
    assert error_code(patched) == "watch_no_notifications"


async def test_deleted_watch_accepts_only_is_active(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """`deleted`: вимкнути можна, переналаштувати — ні (див. `WatchService.update`)."""
    tokens = await create_user_with_tokens(watch_client, "deleted-watch@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)
    watch = await db_session.get(ListingWatch, created["id"])
    assert watch is not None
    watch.status = WatchStatus.DELETED
    await db_session.commit()

    refused = await watch_client.patch(
        f"/watches/{created['id']}", json={"check_interval_seconds": 900}, headers=headers
    )
    assert refused.status_code == 409
    assert error_code(refused) == "watch_deleted"

    # А от прибрати мертвий рядок з-перед очей людина має могти.
    paused = await watch_client.patch(
        f"/watches/{created['id']}", json={"is_active": False}, headers=headers
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["is_active"] is False


async def test_delete_removes_watch_but_keeps_listing(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Оголошення спільне — воно переживає видалення стеження."""
    tokens = await create_user_with_tokens(watch_client, "delete@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)

    deleted = await watch_client.delete(f"/watches/{created['id']}", headers=headers)

    assert deleted.status_code == 204
    assert await db_session.get(ListingWatch, created["id"]) is None
    assert await db_session.scalar(select(Listing).where(Listing.olx_id == OLX_ID)) is not None
    gone = await watch_client.get(f"/watches/{created['id']}", headers=headers)
    assert gone.status_code == 404


# ────────────────────────── обмеження частоти ──────────────────────────


async def test_create_is_rate_limited(
    watch_client: AsyncClient, olx: FakeOfferApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ендпоінт, який ходить у чужий API, обмежений за частотою.

    Ліміт лічить **спроби**, а не створені стеження: у OLX ми йдемо ще до
    того, як стало відомо, чи оголошення існує, тож невдала спроба коштує
    чужому API рівно стільки ж, скільки вдала.
    """
    # `RateLimitRule` — frozen dataclass, зібраний з `settings` на імпорті
    # модуля, тож правити саме `settings` тут пізно: підміняємо готові правила
    # в тому місці, звідки їх бере залежність.
    monkeypatch.setattr(
        "app.api.deps.WATCH_CREATE_PER_USER",
        RateLimitRule("watch-create-test:user", 1, 3600),
    )
    monkeypatch.setattr(
        "app.api.deps.WATCH_CREATE_PER_IP",
        RateLimitRule("watch-create-test:ip", 50, 3600),
    )
    tokens = await create_user_with_tokens(watch_client, "throttled@example.com")
    headers = auth_headers(tokens["access_token"])
    await create_watch(watch_client, headers)

    olx.set_active(OLX_ID + 3, offer_payload(OLX_ID + 3))
    response = await watch_client.post("/watches", json=watch_payload(OLX_ID + 3), headers=headers)

    assert response.status_code == 429
    assert error_code(response) == "too_many_requests"
    assert response.headers["Retry-After"]


async def test_refused_silencing_leaves_no_dirty_state(
    watch_client: AsyncClient, olx: FakeOfferApi
) -> None:
    """Відхилений PATCH не має лишати по собі напівзастосованих змін.

    Регресія на конкретну помилку: якщо перевірку «хоч один прапорець»
    робити **після** присвоєння, відхилені значення лишаються на об'єкті в
    identity map сесії — і найближчий чужий `commit()` тихо їх запише. Тобто
    409 у відповіді, а прапорці все одно зняті.
    """
    tokens = await create_user_with_tokens(watch_client, "dirty@example.com")
    headers = auth_headers(tokens["access_token"])
    created = await create_watch(watch_client, headers)

    refused = await watch_client.patch(
        f"/watches/{created['id']}",
        json={"notify_price": False, "notify_content": False, "notify_removed": False},
        headers=headers,
    )
    assert refused.status_code == 409

    # Наступний успішний запит у тій самій сесії не має «донести» відхилене.
    ok = await watch_client.patch(
        f"/watches/{created['id']}", json={"check_interval_seconds": 900}, headers=headers
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["check_interval_seconds"] == 900
    assert body["notify_price"] is True
    assert body["notify_content"] is True
    assert body["notify_removed"] is True
