"""Трекінг стану вже відомих оголошень: активне, зникло, змінилася ціна.

Опитування фільтрів бачить лише те, що зараз є у видачі, і лише її свіжу
голову: оголошення, яке з неї випало, ми не побачимо більше ніколи — ні його
зникнення, ні зниження ціни. Тому потрібен окремий прохід, який опитує вже
відомі оголошення поштучно, `GET /api/v2/offers/{id}/`, і розрізняє три
відповіді (`docs/olx-api/README.md`, §7):

* **200** — живе: поля оновлюються, `last_seen_at` зсувається, а зміна ціни,
  заголовка чи опису лягає в `listing_snapshots`;
* **410** — було і зникло: `status = removed`, `removed_at = now()`. Сигнал
  надійний, тому позначене `removed` не перевіряється більше ніколи;
* **404** — id не резолвиться: `status = unknown`, і саме `unknown`, а не
  `removed`. 404 неоднозначний: оголошення могло не існувати ніколи, а могло
  бути давно вичищене (§7). Затирати ним `removed` не можна, вигадувати
  `removed_at` — теж.

⚠️ **Головне тут — не логіка станів, а ціна проходу.** Одне опитування фільтра
це 1–3 запити на 50–150 оголошень; тут — **один запит на кожне оголошення**.
На базі з кількох сотень відомих оголошень наївне «перевірити все, що
набралося» дало б 600+ запитів за прохід, тобто на порядок більше за весь
інший трафік сервісу. Прохід обмежений з чотирьох боків, і жоден з
обмежувачів не декоративний:

1. **Пріоритет — сповіщені оголошення.** Спершу ті, про які користувачеві
   справді надсилали повідомлення (є рядок у `notifications`): саме їх він
   бачив і саме про них спитає «а воно ще продається?». Оголошення, яке не
   потрапило нікому, перевіряється в останню чергу — з рештою бюджету.
2. **Бюджет на прохід** (`LISTING_TRACKER_BATCH_SIZE`), а не «скільки
   набралося». Прохід із бюджетом 25 коштує 25 запитів — і крапка.
3. **Крок перевірки росте з віком оголошення** (`CHECK_CADENCE`). Свіже
   оголошення живе бурхливо: його знімають, продають, у ньому правлять ціну в
   перші ж дні. Місячне майже завжди лежить без змін, і витрачати на нього ту
   саму частоту означає не перевірити замість нього три свіжі.
4. **Спільний слот запитів до OLX** (`OlxRequestSlot`, той самий, що й в
   опитуванні) — і береться він **на кожен запит окремо**, а не на весь
   прохід. Тому опитування фільтрів чекає щонайбільше один запит трекінгу, а
   не всю пачку: воно знаходить нове, а ми лише уточнюємо старе. Слота немає —
   прохід закінчується достроково, решта дочекається наступного разу.

**А ще саме тут ловиться зниження ціни.** Оголошення, яке випало з голови
стрічки, дешевшає непомітно для опитування — його бачить лише цей прохід. Тому
поруч із записом зліпка створюється подія «ціна впала»: кому саме й за яким
порогом, вирішує `app/services/price_drop.py`, а трекінг лише повідомляє йому,
що саме змінилося. Ключ ідемпотентності події на це розрахований — рядок про
те саме оголошення тепер не один (`app/models/notification.py`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol

from sqlalchemy import ColumnElement, case, func, literal_column, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Listing, ListingStatus, Notification
from app.olx import OfferCheck, OfferLiveness, OlxBlockedError, OlxError
from app.services.listings import ListingStore
from app.services.price_drop import PriceDropNotifier

logger = logging.getLogger(__name__)

#: Сходинка «вік оголошення → як часто перевіряти його стан». Верхня межа віку
#: — крок перевірки. Порядок від молодших до старших, він же й читається як
#: пояснення: перша доба — кожні пів години (оголошення знімають найчастіше
#: саме тоді), перший тиждень — кожні 6 годин, перший місяць — раз на добу.
CHECK_CADENCE: Final[tuple[tuple[timedelta, timedelta], ...]] = (
    (timedelta(days=1), timedelta(minutes=30)),
    (timedelta(days=7), timedelta(hours=6)),
    (timedelta(days=30), timedelta(days=1)),
)
#: Крок для всього, що старше за останню сходинку. Раз на тиждень: таке
#: оголошення або висить мертвим вантажем, або його вже ніхто не чекає.
OLDEST_CHECK_INTERVAL: Final = timedelta(days=7)

#: У скільки разів сторінка кандидатів більша за бюджет проходу. Запас потрібен
#: через паузу перевірок: частина кандидатів відсіється вже після запиту в БД
#: (див. `ListingCheckCooldown`), і без запасу прохід витрачав би не весь
#: бюджет.
_PAGE_FACTOR: Final = 4
#: Скільки таких сторінок прохід готовий переглянути, поки набирає бюджет.
#:
#: ⚠️ Не декоративна межа, а захист від голодування. Пауза перевірки живе в
#: Redis, і SQL про неї не знає, тому вибірка може цілком складатися з уже
#: перевіреного. Найгірший випадок реальний: 404 не зсуває `last_seen_at`
#: (тіла оголошення немає — оновлювати нічого), тож `unknown`-оголошення
#: назавжди лишаються на початку черги «бачені найдавніше». Набереться їх
#: більше за одну сторінку — і прохід з єдиною сторінкою не робив би **нічого**
#: доти, доки не спливуть їхні паузи, тобто до тижня. Тому сторінки
#: догортуються, аж поки не набереться бюджет.
_MAX_PAGES: Final = 5


@dataclass(frozen=True, slots=True)
class TrackingTarget:
    """Оголошення, яке треба перевірити, і все, що для цього потрібно."""

    listing_id: int
    olx_id: int
    #: Вік — за датою публікації, а якщо OLX її не дав, за першою зустріччю.
    age: timedelta

    @property
    def check_interval(self) -> timedelta:
        """Через скільки це оголошення варто перевіряти наступного разу."""
        return check_interval(self.age)


@dataclass(slots=True)
class TrackReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery."""

    #: Скільки запитів до OLX витрачено (успішних і ні) — головна цифра.
    checked: int = 0
    active: int = 0
    #: 410: переведено в `removed`.
    removed: int = 0
    #: 404: переведено в `unknown` — без `removed_at`.
    unknown: int = 0
    #: Скільки зліпків додано в історію (зміна ціни/заголовка/опису/стану).
    changed: int = 0
    #: Скільки подій «ціна впала» створено — по одній на фільтр, який чекав.
    price_drops: int = 0
    #: Оголошень, на яких запит або запис упав. Прохід від цього не зупиняється.
    errors: int = 0
    #: Чому прохід закінчився достроково: `busy` (слоти зайняті опитуванням)
    #: або `blocked` (403 від WAF — це стосується всього воркера, а не нас).
    stopped: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class OfferChecker(Protocol):
    """Те, що трекінг вимагає від клієнта OLX, — і не більше.

    Протокол потрібен рівно заради тестів; справжній `OlxClient` відповідає
    йому структурно, реєструвати нічого не треба.
    """

    async def check_offer(self, offer_id: int) -> OfferCheck: ...


class RequestGate(Protocol):
    """Дозвіл «прямо зараз можна сходити в OLX».

    Реалізація в проді — `OlxRequestSlot` (`app/core/locks.py`), тобто той
    самий обмежувач, що й в опитуванні фільтрів: сумарне навантаження на OLX
    має бути обмежене глобально, а не окремо в кожної задачі.
    """

    async def acquire(self) -> bool: ...

    async def release(self) -> None: ...


class CheckCooldown(Protocol):
    """Пам'ять «це оголошення вже перевіряли» — `ListingCheckCooldown`."""

    async def due(self, listing_ids: Sequence[int]) -> list[int]: ...

    async def mark(self, listing_id: int, *, seconds: float) -> None: ...


def check_interval(age: timedelta) -> timedelta:
    """Крок перевірки для оголошення такого віку (див. `CHECK_CADENCE`)."""
    for max_age, interval in CHECK_CADENCE:
        if age <= max_age:
            return interval
    return OLDEST_CHECK_INTERVAL


async def select_tracking_candidates(
    session: AsyncSession, *, limit: int, offset: int = 0
) -> list[TrackingTarget]:
    """Оголошення, яким пора на перевірку, — найцінніші згори.

    Три умови, і кожна прибирає окремий спосіб змарнувати бюджет:

    * `status NOT IN ('removed', 'archived')` — зникле оголошення не оживе,
      другий запит про нього був би витрачений даремно. `archived` — те саме
      зникле, лише дозріле до архіву (`app/services/lifecycle.py`), і виключати
      його тут обов'язково з двох причин: воно так само не оживе, а `unknown`
      від невдалої перевірки затер би `archived` і забрав би рядок із черги на
      видалення назавжди — `mark_status` пише стан без огляду на попередній;
    * `last_seen_at` старший за крок перевірки — оголошення, яке щойно бачили
      у видачі, і так свіже в базі **з усіма полями**: опитування фільтра
      пише зліпки не гірше за нас, а коштує один запит на всю сторінку. Тобто
      перевіряти варто саме те, що з голови стрічки вже випало;
    * порядок — спершу сповіщені (`notifications`), далі найдавніше бачені.

    `offset` потрібен, щоб догорнути чергу далі, коли початок вибірки вже на
    паузі (`ListingTracker._targets`). Сортування повне — `Listing.id`
    третім ключем, — тож сторінки не перетасуються між запитами.
    """
    notified = select(Notification.id).where(Notification.listing_id == Listing.id).exists()
    seen_since = func.coalesce(Listing.published_at, Listing.first_seen_at)
    statement = (
        select(Listing.id, Listing.olx_id, seen_since.label("since"))
        .where(
            Listing.status.not_in((ListingStatus.REMOVED, ListingStatus.ARCHIVED)),
            _is_due(),
        )
        .order_by(notified.desc(), Listing.last_seen_at.asc(), Listing.id)
        .limit(limit)
        .offset(offset)
    )
    now = datetime.now(UTC)
    return [
        TrackingTarget(listing_id=row.id, olx_id=row.olx_id, age=now - row.since)
        for row in await session.execute(statement)
    ]


class ListingTracker:
    """Один прохід трекінгу: пачка відомих оголошень, по запиту на кожне.

    Лок на прохід і клієнт до OLX живуть у Celery-задачі
    (`app/tasks/tracking.py`) — тут лише логіка, тож її можна ганяти в тестах
    проти справжньої БД. `gate` і `cooldown` навмисно необов'язкові: без них
    трекер перевіряє все, що вибрав, і саме так його зручно тестувати; у
    проді задача передає обидва.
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
        self._prices = PriceDropNotifier(session)

    async def run(self, *, budget: int | None = None) -> TrackReport:
        """Перевірити до `budget` оголошень. Бюджет — це і є ціна проходу."""
        limit = settings.listing_tracker_batch_size if budget is None else budget
        report = TrackReport()
        if limit < 1:
            return report

        targets = await self._targets(limit)
        if not targets:
            logger.debug("Трекінг: перевіряти нічого — усі відомі оголошення свіжі")
            return report

        for target in targets:
            if not await self._check_one(target, report):
                break

        logger.info(
            "Трекінг: запитів=%s, активних=%s, зникло=%s, невідомих=%s, зліпків=%s, "
            "подешевшало=%s, помилок=%s%s",
            report.checked,
            report.active,
            report.removed,
            report.unknown,
            report.changed,
            report.price_drops,
            report.errors,
            f", прохід зупинено ({report.stopped})" if report.stopped else "",
        )
        return report

    # ─────────────────────────────── вибірка ───────────────────────────────

    async def _targets(self, budget: int) -> list[TrackingTarget]:
        """Кого перевіряємо цього проходу — рівно `budget` штук або менше.

        Черга догортується сторінками, поки не набереться бюджет: початок
        вибірки цілком може складатися з оголошень на паузі, і зупинятися на
        першій сторінці означало б не перевірити нікого (див. `_MAX_PAGES`).
        Сторінки беруться до першої перевірки, тобто в одній транзакції, — тож
        `now()` у відсічці й порядок рядків у них однакові.
        """
        if self._cooldown is None:
            return await select_tracking_candidates(self._session, limit=budget)

        page_size = budget * _PAGE_FACTOR
        targets: list[TrackingTarget] = []
        for page in range(_MAX_PAGES):
            candidates = await select_tracking_candidates(
                self._session, limit=page_size, offset=page * page_size
            )
            due = set(await self._cooldown.due([target.listing_id for target in candidates]))
            targets.extend(target for target in candidates if target.listing_id in due)
            if len(targets) >= budget or len(candidates) < page_size:
                break
        return targets[:budget]

    # ──────────────────────────── одна перевірка ────────────────────────────

    async def _check_one(self, target: TrackingTarget, report: TrackReport) -> bool:
        """Перевірити одне оголошення. `False` — прохід треба зупинити."""
        if self._gate is not None and not await self._gate.acquire():
            # Слоти зайняті опитуванням фільтрів, і воно важливіше: знаходить
            # нове, а не уточнює старе. Решта оголошень дочекається.
            logger.info("Слотів запитів до OLX немає — решту перевіримо наступного проходу")
            report.stopped = "busy"
            return False

        check: OfferCheck | None = None
        try:
            check = await self._olx.check_offer(target.olx_id)
        except OlxBlockedError as exc:
            # 403 стосується не одного оголошення, а всього воркера — довбати
            # OLX рештою пачки після цього не можна.
            logger.error("Трекінг зупинено: OLX заблокував запит (403). %s", exc)
            report.checked += 1
            report.errors += 1
            report.stopped = "blocked"
            # ⚠️ Пауза й тут: без неї оголошення лишалося б головою черги
            # (`last_seen_at` не зсувається) — і кожен прохід упирався б у той
            # самий 403, не перевіряючи більше нікого.
            await self._pause(target)
            return False
        except OlxError as exc:
            # Збій на одному оголошенні не зриває прохід: решта перевіряється
            # незалежно.
            logger.warning("Оголошення %s: перевірка не вдалася. %s", target.olx_id, exc)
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
                # Відповідь OLX неофіційна: одне оголошення з несподіваним
                # полем не має валити весь прохід. Відкат обов'язковий — інакше
                # транзакція лишиться в стані abort і решта проходу теж не
                # запишеться.
                logger.exception("Оголошення %s: не вдалося записати стан", target.olx_id)
                await self._session.rollback()
                report.errors += 1
        # Пауза ставиться і після невдачі: запит уже витрачено, і наступний
        # прохід має піти на інші оголошення, а не битися об те саме.
        await self._pause(target)
        return True

    async def _apply(self, target: TrackingTarget, check: OfferCheck, report: TrackReport) -> None:
        """Записати те, що показала перевірка."""
        match check.liveness:
            case OfferLiveness.ACTIVE:
                # Тіло того самого формату, що й у видачі (§8), тож і пишеться
                # тим самим кодом: поля, фото, `last_seen_at` і зліпок на зміну.
                offer = check.offer
                if offer is None:  # pragma: no cover — ACTIVE завжди з тілом
                    raise RuntimeError(f"OLX віддав 200 без тіла оголошення {target.olx_id}")
                stored = await self._listings.save_many([offer])
                report.active += 1
                report.changed += sum(item.changed for item in stored)
                # Подешевшало — привід написати тим, кому це оголошення вже
                # надсилали. Решту вирішує сам `PriceDropNotifier`.
                report.price_drops += await self._prices.announce(stored)
            case OfferLiveness.GONE:
                if await self._listings.mark_status(target.listing_id, ListingStatus.REMOVED):
                    report.changed += 1
                report.removed += 1
            case OfferLiveness.UNKNOWN:
                if await self._listings.mark_status(target.listing_id, ListingStatus.UNKNOWN):
                    report.changed += 1
                report.unknown += 1
        await self._session.commit()

    async def _pause(self, target: TrackingTarget) -> None:
        """Відкласти наступну перевірку цього оголошення на його крок."""
        if self._cooldown is not None:
            await self._cooldown.mark(
                target.listing_id, seconds=target.check_interval.total_seconds()
            )


def _is_due() -> ColumnElement[bool]:
    """`last_seen_at` старший за крок перевірки, який належить віку оголошення.

    Сходинка та сама, що й у `check_interval()`, — CASE будується з `CHECK_CADENCE`,
    щоб SQL і Python не могли розійтися.
    """
    age_since = func.coalesce(Listing.published_at, Listing.first_seen_at)
    branches = [
        (age_since > func.now() - _interval(max_age), _interval(interval))
        for max_age, interval in CHECK_CADENCE
    ]
    step = case(*branches, else_=_interval(OLDEST_CHECK_INTERVAL))
    return Listing.last_seen_at < func.now() - step


def _interval(value: timedelta) -> ColumnElement[Any]:
    """`timedelta` як літерал інтервалу Postgres.

    Саме літерал, а не bind-параметр: через параметр Postgres не вивів би тип
    (та сама причина, що й у `app/services/polling.py`). Значення береться з
    констант модуля, у нього не потрапляє нічого ззовні.
    """
    return literal_column(f"interval '{value.total_seconds():.0f} seconds'")
