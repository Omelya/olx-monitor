"""Адмінка по користувачах: перелік, картка, блокування, видача ролі, журнал.

**Другий адмінський модуль, а не розділ у `admin.py`, і причина не в розмірі.**
`admin.py` тримає один маршрут — зміну полиці, — і група, яку він задає, це
«адмінські дії над одним полем акаунта». Тут група інша: **робота підтримки з
акаунтом як такий** — знайти людину, подивитися, чим вона зайнята, за потреби
відібрати доступ і подивитися, хто це вже робив. Ці шість маршрутів
читаються разом і міняються разом; зміна полиці до них не приєднується
нічим, крім префікса шляху.

Ціна рішення чесна: `AdminUser`-маршрути тепер у двох файлах, і на питання
«що взагалі вміє адміністратор» відповідає не один модуль, а два. Прийнятно
рівно тому, що межа між ними називається однією фразою й не потребує
розбирання: **`admin.py` — про полицю, `admin_users.py` — про акаунт**. Обидва
підключені в `app/api/router.py` поруч; злиття в один файл лишається
можливим у будь-яку мить, а зворотний поділ уже розрослого файлу — ні.

🔴 **Рівні доступу тут два, і різниця між ними навмисна.**

*Читання й блокування* — `ModeratorUser`. Модератор існує рівно для цього:
подивитися, хто створює навантаження, і зупинити того, хто зловживає.
*Видача ролі* — `SuperadminUser`: право призначати собі товаришів робить
ієрархію фікцією (розбір — у докстрінгу `app/services/roles.py`).

*Журнал читають обидві ролі*, включно з власними діями кожної. Це не
недогляд, а суть підзвітності: журнал, який модератор не бачить, не стримує
модератора, а журнал, у якому не видно власних дій, виглядає як список
чужих провин. Модератор і так знає, що зробив; питання лише в тому, чи знає
він, що це видно іншим.

✅ **2FA-гейт тут не згадується жодного разу — і це правильно.** Він уже
всередині `ModeratorUser` і `SuperadminUser` (`_require_admin_mfa` в
`app/api/deps.py`), тобто адмін без другого фактора не проходить у жоден із
цих маршрутів, і жодного рядка про це в модулі бути не має. Закріплено тестом
на кожен маршрут (`tests/test_admin_users.py`).

🔴 **Наскрізне правило модуля: дія і слід у журналі — в ОДНОМУ коміті.**
Ні `change_role()`, ні `set_blocked()`, ні `record_admin_action()` не комітять
самі; кожен мутуючий маршрут кличе `session.commit()` рівно один раз, після
обох. Інакше з'являється стан «доступ відібрано, а хто це зробив — невідомо»,
заради уникнення якого журнал і заводили. Зворотний бік того ж механізму
теж потрібен: упала дія — не лишилося й сліду.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from fastapi import APIRouter, Path, Query, Request, status

from app.api.deps import ModeratorUser, SessionDep, SuperadminUser
from app.core.errors import NotFoundError, error_responses
from app.core.rate_limit import client_ip
from app.models import AdminAction, AdminAuditLog, User
from app.models.user import Role
from app.schemas.admin import (
    AdminAuditPage,
    AdminAuditRead,
    AdminUserCard,
    AdminUserPage,
    AdminUserRead,
    BlockRequest,
    RoleAssignment,
    UnblockRequest,
)
from app.services import admin_audit, user_admin
from app.services.roles import change_role, parse_role

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

# ──────────────────────────── Параметри запиту ────────────────────────────
# Модульні константи, а не інлайн у сигнатурі, — за зразком
# `app/api/routes/notifications.py`: опис параметра в OpenAPI буває довшим за
# сам маршрут, і в сигнатурі він ховає її форму.

EmailQuery = Query(
    default=None,
    max_length=320,
    description=(
        "Пошук за поштою — **підрядок, нечутливий до регістру**. `example` знайде "
        "і `user@example.com`, і `EXAMPLE@gmail.com`. Символи `%` і `_` шукаються "
        "буквально, а не як шаблон."
    ),
    examples=["example.com"],
)
RoleQuery = Query(default=None, description="Лишити лише акаунти з цією роллю.")
PlanQuery = Query(default=None, description="Лишити лише акаунти на цьому тарифі.")
IsActiveQuery = Query(
    default=None,
    description=(
        "`false` — тільки заблоковані, `true` — тільки живі, не передали — всі. "
        "Заблоковані найчастіше і є тим, що шукають у цьому переліку."
    ),
    examples=[False],
)
LimitQuery = Query(
    default=user_admin.DEFAULT_PAGE_SIZE,
    description="Скільки акаунтів повернути.",
    ge=1,
    le=user_admin.MAX_PAGE_SIZE,
)
OffsetQuery = Query(default=0, description="Скільки акаунтів пропустити.", ge=0)

AuditLimitQuery = Query(
    default=admin_audit.DEFAULT_PAGE_SIZE,
    description="Скільки записів журналу повернути.",
    ge=1,
    le=admin_audit.MAX_PAGE_SIZE,
)
AuditOffsetQuery = Query(default=0, description="Скільки записів пропустити.", ge=0)

UserIdPath = Path(description="Про кого йдеться", examples=[42], ge=1)

#: Спільний хвіст опису для всіх маршрутів модуля.
#:
#: Один рядок замість шести копій: правило про 403 однакове скрізь, і саме
#: тому, що воно однакове, розповідати його шість разів різними словами не
#: можна — розбіжність у формулюваннях читалася б як розбіжність у поведінці.
_ACCESS_NOTE = (
    "\n\n**Доступ.** Не адміністраторові — `403 admin_required`, і ця відмова "
    "**не розрізняє** «ти не адміністратор» від «такого користувача немає»: "
    "відповідь стороннього по існуючому й неіснуючому `user_id` збігається "
    "біт у біт. Адміністраторові без увімкненої 2FA — `403 admin_mfa_required` "
    "(цей код бачить лише той, хто вже є адміністратором)."
)

#: Що саме робить блокування — одним абзацом, перевіреним по коду.
#:
#: Текст, а не посилання «див. код»: адміністратор, який натискає кнопку, має
#: розуміти наслідки, не читаючи `app/services/polling.py`. Абзац звірений із
#: трьома місцями, де `is_active` справді перевіряється, і якщо їх стане
#: більше — оновлювати треба саме тут.
_BLOCK_EFFECTS = (
    "\n\n**Що саме робить блокування** (`users.is_active = false`; нової колонки "
    "заради цього не заводили — ця вже є й уже перевіряється):\n\n"
    "1. **Вхід перестає працювати.** `POST /auth/login` з правильним паролем "
    "віддає `401 inactive_user` (`app/services/auth.py`).\n"
    "2. **Уже видані токени перестають діяти негайно** — користувач "
    "перечитується з БД на кожен запит, тож чекати протухання access-токена не "
    "треба.\n"
    "3. **Опитування зупиняється.** `select_due_filter_ids` не бере фільтри "
    "неактивних користувачів (`app/services/polling.py`), тобто заблокований "
    "акаунт більше не витрачає нашу квоту до OLX.\n\n"
    "**Чого блокування НЕ робить:** нічого не видаляє й нічого не вимикає. "
    "Фільтри, стеження, канали й історія лишаються на місці рівно такими, як "
    "були, і повертаються в роботу від розблокування. Це **не** видалення "
    "акаунта (`deleted_at`) — та мітка належить самій людині, ставиться нею "
    "через `DELETE /me` і має строк; ця — наша й безстрокова. Стани "
    "співіснують: заблокувати можна й видалений акаунт."
)


# ────────────────────────────── Перелік і картка ──────────────────────────


@router.get(
    "/users",
    response_model=AdminUserPage,
    summary="Перелік користувачів з агрегатами",
    description=(
        "Кого шукати — задають `email` (підрядок), `role`, `plan` і `is_active`; "
        "усі чотири необов'язкові й комбінуються через «і».\n\n"
        "Порядок — **найновіші згори** (`id` за спаданням) і він сталий: "
        "сортування йде за унікальною колонкою, тож гортання не пропускає й не "
        "дублює рядків навіть тоді, коли між двома запитами хтось зареєструвався. "
        "`limit` має стелю; більше за неї не віддасть навіть явний запит.\n\n"
        "🔴 **У відповіді немає вмісту чужих даних.** Ні назв фільтрів, ні "
        "пошукових запитів, ні заголовків оголошень — тільки числа й метадані "
        "акаунта. Питання «які оголошення в кого відкриті» тут відповідається "
        "числом `listings_in_progress`, і це свідома межа: скільки — можна, що "
        "саме — ні. Секретів (хеш пароля, токени, TOTP-секрет, коди "
        "відновлення) тут теж немає, і не тому, що схема їх не показує, а тому, "
        "що вони не вибираються з бази.\n\n"
        "**Числа рахуються груповими запитами по сторінці**, тож ціна відповіді "
        "не залежить від того, скільки акаунтів на ній: сторінка на 100 рядків "
        "коштує стільки ж запитів, скільки на 1." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def list_users(
    moderator: ModeratorUser,
    session: SessionDep,
    email: str | None = EmailQuery,
    role: Role | None = RoleQuery,
    plan: str | None = PlanQuery,
    is_active: bool | None = IsActiveQuery,
    limit: int = LimitQuery,
    offset: int = OffsetQuery,
) -> AdminUserPage:
    """Сторінка акаунтів. Читання, тож ні коміту, ні запису в журнал.

    🔴 **Перегляд переліку в журнал не пишеться, і це рішення, а не пропуск.**
    Спокуса є: `AdminAction.USER_CONTENT_VIEWED` існує й вимагає причини. Але
    вона про перегляд **вмісту** — чужих фільтрів і запитів, — а тут його немає
    за побудовою: віддаються числа. Записувати сюди означало б або вимагати
    причину на кожне відкриття списку (тобто отримати причини виду «.» і
    знецінити вимогу там, де вона справді потрібна), або писати рядки без
    причини й тим розмити зміст самої дії в журналі. Коли приїде маршрут
    перегляду вмісту, писатиме він — і причина в нього буде обов'язкова.
    """
    page = await user_admin.list_users(
        session,
        email=email,
        role=role,
        plan=plan,
        is_active=is_active,
        limit=limit,
        offset=offset,
    )
    return AdminUserPage(
        items=[AdminUserRead.from_user(row.user, row.aggregates) for row in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
        has_more=page.offset + len(page.items) < page.total,
    )


@router.get(
    "/users/{user_id}",
    response_model=AdminUserCard,
    summary="Картка одного користувача",
    description=(
        "Те саме, що рядок переліку, плюс три поля, яких у списку немає: коли "
        "підтверджено пошту, чи увімкнена двофакторна автентифікація і скільки "
        "увімкнених каналів сповіщень. Перших двох у переліку немає навмисно — "
        "вони коштували б зайвих запитів на кожну сторінку заради даних, які в "
        "списку нема куди подіти.\n\n"
        "🔴 **`mfa_enabled` — рівно прапорець.** Ні TOTP-секрета, ні кодів "
        "відновлення, ні їх хешів адміністраторові не показують: він має знати, "
        "чи захищений акаунт, і не має отримувати способу в нього увійти.\n\n"
        "Вмісту тут теж немає — ті самі числа, що в переліку, з тими самими "
        "межами.\n\n"
        "Неіснуючий `user_id` — `404`, але **лише для адміністратора**: "
        "сторонній упирається в `403` раніше, ніж маршрут піде в базу." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def get_user(
    moderator: ModeratorUser,
    session: SessionDep,
    user_id: int = UserIdPath,
) -> AdminUserCard:
    """Картка акаунта. `404` адміністраторові — за тим самим правилом, що в `admin.py`.

    Сторонній сюди не доходить: `ModeratorUser` — залежність, тобто FastAPI
    обчислює її **до** входу в тіло функції, і `403` приходить ще до першого
    походу в БД за `user_id`. Різниця між «є така людина» і «немає» з'являється
    лише після пройденої авторизації, тож маршрут не є оракулом по чужих
    акаунтах, попри те що приймає чужий ідентифікатор.
    """
    user = await _load_user(session, user_id)
    aggregates = await user_admin.get_user_aggregates(session, user)
    extras = await user_admin.get_user_card_extras(session, user)
    return AdminUserCard.from_user_card(user, aggregates, extras)


# ─────────────────────────── Блокування й розблокування ───────────────────


@router.post(
    "/users/{user_id}/block",
    response_model=AdminUserCard,
    summary="Заблокувати користувача",
    description=(
        "Відбирає доступ до сервісу. Причина **обов'язкова**: порожня — `422`."
        + _BLOCK_EFFECTS
        + "\n\n**Кого заблокувати не можна:**\n\n"
        "* **себе** — `403 self_block`. Заблокований адміністратор не може "
        "увійти, а отже й розблокувати себе: сервіс лишився б без цієї людини "
        "до втручання в БД руками;\n"
        "* **адміністратора — якщо ви модератор** — `403 "
        "moderator_cannot_block_admin`. Інакше один модератор знімає з сервісу "
        "всю адміністрацію за стільки запитів, скільки в ній людей. Суперадмін "
        "блокувати колег може — він і так має право спершу змінити їм роль.\n\n"
        "**Ідемпотентно**: блокування вже заблокованого — знову `200`. Другого "
        "однакового рядка в журналі при цьому не з'являється: історія має "
        "відповідати на «коли це сталося», а не на «скільки разів натиснули "
        "кнопку».\n\n"
        "Запис у журнал (`user_blocked`) іде **в ту саму транзакцію**, що й сама "
        "зміна, тож заблокованого акаунта без сліду про те, хто і навіщо його "
        "заблокував, не буває." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def block_user(
    payload: BlockRequest,
    request: Request,
    moderator: ModeratorUser,
    session: SessionDep,
    user_id: int = UserIdPath,
) -> AdminUserCard:
    """Заблокувати акаунт і лишити слід — одним комітом."""
    return await _apply_block(
        session,
        request=request,
        actor=moderator,
        user_id=user_id,
        blocked=True,
        reason=payload.reason,
    )


@router.post(
    "/users/{user_id}/unblock",
    response_model=AdminUserCard,
    summary="Розблокувати користувача",
    description=(
        "Повертає доступ: вхід знову працює, фільтри знову опитуються. Нічого не "
        "вмикає й не відновлює додатково — стан просто повертається до того, "
        "яким був до блокування.\n\n"
        "Причина тут **необов'язкова**, на відміну від блокування. Асиметрія "
        "навмисна: блокування відбирає доступ і мусить бути пояснене, а "
        "розблокування повертає стан за замовчуванням — вимагати пояснення там, "
        "де його нема з чого писати, означає отримати причини виду «.» у "
        "кожному рядку журналу.\n\n"
        "**Обмеження ті самі, що в блокуванні** (себе не можна; модератор не "
        "чіпає адміністрацію), і це не формальність: модератор, який може "
        "**роз**блокувати суперадміна, теж міняє склад адміністрації — просто в "
        "інший бік.\n\n"
        "**Ідемпотентно**, і так само без другого рядка в журналі." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def unblock_user(
    payload: UnblockRequest,
    request: Request,
    moderator: ModeratorUser,
    session: SessionDep,
    user_id: int = UserIdPath,
) -> AdminUserCard:
    """Зняти блокування й лишити слід — тим самим шляхом, що й блокування."""
    return await _apply_block(
        session,
        request=request,
        actor=moderator,
        user_id=user_id,
        blocked=False,
        reason=payload.reason,
    )


# ───────────────────────────────── Видача ролі ────────────────────────────


@router.post(
    "/users/{user_id}/role",
    response_model=AdminUserCard,
    summary="Змінити роль користувача",
    description=(
        "**Тільки для суперадміністратора.** Модератор отримує тут байт у байт ту "
        "саму відмову, що й сторонній, — інакше за різницею відповідей будь-хто "
        "з'ясував би власний рівень доступу.\n\n"
        "Причина **обов'язкова**: видача прав — дія, яку читають у зворотному "
        "порядку («хто зробив цю людину модератором і навіщо»).\n\n"
        "**Три заборони, кожна з власним кодом** (сам маршрут їх не перевіряє — "
        "правила живуть у `app/services/roles.py`, тож той самий набір діє й для "
        "CLI):\n\n"
        "* `403 self_role_change` — **собі роль не міняють, у жоден бік**. "
        "Суперадмін, який поставив собі `moderator`, у ту ж мить втрачає право це "
        "відкотити;\n"
        "* `403 last_superadmin` — **останнього суперадміністратора не "
        "розжалувати**: сервіс лишився б без керування. У лік ідуть лише живі — "
        "видалені й заблоковані суперадміни страховкою не є;\n"
        "* `403 superadmin_required` — ролі роздає лише суперадмін (до маршруту "
        "доходить лише він, тож на практиці цей код видно з CLI);\n"
        "* `422` — невідома назва ролі (через HTTP її відсіє схема ще раніше).\n\n"
        "**Підвищення до суперадміністратора дозволене**, і це навмисно: "
        "суперадмін і так може все, що вміє інший суперадмін. Загроза тут не "
        "«суперадмінів стало двоє», а «суперадміном став не той».\n\n"
        "**Ідемпотентно**: та сама роль удруге — `200`, і рядок у журналі "
        "з'являється лише тоді, коли роль справді змінилася.\n\n"
        "`role_changed` пишеться **в ту саму транзакцію**, що й зміна ролі." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def set_user_role(
    payload: RoleAssignment,
    request: Request,
    superadmin: SuperadminUser,
    session: SessionDep,
    user_id: int = UserIdPath,
) -> AdminUserCard:
    """HTTP над готовим `change_role()` — без жодної копії його правил.

    🔴 **Маршрут не перевіряє нічого з того, що перевіряє сервіс**, і це
    головне в ньому. Спокуса продублювати «не собі» тут (щоб відповісти
    швидше, не ходячи в БД) закінчилася б двома правилами, які колись
    розійдуться, — а розійшовшись, дадуть тихо дозволену зміну ролі. Тому
    порядок такий: знайти ціль, покликати сервіс, записати слід, закомітити.

    `parse_role()` кличеться попри те, що схема вже звузила значення до трьох
    літералів: це один вхід для всіх, хто приймає роль ззовні, і саме він
    перетворює рядок на `Role`. Дублювати `Role(payload.role)` тут означало б
    завести друге місце, де рядок стає роллю.
    """
    user = await _load_user(session, user_id)
    role = parse_role(payload.role)

    previous = await change_role(session, actor=superadmin, target=user, role=role)
    if previous != role.value:
        # Рядок у журналі — лише на справжню зміну. Присвоєння тієї самої ролі
        # успішне (маршрут описує бажаний стан), але подією не є, і засмічувати
        # ним історію не можна: її читають, щоб зрозуміти, що змінилося.
        admin_audit.record_admin_action(
            session,
            actor=superadmin,
            action=AdminAction.ROLE_CHANGED,
            target=user,
            reason=payload.reason,
            details={"from": previous, "to": role.value},
            ip=client_ip(request),
        )
    # Один коміт на зміну ролі й на слід: розділити їх означало б завести стан
    # «роль видана, ким — невідомо».
    await session.commit()
    await session.refresh(user)

    logger.info(
        "Роль користувача %s змінено: %r → %r (суперадміністратор %s)",
        user.id,
        previous,
        role.value,
        superadmin.id,
    )
    return await _card(session, user)


# ───────────────────────────────── Журнал ─────────────────────────────────


@router.get(
    "/audit",
    response_model=AdminAuditPage,
    summary="Журнал адміністративних дій — загальна стрічка",
    description=(
        "Що взагалі відбувалося, найсвіжіше згори: зміни тарифу й ролі, "
        "блокування, розблокування, перегляди чужого вмісту.\n\n"
        "**Читають обидві адмінські ролі, включно з власними діями кожної.** "
        "Журнал, якого модератор не бачить, модератора не стримує; журнал, у "
        "якому не видно власних дій, виглядає як список чужих провин.\n\n"
        "Пошта діяча й цілі лежать **у самому записі**, а не беруться через "
        "зв'язок з `users`: вони знімаються копією в мить дії, щоб запис пережив "
        "видалення акаунта, про який він розповідає.\n\n"
        "⚠️ `total` тут немає навмисно, на відміну від переліку користувачів: "
        "журнал росте роками, і `count(*)` по ньому коштував би проходу по всій "
        "таблиці на кожне гортання. Для кнопки «далі» вистачає `has_more`.\n\n"
        "Записи старші за строк зберігання прибирає щоденна задача, тож повної "
        "історії «від початку часів» тут немає." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def list_audit(
    moderator: ModeratorUser,
    session: SessionDep,
    limit: int = AuditLimitQuery,
    offset: int = AuditOffsetQuery,
) -> AdminAuditPage:
    """Загальна стрічка журналу — HTTP над готовим `list_recent_actions()`."""
    rows = await admin_audit.list_recent_actions(session, limit=limit, offset=offset)
    return _audit_page(rows, limit=limit, offset=offset)


@router.get(
    "/users/{user_id}/audit",
    response_model=AdminAuditPage,
    summary="Журнал дій над одним користувачем",
    description=(
        "Уся історія адміністративних дій **над цим акаунтом**, найсвіжіші згори: "
        "коли міняли тариф, коли блокували й за що, хто видав роль. Головний "
        "сценарій читання журналу — під нього ж заведений складений індекс.\n\n"
        "⚠️ **Це дії над ним, а не його дії.** Якщо цей користувач сам є "
        "адміністратором, зроблене **ним** сюди не потрапляє — воно є в загальній "
        "стрічці `GET /admin/audit`. Дві різні відповіді на два різні питання: "
        "«що з ним робили» і «що робив він».\n\n"
        "Неіснуючий `user_id` — `404`, а не порожня сторінка: адміністратор має "
        "право знати, що помилився ідентифікатором. Акаунт **без жодної дії** — "
        "це `200` і порожній `items`." + _ACCESS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def list_user_audit(
    moderator: ModeratorUser,
    session: SessionDep,
    user_id: int = UserIdPath,
    limit: int = AuditLimitQuery,
    offset: int = AuditOffsetQuery,
) -> AdminAuditPage:
    """Історія одного акаунта — HTTP над готовим `list_user_history()`.

    Користувач вантажиться, хоч сама вибірка його й не потребує (вона ходить за
    `target_user_id`). Це не зайвий запит, а різниця між `404` і `200 []`:
    порожня сторінка на неіснуючий id виглядала б як «дій не було», і
    адміністратор, що помилився цифрою, зробив би з цього неправильний
    висновок — саме тоді, коли шукає сліди.
    """
    await _load_user(session, user_id)
    rows = await admin_audit.list_user_history(
        session, target_user_id=user_id, limit=limit, offset=offset
    )
    return _audit_page(rows, limit=limit, offset=offset)


# ──────────────────────────────── Спільне ─────────────────────────────────


async def _load_user(session: SessionDep, user_id: int) -> User:
    """Знайти акаунт або `404`. Один вхід на всі п'ять маршрутів із `user_id`.

    `deleted_at` тут навмисно не перевіряється — те саме рішення, що в
    `POST /admin/users/{id}/plan`. Акаунт у вікні відновлення ще повертається
    входом, і саме він найчастіше й цікавить підтримку: людина написала, що не
    може увійти, і адміністратор має побачити чому, а не `404`. Приховувати від
    адміністратора рядок, який ще існує, — не безпека, а перешкода.
    """
    user = await session.get(User, user_id)
    if user is None:
        raise NotFoundError("Користувача не знайдено")
    return user


async def _card(session: SessionDep, user: User) -> AdminUserCard:
    """Зібрати картку — спільний хвіст усіх трьох мутуючих маршрутів.

    Мутація повертає **ту саму картку**, що й `GET`, а не голе `204`: клієнт
    бачить результат одразу, без другого запиту, і — важливіше — без спокуси
    домалювати новий стан у себе локально. Домальований стан розходиться з
    сервером рівно там, де правила складніші за «що надіслали, те й стало»,
    а тут вони саме такі.
    """
    aggregates = await user_admin.get_user_aggregates(session, user)
    extras = await user_admin.get_user_card_extras(session, user)
    return AdminUserCard.from_user_card(user, aggregates, extras)


async def _apply_block(
    session: SessionDep,
    *,
    request: Request,
    actor: User,
    user_id: int,
    blocked: bool,
    reason: str | None,
) -> AdminUserCard:
    """Спільне тіло блокування й розблокування — вони відрізняються одним бітом.

    Два маршрути замість одного з полем `blocked` у тілі — бо це різні дії з
    різними правами на причину й різними записами в журналі, і адреса має це
    називати. Але **виконуються** вони однаково, і копія цього тіла з
    перевернутим прапорцем була б рівно тим місцем, де перевірка прав колись
    з'явиться лише в одному з двох.

    🔴 Порядок кроків не довільний: спершу знайти ціль (`404`), потім
    перевірити стосунки (`403`), і лише тоді щось міняти. Перевірка прав **до**
    зміни означає, що відмова не лишає по собі нічого — ні в сесії, ні в
    журналі; закріплено тестом `test_refused_block_leaves_no_audit_row`.
    """
    user = await _load_user(session, user_id)
    user_admin.ensure_can_block(actor=actor, target=user)

    if user_admin.set_blocked(actor=actor, target=user, blocked=blocked):
        # Слід — лише на справжню зміну стану: повторне блокування вже
        # заблокованого успішне, але подією не є (див. `set_blocked()`).
        admin_audit.record_admin_action(
            session,
            actor=actor,
            action=AdminAction.USER_BLOCKED if blocked else AdminAction.USER_UNBLOCKED,
            target=user,
            reason=reason,
            details={"is_active": user.is_active},
            ip=client_ip(request),
        )
        # Один коміт на зміну й на слід. Порожнього коміту в гілці «нічого не
        # змінилося» не робимо: міняти нічого, і зайва транзакція лише додала б
        # рядок у лог БД.
        await session.commit()
        await session.refresh(user)

    return await _card(session, user)


def _audit_page(rows: Sequence[AdminAuditLog], *, limit: int, offset: int) -> AdminAuditPage:
    """Сторінка журналу з `has_more`, виведеним із **повноти сторінки**.

    `total` у цій відповіді немає (розбір — у докстрінгу `AdminAuditPage`), тож
    «чи є далі» доводиться визначати інакше: сторінка, набита під зав'язку,
    майже напевно не остання. Ціна цього наближення — одне зайве натискання
    «далі», яке приведе на порожню сторінку рівно тоді, коли записів було
    ціле число сторінок. Ціна альтернативи — `count(*)` по таблиці, що росте
    роками, на кожне гортання. Розмін очевидний.
    """
    return AdminAuditPage(
        items=[AdminAuditRead.from_row(row) for row in rows],
        limit=limit,
        offset=offset,
        has_more=len(rows) == limit,
    )
