"""Журнал подій автентифікації: запис, читання за вікном, прибирання.

Єдиний вхід у таблицю `auth_events`. Маршрути `/auth/*` передають сюди запит і
те, що вони знають про подію, — і більше нічого не мусять знати: ні про стелю
довжини user-agent, ні про те, звідки береться IP, ні про те, що збій запису
тут нікого не валить.

🔴 **ГОЛОВНЕ РІШЕННЯ МОДУЛЯ, І ВОНО ПРОТИЛЕЖНЕ ДО `admin_audit.py`.**

Журнал адміністративних дій пишеться **в ту саму транзакцію**, що й сама дія:
там вимога «дії без сліду не буває», і за неї свідомо заплачено тим, що збій
запису журналу відкочує саму дію. Незапротокольованої адміністративної дії не
повинно існувати — краще відмовити в ній, ніж виконати мовчки.

**Тут так робити не можна, і це не недогляд, а протилежна вимога.** Ці рядки —
телеметрія, а не підзвітність: вони живлять скоринг, який шукає зловживання, а
не доводять чиюсь правоту. Ціна дірки у вимірах — трохи слабший детект; ціна
жорсткого зв'язку — впала вставка в `auth_events` (мертве з'єднання, повна
таблиця, битий FK) валить **логін і реєстрацію всім**. Тобто, ставлячи журнал
антифроду в одну транзакцію з входом, ми власними руками замінили б антифрод
на відмову в обслуговуванні: сервіс лягав би від того, що зламався компонент,
який мав захищати його від того, щоб він ліг.

Тому тут **fail-open**: усе, що може піти не так, лишається всередині
`record_auth_event()`, назовні йде `False` і `logger.warning`. Зразок — не
`admin_audit.py`, а `app/services/poll_runs.py` (`record_poll_runs`), і те саме
правило вже діє в сусідніх місцях цього ж маршруту: лист підтвердження при
реєстрації (`send_verification_quietly`) і обмеження частоти при недоступному
Redis (`app/core/rate_limit.py`) теж не валять головний сценарій.

⚠️ **Наступному читачеві:** якщо здається, що записові тут бракує суворості
`admin_audit.py`, — це те саме, що здавалося й авторові, і відповідь вище.
Перш ніж «лагодити», згадайте, що станеться з логіном, коли `auth_events`
переповнить диск.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import client_ip
from app.models import AuthEvent, AuthEventType
from app.models.auth_event import USER_AGENT_MAX_LENGTH

logger = logging.getLogger(__name__)


def _clean_user_agent(raw: str | None) -> str | None:
    """UA, обрізаний до стелі; порожній і з самих пробілів — це `None`.

    Обрізає **сервіс, до запису**, а не БД помилкою про задовгий рядок. Це
    чужий ввід із заголовка, і кілобайтний `User-Agent` — не аварія, а звичайна
    поведінка того, хто нас і цікавить: подія від нього мусить записатися, а не
    зникнути разом із винятком (див. `USER_AGENT_MAX_LENGTH`).

    Порожній рядок зводиться до `NULL` з тієї ж причини, що й у
    `_clean_reason()` (`app/services/admin_audit.py`): `""` і відсутній
    заголовок — це той самий факт «UA не надіслали», і два різні представлення
    одного факту розійшлися б у першому ж `GROUP BY`.
    """
    if raw is None:
        return None
    cleaned = raw.strip()[:USER_AGENT_MAX_LENGTH]
    return cleaned or None


async def record_auth_event(
    session: AsyncSession,
    request: Request,
    event_type: AuthEventType,
    *,
    user_id: int | None = None,
    email: str | None = None,
) -> bool:
    """Записати подію входу. `False` — не вдалося, і це **не привід падати**.

    Комітить сама (на відміну від `record_admin_action()`), і причина — у
    докстрінгу модуля: подія має пережити те, що станеться із запитом далі.
    Невдалий вхід закінчується винятком, після якого транзакцію маршруту ніхто
    не комітить, — рядок, покладений у сесію без коміту, просто зник би, і з
    журналу випало б рівно те, заради чого він є.

    🔴 **Вставка йде в savepoint (`begin_nested`), і без цього fail-open був би
    несправжнім.** Наївний варіант — `add()` + `commit()` + `rollback()` у
    `except` — рятує від винятку, але не від наслідків: `rollback()` відкочує
    транзакцію викликача цілком і **прострочує (`expire`) всі його об'єкти**.
    Маршрут, який після цього торкнеться `user.id`, отримає ліниве
    довантаження по щойно відкоченій сесії — тобто впаде, і впаде вже не в
    журналі, а в `issue_tokens()`. Тихий збій телеметрії перетворився б на
    гучну 500 у логіні: рівно те, чого весь цей модуль і уникає.

    Savepoint робить збій справді локальним: відкочується лише вставка події,
    зовнішня транзакція лишається живою, а об'єкти викликача — незайманими.
    `commit()` після нього потрібен усе одно (savepoint сам по собі нічого не
    фіксує), але виконується вже над чистою транзакцією.

    ⚠️ **Ловиться `Exception`, а не `SQLAlchemyError`, і це свідомо ширше, ніж
    у `record_poll_runs()`.** Там викликач — фонова задача, і зайва суворість
    коштує щонайбільше впалого проходу; тут викликач — вхід у сервіс, і будь-яка
    несподіванка нижче по стеку (обірваний пул, помилка драйвера, збій кодування
    в чужому заголовку) не має права перетворитися на відмову в автентифікації.
    Вужчий `except` означав би, що fail-open діє рівно для тих збоїв, які автор
    зумів передбачити, — тобто саме там, де він і не потрібен.

    IP і user-agent беруться **тільки із запиту** і тільки тут: `client_ip()` —
    єдине джерело адреси в проєкті (воно свідомо не розбирає `X-Forwarded-For`,
    див. `app/core/rate_limit.py`), а UA обрізається до стелі перед записом.
    Викликач не передає ні того, ні того — інакше два маршрути з часом почали б
    брати їх по-різному.
    """
    try:
        event = AuthEvent(
            event_type=event_type,
            user_id=user_id,
            email=email,
            ip=client_ip(request),
            user_agent=_clean_user_agent(request.headers.get("user-agent")),
        )
        async with session.begin_nested():
            session.add(event)
        await session.commit()
    except Exception:
        logger.warning(
            "Не вдалося записати подію автентифікації (%s, user_id=%s)",
            event_type.value,
            user_id,
            exc_info=True,
        )
        # 🔴 **Тут навмисно немає `session.rollback()`, і це не забута строчка.**
        # Вихід із `begin_nested()` по винятку вже відкотив savepoint — тобто
        # рівно те, що встигло зіпсуватися, — і зовнішня транзакція лишилася
        # робочою. Додати сюди `rollback()` (як робить `record_poll_runs()`,
        # у якого savepoint-а немає) означало б відкотити транзакцію викликача
        # цілком і **прострочити всі його об'єкти**: маршрут, який на
        # наступному рядку читає `user.id`, отримав би ліниве довантаження по
        # відкоченій сесії й впав би вже в `issue_tokens()`. Тихий збій
        # телеметрії перетворився б на 500 у логіні — рівно те, чого весь цей
        # модуль і уникає, і саме це ловить
        # `test_a_broken_event_write_does_not_break_login`.
        #
        # Сесію по собі не прибираємо ще й тому, що вона не наша: її межами
        # володіє запит (`get_session`), і він же її закриє.
        return False
    return True


# ─────────────────────────── читання (для скорингу) ───────────────────────────
# Хелпери нижче нічого не вирішують — вони лише дістають вікно подій у тому
# вигляді, у якому його чекає наступний крок хвилі (скоринг і
# `GET /admin/suspicious`). Поріг «скільки це багато» живе там, а не тут:
# сервіс запису не має думок про те, що є фродом.


def _window_start(*, window: timedelta, now: datetime | None = None) -> datetime:
    """Ліва межа вікна. Винесена, щоб усі читальні хелпери міряли час однаково."""
    return (now or datetime.now(UTC)) - window


async def events_from_ip(
    session: AsyncSession,
    ip: str,
    *,
    window: timedelta,
    event_type: AuthEventType | None = None,
    now: datetime | None = None,
) -> Sequence[AuthEvent]:
    """Усі події з однієї адреси за вікно, найдавніші спершу.

    Головний запит скорингу; ходить за `ix_auth_events_ip_created_at`, і
    порядок умов тут збігається з порядком колонок індексу не випадково.

    Сортування **зростаюче**, на відміну від `admin_audit.list_user_history()`:
    там сторінка для людини («найсвіжіше згори»), тут — послідовність подій, у
    якій шукають щільність, а її читають за часом уперед.
    """
    query = select(AuthEvent).where(
        AuthEvent.ip == ip,
        AuthEvent.created_at >= _window_start(window=window, now=now),
    )
    if event_type is not None:
        query = query.where(AuthEvent.event_type == event_type)
    return (await session.scalars(query.order_by(AuthEvent.created_at, AuthEvent.id))).all()


async def events_for_user(
    session: AsyncSession,
    user_id: int,
    *,
    window: timedelta,
    now: datetime | None = None,
) -> Sequence[AuthEvent]:
    """Усі події одного акаунта за вікно — «з яких адрес сюди входили».

    Ходить за `ix_auth_events_user_id_created_at`. Рядки з `user_id IS NULL`
    сюди не потрапляють за визначенням: подія на неіснуючий email не належить
    жодному акаунту, і шукають її за адресою (`events_from_ip`), а не за
    користувачем.
    """
    query = (
        select(AuthEvent)
        .where(
            AuthEvent.user_id == user_id,
            AuthEvent.created_at >= _window_start(window=window, now=now),
        )
        .order_by(AuthEvent.created_at, AuthEvent.id)
    )
    return (await session.scalars(query)).all()


async def count_events(
    session: AsyncSession,
    *,
    event_type: AuthEventType,
    window: timedelta,
    ip: str | None = None,
    now: datetime | None = None,
) -> int:
    """Скільки подій одного типу сталося за вікно (за потреби — з однієї адреси).

    Саме та форма, у якій скорингу потрібні обидва сценарії власника:
    `count_events(..., REGISTER, window=1 доба, ip=…)` — мультиакаунтинг,
    `count_events(..., LOGIN_FAILED, window=1 хвилина, ip=…)` — перебір.
    Без `ip` — та сама цифра по всьому сервісу, тобто фон, відносно якого
    цифра по адресі взагалі щось означає.

    `count()` у БД, а не `len()` над вибіркою: скоринг питає число, і тягти
    заради нього десятки тисяч рядків у застосунок означало б платити пам'яттю
    за те, що індекс віддає й так.
    """
    query = (
        select(func.count())
        .select_from(AuthEvent)
        .where(
            AuthEvent.event_type == event_type,
            AuthEvent.created_at >= _window_start(window=window, now=now),
        )
    )
    if ip is not None:
        query = query.where(AuthEvent.ip == ip)
    return int(await session.scalar(query) or 0)


async def purge_old_auth_events(
    session: AsyncSession, *, retention_days: int | None = None, now: datetime | None = None
) -> int:
    """Прибрати події, старші за строк зберігання. Повертає, скільки видалено.

    Форма та сама, що в `purge_admin_audit_log()` і `purge_poll_runs()`, — один
    `DELETE` за індексом (`ix_auth_events_created_at`), щоденний ритм, — а
    **строк утричі коротший за журнал адміністративних дій**: 90 днів проти
    365. Різниця не в обережності, а в тому, чиї це дані.

    У `admin_audit_log` лежать дії адміністрації, і питання до них приходять із
    затримкою — скарга, перевірка, розбір інциденту, який помітили не одразу.
    Тут лежать **IP користувачів**, тобто персональні дані людей, які нічого не
    зробили. Фрод-патерн живе днями, у крайньому разі тижнями; жоден агрегат
    скорингу не дивиться далі, ніж на кілька тижнів назад. Тримати сирі адреси
    довше, ніж вони потрібні для детекту, — це ризик без користі, і саме цей
    строк є компенсацією за рішення зберігати IP не хешем (див. докстрінг
    `app/models/auth_event.py`).
    """
    days = settings.auth_event_retention_days if retention_days is None else retention_days
    if days <= 0:
        # Те саме рішення, що в `purge_poll_runs` і `purge_admin_audit_log`:
        # нуль у конфізі — це майже напевно помилка, і тлумачити її як
        # «стерти журнал цілком» не можна.
        logger.warning("AUTH_EVENT_RETENTION_DAYS=%s — прибирання пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    stale = select(func.count()).select_from(AuthEvent).where(AuthEvent.created_at < cutoff)
    purged = int(await session.scalar(stale) or 0)
    if not purged:
        return 0

    await session.execute(delete(AuthEvent).where(AuthEvent.created_at < cutoff))
    await session.commit()
    logger.info("Прибрано подій автентифікації: %s (старші за %s днів)", purged, days)
    return purged
