"""Celery-задача прибирання журналу адміністративних дій.

Логіка — у `app/services/admin_audit.py`; тут лише обгортка, як і в
`purge_old_poll_runs` (`app/tasks/polling.py`), з якої ця задача й змальована.

**Окремий модуль, а не рядок у `tasks/polling.py`.** Та задача живе поруч з
опитуванням тому, що чистить таблицю, яку пишуть дві сусідні задачі того ж
файлу. Журнал адміністративних дій до опитування стосунку не має взагалі: його
пишуть HTTP-маршрути адмінки, і складати дві незв'язані чистки в один модуль
означало б групувати код за тим, що він робить (`DELETE` за строком), а не за
тим, про що він, — а це рівно та ознака, за якою модулі в цьому проєкті **не**
групуються.

Лока на прохід тут немає — свідомо, і з тієї ж причини, що в
`purge_old_poll_runs`: прибирання ідемпотентне (`DELETE ... WHERE created_at <
cutoff`), два одночасні проходи дадуть один і той самий результат, а другий
просто не знайде рядків. Лок потрібен там, де прохід має ціну поза базою
(запити в OLX) або де він читає-змінює-пише, — тут ні того, ні того.
"""

from __future__ import annotations

from celery import shared_task

from app.core.db import session_factory
from app.core.loop import run_async
from app.services.admin_audit import purge_admin_audit_log


@shared_task(name="app.tasks.admin_audit.purge_old_admin_audit_log", ignore_result=True)
def purge_old_admin_audit_log() -> dict[str, int]:
    """Прибрати записи журналу, старші за `ADMIN_AUDIT_RETENTION_DAYS`."""
    return {"purged": run_async(_purge())}


async def _purge() -> int:
    async with session_factory() as session:
        return await purge_admin_audit_log(session)
