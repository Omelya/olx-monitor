"""Прохід перевірки стежень: машина станів і чотири типи подій.

Людина обрала конкретне оголошення й період, з яким його перевіряти. Цей
модуль ходить в OLX по одному запиту на стеження, веде стеження машиною станів
і складає події в `notifications`. Тексти повідомлень — не тут: цей прохід
лишає рядок із типом і `event_key`, а що саме з нього прочитають канали,
вирішує рівень доставки.

**Чому окремий прохід, а не гілка в `track_known_listings`.** Дві причини, і
обидві тверді. По-перше, трекер **ніколи не перевіряє зняте**:
`select_tracking_candidates` має `status != REMOVED`, а вся 24-годинна
відстрочка — це саме про перевірку знятого. По-друге, у трекера власний бюджет
із пріоритетами й сходинками за віком оголошення; період стеження обирає
людина, і в чужій черзі воно легко заморилося б.

## Машина станів

| Звідки | Подія | Куди | Сповіщення |
|---|---|---|---|
| `active` | 200 | `active`, поля оновлені | події з діфа |
| `active` | 410 | `gone`, `removed_at = now()` | `listing_removed` |
| `gone` | 200 | `active`, `removed_at = NULL` | `listing_restored` |
| `gone` | минув `REMOVED_GRACE_PERIOD` | `deleted` | — |
| будь-який | 404 | без змін | — |
| `deleted` | — | термінальний, не перевіряється ніколи | — |

**Перехід у `deleted` перевіряється ДО запиту в OLX**, а не після: інакше
кожне стеження, яке й так закривається, забрало б із собою один запит.

**На переході в `deleted` сповіщення немає** — людині вже написали «знято», а
«остаточно знято» це не новина, а друге повідомлення про те саме.

**404 стану не міняє** — це наскрізна доктрина репозиторію (`app/models/
listing_watch.py`, `app/services/tracking.py`): 410 означає «оголошення точно
було і зникло», 404 — «id не резолвиться», і з другого не випливає нічого.
Відстрочку запускає тільки 410.

## Графік у відстрочці

Поки стеження в `gone`, обраний людиною період більше не орієнтир: добовий дав
би рівно одну перевірку за всю відстрочку й майже напевно прогавив би
відновлення. Тому у відстрочці крок — `min(період людини, WATCH_GRACE_CHECK_INTERVAL)`,
тобто не рідше ніж раз на годину, але й не частіше, ніж людина просила.

Чому саме `min`, а не фіксована година: людина, яка обрала 30 хвилин, платить
за них свідомо, і у відстрочці — коли оголошення саме й вирішується — сповільнювати
її було б навпаки. А стеля в годину обмежує ціну знизу: щонайбільше 24 запити
на одне зняття.

## Ввічливість до OLX

Один запит на стеження — та сама ціна, що в трекінгу, і ті самі обмежувачі:
спільний `OlxRequestSlot` (береться **на кожен запит окремо**, а не на весь
прохід), бюджет проходу (`WATCH_CHECK_BATCH_SIZE`), лок на прохід (у задачі), а
403 (`OlxBlockedError`) зупиняє весь прохід — це стосується воркера, а не
одного оголошення.

⚠️ **`ListingCheckCooldown` — той самий, що читає трекер.** Стеження й трекінг
дивляться на ті самі `listings`, і без спільної паузи за одне оголошення ми
платили б двічі: раз стеженням, раз трекером.

`last_checked_at` зсувається **й після невдачі** — інакше зламане стеження
крутилося б у нескінченному циклі (те саме правило, що у фільтрів).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    REMOVED_GRACE_PERIOD,
    Listing,
    ListingWatch,
    Notification,
    NotificationType,
    User,
    WatchStatus,
)
from app.olx import Offer, OfferCheck, OfferLiveness, OlxBlockedError, OlxError
from app.services.listings import ListingStore, StoredListing
from app.services.price_drop import ARROW
from app.services.tracking import CheckCooldown, OfferChecker, RequestGate

logger = logging.getLogger(__name__)

#: Стеля кроку перевірки у відстрочці (`gone`). Година — це щонайбільше 24
#: запити на одне зняття, і водночас достатньо часто, щоб побачити оголошення,
#: яке продавець зняв «на паузу» і повернув того ж дня. Обраний людиною період
#: при цьому лишається нижньою межею — див. `grace_check_interval()`.
WATCH_GRACE_CHECK_INTERVAL: Final = timedelta(hours=1)

#: Скільки знаків хеша йде в `event_key` події `content_change`. 12 шістнадцяткових
#: знаків — 48 біт: випадковий збіг на масштабі сервісу неможливий, а ключ
#: лишається читабельним у логах і в таблиці.
_CONTENT_HASH_LENGTH: Final = 12

#: Стільки ж знаків після коми, скільки в `numeric(14,2)` і в `PriceDrop.event_key`:
#: інакше «550» і «550.00» дали б два різні ключі на одну зміну.
_SCALE: Final = Decimal("0.01")

#: Ціна, якої немає (вакансії й «віддам даром»), у ключі події. Порожній рядок
#: тут не годиться: `→27800.00 UAH` читається як зіпсований ключ, а `—→27800.00 UAH`
#: однозначно означає «ціни не було».
NO_PRICE: Final = "—"


@dataclass(frozen=True, slots=True)
class WatchTarget:
    """Стеження, якому пора на перевірку, і все, що для цього потрібно."""

    watch_id: int
    user_id: int
    listing_id: int
    olx_id: int
    status: WatchStatus
    removed_at: datetime | None
    check_interval_seconds: int
    notify_price: bool
    notify_content: bool
    notify_removed: bool

    @property
    def check_interval(self) -> timedelta:
        """Через скільки це стеження варто перевіряти наступного разу.

        У відстрочці — власний крок (`grace_check_interval()`), в `active` —
        рівно той, що обрала людина.
        """
        chosen = timedelta(seconds=self.check_interval_seconds)
        if self.status is WatchStatus.GONE:
            return grace_check_interval(chosen)
        return chosen

    def grace_expired(self, now: datetime) -> bool:
        """Чи минула 24-годинна відстрочка після зняття.

        `removed_at IS NULL` у стані `gone` — стан, якого не буває (мітку
        ставить той самий UPDATE, що й статус), але вигадувати за нього дату
        зникнення не можна: таке стеження просто перевіряється далі.
        """
        if self.status is not WatchStatus.GONE or self.removed_at is None:
            return False
        return now - _aware(self.removed_at) >= REMOVED_GRACE_PERIOD


@dataclass(frozen=True, slots=True)
class _Before:
    """Стан оголошення до проходу — рівно те, з чим порівнюємо."""

    title: str
    description: str | None
    price: Decimal | None
    currency: str | None


@dataclass(slots=True)
class WatchReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery."""

    #: Скільки запитів до OLX витрачено (успішних і ні) — головна цифра.
    checked: int = 0
    #: 200: оголошення живе (включно з тим, що повернулося з відстрочки).
    active: int = 0
    #: 410: стеження переведено в `gone`.
    removed: int = 0
    #: Повернулося з відстрочки: `gone` → `active`.
    restored: int = 0
    #: Закрито по відстрочці: `gone` → `deleted`. Запиту в OLX не коштує.
    deleted: int = 0
    #: 404: стан не змінено, відстрочка не запущена.
    unknown: int = 0
    #: Скільки подій створено — усіх чотирьох типів разом.
    events: int = 0
    #: Стежень, на яких запит або запис упав. Прохід від цього не зупиняється.
    errors: int = 0
    #: Чому прохід закінчився достроково: `busy` (слоти зайняті опитуванням)
    #: або `blocked` (403 від WAF — це стосується всього воркера, а не нас).
    stopped: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def grace_check_interval(chosen: timedelta) -> timedelta:
    """Крок перевірки у відстрочці: `min(період людини, година)`.

    Обгрунтування — у докстрінгу модуля: добовий період дав би рівно одну
    перевірку за всю відстрочку, а частіший за годину людина обирає свідомо, і
    саме у відстрочці сповільнювати її не варто.
    """
    return min(chosen, WATCH_GRACE_CHECK_INTERVAL)


def content_event_key(title: str, description: str | None) -> str:
    """Ключ події `content_change` — короткий хеш нової пари (заголовок, опис).

    Хеш, а не самі тексти: опис буває на кілька кілобайт, а ключ лежить в
    індексі. Довжини частин у вхід хеша входять явно — інакше пара
    («ab», «c») і («a», «bc») дала б один ключ.

    Ключ детермінований і різний для різних текстів: правка, скасування правки
    і та сама правка вдруге дадуть відповідно новий ключ, старий і знову
    старий, тобто друга поява того самого тексту сповіщення не породить. Це
    свідомо: «опис повернувся до попереднього» — не новина.
    """
    body = description or ""
    payload = f"{len(title)}:{title}\n{len(body)}:{body}".encode()
    return hashlib.sha256(payload).hexdigest()[:_CONTENT_HASH_LENGTH]


def price_event_key(
    was: Decimal | None,
    now: Decimal | None,
    *,
    was_currency: str | None,
    currency: str | None,
) -> str:
    """Ключ події `price_change` — `було→стало ВАЛЮТА`.

    Формат той самий, що в `PriceDrop.event_key` (`app/services/price_drop.py`),
    і стрілка та сама: наступна задача парситиме обидва типи, і другого формату
    для того самого «було → стало» бути не має.

    ⚠️ **Зміна валюти.** 500 USD проти 500 UAH порівнювати немає чого — це вже
    сформульовано в `PriceDrop.between()`, і саме тому падінням ціни така зміна
    не вважається ніколи. Але **мовчки пропустити її теж не можна**: для
    людини, яка стежить за оголошенням, «продавець перевиставив ціну в іншій
    валюті» — це рівно те, заради чого вона стежить, і найчастіше ще й реальна
    зміна вартості.

    Тому подія створюється, а валюта переїжджає до **кожної** ціни окремо:
    `500.00 USD→500.00 UAH`. Коли валюта не змінилася, вона лишається одна на
    обидві ціни (`29500.00→27800.00 UAH`) — тобто формат `PriceDrop` збігається
    знак у знак, і той, хто його вже парсить, нічого не помітить. Розрізнити
    два випадки тривіально: у першому валюта є з обох боків стрілки.

    Ціни немає (вакансії, «віддам даром») — у ключі `—`, а не порожньо: інакше
    `→27800.00 UAH` читався б як зіпсований ключ.
    """
    if was_currency == currency:
        prices = f"{_amount(was)}{ARROW}{_amount(now)}"
        return f"{prices} {currency}" if currency else prices
    return f"{_side(was, was_currency)}{ARROW}{_side(now, currency)}"


async def select_due_watches(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> list[WatchTarget]:
    """Стеження, яким пора: активні, живого користувача, з простроченим періодом.

    Чотири умови, і кожна прибирає окремий спосіб змарнувати запит:

    * `is_active` — призупинене стеження воркера не цікавить;
    * `status <> 'deleted'` — термінальний стан, оголошення не повернеться;
    * обидві умови на користувача — ті самі, що у `select_due_filter_ids`:
      деактивований сповіщень не отримує, а видалений (`deleted_at`) — тим
      більше, інакше м'яке видалення було б обіцянкою, а не фактом;
    * період минув. У відстрочці період власний (`grace_check_interval()`), і
      SQL знає про це так само, як Python: `LEAST(період, година)` для `gone`.

    Порядок — від найдавніше перевірених (`NULL` першими): якщо стежень більше,
    ніж бюджет проходу, першими підуть ті, хто чекає найдовше. `ListingWatch.id`
    другим ключем — щоб сторінки не перетасовувалися між запитами.

    Умови збігаються з частковим індексом `ix_listing_watches_due`.
    """
    step = func.least(
        ListingWatch.check_interval_seconds,
        _seconds(WATCH_GRACE_CHECK_INTERVAL),
    )
    # У відстрочці крок свій, в решті станів — рівно той, що обрала людина.
    interval_seconds = case(
        (ListingWatch.status == WatchStatus.GONE, step),
        else_=ListingWatch.check_interval_seconds,
    )
    due_at = ListingWatch.last_checked_at + func.make_interval(0, 0, 0, 0, 0, 0, interval_seconds)
    statement = (
        select(
            ListingWatch.id,
            ListingWatch.user_id,
            ListingWatch.listing_id,
            Listing.olx_id,
            ListingWatch.status,
            ListingWatch.removed_at,
            ListingWatch.check_interval_seconds,
            ListingWatch.notify_price,
            ListingWatch.notify_content,
            ListingWatch.notify_removed,
        )
        .join(Listing, Listing.id == ListingWatch.listing_id)
        .join(User, User.id == ListingWatch.user_id)
        .where(
            ListingWatch.is_active.is_(True),
            ListingWatch.status != WatchStatus.DELETED,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            or_(ListingWatch.last_checked_at.is_(None), due_at <= (now or func.now())),
        )
        .order_by(ListingWatch.last_checked_at.asc().nulls_first(), ListingWatch.id)
        .limit(limit)
    )
    return [
        WatchTarget(
            watch_id=row.id,
            user_id=row.user_id,
            listing_id=row.listing_id,
            olx_id=row.olx_id,
            status=row.status,
            removed_at=row.removed_at,
            check_interval_seconds=row.check_interval_seconds,
            notify_price=row.notify_price,
            notify_content=row.notify_content,
            notify_removed=row.notify_removed,
        )
        for row in await session.execute(statement)
    ]


class WatchChecker:
    """Один прохід перевірки стежень: пачка стежень, по запиту на кожне.

    Лок на прохід і клієнт до OLX живуть у Celery-задачі
    (`app/tasks/watches.py`) — тут лише логіка, тож її можна ганяти в тестах
    проти справжньої БД. `gate` і `cooldown` навмисно необов'язкові: без них
    прохід перевіряє все, що вибрав, і саме так його зручно тестувати; у проді
    задача передає обидва.
    """

    def __init__(
        self,
        session: AsyncSession,
        olx: OfferChecker,
        *,
        gate: RequestGate | None = None,
        cooldown: CheckCooldown | None = None,
    ) -> None:
        self._session = session
        self._olx = olx
        self._gate = gate
        self._cooldown = cooldown
        self._listings = ListingStore(session)
        self._before: dict[int, _Before] = {}

    async def run(self, *, budget: int | None = None) -> WatchReport:
        """Перевірити до `budget` стежень. Бюджет — це і є ціна проходу."""
        limit = settings.watch_check_batch_size if budget is None else budget
        report = WatchReport()
        if limit < 1:
            return report

        targets = await select_due_watches(self._session, limit=limit)
        if not targets:
            logger.debug("Стеження: перевіряти нічого — усім ще не час")
            return report

        for target in targets:
            if not await self._check_one(target, report):
                break

        logger.info(
            "Стеження: запитів=%s, активних=%s, знято=%s, відновлено=%s, закрито=%s, "
            "невідомих=%s, подій=%s, помилок=%s%s",
            report.checked,
            report.active,
            report.removed,
            report.restored,
            report.deleted,
            report.unknown,
            report.events,
            report.errors,
            f", прохід зупинено ({report.stopped})" if report.stopped else "",
        )
        return report

    # ──────────────────────────── одна перевірка ────────────────────────────

    async def _check_one(self, target: WatchTarget, report: WatchReport) -> bool:
        """Перевірити одне стеження. `False` — прохід треба зупинити."""
        now = datetime.now(UTC)
        # ⚠️ Закриття по відстрочці — ДО запиту в OLX: стеження, яке й так
        # закривається, не має забирати з собою запит.
        if target.grace_expired(now):
            await self._close(target, report)
            return True

        if self._gate is not None and not await self._gate.acquire():
            # Слоти зайняті опитуванням фільтрів, і воно важливіше: знаходить
            # нове, а не уточнює вже обране. Решта дочекається наступного проходу.
            logger.info("Слотів запитів до OLX немає — решту стежень перевіримо наступного разу")
            report.stopped = "busy"
            return False

        check: OfferCheck | None = None
        try:
            check = await self._olx.check_offer(target.olx_id)
        except OlxBlockedError as exc:
            # 403 стосується не одного оголошення, а всього воркера — довбати
            # OLX рештою пачки після цього не можна.
            logger.error("Прохід стежень зупинено: OLX заблокував запит (403). %s", exc)
            report.checked += 1
            report.errors += 1
            report.stopped = "blocked"
            await self._touch(target)
            return False
        except OlxError as exc:
            # Збій на одному стеженні не зриває прохід: решта перевіряється
            # незалежно.
            logger.warning("Стеження %s: перевірка не вдалася. %s", target.watch_id, exc)
            report.errors += 1
        finally:
            # Слот тримається рівно на час запиту — не на весь прохід.
            if self._gate is not None:
                await self._gate.release()

        report.checked += 1
        if check is not None:
            try:
                await self._apply(target, check, report)
            except SQLAlchemyError:
                # Відповідь OLX неофіційна: одне стеження з несподіваним полем
                # не має валити весь прохід. Відкат обов'язковий — інакше
                # транзакція лишиться в стані abort і решта проходу теж не
                # запишеться.
                logger.exception("Стеження %s: не вдалося записати стан", target.watch_id)
                await self._session.rollback()
                report.errors += 1
        # `last_checked_at` зсувається і після невдачі — інакше зламане
        # стеження крутилося б у нескінченному циклі.
        await self._touch(target)
        await self._pause(target)
        return True

    async def _apply(self, target: WatchTarget, check: OfferCheck, report: WatchReport) -> None:
        """Записати те, що показала перевірка, і скласти події."""
        match check.liveness:
            case OfferLiveness.ACTIVE:
                offer = check.offer
                if offer is None:  # pragma: no cover — ACTIVE завжди з тілом
                    raise RuntimeError(f"OLX віддав 200 без тіла оголошення {target.olx_id}")
                await self._alive(target, offer, report)
            case OfferLiveness.GONE:
                await self._gone(target, report)
            case OfferLiveness.UNKNOWN:
                # 404 стану не міняє й відстрочки не запускає — з нього не
                # випливає нічого (див. докстрінг модуля).
                report.unknown += 1
        await self._session.commit()

    async def _alive(self, target: WatchTarget, offer: Offer, report: WatchReport) -> None:
        """200: оновити поля оголошення, скласти події з діфа, зняти відстрочку."""
        report.active += 1
        # Що саме змінилося, видно лише до запису — після нього в базі вже нове.
        #
        # 🔴 Стан запам'ятовується НА ПРОХІД, а не читається щоразу з бази.
        # `listings` спільні для всього сервісу, тож за одним оголошенням легко
        # стежать двоє: перше стеження запише нову ціну, і друге, прочитавши
        # рядок після нього, не побачило б жодної зміни — його власник мовчки
        # не отримав би нічого. Базою для діфа має бути стан ДО проходу, один
        # на всіх, хто стежить за цим оголошенням.
        before = await self._snapshot(target.listing_id)
        stored = (await self._listings.save_many([offer]))[0]

        if target.status is WatchStatus.GONE:
            # Повернулося з відстрочки. Подія — про те саме зняття, з якого
            # повернулися, тож ключ береться з `removed_at` ДО його скидання.
            await self._restore(target, report)
        else:
            # Дифові події — лише поки стеження живе своїм звичайним життям.
            # У момент повернення «ціна змінилася» була б другим повідомленням
            # про ту саму подію: людина щойно отримала «оголошення повернулося».
            await self._diff_events(target, stored, before, report)

    async def _diff_events(
        self,
        target: WatchTarget,
        stored: StoredListing,
        before: _Before | None,
        report: WatchReport,
    ) -> None:
        """Події `price_change` і `content_change` — кожна за своїм прапорцем.

        `StoredListing.changed` тут не годиться: це «щось із п'яти полів», а
        нам треба розрізнити ціну й вміст. Не годиться й `previous_price` —
        воно означає «що лежало в рядку мить тому», а рядок міг щойно оновити
        сусіднє стеження за тим самим оголошенням. Тому обидва порівняння
        йдуть проти `_Before` — стану ДО проходу, спільного для всіх стежень за
        цим оголошенням (див. `_alive()`). Розширювати `StoredListing` заради
        цього не варто: ним користуються ще й поллер, і трекер.

        Оголошення, якого до цього проходу в базі не було, подій не дає взагалі:
        порівнювати нема з чим (`before is None`).
        """
        if before is None:
            return

        if target.notify_price and (before.price, before.currency) != (
            stored.price,
            stored.currency,
        ):
            await self._event(
                target,
                NotificationType.PRICE_CHANGE,
                price_event_key(
                    before.price,
                    stored.price,
                    was_currency=before.currency,
                    currency=stored.currency,
                ),
                report,
            )

        after = await self._content(target.listing_id)
        if (
            target.notify_content
            and after is not None
            and after
            != (
                before.title,
                before.description,
            )
        ):
            # Одна подія на заголовок І опис — це ухвалене рішення: правлять їх
            # зазвичай разом, і два сповіщення про одну правку були б спамом.
            await self._event(
                target, NotificationType.CONTENT_CHANGE, content_event_key(*after), report
            )

    async def _gone(self, target: WatchTarget, report: WatchReport) -> None:
        """410: стеження в `gone`, `removed_at = now()`, подія про зняття.

        Повторне 410 у вже знятому стеженні не робить нічого: `removed_at` не
        зсувається (інакше відстрочка ніколи б не спливала), а подія про це
        зняття вже створена.
        """
        report.removed += 1
        if target.status is WatchStatus.GONE:
            return

        # ⚠️ `now()` Postgres тут НЕ годиться, хоч так і зроблено в
        # `ListingStore.mark_status()`. `now()` — це час початку транзакції, а
        # не момент запису: за один прохід усі зняття отримали б однакову
        # мітку, а разом із нею й однаковий `event_key`. Для циклу «зняли →
        # відновили → зняли» це означало б, що друга пара подій мовчки зникне
        # на `ON CONFLICT`, — тобто рівно та втрата, проти якої цей ключ і
        # заведено. Тому мітка береться з годинника Python, одна на це зняття.
        removed_at = datetime.now(UTC)
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.GONE, removed_at=removed_at)
        )
        if target.notify_removed:
            await self._event(
                target,
                NotificationType.LISTING_REMOVED,
                _moment_key(removed_at),
                report,
            )

    async def _restore(self, target: WatchTarget, report: WatchReport) -> None:
        """200 у відстрочці: стеження назад в `active`, `removed_at = NULL`.

        Ключ події — мітка **того зняття, з якого повернулися**, а не моменту
        повернення. Саме це робить цикл «зняли → відновили → зняли» чотирма
        різними подіями, а не двома й двома проковтнутими: друге зняття дає
        нову `removed_at`, тобто новий ключ і для `listing_removed`, і для
        наступного `listing_restored`.
        """
        report.restored += 1
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.ACTIVE, removed_at=None)
        )
        if target.notify_removed and target.removed_at is not None:
            await self._event(
                target,
                NotificationType.LISTING_RESTORED,
                _moment_key(target.removed_at),
                report,
            )

    async def _close(self, target: WatchTarget, report: WatchReport) -> None:
        """Відстрочка минула — стеження в `deleted`, і це назавжди.

        Сповіщення тут немає навмисно: людині вже написали «знято», а
        «остаточно знято» — це не новина, а друге повідомлення про те саме.
        `removed_at` лишається як мітка «зникло ось тоді».
        """
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.DELETED, last_checked_at=func.now())
        )
        await self._session.commit()
        report.deleted += 1
        logger.info(
            "Стеження %s: оголошення не повернулося за %s — закриваю",
            target.watch_id,
            REMOVED_GRACE_PERIOD,
        )

    # ──────────────────────────────── запис ────────────────────────────────

    async def _event(
        self,
        target: WatchTarget,
        type_: NotificationType,
        event_key: str,
        report: WatchReport,
    ) -> None:
        """Поставити одну подію в чергу (`pending`).

        🔴 **Поодинці, а не батчем — і це не стиль, а виправлення бага.** У
        задачі 556 батчева вставка під `except IntegrityError` ковтала весь
        батч: один невалідний рядок відхилявся `CHECK`-ом, `except` читав це як
        «уже створено», і сусідня справжня подія зникала безшумно. Тут кожна
        подія має власний savepoint, тож зіпсована забирає з собою рівно себе.

        🔴 **`index_where` обов'язковий**: `uq_notifications_watch_event` —
        частковий (`WHERE watch_id IS NOT NULL`), і без повторення його умови
        PostgreSQL не впізнає індекс і падає з «there is no unique or exclusion
        constraint matching the ON CONFLICT specification». Правило записане в
        `docs/schema.md`; так само зроблено в `app/services/polling.py` і
        `price_drop.py`.
        """
        statement = (
            pg_insert(Notification)
            .values(
                user_id=target.user_id,
                watch_id=target.watch_id,
                listing_id=target.listing_id,
                type=type_,
                event_key=event_key,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    Notification.watch_id,
                    Notification.listing_id,
                    Notification.type,
                    Notification.event_key,
                ],
                index_where=Notification.watch_id.isnot(None),
            )
            .returning(Notification.id)
        )
        try:
            async with self._session.begin_nested():
                created = await self._session.scalar(statement)
        except IntegrityError:
            # Другий рубіж — на випадок, коли унікальність спрацює інакше.
            # Savepoint уже відкотився, решта проходу цілком жива.
            logger.info(
                "Стеження %s: подія %s (%s) уже існує — другий раз не шлю",
                target.watch_id,
                type_.value,
                event_key,
            )
            return
        if created is None:
            # `DO NOTHING` — про це вже сповіщали. Штатний шлях, не помилка.
            return
        report.events += 1
        logger.info("Стеження %s: подія %s (%s)", target.watch_id, type_.value, event_key)

    async def _snapshot(self, listing_id: int) -> _Before | None:
        """Стан оголошення до того, як цей прохід його торкнувся.

        Запам'ятовується один раз на прохід: усі стеження за цим оголошенням
        мають рівнятися на ту саму базу (див. `_alive()`).
        """
        remembered = self._before.get(listing_id)
        if remembered is not None:
            return remembered
        row = (
            await self._session.execute(
                select(Listing.title, Listing.description, Listing.price, Listing.currency).where(
                    Listing.id == listing_id
                )
            )
        ).first()
        if row is None:
            return None
        state = _Before(
            title=row.title,
            description=row.description,
            price=row.price,
            currency=row.currency,
        )
        self._before[listing_id] = state
        return state

    async def _content(self, listing_id: int) -> tuple[str, str | None] | None:
        """Заголовок і опис оголошення просто зараз — рівно те, що порівнюємо."""
        row = (
            await self._session.execute(
                select(Listing.title, Listing.description).where(Listing.id == listing_id)
            )
        ).first()
        return (row.title, row.description) if row is not None else None

    async def _touch(self, target: WatchTarget) -> None:
        """Зсунути `last_checked_at` — і після успіху, і після невдачі."""
        try:
            await self._session.execute(
                update(ListingWatch)
                .where(ListingWatch.id == target.watch_id)
                .values(last_checked_at=func.now())
            )
            await self._session.commit()
        except SQLAlchemyError:
            # Мітка важлива, але не важливіша за прохід: без неї це стеження
            # просто повернеться у вибірку наступного разу.
            logger.exception("Стеження %s: не вдалося зсунути last_checked_at", target.watch_id)
            await self._session.rollback()

    async def _pause(self, target: WatchTarget) -> None:
        """Відкласти наступну перевірку **оголошення** на крок цього стеження.

        ⚠️ Пауза спільна з трекінгом (`ListingCheckCooldown`): обидва проходи
        дивляться на ті самі `listings`, і без неї за одне оголошення ми
        платили б двічі — раз стеженням, раз трекером.
        """
        if self._cooldown is not None:
            await self._cooldown.mark(
                target.listing_id, seconds=target.check_interval.total_seconds()
            )


# ──────────────────────────────── допоміжне ────────────────────────────────


def _moment_key(moment: datetime) -> str:
    """ISO-мітка моменту як ключ події про зняття/відновлення.

    Мікросекунди лишаються: два зняття того самого оголошення в межах секунди
    неможливі на практиці, але ключ має бути точно тим самим рядком для однієї
    події й точно іншим для іншої, а не «майже тим самим».
    """
    return _aware(moment).isoformat()


def _aware(moment: datetime) -> datetime:
    """Мітка з БД у UTC-aware вигляді.

    Колонки часу тут `TIMESTAMP WITHOUT TIME ZONE` в UTC (`app/models/mixins.py`),
    і asyncpg віддає їх наївними. Порівнювати таку з `datetime.now(UTC)` —
    `TypeError`, тож зона проставляється тут, в одному місці.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _amount(value: Decimal | None) -> str:
    """Ціна в ключі події — з тим же масштабом, що в `numeric(14,2)`."""
    return NO_PRICE if value is None else str(value.quantize(_SCALE))


def _side(value: Decimal | None, currency: str | None) -> str:
    """Один бік стрілки з власною валютою — для випадку, коли валюта змінилася."""
    amount = _amount(value)
    return f"{amount} {currency}" if currency else amount


def _seconds(value: timedelta) -> int:
    return int(value.total_seconds())
