"""Журнал адміністративних дій: запис, читання, прибирання.

Єдиний вхід у таблицю `admin_audit_log`. Прямий `session.add(AdminAuditLog(...))`
з маршруту технічно можливий, але означав би, що правило «блокування без
причини не буває» діє рівно доти, доки про нього пам'ятає автор наступного
маршруту. Тому копії пошти й ролі знімає сервіс, і він же перевіряє причину:
викликач передає діяча, дію й ціль — і більше нічого знати не мусить.

🔴 **Запис іде в ту саму транзакцію, що й сама дія, — `commit()` тут немає.**
Це протилежність тому, що робить `logger.info` у `app/api/routes/admin.py`, і
різниця навмисна.

Той рядок пишеться **після** коміту, і для лога це правильно: лог розповідає
про те, що вже сталося, і запис про зміну, якої не було (коміт упав, а рядок
уже в файлі), був би гіршим за його відсутність. Ціна такого порядку — вікно,
у якому дія сталася, а сліду ще немає: якщо процес помре між `commit()` і
`logger.info`, зміна лишиться в базі назавжди, а рядок не з'явиться ніколи.
Для файлового лога це прийнятно — він і так не є доказом.

Для журналу підзвітності — ні. Тут вимога зворотна: **дії без сліду не буває**.
Тому запис лягає в ту саму транзакцію, і в неї ж комітиться викликачем. Обидва
напрямки помилки при цьому закриті одним і тим самим механізмом: упаде дія —
відкотиться й запис журналу (сліду від того, чого не сталося, не лишається);
упаде запис журналу — відкотиться дія (незапротокольованої дії не існує).
Перше — те, що дає лог; друге — те, чого лог дати не може в принципі.

Ціна рішення чесна: збій запису в журнал тепер валить саму дію. Це свідомий
розмін, і він протилежний тому, що прийнято у телеметрії
(`app/services/poll_runs.py`, де збій запису `poll_runs` — це `warning` і рух
далі). Різниця в тому, чим є рядок: там — вимір, тут — підзвітність. Дірка у
вимірах дешевша за непроведене опитування; адміністративна дія без сліду
дорожча за відмову її виконати.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import APIError
from app.models import AdminAction, AdminAuditLog, User

logger = logging.getLogger(__name__)

#: Дії, які без причини не бувають, — перелік власника.
#:
#: Спільне в усіх трьох: вони або відбирають доступ (`user_blocked`,
#: `role_changed`), або дають адміністраторові побачити чужі персональні дані
#: (`user_content_viewed`). Питання «чому» тут ставить не звіт, а людина, якої
#: це стосується, — і відповідь «не знаю, у журналі порожньо» означала б, що
#: журнал є, а підзвітності немає.
#:
#: `user_unblocked` і `plan_changed` у переліку немає навмисно: перше повертає
#: стан за замовчуванням, друге — звичайна робота підтримки. Вимагати
#: пояснення там, де його нема з чого писати, — найкоротший шлях до причин
#: виду «.» у кожному рядку.
REASON_REQUIRED: frozenset[AdminAction] = frozenset(
    {
        AdminAction.USER_BLOCKED,
        AdminAction.ROLE_CHANGED,
        AdminAction.USER_CONTENT_VIEWED,
    }
)

#: Скільки записів віддає сторінка історії, якщо не сказано інакше.
DEFAULT_PAGE_SIZE = 50
#: Стеля розміру сторінки. Журнал росте роками, і `limit=100000` перетворив би
#: читання історії на вивантаження таблиці одним запитом.
MAX_PAGE_SIZE = 200


class ReasonRequiredError(APIError):
    """Ця дія без причини не записується.

    422, а не 403: справа не в правах діяча — він має право це зробити, — а в
    неповному описі дії. Через HTTP сюди майже не потрапляють (схема маршруту
    відсіє порожній рядок раніше), але сервіс кличуть і не з HTTP, і мовчки
    записати `reason = NULL` там, де власник вимагав пояснення, він не має
    права: такий рядок виглядав би як повноцінний запис і при цьому не
    відповідав би на єдине питання, заради якого його читають.
    """

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "audit_reason_required"
    message = "Для цієї дії потрібно вказати причину"


def _clean_reason(reason: str | None) -> str | None:
    """Причина без країв; порожня й з самих пробілів — це `None`.

    Нормалізація тут, а не на місці виклику, з тієї ж причини, з якої
    `parse_role()` нормалізує роль у `app/services/roles.py`: щойно таких
    місць стає два, вони розходяться. Причина з самих пробілів мусить
    відмовляти так само, як порожня, — інакше вимогу обходить один пробіл.
    """
    if reason is None:
        return None
    cleaned = reason.strip()
    return cleaned or None


def record_admin_action(
    session: AsyncSession,
    *,
    actor: User,
    action: AdminAction,
    target: User | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
    ip: str | None = None,
) -> AdminAuditLog:
    """Записати дію в журнал. **Коміт — на місці виклику**, разом із самою дією.

    Копії пошти й ролі знімаються тут, а не викликачем: це властивість журналу
    («запис має пережити акаунт»), а не турбота маршруту. Викликач передає
    об'єкти й не думає про денормалізацію.

    Рядок додається в сесію (`session.add`) і **не** комітиться — див.
    докстрінг модуля: слід має потрапити в ту саму транзакцію, що й дія. Той,
    хто знає межі операції, той нею і керує — те саме правило, що в
    `change_role()` (`app/services/roles.py`).

    ⚠️ Функція **не** `async`, хоч і сусідить із трьома корутинами цього
    модуля: `session.add()` у SQLAlchemy синхронний, у БД тут не ходять узагалі
    (запис поїде разом із транзакцією викликача), і `async def` без жодного
    `await` лише робив би вигляд, що чекати є на що.

    ⚠️ **`ip` необов'язковий, і це не послаблення вимоги.** Дія не завжди
    приходить запитом: `scripts/grant_role.py` і майбутній bulk-імпорт HTTP не
    мають узагалі, тож `client_ip()` там нема звідки взяти. Підставляти в таких
    рядках `"unknown"` означало б записати в колонку вигадку — `NULL` чесніший.
    """
    cleaned_reason = _clean_reason(reason)
    if action in REASON_REQUIRED and cleaned_reason is None:
        raise ReasonRequiredError(f"Дія {action.value!r} записується лише з причиною")

    entry = AdminAuditLog(
        actor_id=actor.id,
        actor_email=actor.email,
        actor_role=actor.role,
        action=action,
        target_user_id=target.id if target is not None else None,
        target_user_email=target.email if target is not None else None,
        reason=cleaned_reason,
        details=details,
        ip=ip,
    )
    session.add(entry)
    return entry


async def list_user_history(
    session: AsyncSession,
    *,
    target_user_id: int,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Sequence[AdminAuditLog]:
    """Історія дій над одним акаунтом — найсвіжіші згори.

    Головний сценарій читання журналу; під нього ж заведений складений індекс
    `ix_admin_audit_log_target_user_id_created_at`, і порядок сортування тут
    збігається з ним не випадково.

    ⚠️ **Другий ключ сортування — `id DESC`, і він обов'язковий.** `created_at`
    проставляє `now()`, яка в PostgreSQL однакова на всю транзакцію: два записи
    з однієї дії (а вони будуть — хвиля 3 пише роль і слід разом) отримають
    **однакову** мітку. Сортування лише за нею лишає їх порядок на розсуд
    планувальника, тобто сторінка 1 і сторінка 2 можуть перетнутися або
    загубити рядок. `id` монотонний і розводить такі пари однозначно.
    """
    query = (
        select(AdminAuditLog)
        .where(AdminAuditLog.target_user_id == target_user_id)
        .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
        .limit(min(max(limit, 1), MAX_PAGE_SIZE))
        .offset(max(offset, 0))
    )
    return (await session.scalars(query)).all()


async def list_recent_actions(
    session: AsyncSession,
    *,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Sequence[AdminAuditLog]:
    """Загальна стрічка: що взагалі відбувалося, найсвіжіше згори.

    Другий сценарій читання — «покажи все за вчора», без прив'язки до акаунта.
    Ходить за `ix_admin_audit_log_created_at`; порядок і другий ключ — ті самі,
    що в `list_user_history()`, і з тієї ж причини.
    """
    query = (
        select(AdminAuditLog)
        .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
        .limit(min(max(limit, 1), MAX_PAGE_SIZE))
        .offset(max(offset, 0))
    )
    return (await session.scalars(query)).all()


async def purge_admin_audit_log(
    session: AsyncSession, *, retention_days: int | None = None, now: datetime | None = None
) -> int:
    """Прибрати записи, старші за строк зберігання. Повертає, скільки видалено.

    Форма та сама, що в `purge_poll_runs()` (`app/services/poll_runs.py`), —
    один `DELETE` за індексом, щоденний ритм, — а **строк інший на порядок**:
    рік проти тридцяти днів. Це не обережність, а призначення таблиці. Сліди
    опитування — вимір, який читають, поки він свіжий; журнал адміністративних
    дій — підзвітність, і питання до нього приходять із затримкою: скарга,
    перевірка, розбір інциденту, який помітили не одразу. Місяць означав би, що
    відповідь на «хто дивився мої дані в березні» перестає існувати ще до того,
    як хтось устигне її запитати.

    «Назавжди» при цьому теж не варіант: у рядках лежать пошти живих людей,
    тобто персональні дані, і зберігати їх без кінця немає підстав. Рік — це
    строк, за який питання ще ставлять, а після якого вже ні.
    """
    days = settings.admin_audit_retention_days if retention_days is None else retention_days
    if days <= 0:
        # Те саме рішення, що в `purge_poll_runs`: нуль у конфізі — це майже
        # напевно помилка, і тлумачити її як «видалити журнал цілком» не можна.
        logger.warning("ADMIN_AUDIT_RETENTION_DAYS=%s — прибирання пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    stale = select(func.count()).select_from(AdminAuditLog).where(AdminAuditLog.created_at < cutoff)
    purged = int(await session.scalar(stale) or 0)
    if not purged:
        return 0

    await session.execute(delete(AdminAuditLog).where(AdminAuditLog.created_at < cutoff))
    await session.commit()
    logger.info(
        "Прибрано записів журналу адміністративних дій: %s (старші за %s днів)", purged, days
    )
    return purged
