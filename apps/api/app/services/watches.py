"""CRUD стежень за окремими оголошеннями.

Головне правило те саме, що у `app/services/filters.py`: **жоден метод не
приймає просто `watch_id`** — лише пару `(user_id, watch_id)`, і власник
входить у `WHERE` кожного запиту, а не перевіряється `if`-ом після вибірки.
Забути умову в `WHERE` помітно одразу (тест червоний), забути перевірку
після — ні. Чуже стеження дає **404, а не 403**: 403 підтверджує, що об'єкт
існує, і дозволяє перебором дізнатися, за чим стежить сусід.

**Створення — єдиний метод тут, який ходить у чужий API.** Ланцюжок такий:
розібрати посилання (офлайн, `app/olx/links.py`) → спитати OLX, чи оголошення
живе (`check_offer`) → записати оголошення через `ListingStore` → створити
рядок. Обійти похід в OLX неможливо: без нього ми не знаємо ні `listing_id`
(колонка NOT NULL), ні того, чи є за чим стежити взагалі. Тому «файл-оупен»,
яким довідники й denylist рятуються від недоступного OLX, тут не працює —
натомість недоступність чужого API стає чесним **503** (`WatchOlxUnavailableError`).

🔴 **Дубль ловиться `IntegrityError` на `uq_listing_watches_user_listing`, а не
перевіркою «спочатку SELECT, потім INSERT».** Два паралельні запити з тим
самим посиланням пройшли б таку перевірку обидва — і другий упав би вже
неконтрольованим 500. Індекс — єдине місце, де ця умова справді тримається,
тож саме його конфлікт і перекладається в 409.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import Row, Select, func, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import LateralFromClause

from app.core.config import settings
from app.core.errors import ConflictError, ErrorDetail, NotFoundError, ServiceUnavailableError
from app.models import Listing, ListingPhoto, ListingWatch, WatchStatus
from app.olx import (
    OfferCheck,
    OfferLiveness,
    OlxBlockedError,
    OlxError,
    parse_offer_id,
    render_photo_url,
)
from app.schemas.watch import CARD_PHOTO_SIZE, WatchCreate, WatchListing, WatchRead, WatchUpdate
from app.services.listings import ListingStore
from app.services.tracking import OfferChecker

logger = logging.getLogger(__name__)

#: Ім'я унікального індексу `(user_id, listing_id)`. Звіряємося саме з ним, а
#: не з будь-яким `IntegrityError`: порушення FK чи `CHECK` — це інша помилка,
#: і видавати за неї 409 «ви вже стежите» означало б збрехати.
_UNIQUE_INDEX: str = "uq_listing_watches_user_listing"


class WatchNotFoundError(NotFoundError):
    """Стеження немає — або воно чуже. Ззовні ці випадки нерозрізненні."""

    code = "watch_not_found"
    message = "Стеження не знайдено"


class WatchLimitError(ConflictError):
    """Вичерпано ліміт одночасно активних стежень."""

    code = "watch_limit_reached"

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"Досягнуто ліміт активних стежень ({limit}). "
            "Призупиніть або видаліть якесь інше, щоб додати нове."
        )


class WatchAlreadyExistsError(ConflictError):
    """За цим оголошенням користувач уже стежить.

    Id наявного стеження їде в `details` — щоб UI міг запропонувати «відкрити
    наявне» замість глухого кута «409, розбирайтеся самі». `field="watch_id"`
    тут не про поле тіла запиту (його там немає), а про те, **що саме** лежить
    у `message` деталі: конверт помилок іншого місця для машиночитної довідки
    не має, а заводити його заради одного випадку — дорожче.
    """

    code = "watch_already_exists"

    def __init__(self, watch_id: int) -> None:
        self.watch_id = watch_id
        super().__init__(
            "Ви вже стежите за цим оголошенням",
            details=[ErrorDetail(field="watch_id", message=str(watch_id))],
        )


class WatchListingGoneError(ConflictError):
    """OLX відповів 410: оголошення було і його зняли.

    Окремий код від `watch_listing_not_found` навмисно. 410 — це надійний
    сигнал «оголошення точно існувало і зникло», і людині треба сказати саме
    це: стежити вже ні за чим, а не «перевірте посилання».
    """

    code = "watch_listing_gone"
    message = "Оголошення вже зняте з публікації — стежити за ним немає сенсу"


class WatchListingNotFoundError(ConflictError):
    """OLX відповів 404: такого id він не знає.

    Це **не** те саме, що 410 (наскрізна доктрина репозиторію, див.
    `app/services/tracking.py` і §7 розвідки): з 404 не випливає, що
    оголошення колись існувало. Найімовірніша причина з боку людини — не
    «зняли», а помилка в посиланні, і повідомлення каже саме це.
    """

    code = "watch_listing_not_found"
    message = "OLX не знає такого оголошення — перевірте посилання"


class WatchDeletedError(ConflictError):
    """Спроба переналаштувати стеження, оголошення якого зникло назавжди."""

    code = "watch_deleted"
    message = (
        "Оголошення зникло назавжди — налаштування цього стеження вже ні на що не впливають. "
        "Його можна лише призупинити або видалити."
    )


class WatchSilentError(ConflictError):
    """Після оновлення не лишилося жодного увімкненого типу сповіщень."""

    code = "watch_no_notifications"
    message = "Лишіть увімкненим хоча б один тип сповіщень — інакше стеження нічого не повідомить"


class WatchOlxUnavailableError(ServiceUnavailableError):
    """OLX не відповів, а без нього створити стеження неможливо.

    Саме 503, а не 500: наш код справний, мовчить чужий API — і повторити за
    хвилину справді має сенс. І не «створимо наосліп»: `listing_id` — NOT NULL,
    тобто без відповіді OLX писати в базу просто нічого.
    """

    code = "watch_olx_unavailable"
    message = "OLX зараз не відповідає — не вдалося перевірити оголошення. Спробуйте за хвилину."


class WatchService:
    """Стеження в межах одного користувача.

    `olx` — це `OfferChecker` (протокол із `app/services/tracking.py`), а не
    конкретний `OlxClient`: у тестах на його місце стає підставний клієнт, і
    жоден тест CRUD не ходить у справжній OLX.
    """

    def __init__(self, session: AsyncSession, olx: OfferChecker) -> None:
        self._session = session
        self._olx = olx
        self._listings = ListingStore(session)

    # ──────────────────────────── читання ────────────────────────────

    async def list_for_user(self, user_id: int) -> list[WatchRead]:
        """Усі стеження користувача зі зрізом оголошення, найновіші згори.

        **Один запит на сторінку, а не один на рядок.** Оголошення приїжджає
        звичайним `JOIN` (`listing_id` — NOT NULL), а перше фото — `LEFT JOIN
        LATERAL … ORDER BY position LIMIT 1`, тим самим прийомом, що й в
        історії сповіщень (`app/services/notifications.py`): один індексний
        пошук на рядок замість другого запиту й без розмноження рядків, яке
        дав би звичайний join по фото.

        Пагінації немає навмисно — та сама логіка, що в `GET /filters`:
        кількість обмежена лімітом, тож повний список — один невеликий запит.
        """
        rows = await self._session.execute(
            _watch_query()
            .where(ListingWatch.user_id == user_id)
            # id як другий ключ: стеження, створені в одній транзакції, мають
            # однаковий `created_at` (`now()` — час початку транзакції).
            .order_by(ListingWatch.created_at.desc(), ListingWatch.id.desc())
        )
        return [_to_read(row) for row in rows]

    async def get_owned(self, user_id: int, watch_id: int) -> WatchRead:
        """Одне стеження користувача — зі зрізом оголошення, як і в списку."""
        row = (
            await self._session.execute(
                _watch_query().where(ListingWatch.id == watch_id, ListingWatch.user_id == user_id)
            )
        ).first()
        if row is None:
            raise WatchNotFoundError
        return _to_read(row)

    # ──────────────────────────── створення ────────────────────────────

    async def create(self, user_id: int, data: WatchCreate) -> WatchRead:
        """Розібрати посилання, перевірити оголошення в OLX і завести стеження.

        Порядок кроків не випадковий: спершу **безкоштовні** перевірки (розбір
        посилання, ліміт), і лише потім похід у чужий API. Інакше вичерпаний
        ліміт усе одно коштував би запиту в OLX — тобто ендпоінт залишався б
        способом ганяти чужий сервіс і після того, як ми відмовилися.

        `parse_offer_id` кидає підкласи `OlxLinkError` — кожен зі своїм `code`;
        у 422 їх перекладає HTTP-шар (`app/api/routes/watches.py`), бо це
        помилки **вводу людини**, а не стану ресурсу.
        """
        olx_id = parse_offer_id(data.url)
        await self._ensure_slot(user_id)

        listing_id = await self._resolve_listing(olx_id)

        watch = ListingWatch(
            user_id=user_id,
            listing_id=listing_id,
            check_interval_seconds=data.check_interval_seconds,
            notify_price=data.notify_price,
            notify_content=data.notify_content,
            notify_removed=data.notify_removed,
        )
        self._session.add(watch)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            # Єдиний надійний спосіб упіймати дубль: перевірка «а чи немає вже»
            # окремим SELECT-ом пропустила б два паралельні запити.
            await self._session.rollback()
            if _UNIQUE_INDEX not in str(exc.orig):
                raise
            raise WatchAlreadyExistsError(await self._existing_id(user_id, listing_id)) from exc

        await self._session.refresh(watch)
        logger.info(
            "Створено стеження id=%s (user_id=%s, listing_id=%s)", watch.id, user_id, listing_id
        )
        return await self.get_owned(user_id, watch.id)

    async def _resolve_listing(self, olx_id: int) -> int:
        """Спитати OLX про оголошення й повернути `listings.id`.

        Три наслідки `check_offer`, і кожен свій: живе — записуємо й стежимо;
        410 — відмова з кодом «вже зняте»; 404 — відмова з кодом «такого
        немає». Помилка спілкування з OLX — 503, бо без відповіді нам просто
        нічого писати в NOT NULL `listing_id`.
        """
        try:
            check: OfferCheck = await self._olx.check_offer(olx_id)
        except OlxBlockedError as exc:
            # 403 від WAF — це не про конкретне оголошення, а про весь наш
            # доступ до OLX; людині все одно лишається «спробуйте пізніше».
            logger.error("Створення стеження: OLX заблокував запит (403). %s", exc)
            raise WatchOlxUnavailableError from exc
        except OlxError as exc:
            logger.warning(
                "Створення стеження: перевірка оголошення %s не вдалася. %s", olx_id, exc
            )
            raise WatchOlxUnavailableError from exc

        match check.liveness:
            case OfferLiveness.GONE:
                raise WatchListingGoneError
            case OfferLiveness.UNKNOWN:
                raise WatchListingNotFoundError

        offer = check.offer
        if offer is None:  # pragma: no cover — ACTIVE завжди з тілом
            raise WatchOlxUnavailableError
        stored = await self._listings.save_many([offer])
        await self._session.commit()
        return stored[0].listing_id

    async def _existing_id(self, user_id: int, listing_id: int) -> int:
        """Id стеження, з яким щойно стався конфлікт, — для `details` у 409."""
        watch_id = await self._session.scalar(
            select(ListingWatch.id).where(
                ListingWatch.user_id == user_id, ListingWatch.listing_id == listing_id
            )
        )
        if watch_id is None:  # pragma: no cover — конфлікт означає, що рядок є
            raise WatchNotFoundError
        return int(watch_id)

    # ──────────────────────────── зміна ────────────────────────────

    async def update(self, user_id: int, watch_id: int, data: WatchUpdate) -> WatchRead:
        """Часткове оновлення: період, три прапорці, `is_active`.

        **`PATCH` на стеження зі статусом `deleted` приймається — але тільки
        те, що має сенс.** Рішення тут таке: `is_active` міняти можна, решту —
        ні (**409**, код `watch_deleted`).

        Обґрунтування. `deleted` означає, що оголошення зникло **назавжди**:
        410 від OLX, відстрочка в добу минула, повертатися нема чому. Міняти
        такому стеженню період перевірки — безглуздя: перевірок більше не
        буде ніколи (індекс воркера `ix_listing_watches_due` цей рядок навіть
        не бачить), і мовчазне «ок» створювало б враження, що налаштування
        працює. Але глуха відмова на спробу **вимкнути** стеження була б
        гіршою: людина хоче прибрати мертвий рядок з-перед очей, і єдине, що
        їй лишалося б, — видалити його разом з історією. Тому `is_active`
        (і тільки він) лишається доступним завжди.

        Той самий інваріант «хоч один прапорець увімкнений» тримає `CHECK` у
        БД; перевіряємо його й тут, щоб віддати 422 замість 500 від бази.
        """
        watch = await self._owned_row(user_id, watch_id)
        changes = data.changes()
        if not changes:
            return await self.get_owned(user_id, watch_id)

        if watch.status is WatchStatus.DELETED and set(changes) - {"is_active"}:
            raise WatchDeletedError

        # ⚠️ Перевіряємо **до** присвоєння, а не після. Виняток, кинутий уже
        # після `setattr`, лишив би на об'єкті брудні атрибути: рядок живе в
        # identity map сесії, і найближчий чужий `commit()` тихо записав би
        # зміну, яку ми щойно відхилили. Тому результат рахуємо на значеннях,
        # а до самого об'єкта не торкаємося, поки він не пройшов перевірку.
        notify = {
            field: changes.get(field, getattr(watch, field))
            for field in ("notify_price", "notify_content", "notify_removed")
        }
        if not any(notify.values()):
            raise WatchSilentError

        for field, value in changes.items():
            setattr(watch, field, value)

        await self._session.commit()
        return await self.get_owned(user_id, watch_id)

    async def delete(self, user_id: int, watch_id: int) -> None:
        """Видалити стеження разом з його сповіщеннями (FK CASCADE).

        Саме оголошення (`listings`) не чіпається: воно спільне для сервісу, і
        за ним цілком можуть стежити інші люди.
        """
        watch = await self._owned_row(user_id, watch_id)
        await self._session.delete(watch)
        await self._session.commit()
        logger.info("Видалено стеження id=%s (user_id=%s)", watch_id, user_id)

    # ──────────────────────────── допоміжне ────────────────────────────

    async def _owned_row(self, user_id: int, watch_id: int) -> ListingWatch:
        """Сам рядок (не схема) для зміни й видалення. Власник — у `WHERE`."""
        watch = await self._session.scalar(
            select(ListingWatch).where(ListingWatch.id == watch_id, ListingWatch.user_id == user_id)
        )
        if watch is None:
            raise WatchNotFoundError
        return watch

    async def count_active(self, user_id: int) -> int:
        """Скільки активних стежень зараз у користувача."""
        total = await self._session.scalar(
            select(func.count())
            .select_from(ListingWatch)
            .where(ListingWatch.user_id == user_id, ListingWatch.is_active.is_(True))
        )
        return int(total or 0)

    async def _ensure_slot(self, user_id: int) -> None:
        limit = settings.max_active_watches_per_user
        if await self.count_active(user_id) >= limit:
            raise WatchLimitError(limit)


# ─────────────────────────────── запит ───────────────────────────────


def _first_photo() -> LateralFromClause:
    """Перше фото оголошення — один рядок по індексу позицій.

    Той самий прийом, що в `app/services/notifications.py`: `LEFT JOIN LATERAL`
    замість другого запиту або звичайного join-а по фото (той розмножив би
    рядок стеження на кількість фотографій).
    """
    return (
        select(ListingPhoto.url.label("url"))
        .where(ListingPhoto.listing_id == ListingWatch.listing_id)
        .order_by(ListingPhoto.position)
        .limit(1)
        .lateral("first_photo")
    )


def _watch_query() -> Select[Any]:
    """Стеження + зріз оголошення + перше фото — одним запитом.

    ⚠️ Умови на власника тут навмисно **немає**: її додає кожен виклик сам
    (`user_id` у `WHERE`, а не `if` після вибірки). Функція лишається спільною
    формою запиту, а не місцем, де можна забути фільтр.
    """
    photo = _first_photo()
    return (
        select(
            ListingWatch.id,
            ListingWatch.check_interval_seconds,
            ListingWatch.notify_price,
            ListingWatch.notify_content,
            ListingWatch.notify_removed,
            ListingWatch.is_active,
            ListingWatch.status,
            ListingWatch.removed_at,
            ListingWatch.last_checked_at,
            ListingWatch.created_at,
            ListingWatch.updated_at,
            Listing.id.label("listing_id"),
            Listing.olx_id,
            Listing.title,
            Listing.url,
            Listing.price,
            Listing.currency,
            Listing.status.label("listing_status"),
            photo.c.url.label("photo_template"),
        )
        # `join`, а не `outerjoin`: `listing_id` — NOT NULL, оголошення є завжди.
        .join(Listing, Listing.id == ListingWatch.listing_id)
        .outerjoin(photo, true())
    )


def _to_read(row: Row[Any]) -> WatchRead:
    return WatchRead(
        id=row.id,
        listing=WatchListing(
            id=row.listing_id,
            olx_id=row.olx_id,
            title=row.title,
            url=row.url,
            photo_url=(
                render_photo_url(row.photo_template, CARD_PHOTO_SIZE, CARD_PHOTO_SIZE)
                if row.photo_template
                else None
            ),
            price=row.price,
            currency=row.currency,
            status=row.listing_status,
        ),
        check_interval_seconds=row.check_interval_seconds,
        notify_price=row.notify_price,
        notify_content=row.notify_content,
        notify_removed=row.notify_removed,
        is_active=row.is_active,
        status=row.status,
        removed_at=row.removed_at,
        last_checked_at=row.last_checked_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
