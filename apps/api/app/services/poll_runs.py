"""Запис і прибирання слідів опитування (`poll_runs`).

Дві функції й одне правило на обидві.

🔴 **Телеметрія не має права ламати похід.** Опитування фільтра — це робота, за
яку користувач платить очікуванням; вимір її результату — ні. Тому збій запису
`poll_runs` (немає таблиці після викочування коду поперед міграції, впала БД,
FK вказує на фільтр, який щойно видалили) — це `logger.warning` і рух далі, а
не виняток нагору. Ціна — дірка в статистиці; ціна протилежного рішення —
непроведене опитування через зламаний лічильник.

Ця ж стриманість пояснює, чому тут немає ретраїв: другий шанс записати рядок
вимірів не вартий ще одного походу в БД усередині задачі, яка вже зробила своє.

**Прибирання** живе поруч, бо це та сама таблиця й той самий індекс за
`started_at`. Рядок на прохід на фільтр кожні 5 хвилин — це ~288 рядків на
фільтр на добу, тож без строку зберігання таблиця росла б безмежно; щоденна
задача beat (`app/tasks/polling.py`) знімає з неї все, старше за
`POLL_RUN_RETENTION_DAYS`.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import PollRun

logger = logging.getLogger(__name__)


def elapsed_ms(started_at: datetime, finished_at: datetime) -> int:
    """Тривалість у мілісекундах — те, що лягає в `poll_runs.duration_ms`.

    Не менша за нуль: годинник на машині може стрибнути назад (NTP), а
    від'ємна тривалість у вимірах гірша за втрачену точність.
    """
    return max(int((finished_at - started_at).total_seconds() * 1000), 0)


async def record_poll_runs(session: AsyncSession, *runs: PollRun) -> bool:
    """Записати сліди проходів. `False` — не вдалося, і це не привід падати.

    Пачкою, бо планувальник за раз бачить одразу всі фільтри, що стоять на
    бекофі. Транзакція одна на всю пачку: один битий рядок (наприклад, FK на
    фільтр, видалений між вибіркою і записом) забирає з собою решту — свідомий
    розмін на користь одного походу в БД замість N.
    """
    if not runs:
        return True
    try:
        session.add_all(runs)
        await session.commit()
    except SQLAlchemyError:
        logger.warning(
            "Не вдалося записати телеметрію опитування (%s рядків, фільтри %s)",
            len(runs),
            [run.filter_id for run in runs],
            exc_info=True,
        )
        # Сесія після невдалого commit лишається в стані abort — її треба
        # відкотити, інакше наступний же запит по ній упаде. Якщо не вдається
        # і це, значить з'єднання вже мертве: закриє його контекстний менеджер
        # сесії, а нам тут лишається не завадити.
        with suppress(SQLAlchemyError):
            await session.rollback()
        return False
    return True


async def purge_poll_runs(
    session: AsyncSession, *, retention_days: int | None = None, now: datetime | None = None
) -> int:
    """Прибрати сліди, старші за строк зберігання. Повертає, скільки видалено.

    Одним `DELETE` без пачок: щоденний ритм і сам обмежує розмір — за раз
    зникає приблизно те, що набігло за добу, а не вся таблиця. Індекс
    `ix_poll_runs_started_at` робить це вибіркою за діапазоном, а не
    послідовним читанням.
    """
    days = settings.poll_run_retention_days if retention_days is None else retention_days
    if days <= 0:
        # Нуль або менше — «нічого не зберігати» звучало б як «видалити все», а
        # це не те, чого хтось хоче від помилки в конфізі. Тому не чіпаємо.
        logger.warning("POLL_RUN_RETENTION_DAYS=%s — прибирання пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    # Спершу порахувати, потім видалити: число потрібне рівно для лога, а
    # покладатися на `rowcount` після `DELETE` не хочеться — у прибиранні
    # акаунтів воно теж рахується окремо.
    stale = select(func.count()).select_from(PollRun).where(PollRun.started_at < cutoff)
    purged = int(await session.scalar(stale) or 0)
    if not purged:
        return 0

    await session.execute(delete(PollRun).where(PollRun.started_at < cutoff))
    await session.commit()
    logger.info("Прибрано слідів опитування: %s (старші за %s днів)", purged, days)
    return purged
