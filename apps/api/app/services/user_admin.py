"""Адмінський погляд на чужі акаунти: перелік, агрегати й блокування.

Три речі, які об'єднує одне: **вони про чужий акаунт, і всі три мають бути
однаковими незалежно від того, хто їх покликав** — маршрут, майбутній CLI чи
задача. Тому вони тут, а не в тілі ендпоінта.

🔴 **Приватність тут — властивість сервісу, а не оформлення відповіді.**
Модератор має право знати, **скільки** в людини фільтрів і **яке
навантаження** вона створює, і не має права знати, **що саме** вона шукає.
Різниця між цими двома реченнями — це різниця між «підтримка бачить, чому
акаунт з'їдає квоту» і «підтримка читає чужі пошукові запити». Тому запити
цього модуля **не вибирають** ні `filters.name`, ні `filters.params`, ні
заголовків оголошень: вони повертають числа. Не «схема відповіді їх не
покаже», а «вони не виїжджають з бази» — схему змінить будь-хто, а `SELECT`
без колонки віддати її не може в принципі.

Перегляд самого вмісту в моделі доступу передбачений (`AdminAction
.USER_CONTENT_VIEWED` і вимога причини для нього), але це **інша дія й інший
маршрут**, якого поки немає. Змішувати її зі списком не можна: тоді кожен
перегляд списку був би переглядом вмісту, а вимога причини перетворилася б на
формальність.

🔴 **Друга наскрізна властивість — сталa кількість запитів.** Агрегати
рахуються **груповими** запитами по сторінці ідентифікаторів
(`WHERE user_id = ANY(:ids) GROUP BY user_id`), а не підзапитом на рядок.
Різниця не косметична: сторінка на 100 користувачів з п'ятьма агрегатами — це
або 6 запитів, або 501. Друге завалить базу рівно тоді, коли адміністратор
відкриє адмінку під час інциденту, тобто в найгіршу можливу мить. Закріплено
тестом, який лічить запити й доводить, що їх кількість **не залежить** від
розміру сторінки (`tests/test_admin_users.py`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from fastapi import status
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import APIError
from app.models import (
    Filter,
    FilterMatch,
    Listing,
    ListingWatch,
    Notification,
    NotificationChannel,
    PollRun,
    User,
    UserTotp,
)
from app.models.enums import ListingStatus, WatchStatus
from app.models.user import MODERATOR_ROLES, Role

logger = logging.getLogger(__name__)

#: Скільки акаунтів віддає сторінка переліку без явного `limit`.
DEFAULT_PAGE_SIZE: Final = 20

#: Стеля розміру сторінки. Та сама причина, що в `list_recent_actions()`
#: (`app/services/admin_audit.py`): без неї `limit=100000` перетворює перелік
#: користувачів на вивантаження таблиці одним запитом — з п'ятьма агрегатами
#: по кожному рядку.
MAX_PAGE_SIZE: Final = 100

#: Вікно, за яке рахуються «сповіщення за добу» й «навантаження за добу».
#:
#: Доба, а не «за весь час», бо питання, на яке відповідає перелік, — «хто
#: створює навантаження **зараз**». Акаунт, який рік тому зробив мільйон
#: запитів, а тепер спить, у списку винних бути не повинен.
LOAD_WINDOW: Final = timedelta(days=1)

#: Стани стеження, які ще коштують нам походів в OLX.
#:
#: `deleted` сюди не входить: відстрочка минула, воркер за таким стеженням не
#: ходить **ніколи** (див. `WatchStatus` в `app/models/enums.py`), тож рахувати
#: його «активним» означало б приписати людині навантаження, якого немає.
#: `gone` входить — оголошення ще перевіряється два тижні, раптом відновлять.
LIVE_WATCH_STATUSES: Final = (WatchStatus.ACTIVE, WatchStatus.GONE)


class BlockForbiddenError(APIError):
    """База для відмов у блокуванні — 403 з машиночитним кодом на причину.

    Форма запозичена з `RoleChangeForbiddenError` (`app/services/roles.py`), і
    міркування те саме: ці винятки бачить **адміністратор, який уже
    всередині**, тож ховати від нього причину відмови означало б лише зіпсувати
    налагодження. Межу як таку стереже `AdminRequiredError`, і вона мовчить.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "block_forbidden"
    message = "Це блокування виконати не можна"


class SelfBlockError(BlockForbiddenError):
    """Себе не блокують.

    Той самий дух, що `SelfRoleChangeError`, і та сама причина: дія
    незворотна **для того, хто її робить**. Заблокований адміністратор не може
    увійти (`AuthService.authenticate` кидає `InactiveUserError`), а отже й
    розблокувати себе — сервіс лишається без цього адміністратора до втручання
    в БД руками. Корисного випадку «заблокувати себе» не існує: хто хоче піти,
    видаляє акаунт (`DELETE /me`), і це зворотно.
    """

    code = "self_block"
    message = "Не можна заблокувати самого себе"


class ModeratorTargetError(BlockForbiddenError):
    """Модератор не блокує адміністрацію — ні суперадміна, ні колегу-модератора.

    🔴 **Нове правило хвилі 3, і воно про єдину реальну загрозу цієї ролі.**
    Модератор існує, щоб блокувати **користувачів**; якщо він може блокувати ще
    й модераторів із суперадмінами, то один модератор (свій, що помилився, або
    чужий, що зайшов украденим токеном) знімає з сервісу всю адміністрацію за
    стільки запитів, скільки в ній людей. Ролі при цьому лишаються на місці —
    і саме тому це не ловиться правилом «останнього суперадміна не
    розжалувати» з `roles.py`: там дивляться на `users.role`, а тут не змінюється
    жодна роль, лише `is_active`. Дві різні колонки, дві різні перевірки.

    Симетрії з `roles.py` тут навмисно немає: **суперадмін блокувати колег
    може** (крім себе). Заборонити йому означало б захищати сервіс від людини,
    яка й так має право змінити колезі роль на `user` і заблокувати вже його —
    тобто отримати той самий результат двома запитами замість одного.
    Обмеження, яке обходиться зайвим кроком, не є обмеженням; воно лише робить
    журнал менш читабельним, розмазуючи одну дію на дві.
    """

    code = "moderator_cannot_block_admin"
    message = "Модератор не може заблокувати адміністратора"


@dataclass(frozen=True, slots=True)
class UserLoad:
    """Навантаження, яке акаунт створив за добу. Тільки числа.

    Окремий об'єкт, а не чотири поля поруч з іншими, бо це один вимір з двома
    складниками: **проходи** (скільки разів воркер брався за фільтри цієї
    людини) і **запити** (скільки з цього вийшло походів у чужий API). Друге —
    те, чим ми ризикуємо перед OLX, і саме воно цікаве, коли шукають, хто з'їв
    квоту.
    """

    #: Скільки проходів опитування зроблено за фільтрами цієї людини за добу.
    poll_runs: int = 0
    #: Скільки HTTP-запитів до OLX ці проходи коштували (`PollRun.requests`).
    olx_requests: int = 0


@dataclass(frozen=True, slots=True)
class UserAggregates:
    """Числа по одному акаунту — рівно те, що адміністратор має право бачити.

    Дефолти нульові навмисно: групові запити повертають рядок лише для тих
    користувачів, у кого щось є, і акаунт без жодного фільтра просто не
    з'явиться у відповіді на `GROUP BY`. Нуль — це правильна відповідь для
    нього, а не відсутність даних, тож збирати його з `None` було б зайвою
    роботою на кожному місці читання.
    """

    active_filters: int = 0
    active_watches: int = 0
    #: Скільки різних оголошень зараз «у роботі»: знайдені **активними**
    #: фільтрами цієї людини. Саме різних — одне оголошення легко підходить під
    #: два її фільтри, і рахувати його двічі означало б завищувати число тим,
    #: у кого фільтри перетинаються.
    listings_in_progress: int = 0
    #: Сповіщення, створені за добу (`LOAD_WINDOW`).
    notifications_last_day: int = 0
    load: UserLoad = field(default_factory=UserLoad)


@dataclass(frozen=True, slots=True)
class UserCardExtras:
    """Те, що є лише в картці одного акаунта, а в переліку не рахується.

    Розділення не косметичне: `mfa_enabled` і кількість каналів — це ще два
    групові запити, і в переліку вони коштували б по запиту на сторінку заради
    двох чисел, які в списку нема куди подіти. У картці ж рядок один, і питання
    «чому ця людина не отримує сповіщень» без кількості каналів не відповідається.
    """

    #: Чи підтверджено другий фактор (`user_totp.confirmed_at IS NOT NULL`).
    #: Саме прапорець: ні секрета, ні кодів відновлення звідси не виїжджає.
    mfa_enabled: bool = False
    #: Скільки в людини **увімкнених** каналів сповіщень. Без конфігурації:
    #: у ній лежать чужі адреси й токени вебхуків.
    active_channels: int = 0


@dataclass(frozen=True, slots=True)
class UserRow:
    """Рядок переліку: сам акаунт плюс його числа."""

    user: User
    aggregates: UserAggregates


@dataclass(frozen=True, slots=True)
class UserPage:
    """Сторінка переліку. Конверт із `total`, за наскрізною конвенцією проєкту."""

    items: Sequence[UserRow]
    total: int
    limit: int
    offset: int


def ensure_can_block(*, actor: User, target: User) -> None:
    """Чи має право цей адміністратор заблокувати цього користувача.

    Дві заборони й обидві — про втрату керування, а не про ввічливість.

    Порядок перевірок такий, що дешевша й важливіша йде першою: «не собі»
    стосується обох ролей і не потребує нічого, крім двох ідентифікаторів,
    а «модератор не чіпає адміністрацію» звужує вже лише модератора.

    🔴 **Функція навмисно не питає, у який бік іде зміна.** Розблокування
    ходить через ту саму перевірку, що й блокування, і це не недогляд:
    модератор, який може **роз**блокувати суперадміна, теж міняє склад
    адміністрації — просто в інший бік, — а «зняти чуже блокування» цілком може
    бути тим, заради чого чужий токен і брали. Симетрична перевірка на обидва
    напрямки дешевша за розбір напрямку й не лишає щілини; ціна — модератор не
    може виправити власну помилку щодо адміністратора, і це правильно: таку
    помилку виправляє суперадмін.

    ⚠️ **Перевірки «чи це взагалі адміністратор» тут немає** — її вже зробила
    залежність `ModeratorUser` (`app/api/deps.py`), і дублювати її означало б
    завести другий гейт, який колись розійдеться з першим. Сервіс перевіряє
    рівно те, чого гейт не знає: **стосунки** діяча й цілі.
    """
    if actor.id == target.id:
        raise SelfBlockError

    # Належність до переліку, а не порівняння ролей: `Role` — `StrEnum`, і
    # будь-яке `>=` порівняло б значення лексикографічно ('user' > 'superadmin'
    # — правда). Наскрізне правило проєкту, закріплене `tests/test_roles.py`.
    actor_is_superadmin = actor.role == Role.SUPERADMIN.value
    target_is_admin = target.role in MODERATOR_ROLES
    if target_is_admin and not actor_is_superadmin:
        raise ModeratorTargetError


def set_blocked(*, actor: User, target: User, blocked: bool) -> bool:
    """Заблокувати або розблокувати акаунт. Повертає, чи стан **змінився**.

    🔴 **`commit()` тут немає — те саме правило, що в `change_role()`.**
    Викликач мусить покласти зміну `is_active` і слід у журналі в одну
    транзакцію, інакше можлива заблокована людина без запису про те, хто і
    навіщо її заблокував.

    Повертається не новий стан, а **факт зміни**: маршрут за ним вирішує,
    чи писати рядок у журнал. Повторне блокування вже заблокованого — успіх
    (маршрут описує бажаний стан), але другого однакового рядка в журналі бути
    не повинно: історія має відповідати на «коли це сталося», а не «скільки
    разів натиснули кнопку».

    Права перевіряє `ensure_can_block()`, і навмисно **не** ця функція:
    так само, як `change_role()` не питає, чи є в діяча токен. Кожна перевірка
    в одному місці.
    """
    if target.is_active is not blocked:
        return False

    target.is_active = not blocked
    logger.info(
        "Акаунт %s %s (адміністратор %s)",
        target.id,
        "заблоковано" if blocked else "розблоковано",
        actor.id,
    )
    return True


def _window_start(now: datetime | None = None) -> datetime:
    """Початок доби навантаження. `now` — щоб тести не залежали від годинника."""
    return (now or datetime.now(UTC)) - LOAD_WINDOW


def _users_query(
    *,
    email: str | None = None,
    role: Role | None = None,
    plan: str | None = None,
    is_active: bool | None = None,
) -> Select[tuple[int]]:
    """Спільний `WHERE` для сторінки й для лічильника — щоб вони не розійшлися.

    Повертає запит по `User.id`, а не по `User`: сторінка добере самі рядки
    окремо, а лічильник обгорне це в `COUNT`. Одна декларація фільтрів на два
    сценарії — рівно щоб `total` завжди відповідав тому, що видно в `items`.
    """
    query = select(User.id)
    if email:
        # `ilike` з екранованим підрядком: `%` і `_` в чужому вводі — це
        # шаблон, а не літерал, і без екранування пошук за `a_b` мовчки
        # перетворився б на «a, будь-що, b». Зайвим його не назвеш: пошту з
        # підкресленням має хтось із кожної сотні.
        pattern = email.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(User.email.ilike(f"%{pattern}%", escape="\\"))
    if role is not None:
        query = query.where(User.role == role.value)
    if plan is not None:
        query = query.where(User.plan == plan)
    if is_active is not None:
        query = query.where(User.is_active.is_(is_active))
    return query


async def _aggregate_map(session: AsyncSession, query: Select[tuple[int, int]]) -> dict[int, int]:
    """`SELECT user_id, число ... GROUP BY user_id` → словник. Один запит.

    Спільна обгортка на всі лічильники сторінки: кожен з них — це один груповий
    запит по вже відомому набору ідентифікаторів, і різниця між ними лише в
    тому, що саме рахують. Виносити її окремо варто рівно тому, що інакше
    п'ять однакових `{row.user_id: row.value for row in ...}` рано чи пізно
    розійдуться в дрібниці.
    """
    return {int(user_id): int(value) for user_id, value in (await session.execute(query)).all()}


async def _collect_aggregates(
    session: AsyncSession, user_ids: Sequence[int], *, now: datetime | None = None
) -> dict[int, UserAggregates]:
    """Числа по сторінці акаунтів. **П'ять запитів на сторінку, а не на рядок.**

    🔴 Це і є анти-N+1 усього переліку. Кожен агрегат — окремий груповий запит
    `WHERE user_id = ANY(:ids) GROUP BY user_id`, тобто кількість запитів
    залежить лише від **кількості агрегатів** і ніяк — від розміру сторінки.
    Альтернатива у вигляді п'яти корельованих підзапитів в одному `SELECT`
    дала б один запит замість п'яти, але кожен з них планувальник виконував би
    **на рядок**: один запит з такою самою складністю всередині — це не
    оптимізація, а її маскування від тесту, який лічить запити.

    Порожня сторінка коротко замикається: `= ANY('{}')` — це п'ять походів у
    базу за гарантовано порожнім результатом.
    """
    if not user_ids:
        return {}

    ids = list(user_ids)
    since = _window_start(now)

    active_filters = await _aggregate_map(
        session,
        select(Filter.user_id, func.count())
        .where(Filter.user_id.in_(ids), Filter.is_active.is_(True))
        .group_by(Filter.user_id),
    )
    active_watches = await _aggregate_map(
        session,
        select(ListingWatch.user_id, func.count())
        .where(
            ListingWatch.user_id.in_(ids),
            ListingWatch.is_active.is_(True),
            ListingWatch.status.in_(LIVE_WATCH_STATUSES),
        )
        .group_by(ListingWatch.user_id),
    )
    # «Оголошення в роботі» = різні **живі** оголошення, знайдені **активними**
    # фільтрами цієї людини.
    #
    # Три уточнення, і кожне міняє число:
    #   • `DISTINCT` — `filter_matches` унікальна по (фільтр, оголошення), а не
    #     по (користувач, оголошення), тож одне оголошення під двома її
    #     фільтрами дало б два рядки;
    #   • тільки активні фільтри — вимкнений фільтр більше нічого не знаходить,
    #     і його давні знахідки не є «роботою»;
    #   • тільки `status = 'active'` — зняте чи заархівоване оголошення в роботі
    #     не перебуває. Без цієї умови число росло б **назавжди**: рядки в
    #     `filter_matches` не зникають, і акаунт річної давнини мав би десятки
    #     тисяч «у роботі» при трьох живих. Тобто це не косметика — без неї
    #     колонка відповідала б на інше питання, ніж її назва.
    listings_in_progress = await _aggregate_map(
        session,
        select(Filter.user_id, func.count(func.distinct(FilterMatch.listing_id)))
        .join(FilterMatch, FilterMatch.filter_id == Filter.id)
        .join(Listing, Listing.id == FilterMatch.listing_id)
        .where(
            Filter.user_id.in_(ids),
            Filter.is_active.is_(True),
            Listing.status == ListingStatus.ACTIVE,
        )
        .group_by(Filter.user_id),
    )
    notifications = await _aggregate_map(
        session,
        select(Notification.user_id, func.count())
        .where(Notification.user_id.in_(ids), Notification.created_at >= since)
        .group_by(Notification.user_id),
    )
    # Навантаження: `poll_runs` не має `user_id`, зв'язок іде через фільтр.
    # Проходи з `filter_id IS NULL` (загальні, не чиїсь) відсікає сам `JOIN`.
    # `coalesce` на суму — бо `SUM` по групі без рядків це `NULL`, а не 0;
    # групи без рядків тут не буває, але `NULL` у `requests` окремого проходу
    # цілком можливий у майбутньому, і мовчазний `None` зламав би `int()`.
    load_rows = (
        await session.execute(
            select(
                Filter.user_id,
                func.count(),
                func.coalesce(func.sum(PollRun.requests), 0),
            )
            .join(PollRun, PollRun.filter_id == Filter.id)
            .where(Filter.user_id.in_(ids), PollRun.started_at >= since)
            .group_by(Filter.user_id)
        )
    ).all()
    load = {
        int(user_id): UserLoad(poll_runs=int(runs), olx_requests=int(requests))
        for user_id, runs, requests in load_rows
    }

    return {
        user_id: UserAggregates(
            active_filters=active_filters.get(user_id, 0),
            active_watches=active_watches.get(user_id, 0),
            listings_in_progress=listings_in_progress.get(user_id, 0),
            notifications_last_day=notifications.get(user_id, 0),
            load=load.get(user_id, UserLoad()),
        )
        for user_id in ids
    }


async def list_users(
    session: AsyncSession,
    *,
    email: str | None = None,
    role: Role | None = None,
    plan: str | None = None,
    is_active: bool | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
    now: datetime | None = None,
) -> UserPage:
    """Сторінка акаунтів з агрегатами. Сім запитів незалежно від розміру сторінки.

    Порядок — `id DESC`, тобто найновіші зверху, і другого ключа не потрібно:
    `id` унікальний, тож порядок визначений повністю. Сортувати за
    `created_at`, як у журналі, тут було б гірше — мітка не унікальна, і
    сторінки могли б перетинатися; `id` монотонно зростає разом із нею й дає
    те саме «найновіші згори» без другого ключа. Сталість порядку — не
    прикраса: без неї гортання пропускає рядки, і саме це перевіряє тест.

    Стеля `limit` тут, а не лише в схемі маршруту, з тієї ж причини, з якої
    вона є в `list_recent_actions()`: сервіс кличуть і не з HTTP, а
    `limit=100000` з CLI має так само впертися в стелю, а не вивантажити
    таблицю з п'ятьма агрегатами по кожному рядку.

    `now` пробрасується наскрізь заради тестів навантаження: інакше «за добу»
    залежало б від годинника машини, і тест на межі вікна був би флаком.
    """
    capped = min(max(limit, 1), MAX_PAGE_SIZE)
    safe_offset = max(offset, 0)
    base = _users_query(email=email, role=role, plan=plan, is_active=is_active)

    total = int(await session.scalar(select(func.count()).select_from(base.subquery())) or 0)

    page = (
        await session.scalars(
            select(User)
            .where(User.id.in_(base))
            .order_by(User.id.desc())
            .limit(capped)
            .offset(safe_offset)
        )
    ).all()

    aggregates = await _collect_aggregates(session, [user.id for user in page], now=now)
    return UserPage(
        items=[UserRow(user=user, aggregates=aggregates[user.id]) for user in page],
        total=total,
        limit=capped,
        offset=safe_offset,
    )


async def get_user_aggregates(
    session: AsyncSession, user: User, *, now: datetime | None = None
) -> UserAggregates:
    """Ті самі числа, що в переліку, але для одного акаунта.

    Свідомо перевикористовує `_collect_aggregates()` зі сторінкою на один
    ідентифікатор, а не має власних запитів. Ціна — кілька зайвих `= ANY`
    з одним елементом; вигода — картка й рядок переліку **не можуть** показати
    різні числа для того самого акаунта, бо рахує їх один і той самий код.
    Розійшлися б вони обов'язково: правило «активним вважається `active` або
    `gone`» живе в одному місці рівно доти, доки місце одне.
    """
    return (await _collect_aggregates(session, [user.id], now=now))[user.id]


async def get_user_card_extras(session: AsyncSession, user: User) -> UserCardExtras:
    """Два числа, які є тільки в картці: другий фактор і канали.

    2FA — це `confirmed_at IS NOT NULL`, і саме `confirmed_at`, а не наявність
    рядка: `user_totp` з'являється в мить, коли людина відкрила QR, і до
    введення першого коду другого фактора в неї ще немає. Рахувати такий рядок
    за ввімкнену 2FA означало б показати адміністраторові захист, якого немає —
    тобто збрехати рівно в тому полі, заради якого картку й відкривають.
    Та сама умова, що в `MfaService.is_enabled()`.
    """
    mfa_enabled = bool(
        await session.scalar(
            select(func.count())
            .select_from(UserTotp)
            .where(UserTotp.user_id == user.id, UserTotp.confirmed_at.is_not(None))
        )
    )
    channels = int(
        await session.scalar(
            select(func.count())
            .select_from(NotificationChannel)
            .where(
                NotificationChannel.user_id == user.id,
                NotificationChannel.is_active.is_(True),
            )
        )
        or 0
    )
    return UserCardExtras(mfa_enabled=mfa_enabled, active_channels=channels)
