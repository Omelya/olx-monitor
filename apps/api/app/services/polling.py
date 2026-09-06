"""Опитування одного фільтра: сходити в OLX, зберегти знайдене, вирішити, що нове.

Тут живе головна відповідь сервісу на питання «що вважати новим». Вона
складається з чотирьох незалежних рубежів, і кожен закриває свій сценарій
провалу — прибрати будь-який означає або спам, або мовчання.

**1. Новизна пофільтрова, а не глобальна.** Орієнтир — `filter_matches`, а не
наявність рядка в `listings`: оголошення вже може бути в базі через чужий
фільтр і при цьому бути новим для цього. Вставка `INSERT ... ON CONFLICT DO
NOTHING ... RETURNING` робить прохід ідемпотентним: скільки рядків повернулося,
стільки й новинок.

**2. Вторинна відсічка за віком.** `sort_by=created_at:desc` сортує насправді за
часом **підняття**, тож половина «найновішої» видачі — старі оголошення, які
щойно підняли (`docs/olx-api/README.md`, §6.1). Без відсічки за `created_time`
користувачу прилітали б підняття трирічної давнини. Оголошення без
`created_time` сповіщення не спричиняє: вік невідомий — вважаємо, що старе.

Поріг віку **пофільтровий**: `filters.listing_max_age_days`, а порожня колонка
означає дефолт сервісу. Спільні три доби правильні для телефонів і неправильні
для нерухомості й авто, де оголошення місячної давнини цілком може бути новиною
для щойно заведеного фільтра. Це послаблення саме **другого** рубежа й нічого
не робить із рештою: усе, про що цей фільтр уже писав, лишається в
`filter_matches` і вдруге не поїде.

🔴 **І саме тому цю відсічку сторожать окремо.** Час публікації в другого
джерела (М10) береться з розмітки сторінки, а розмітка не є контрактом: у день,
коли джерело перестане її віддавати, ця відсічка відповість «ні» на **кожне**
оголошення — і продукт перестане сповіщати не з помилкою, а мовчки. Тому прохід,
у якому картки **є**, а часу публікації немає в жодній, закінчується
`FAILED`, а не тихим успіхом із нулем нових: `_undated_breakdown` нижче. Порожня
стрічка при цьому лишається нормою — це два різні стани, і плутати їх не можна
(§2.5.2, крок 7).

**3. Перший прохід нічого не шле.** Щойно створений фільтр знаходить 50 давно
існуючих оголошень; надіслати їх усі означає, що користувач вимкне бота в
першу ж хвилину. Перший прохід тихо засіває `filter_matches`.

Що вважати першим проходом — не таке очевидне питання, як здається.
`last_checked_at IS NULL` замало: мітка оновлюється й після **невдалого**
опитування (інакше зламаний фільтр крутився б у нескінченному циклі), тож
фільтр, чий перший похід в OLX упав, наступного разу вже не був би «першим» —
і розіслав би всю сторінку. Тому умова подвійна: перший прохід — це або
жодної перевірки, або жодного збігу в `filter_matches`.

Ціна цього рішення: фільтр, який довго не знаходив **нічого**, свій найперший
збіг теж засіє мовчки. Це свідомий вибір на користь безпечнішої відмови —
пропустити одне сповіщення краще, ніж надіслати п'ятдесят.

**4. Повторна відправка неможлива структурно.** `UNIQUE (filter_id, listing_id,
type, event_key)` на `notifications`: конфлікт на цьому індексі означає «вже
сповіщали», а не помилку. Для події «знайдено нове оголошення» `event_key`
порожній, тож ключ згортається рівно до пари «фільтр + оголошення» — рубіж той
самий, що й був до розділення подій і доставок.

**5. Дублікат не сповіщає вдруге.** Те саме оголошення висить на OLX по кілька
разів — перевиставлене, перепощене в іншу категорію, виставлене перекупником.
Якщо про групу дублікатів **цьому фільтру** вже сповіщали, нове сповіщення не
створюється, але `filter_matches` пишеться як завжди: збіг був, просто не
вартий повідомлення. Логіка — в `app/dedup/`, тут лише її застосування.

Це п'ятий рубіж **поверх** чотирьох попередніх, а не заміна жодному з них. І він
навмисно пофільтровий: інший користувач цього оголошення ще не бачив, і те, що
хтось інший уже отримав повідомлення про його близнюка, до нього стосунку не має.

🔴 **Виняток — перепост, дешевший за надіслане.** Перевиставляють товар
найчастіше саме заради нової ціни, і мовчки з'їдене оголошення за 27 800
замість надісланого за 29 500 — найпомітніша втрата, яку взагалі може дати
глушіння. Тому дублікат, дешевший за все, про що цьому фільтру вже сповіщали в
цій групі, дає подію «ціна впала» замість мовчання
(`app/services/price_drop.py`). Рубіж від цього не слабшає: рівноцінний і
дорожчий перепост мовчать так само, `filter_matches` пишеться як завжди,
`duplicate_of_id` проставляється як завжди — це ставлення до сповіщення, а не
до факту дублювання.

Окремо — **подія «ціна впала» не про новизну взагалі**. Її отримують ті, кому
це оголошення вже надсилали, тож п'ять рубежів вище її не стосуються: прохід
лише повідомляє `app/services/price_drop.py`, що саме змінилося в записаних
оголошеннях, а кому й за яким порогом писати — вирішує той модуль.

Окремо — **виключні слова фільтра відсіюються ще до всього цього**. Це не
шостий рубіж новизни, а інша вісь: рубежі вирішують «нове чи вже бачили»,
мінус-слова — «взагалі не наше». В API OLX такого параметра немає (спроба
віддати його в запит поверне 400), тому відсів робиться на нашому боці, між
`_fetch` і `_store` — `app/services/exclusions.py`.

⚠️ **Наслідок, який варто знати:** відсіяне оголошення не потрапляє в
`listings` цим проходом узагалі — не лише в `filter_matches`. Порядок тут
навмисний: писати в базу те, чого цей фільтр однаково не побачить, означає
платити за чуже сміття записом і хешуванням фото. Оголошення не зникає з бази
назавжди — його збереже прохід будь-якого іншого фільтра, який його бачить, і
тоді ж воно отримає і знімки, і перевірку на перепост.

Окремо — **`last_checked_at` оновлюється завжди**, навіть коли запит упав.
Інакше фільтр із помилкою одразу знову потрапляв би у вибірку «кому пора» і
крутився б без пауз. Пом'якшення при постійних невдачах — `FilterBackoff`
(`app/core/locks.py`), його враховує планувальник.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Protocol

from pydantic import ValidationError
from sqlalchemy import ColumnClause, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.dedup import DuplicateDetector
from app.models import (
    Filter,
    FilterMatch,
    Listing,
    ListingSource,
    Notification,
    NotificationType,
    PollRun,
    PollRunStatus,
    User,
)
from app.olx import (
    MAX_LIMIT,
    Offer,
    OlxBlockedError,
    OlxError,
    OlxRequestStats,
    SearchPage,
    ShouldContinue,
)
from app.schemas.filter import FilterParams, SortBy
from app.services.cheap_price import CheapPriceNotifier
from app.services.exclusions import matched_exclusion
from app.services.listings import ListingStore, StoredListing
from app.services.poll_runs import elapsed_ms, record_poll_runs
from app.services.price_drop import PriceDropNotifier

logger = logging.getLogger(__name__)

#: `interval '1 second'` як літерал: множимо його на колонку з інтервалом
#: фільтра. Через bind-параметр Postgres не зміг би вивести тип.
_ONE_SECOND: ColumnClause[Any] = literal_column("interval '1 second'")

#: Ключ ідемпотентності події «знайдено нове оголошення». Порожній навмисно:
#: про одне оголошення такий факт може статися рівно раз, тож ключ події
#: згортається до пари «фільтр + оголошення» — того самого четвертого рубежу
#: новизни. Типам, де подія повторювана (зниження ціни), знадобиться ключ, який
#: розрізняє випадки.
NEW_LISTING_EVENT_KEY: Final = ""


class PollStatus(StrEnum):
    """Чим закінчилося опитування — рівно те, що варто бачити в логах."""

    #: Пройшли й записали.
    OK = "ok"
    #: Фільтр зник, вимкнений або належить деактивованому користувачу.
    SKIPPED = "skipped"
    #: Попереднє опитування цього фільтра ще триває — другий раз не йдемо.
    LOCKED = "locked"
    #: Джерело не відповіло як треба; `last_checked_at` усе одно оновлено.
    #: ⚠️ «Не як треба» — це не лише збій запиту. Сюди ж потрапляє прохід, який
    #: пройшов до кінця, але приніс картки **без часу публікації** (див.
    #: `_undated_breakdown`): відповідь була, а вирішити «свіже чи ні» за нею
    #: неможливо, тож успіхом це називати не можна.
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PollResult:
    """Підсумок одного проходу. Їде і в лог, і в result backend Celery."""

    filter_id: int
    status: PollStatus
    #: Тихий перший прохід: збіги записані, сповіщення не створювались.
    seeding: bool = False
    pages: int = 0
    offers: int = 0
    #: Оголошень, яких не було в `listings` взагалі.
    listings_created: int = 0
    #: Відомих оголошень, у яких змінився зміст (записано зліпок).
    listings_changed: int = 0
    #: Оголошень, нових **для цього фільтра**.
    matches: int = 0
    notifications: int = 0
    #: Оголошень, визнаних перепостами вже відомих (проставлено
    #: `listings.duplicate_of_id`).
    duplicates: int = 0
    #: Про скільки з них цьому фільтру вже сповіщали — збіг записано,
    #: повідомлення не створено.
    suppressed: int = 0
    #: Скільки створено подій «ціна впала»: і про дешевші перепости, і про
    #: оголошення, які подешевшали між проходами. ⚠️ Вони можуть належати іншим
    #: фільтрам: ціна впала для всіх, кому це оголошення надсилали, а не лише
    #: для того, чиїм проходом ми її побачили.
    price_drops: int = 0
    #: Скільки створено подій «ціна нижча за типову для сегмента». На відміну
    #: від `price_drops`, ці завжди належать саме цьому фільтру: твердження
    #: про ринок робиться для того, кому оголошення щойно надіслали.
    cheap_prices: int = 0
    #: Інтервал фільтра — база для бекофу при невдачі.
    interval_seconds: int = 0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "status": self.status.value}


class OlxSearcher(Protocol):
    """Те, що `FilterPoller` вимагає від клієнта OLX, — і не більше.

    Протокол потрібен рівно заради тестів: підставити сторінки видачі без
    мережі. Справжній `OlxClient` відповідає йому структурно, реєструвати
    нічого не треба.
    """

    @property
    def stats(self) -> OlxRequestStats:
        """Лічильники походів клієнта: запити, 403, ретраї.

        Прохід знімає з них два зрізи — до й після — і різницю кладе в
        `poll_runs`. Сам клієнт нічого не агрегує (`app/olx/client.py`).
        """
        ...

    def iter_search(
        self,
        params: FilterParams,
        *,
        should_continue: ShouldContinue,
        limit: int = ...,
        offset: int = ...,
        max_pages: int = ...,
    ) -> AsyncIterator[SearchPage]: ...


async def select_due_filter_ids(session: AsyncSession, *, limit: int) -> list[int]:
    """Фільтри, яким пора: активні, живого користувача, з простроченим інтервалом.

    Обидві умови на користувача — не для краси. Деактивований не отримує
    сповіщень (`docs/schema.md`), тож і ходити в OLX за його фільтрами немає
    сенсу. **Видалений (`deleted_at IS NOT NULL`) — тим більше**: інакше м'яке
    видалення виявилося б обіцянкою, а не фактом — людина «видалилася», а
    сервіс далі опитує за неї OLX і складає їй сповіщення в чергу.

    Порядок — від найдавніше перевірених (`NULL` першими): якщо задач більше,
    ніж стеля пачки, першими підуть ті, хто чекає найдовше.
    """
    due_at = Filter.last_checked_at + _ONE_SECOND * Filter.check_interval_seconds
    statement = (
        select(Filter.id)
        .join(User, User.id == Filter.user_id)
        .where(
            Filter.is_active.is_(True),
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            or_(Filter.last_checked_at.is_(None), due_at <= func.now()),
        )
        .order_by(Filter.last_checked_at.asc().nulls_first(), Filter.id)
        .limit(limit)
    )
    return list(await session.scalars(statement))


class FilterPoller:
    """Один прохід по одному фільтру.

    Захист від паралельного запуску (лок на `filter_id`) і глобальна межа
    одночасних запитів до OLX живуть у Celery-задачі — тут лише логіка. Так її
    можна ганяти в тестах проти справжньої БД, не піднімаючи ні Redis, ні
    брокера.
    """

    def __init__(
        self,
        session: AsyncSession,
        olx: OlxSearcher,
        source: ListingSource = ListingSource.OLX,
        *,
        record_runs: bool = True,
    ) -> None:
        self._session = session
        self._olx = olx
        #: Джерело, з яким працює цей поллер. Воно ж іде в ключ кожного запису
        #: і в усі вибірки «а чи бачили ми вже це оголошення» — див.
        #: `_is_known`. Дефолт — OLX, тож наявні виклики не змінилися.
        self._source = source
        #: Чи лишати по собі рядок у `poll_runs`.
        #:
        #: 🔴 **Єдиний випадок, коли `False`, — другий прохід другим джерелом**
        #: (`app/tasks/polling.py`, прапорець `AUTORIA_ENABLED`). Причина не в
        #: економії рядків, а в тому, що `poll_runs` **не має колонки джерела**:
        #: `poll_stats` рахує частку успішних по всій таблиці без розрізнення
        #: (`app/services/telemetry.py:346`), а з неї живе сторож
        #: `app/services/poll_health.py`, який на падінні частки пише адміну й
        #: світить `degraded` в `GET /health`. Тобто рядок від зламаного
        #: AUTO.RIA псував би вимір **першого** джерела й будив би чергового
        #: словами «частка успішних походів у OLX впала» — рівно те, чого
        #: критерій М10 забороняє (§2.5, «не зачепивши перше»).
        #:
        #: Ціна названа чесно: проходи другого джерела не видно в телеметрії
        #: взагалі. Знімається вона колонкою `poll_runs.source` і розрізом по
        #: ній у `poll_stats` — окрема робота, яку ця задача не замовляла
        #: (роадмап §2.5.2, крок 8).
        self._record_runs = record_runs
        self._listings = ListingStore(session, source)
        self._duplicates = DuplicateDetector(session)
        self._prices = PriceDropNotifier(session)
        self._cheap = CheapPriceNotifier(session)

    async def poll(self, filter_id: int) -> PollResult:
        """Прохід по фільтру — і рядок у `poll_runs` про те, як він минув.

        Телеметрія тут, а не в задачі, з того самого поділу, що й усе інше в
        цьому файлі: сервіс знає про сам похід і його підсумок, задача — про
        координацію (лок, слот, бекоф) і пише свої рядки сама.
        """
        started_at = datetime.now(UTC)
        before = self._olx.stats
        try:
            result = await self._poll(filter_id)
        except Exception as exc:
            # Несподіваний збій — теж похід, і саме він найдорожчий для вимірів:
            # без рядка систематична поламка виглядала б як «проходів не було»,
            # тобто стовідсотковий успіх. Виняток іде далі, гучно, як і раніше;
            # транзакція в цей момент може бути в стані abort, тому спершу
            # відкіт — і його власний збій не має підмінити собою причину.
            with suppress(SQLAlchemyError):
                await self._session.rollback()
            crashed = PollResult(
                filter_id=filter_id,
                status=PollStatus.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
            await self._record(crashed, started_at=started_at, stats=self._olx.stats.since(before))
            raise
        await self._record(result, started_at=started_at, stats=self._olx.stats.since(before))
        return result

    async def _poll(self, filter_id: int) -> PollResult:
        instance = await self._load(filter_id)
        if instance is None:
            logger.info("Фільтр %s вимкнений або не існує — не опитую", filter_id)
            return PollResult(filter_id=filter_id, status=PollStatus.SKIPPED)

        seeding = await self._is_seeding(instance)
        try:
            params = _search_params(instance)
        except ValidationError as exc:
            # Параметри лежать у JSONB і могли потрапити туди ще до чинної
            # схеми. Це не привід валити задачу — це привід не ходити в OLX.
            return await self._fail(instance, f"невалідні параметри фільтра: {exc}", seeding)

        try:
            pages, offers = await self._fetch(instance, params, seeding=seeding)
        except OlxBlockedError as exc:
            # 403 — окремий випадок: нас ріже WAF, і це стосується не одного
            # фільтра, а всього воркера.
            logger.error("Фільтр %s: OLX заблокував запит (403). %s", instance.id, exc)
            return await self._fail(instance, str(exc), seeding)
        except OlxError as exc:
            logger.warning("Фільтр %s: опитування не вдалося. %s", instance.id, exc)
            return await self._fail(instance, str(exc), seeding)

        # Шов між «сходили» і «записали»: усе, що зачепило виключне слово, для
        # цього фільтра не існує — і не доходить ні до `listings`, ні до
        # `filter_matches`.
        offers = self._drop_excluded(instance, offers)

        try:
            return await self._store(instance, offers, pages=pages, seeding=seeding)
        except SQLAlchemyError as exc:
            # Відповідь OLX неофіційна: одне оголошення з ціною в 10^15 або
            # несподіваним типом поля не має валити фільтр назавжди. Відкат —
            # обов'язковий, інакше транзакція лишиться в стані abort і мітку
            # перевірки не вдасться записати.
            logger.exception("Фільтр %s: не вдалося зберегти видачу", instance.id)
            await self._session.rollback()
            return await self._fail(instance, f"збій запису: {exc}", seeding)

    async def _record(
        self, result: PollResult, *, started_at: datetime, stats: OlxRequestStats
    ) -> None:
        """Слід проходу в `poll_runs`.

        Збій запису сюди не долітає: `record_poll_runs` пише попередження й
        повертає `False` — телеметрія не має права ламати похід
        (`app/services/poll_runs.py`).

        Прохід із `record_runs=False` не лишає рядка зовсім — чому саме, див.
        `self._record_runs` у конструкторі.
        """
        if not self._record_runs:
            return
        finished_at = datetime.now(UTC)
        await record_poll_runs(
            self._session,
            PollRun(
                filter_id=result.filter_id,
                # Значення збігаються за текстом; ширший тип БД знає ще й
                # `busy`, якого сервіс не повертає ніколи.
                status=PollRunStatus(result.status.value),
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=elapsed_ms(started_at, finished_at),
                seeding=result.seeding,
                pages=result.pages,
                offers=result.offers,
                listings_created=result.listings_created,
                listings_changed=result.listings_changed,
                matches=result.matches,
                notifications=result.notifications,
                duplicates=result.duplicates,
                suppressed=result.suppressed,
                price_drops=result.price_drops,
                interval_seconds=result.interval_seconds,
                requests=stats.requests,
                blocked=stats.blocked,
                retries=stats.retries,
                error=result.error,
            ),
        )

    # ─────────────────────────────── читання ───────────────────────────────

    async def _load(self, filter_id: int) -> Filter | None:
        """Активний фільтр активного, не видаленого користувача — або нічого.

        Умови ті самі, що в `select_due_filter_ids`, і повторені вони навмисно:
        між вибіркою й виконанням задачі минає час, за який людина цілком могла
        вимкнути фільтр або видалити акаунт. Перевірка тут — остання межа перед
        походом в OLX.
        """
        instance: Filter | None = await self._session.scalar(
            select(Filter)
            .join(User, User.id == Filter.user_id)
            .where(
                Filter.id == filter_id,
                Filter.is_active.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
        )
        return instance

    async def _is_seeding(self, instance: Filter) -> bool:
        """Чи це той самий тихий перший прохід (див. докстрінг модуля)."""
        if instance.last_checked_at is None:
            return True
        return not await self._has_matches(instance.id)

    async def _has_matches(self, filter_id: int) -> bool:
        """Чи фільтр знайшов бодай щось хоч колись.

        Саме «бодай щось», а не «скільки»: `LIMIT 1` без `count()` зупиняє
        сканування індексу на першому ж рядку.
        """
        return bool(
            await self._session.scalar(
                select(FilterMatch.id).where(FilterMatch.filter_id == filter_id).limit(1)
            )
        )

    async def _fetch(
        self, instance: Filter, params: FilterParams, *, seeding: bool
    ) -> tuple[int, list[Offer]]:
        """Прочитати видачу; повертає кількість сторінок і органічні оголошення.

        Догортання: поки **найстаріше** оголошення сторінки лишається невідомим
        цьому фільтру, читаємо наступну — це означає, що між опитуваннями
        стрічка встигла оновитися глибше, ніж на одну сторінку (§6.4). Стелі
        дві: кількість сторінок і власне обмеження OLX `offset ≤ 1000`
        (його тримає сам клієнт).

        На першому проході читається рівно одна сторінка: засіяння все одно
        нічого не надсилає, а платити за нього трьома запитами до чужого
        сервера немає за що.
        """
        max_pages = 1 if seeding else settings.olx_max_pages_per_poll
        offers: dict[int, Offer] = {}
        pages = 0

        async def more(page: SearchPage) -> bool:
            oldest = page.oldest_offer
            if oldest is None:
                return False
            if await self._is_known(instance.id, oldest.id):
                return False
            logger.debug(
                "Фільтр %s: найстаріше оголошення сторінки (%s) ще невідоме — читаю далі",
                instance.id,
                oldest.id,
            )
            return True

        async for page in self._olx.iter_search(
            params, should_continue=more, limit=MAX_LIMIT, offset=0, max_pages=max_pages
        ):
            pages += 1
            # `page.offers` — уже чиста органіка: промо-слоти модель відкидає
            # за індексами з `metadata.promoted` (§3.4).
            for offer in page.offers:
                offers.setdefault(offer.id, offer)

        return pages, list(offers.values())

    async def _is_known(self, filter_id: int, olx_id: int) -> bool:
        """Чи цей фільтр уже бачив оголошення з таким `olx_id` у цьому джерелі.

        Джерело в умові обов'язкове: `olx_id` унікальний лише в парі з ним
        (`uq_listings_source_olx_id`), тож без нього збіг чисел між OLX і
        AUTO.RIA видав би чуже оголошення за вже бачене.
        """
        return bool(
            await self._session.scalar(
                select(FilterMatch.id)
                .join(Listing, Listing.id == FilterMatch.listing_id)
                .where(
                    FilterMatch.filter_id == filter_id,
                    Listing.source == self._source,
                    Listing.olx_id == olx_id,
                )
                .limit(1)
            )
        )

    def _drop_excluded(self, instance: Filter, offers: Sequence[Offer]) -> list[Offer]:
        """Викинути з видачі те, що зачепило виключне слово цього фільтра.

        Синхронний метод серед асинхронних навмисно: у базу він не ходить —
        мінус-слова вже лежать у самому фільтрі, а порівняння суто текстове
        (`app/services/exclusions.py`).

        Лог тут не зайвий і не гучний: без нього людина бачила б у підсумку
        проходу менше оголошень, ніж їх було у видачі, без жодного пояснення —
        а «фільтр мовчить» це найгірший стан, який тільки може бути тихим.
        Пишемо лише коли справді щось відсіяли, і показуємо, яке саме слово
        спрацювало: найчастіша помилка — мінус-слово, ширше, ніж здавалося.
        """
        if not instance.exclude_words:
            return list(offers)

        kept: list[Offer] = []
        dropped: list[str] = []
        for offer in offers:
            word = matched_exclusion(instance.exclude_words, offer.title, offer.description)
            if word is None:
                kept.append(offer)
            else:
                dropped.append(f"{offer.id} («{word}»)")
        if dropped:
            logger.info(
                "Фільтр %s: відсіяно виключними словами %s з %s — %s",
                instance.id,
                len(dropped),
                len(offers),
                ", ".join(dropped),
            )
        return kept

    # ─────────────────────────────── запис ───────────────────────────────

    async def _store(
        self, instance: Filter, offers: Sequence[Offer], *, pages: int, seeding: bool
    ) -> PollResult:
        stored = await self._listings.save_many(offers)
        new_for_filter = await self._match(instance.id, stored)
        duplicates = await self._detect_duplicates(stored)

        notifications = 0
        suppressed = 0
        price_drops = 0
        cheap_prices = 0
        if new_for_filter and not seeding:
            fresh = [
                item
                for item in stored
                if item.listing_id in new_for_filter and _is_fresh(instance, item)
            ]
            worth_sending, seen = await self._drop_seen_duplicates(instance, fresh)
            notifications = await self._notify(instance, worth_sending)
            suppressed = len(seen)
            # Заглушений перепост, дешевший за надіслане, — не мовчання, а
            # подія «ціна впала»: єдиний виняток із п'ятого рубежу.
            price_drops = len(
                await self._prices.announce_cheaper_reposts(
                    filter_id=instance.id, user_id=instance.user_id, listing_ids=sorted(seen)
                )
            )
            # «Дешевше за типову для сегмента» — друге твердження про те саме
            # оголошення, а не заміна першому, тому тут той самий набір, що
            # щойно поїхав у `new_listing`. Заглушені перепости сюди не
            # потрапляють навмисно: про них цьому фільтру вже писали, і довідка
            # про ринок услід була б повідомленням нізвідки.
            cheap_prices = len(
                await self._cheap.announce(
                    filter_id=instance.id, user_id=instance.user_id, stored=worth_sending
                )
            )
        # Подешевшало щось із записаного? Це подія для всіх, кому це оголошення
        # надсилали, — і на засіянні теж: чужі фільтри його вже отримали.
        price_drops += await self._prices.announce(stored)

        _touch(instance, stored)
        await self._session.commit()

        # Сторож на зникнення часу публікації (§2.5.2, крок 7). Стоїть **після**
        # запису й коміту навмисно: усе, що прохід устиг зробити, — зроблено й
        # пораховано, і рядок у `poll_runs` несе справжні числа. Змінюється
        # рівно одне — статус, бо саме він вирішує, чи побачить це сторож
        # частки успішних (`app/services/poll_health.py`) і чи ввімкнеться
        # бекоф. Прохід, у якому картки є, а дат немає, — не успіх.
        undated = _undated_breakdown(stored)
        status = PollStatus.OK if undated is None else PollStatus.FAILED
        result = PollResult(
            filter_id=instance.id,
            status=status,
            error=undated,
            seeding=seeding,
            pages=pages,
            offers=len(stored),
            listings_created=sum(item.created for item in stored),
            listings_changed=sum(item.changed for item in stored),
            matches=len(new_for_filter),
            notifications=notifications,
            duplicates=duplicates,
            suppressed=suppressed,
            price_drops=price_drops,
            cheap_prices=cheap_prices,
            interval_seconds=instance.check_interval_seconds,
        )
        logger.info(
            "Фільтр %s «%s»: сторінок=%s, оголошень=%s, нових у базі=%s, зі змінами=%s, "
            "нових для фільтра=%s, перепостів=%s, сповіщень=%s (заглушено дублів=%s, "
            "подешевшало=%s, дешевше за типову=%s)%s",
            result.filter_id,
            instance.name,
            result.pages,
            result.offers,
            result.listings_created,
            result.listings_changed,
            result.matches,
            result.duplicates,
            result.notifications,
            result.suppressed,
            result.price_drops,
            result.cheap_prices,
            " (перший прохід — тихе засіяння)" if seeding else "",
        )
        if undated is not None:
            # Другий гучний бік того самого висновку. Він потрібен окремо, бо
            # `poll_runs.error` сьогодні **ніхто не читає** — ні звіт, ні
            # `/health`, ні повідомлення сторожа в Telegram (там числа, не
            # текст). Сторож приведе чергового до «частка успішних упала»; що
            # саме зламалося, він дізнається рівно з цього рядка.
            logger.error(
                "Фільтр %s «%s»: %s. Джерело — %s",
                instance.id,
                instance.name,
                undated,
                self._source.value,
            )
        return result

    async def _detect_duplicates(self, stored: Sequence[StoredListing]) -> int:
        """Позначити щойно створені оголошення, які виявилися перепостами.

        Тільки `created`: у вже відомих оголошень `duplicate_of_id` визначався
        тоді, коли вони з'явилися вперше, а якщо тоді ознак бракувало —
        перевірку повторить задача хешування, коли дорахує хеші фото.

        Рішення приймається за тим, що відомо **зараз**. Хешування фото завжди
        відстає від опитування (картинку ще треба завантажити), і чекати на
        нього означало б затримувати всі сповіщення заради ознаки, яка потрібна
        меншості оголошень. Краще пропустити дублікат, ніж запізнитися з усім.

        Збій пошуку не має валити прохід: оголошення вже збережені, збіги
        записані, і невдала дедуплікація — це щонайбільше зайве сповіщення.
        Тому savepoint: відкат не забирає з собою решту транзакції.
        """
        fresh_ids = [item.listing_id for item in stored if item.created]
        if not fresh_ids:
            return 0
        try:
            async with self._session.begin_nested():
                matches = await self._duplicates.resolve_many(fresh_ids)
        except SQLAlchemyError:
            logger.exception("Пошук дублікатів не вдався — прохід продовжується без нього")
            return 0
        return len(matches)

    async def _drop_seen_duplicates(
        self, instance: Filter, items: Sequence[StoredListing]
    ) -> tuple[list[StoredListing], set[int]]:
        """Відділити те, про чию групу дублікатів цьому фільтру вже сповіщали.

        Повертає пару «варте сповіщення» і «заглушене». Друге — не сміття:
        серед заглушених шукаються дешевші перепости, і саме вони отримають
        подію «ціна впала» замість мовчання (див. `_store`).

        `filter_matches` при цьому лишається записаним — його пише `_match`
        раніше й безумовно: збіг справді був, просто він не вартий повідомлення.
        """
        if not items:
            return [], set()
        try:
            seen = await self._duplicates.already_notified(
                instance.id, [item.listing_id for item in items]
            )
        except SQLAlchemyError:
            # Помилилися в бік сповіщення: зайве повідомлення дратує, мовчання
            # через збій — втрачає те, заради чого користувач прийшов.
            logger.exception("Перевірка дублікатів для фільтра %s не вдалася", instance.id)
            return list(items), set()
        if not seen:
            return list(items), set()
        logger.info(
            "Фільтр %s: %s оголошень — перепости вже надісланих, сповіщення не створюю",
            instance.id,
            len(seen),
        )
        return [item for item in items if item.listing_id not in seen], seen

    async def _match(self, filter_id: int, stored: Sequence[StoredListing]) -> set[int]:
        """Записати збіги; повертає id оголошень, нових **для цього фільтра**."""
        if not stored:
            return set()
        statement = (
            pg_insert(FilterMatch)
            .values([{"filter_id": filter_id, "listing_id": item.listing_id} for item in stored])
            .on_conflict_do_nothing(index_elements=[FilterMatch.filter_id, FilterMatch.listing_id])
            .returning(FilterMatch.listing_id)
        )
        return set(await self._session.scalars(statement))

    async def _notify(self, instance: Filter, items: Sequence[StoredListing]) -> int:
        """Поставити подію в чергу (`pending`) — по одній на оголошення.

        Створюється саме **подія** («фільтр знайшов оголошення»), а не факт
        доставки: куди її розвести, вирішує той, хто відправляє
        (`app/services/delivery.py`), і на момент постановки в чергу набір
        каналів користувача ще може змінитися.

        `ON CONFLICT DO NOTHING` — штатний захист від повторної відправки.
        Ключ конфлікту включає тип події та її `event_key`, але для
        `new_listing` ключ порожній, тож умова згортається рівно до
        «`(filter_id, listing_id)` вже є» — четвертий рубіж новизни
        недоторканий.

        `IntegrityError` навколо — другий рубіж: якщо унікальність спрацює
        інакше (наприклад, лок на фільтр устиг протухнути й два проходи
        зійшлися), це «вже сповіщали», а не збій. Вставка йде в savepoint, тож
        відкат не забирає з собою решту проходу.
        """
        if not items:
            return 0
        statement = (
            pg_insert(Notification)
            .values(
                [
                    {
                        "user_id": instance.user_id,
                        "filter_id": instance.id,
                        "listing_id": item.listing_id,
                        "type": NotificationType.NEW_LISTING,
                        "event_key": NEW_LISTING_EVENT_KEY,
                    }
                    for item in items
                ]
            )
            # `index_where` обов'язковий: `uq_notifications_event` став
            # **частковим** (`WHERE filter_id IS NOT NULL`), відколи джерелом
            # події може бути стеження, а не лише фільтр. Без повторення умови
            # PostgreSQL не впізнає індекс і падає з «no unique or exclusion
            # constraint matching the ON CONFLICT specification».
            .on_conflict_do_nothing(
                index_elements=[
                    Notification.filter_id,
                    Notification.listing_id,
                    Notification.type,
                    Notification.event_key,
                ],
                index_where=Notification.filter_id.isnot(None),
            )
            .returning(Notification.listing_id)
        )
        try:
            async with self._session.begin_nested():
                inserted = list(await self._session.scalars(statement))
        except IntegrityError:
            logger.info(
                "Фільтр %s: сповіщення про ці оголошення вже створені — другий раз не шлемо",
                instance.id,
            )
            return 0
        return len(inserted)

    async def _fail(self, instance: Filter, error: str, seeding: bool) -> PollResult:
        """Зафіксувати невдалу спробу: перевірка була, результату немає."""
        instance.last_checked_at = datetime.now(UTC)
        await self._session.commit()
        return PollResult(
            filter_id=instance.id,
            status=PollStatus.FAILED,
            seeding=seeding,
            interval_seconds=instance.check_interval_seconds,
            error=error,
        )


def _search_params(instance: Filter) -> FilterParams:
    """Параметри фільтра + сортування, потрібне саме для моніторингу.

    `sort_by` користувача тут перебивається навмисно: нас цікавить голова
    стрічки, а не найдешевше в категорії. На визначення новизни сортування не
    впливає (воно рахується за станом у нашій БД), але від нього залежить, чи
    побачимо ми свіже взагалі.
    """
    params = FilterParams.model_validate(instance.params)
    return params.model_copy(update={"sort_by": SortBy.CREATED_AT_DESC})


def _is_fresh(instance: Filter, item: StoredListing) -> bool:
    """Чи оголошення достатньо молоде, щоб сповіщати про нього цей фільтр.

    Друга відсічка новизни (§6.4). ⚠️ **Вік тут — не визначення новизни, а
    захист від піднять.** Новизна пофільтрова й живе в `filter_matches`; ця
    функція відповідає на інше питання — чи не є «щойно з'явилося у видачі»
    насправді старим оголошенням, яке продавець підняв. OLX у
    `sort_by=created_at:desc` сортує саме за часом підняття
    (`docs/olx-api/README.md`, §6.1), тож без цієї відсічки в голові видачі
    регулярно траплялися б підняття трирічної давнини.

    **Поріг — пофільтровий.** `filters.listing_max_age_days` порожня означає не
    «нуль» і не «вимкнено», а «як у всіх»: діє дефолт сервісу
    (`settings.listing_max_age_days`). Спільні три доби правильні для
    телефонів і неправильні для нерухомості й авто, де оголошення місячної
    давнини цілком може бути новиною для щойно заведеного фільтра — саме через
    це власник може поріг послабити, не змінюючи поведінки для решти.

    Без дати створення відповідь — «ні»: вік невідомий, а помилятися краще в
    бік мовчання. ⚠️ Ця відповідь **навмисно не пом'якшується** й ніколи не має
    пом'якшитись: «без дати — значить свіже» перетворило б тиху втрату на шквал
    фальшивих сповіщень, і жоден пофільтровий поріг цього не змінює. Ціна цього
    рішення — сліпота, і платить її не `_is_fresh`, а `_undated_breakdown`
    нижче: він робить видимою ситуацію, у якій мовчання цієї функції означає не
    «нема свіжого», а «джерело зламалось».
    """
    if item.published_at is None:
        return False
    max_age_days = (
        settings.listing_max_age_days
        if instance.listing_max_age_days is None
        else instance.listing_max_age_days
    )
    return item.published_at >= datetime.now(UTC) - timedelta(days=max_age_days)


def _undated_breakdown(stored: Sequence[StoredListing]) -> str | None:
    """Чи цей прохід — той самий злам розмітки; текст помилки, якщо так.

    🔴 **Перший ризик М10, названий роадмапом (§2.5.2, крок 7).** Час публікації
    береться з розмітки сторінки, а розмітка не є контрактом: у день, коли
    джерело перестане її віддавати, `_is_fresh` почне відповідати «ні» на
    **кожне** оголошення. Це не помилка, не виняток і не нуль у метриці — це
    прохід, який виглядає як цілком успішний із нулем нових. Продукт при цьому
    перестає сповіщати, і помітять це через тижні.

    **Уся суть тут — у розрізненні двох випадків, які ззовні однакові.**

    * *Стрічка порожня, або в ній немає нічого нового* — **нормальна робоча
      ситуація**. Так минає більшість проходів вночі й у вузьких фільтрах, і
      алерт на неї означав би шум щогодини, тобто вимкнений алерт. Тому порожній
      `stored` не є доказом **нічого** й повертає `None`.
    * *Картки є, а часу публікації немає в жодній* — **злам**. Джерело
      відповіло, розбір пройшов, оголошення записались — і всі вони мовчазні.
      Це рівно той редизайн, якого боїться §2.5.2, і на нього треба падати.

    Поріг — `POLL_UNDATED_SHARE_THRESHOLD` (дефолт `1.0`, тобто «в жодній»);
    чому саме одиниця, а не «більшість», — у самій настройці.

    Повертає `None`, коли скаржитись немає на що, і готовий текст помилки, коли
    є: він поїде в `PollResult.error` і в `poll_runs.error`, тобто рівно туди,
    де черговий шукає причину падіння.
    """
    if not stored:
        return None
    undated = sum(1 for item in stored if item.published_at is None)
    share = undated / len(stored)
    if share < settings.poll_undated_share_threshold:
        return None
    return (
        f"джерело віддало {len(stored)} оголошень, і в {undated} з них немає часу "
        f"публікації (частка {share:.0%} ≥ порогу "
        f"{settings.poll_undated_share_threshold:.0%}) — імовірно змінилася розмітка "
        f"джерела; поки цього часу немає, жодне оголошення не пройде відсічку "
        f"свіжості й сповіщень не буде"
    )


def _touch(instance: Filter, stored: Sequence[StoredListing]) -> None:
    """Оновити мітки фільтра після успішного проходу."""
    instance.last_checked_at = datetime.now(UTC)
    newest = max(
        (item.published_at for item in stored if item.published_at is not None), default=None
    )
    if newest is not None and (
        instance.last_seen_listing_at is None or newest > instance.last_seen_listing_at
    ):
        instance.last_seen_listing_at = newest
