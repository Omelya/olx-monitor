"""Celery-задача прибирання журналу подій автентифікації.

Логіка — у `app/services/auth_events.py`; тут лише обгортка, як і в
`purge_old_admin_audit_log` (`app/tasks/admin_audit.py`), з якої ця задача й
змальована.

**Окремий модуль, а не рядок у `tasks/admin_audit.py`.** Обидві задачі роблять
формально одне й те саме — `DELETE` за строком, — і саме тому спокуса скласти
їх разом і виникає. Але це групування за тим, **що код робить**, а не за тим,
**про що він**: журнал адміністративних дій — підзвітність адміністрації,
журнал подій входу — антифрод, у них різні строки (365 проти 90), різні
причини цих строків і різні власники. Модулі в цьому проєкті групуються за
другим, а не за першим.

Лока на прохід тут немає — свідомо, і з тієї ж причини, що в сусідніх
чистках: `DELETE ... WHERE created_at < cutoff` ідемпотентний, два одночасні
проходи дадуть той самий результат, а другий просто не знайде рядків.
"""

from __future__ import annotations

from celery import shared_task

from app.core.db import session_factory
from app.core.loop import run_async
from app.services.auth_events import purge_old_auth_events


@shared_task(name="app.tasks.auth_events.purge_old_auth_events", ignore_result=True)
def purge_old_auth_events_task() -> dict[str, int]:
    """Прибрати події входу, старші за `AUTH_EVENT_RETENTION_DAYS` (90 днів)."""
    return {"purged": run_async(_purge())}


async def _purge() -> int:
    async with session_factory() as session:
        return await purge_old_auth_events(session)
