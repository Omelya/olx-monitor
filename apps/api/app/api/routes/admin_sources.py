"""Адмінський розділ «Джерела»: перемикачі збору оголошень без редеплою.

Два маршрути під тим самим префіксом `/admin`, що й решта адмінки: подивитися
стан джерел і перемкнути одне з них.

🔴 **Навіщо взагалі маршрут, якщо є змінна оточення.** `AUTORIA_ENABLED`
читається один раз, при старті процесу, і змінити її можна лише редеплоєм.
Поки джерело поводиться добре, це не проблема; проблема починається тоді, коли
воно починає віддавати сміття або ловити 403, — а це якраз той момент, коли
редеплой потрібен найменше. Перемикач у базі знімає з термінової зупинки
джерела вимогу зібрати й розкотити образ.

Що при цьому **не** змінилося: змінна оточення лишилася **дефолтом**. Немає
рядка в `runtime_settings` — діє вона, і розгортання, де перемикачем ніхто не
користувався, поводиться байт-у-байт як раніше (`app/services/runtime_settings.py`).

🔴 **Перемикання — `POST`, а не `PUT`/`PATCH`, і це місцева конвенція, а не
випадковість.** Уся адмінка проєкту змінює стан дієсловами
(`POST /admin/users/{id}/block`, `.../plan`, `.../role`), бо кожна така дія —
не «запис поля», а вчинок із наслідками й рядком у журналі. `PUT /admin/sources`
з тілом-словником читався б як редагування документа й приховав би рівно те,
що тут головне: перемикання джерела бачать усі користувачі сервісу.

📌 **Хто має право.** Читання — модератор (`ModeratorUser`): стан джерел це
частина картини «що зараз із сервісом», тобто той самий клас даних, що дашборд
навантаження. Перемикання — тільки суперадмін (`SuperadminUser`), бо воно
змінює поведінку сервісу для всіх. 2FA обидва рівні вимагають однаково — вона
всередині цих залежностей (`app/api/deps.py`).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Path, Request, status

from app.api.deps import ModeratorUser, SessionDep, SuperadminUser
from app.core.config import settings
from app.core.errors import NotFoundError, error_responses
from app.core.rate_limit import client_ip
from app.models import RUNTIME_AUTORIA_ENABLED, AdminAction, RuntimeSetting
from app.schemas.sources import SourcesStatus, SourceToggle, SourceToggleRequest
from app.services import runtime_settings
from app.services.admin_audit import record_admin_action

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

#: Людські назви джерел для інтерфейсу. Словник, а не поле в моделі: назва —
#: це властивість продукту, а не рядка в базі, і перекладати її колись
#: доведеться разом з рештою інтерфейсу, а не міграцією.
_SOURCE_LABELS = {RUNTIME_AUTORIA_ENABLED: "AUTO.RIA"}


def _env_defaults() -> dict[str, bool]:
    """Перелік керованих джерел і дефолт кожного з оточення.

    🔴 **Словник — він і є переліком керованих джерел.** Саме його ключі не
    дають `POST /admin/sources/{source}` прийняти невідомий ключ, і саме по
    ньому будується відповідь `GET`. Нове джерело додається рівно одним рядком
    сюди — і одразу з'являється в обох маршрутах, без шансу потрапити лише в
    один з двох.

    ⚠️ **Функція, а не константа модуля.** Константа прочитала б `settings` на
    імпорті, і підміна в тестах (`monkeypatch.setattr` на
    `settings.autoria_enabled`) лишилася б непоміченою — рівно ті граблі, на
    яких уже попікся `RateLimitRule`.
    """
    return {RUNTIME_AUTORIA_ENABLED: settings.autoria_enabled}


SourcePath = Path(
    description="Ключ джерела. Поки підтримується лише `autoria_enabled`.",
    examples=["autoria_enabled"],
)

#: Правило доступу однакове для обох маршрутів — один рядок замість двох копій
#: (той самий прийом, що `_ACCESS_NOTE` в `admin_users.py`).
_ACCESS_NOTE = (
    "\n\n**Доступ.** Не адміністраторові — `403 admin_required`. "
    "Адміністраторові без увімкненої 2FA — `403 admin_mfa_required` (цей код "
    "бачить лише той, хто вже є адміністратором)."
)


async def _collect(session: SessionDep) -> list[SourceToggle]:
    """Зібрати стан усіх керованих джерел одним проходом по таблиці."""
    rows = {row.key: row for row in await runtime_settings.list_settings(session)}
    toggles: list[SourceToggle] = []
    for key, env_default in _env_defaults().items():
        row = rows.get(key)
        # Рядок є, але значення в ньому не розбирається — поводимось так, ніби
        # рядка немає взагалі: діє дефолт, і `origin` чесно каже `env`. Розбір,
        # чому саме так, — у `parse_bool` (`app/services/runtime_settings.py`).
        parsed = runtime_settings.parse_bool(row.value) if row is not None else None
        toggles.append(
            SourceToggle(
                key=key,
                label=_SOURCE_LABELS.get(key, key),
                enabled=env_default if parsed is None else parsed,
                origin="database" if parsed is not None else "env",
                env_default=env_default,
                updated_at=row.updated_at if row is not None else None,
                updated_by_user_id=row.updated_by_user_id if row is not None else None,
            )
        )
    return toggles


@router.get(
    "/sources",
    response_model=SourcesStatus,
    summary="Стан джерел збору оголошень",
    description=(
        "Які джерела зараз опитуються, і звідки взялося це рішення.\n\n"
        "Для кожного джерела відповідь містить **чинне** значення (`enabled`), "
        "значення зі змінної оточення (`env_default`) і те, що з них двох "
        "переважило (`origin`). Пара потрібна тому, що прапорець має два "
        "джерела правди з чітким пріоритетом: рядок у базі перекриває оточення, "
        "а якщо рядка немає — діє оточення. Без `origin` «увімкнено» не можна "
        "було б відрізнити від «хтось увімкнув».\n\n"
        "OLX у переліку немає навмисно: це основне джерело, і вимикача в нього "
        "не передбачено — сервіс без нього не має сенсу." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    ),
)
async def get_sources(moderator: ModeratorUser, session: SessionDep) -> SourcesStatus:
    return SourcesStatus(sources=await _collect(session))


@router.post(
    "/sources/{source}",
    response_model=SourcesStatus,
    summary="Увімкнути або вимкнути джерело",
    description=(
        "Перемикає збір з указаного джерела. **Діє без перезапуску**: воркери "
        "перечитують прапорець на кожному проході полінгу, тож зміна доходить "
        "до них протягом десятків секунд.\n\n"
        "⚠️ **Вимкнення не видаляє вже зібрані оголошення.** Воно припиняє нові "
        "походи в джерело — усе, що вже в базі, лишається на місці й далі "
        "показується у фільтрах.\n\n"
        "Запис у базі перекриває змінну оточення: після першого ж перемикання "
        "значення `AUTORIA_ENABLED` на цьому розгортанні більше ні на що не "
        "впливає, доки рядок не приберуть з `runtime_settings` руками.\n\n"
        "**Ідемпотентно**: те саме значення вдруге — знову `200`. Журнал при "
        "цьому другого разу не пише: слід лишає зміна, а не натискання.\n\n"
        "Кожна справжня зміна лишає запис у **журналі адміністративних дій** "
        "(хто, коли, з якого IP, з чого на що і — якщо передали — навіщо). "
        "Запис іде в ту саму транзакцію, що й сама зміна.\n\n"
        "Невідомий ключ джерела — `404`.\n\n"
        "🔴 **Це не обхід юридичних умов.** Увімкнення AUTO.RIA тут робить рівно "
        "те саме, що `AUTORIA_ENABLED=true`, і так само **не** знімає двох "
        "передумов, які має закрити людина: видиме зворотне посилання на "
        "AUTO.RIA і правова оцінка оферти. Перемикач прискорює вимкнення, а не "
        "скасовує умови ввімкнення." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def toggle_source(
    admin: SuperadminUser,
    session: SessionDep,
    request: Request,
    payload: SourceToggleRequest,
    source: str = SourcePath,
) -> SourcesStatus:
    env_defaults = _env_defaults()
    if source not in env_defaults:
        raise NotFoundError(f"Джерело {source!r} не існує або ним не можна керувати")

    previous = await runtime_settings.get_bool(session, source, default=env_defaults[source])
    # Те саме значення вдруге не пише ні рядка в журнал, ні нового `updated_at`:
    # слід має лишати зміна поведінки сервісу, а не натискання кнопки. Той
    # самий прийом, що в `_apply_block` (`app/services/user_admin.py`).
    if previous == payload.enabled and await _is_stored(session, source):
        return SourcesStatus(sources=await _collect(session))

    await runtime_settings.set_bool(session, source, value=payload.enabled, actor=admin)
    record_admin_action(
        session,
        actor=admin,
        action=AdminAction.SOURCE_TOGGLED,
        reason=payload.reason,
        details={"source": source, "from": previous, "to": payload.enabled},
        ip=client_ip(request),
    )
    await session.commit()
    logger.info(
        "Адміністратор %s перемкнув джерело %s: %s → %s",
        admin.id,
        source,
        previous,
        payload.enabled,
    )
    return SourcesStatus(sources=await _collect(session))


async def _is_stored(session: SessionDep, key: str) -> bool:
    """Чи є вже рядок у таблиці — окремо від того, яке в ньому значення.

    Потрібне рівно для ідемпотентності: перше перемикання в бік, який збігається
    з оточенням (наприклад, «вимкнути» там, де `AUTORIA_ENABLED=false`), мусить
    таки створити рядок. Інакше рішення адміністратора «хай буде вимкнено» не
    пережило б зміну змінної оточення, хоч він його й ухвалив.
    """
    return await session.get(RuntimeSetting, key) is not None
