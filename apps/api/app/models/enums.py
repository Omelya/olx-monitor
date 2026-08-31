"""Перелічувані типи схеми.

Скрізь використовуємо **нативні PostgreSQL enum**, а не varchar + CHECK:

* значення валідує сама БД, тож жоден скрипт чи ручний INSERT не покладе
  в колонку сміття на кшталт `"Sent"` або `"telegramm"`;
* enum займає 4 байти й порівнюється як int, а не як рядок;
* набори тут майже статичні, а те, що очікувано розширюватиметься
  (`notification_channel_type`, `notification_type`), уже заведене з усіма
  значеннями наперед — MVP шле лише в `telegram` і лише про `new_listing`, але
  `email`, `webpush` і `price_drop` уже існують у типах, тож нових DDL при їх
  увімкненні не буде.

⚠️ Запас «наперед» не безмежний: `webhook` у `notification_channel_type` і
типи подій стеження в `notification_type` довелося додавати вже міграціями
(`c3b8f4e10a95` і `d4a91f7c3e26`). Прийом працює для значень, які видно на
момент проєктування схеми, і не працює для тих, яких тоді ще не задумували.

Мінус нативних enum — `ALTER TYPE ... DROP VALUE` не існує (видалити значення
можна лише перестворенням типу). Для наших наборів це прийнятно: значення
додаються, а не зникають.

У Python усі enum — `StrEnum`, і в БД пишеться саме `value` (нижній регістр),
а не `name`; за це відповідає `values_callable` у `pg_enum()`.
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import Enum as SAEnum


class ChannelType(StrEnum):
    """Транспорт доставки сповіщень."""

    TELEGRAM = "telegram"
    EMAIL = "email"
    WEBPUSH = "webpush"
    #: Вихідний POST на адресу, яку задав користувач. Єдиний канал, доданий
    #: після початкової схеми, — тому й єдиний, що коштував `ALTER TYPE ... ADD
    #: VALUE` (міграція `c3b8f4e10a95`). Решту трьох завели наперед саме для
    #: того, щоб цього не робити; на четвертому запас скінчився.
    WEBHOOK = "webhook"


class ListingStatus(StrEnum):
    """Стан оголошення на боці OLX.

    `unknown` — коли перевірку зробити не вдалося (мережа, 5xx, бан):
    це не те саме, що «знято», і затирати ним `removed` не можна.
    """

    ACTIVE = "active"
    REMOVED = "removed"
    UNKNOWN = "unknown"


class WatchStatus(StrEnum):
    """Стан стеження за окремим оголошенням (`listing_watches.status`).

    ⚠️ Перехід у `gone` робить **тільки 410**. 404 стану не міняє — це та сама
    доктрина, що й у `ListingStatus`: 410 означає «оголошення точно було і
    зникло», 404 — «id не резолвиться», і з другого не випливає нічого.
    """

    #: Перевіряємо за періодом, який обрала людина.
    ACTIVE = "active"
    #: OLX відповів 410; `removed_at` проставлено, і наступні 24 години
    #: оголошення перевіряється далі — його можуть відновити.
    GONE = "gone"
    #: Відстрочка минула, оголошення не повернулося. Більше не перевіряється
    #: **ніколи**, але рядок лишається: людина має бачити в списку, що сталося.
    DELETED = "deleted"


class DeliveryStatus(StrEnum):
    """Стан доставки.

    Значення одне й те саме для рядка доставки (`notification_deliveries`) і
    для підсумку події (`notifications.delivery_status`) — саме тому тип у БД
    один. Правило згортання кількох доставок в один підсумок — у
    `app/services/delivery.py`.
    """

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class NotificationType(StrEnum):
    """Що саме сталося — тип події, про яку сповіщаємо.

    Ключ ідемпотентності в кожного типу свій (`notifications.event_key`), і
    саме тому типів може бути кілька на одне оголошення: `new_listing` — один
    раз на фільтр, `price_drop` — на кожне падіння ціни, про яке варто написати
    (правила — в `app/services/price_drop.py`).

    Джерел події два, і типи між ними не перетинаються: перші два належать
    **фільтрам**, останні чотири — **стеженням** за окремим оголошенням
    (`listing_watches`). Рівно одне з двох джерел заповнене в кожному рядку —
    за цим стежить `CHECK (num_nonnulls(filter_id, watch_id) = 1)`.
    """

    #: Фільтр знайшов оголошення, якого раніше не бачив.
    NEW_LISTING = "new_listing"
    #: Ціна відомого оголошення знизилася.
    PRICE_DROP = "price_drop"

    #: Ціна оголошення, за яким стежать, змінилася **в будь-який бік**.
    #: Свідомо окремий тип від `price_drop`: той належить фільтрам, рахується
    #: від уже сповіщеної ціни й має пороги проти спаму. Тут людина обрала
    #: конкретне оголошення й хоче знати про зміну, а не про «достатньо велику
    #: знижку».
    PRICE_CHANGE = "price_change"
    #: Змінився опис або заголовок — одна подія на двох.
    CONTENT_CHANGE = "content_change"
    #: Оголошення зняли (OLX відповів 410).
    LISTING_REMOVED = "listing_removed"
    #: Оголошення повернулося протягом 24-годинної відстрочки.
    LISTING_RESTORED = "listing_restored"


class NotificationSourceKind(StrEnum):
    """Звідки взялася подія: фільтр чи стеження за оголошенням.

    ⚠️ **Колонки під це немає й не треба.** Джерело вже записане в самому
    рядку — заповненим `filter_id` або `watch_id`, і `CHECK (num_nonnulls(...)
    = 1)` стежить, щоб рівно одне з них було непорожнім. Третя копія тієї ж
    правди могла б розійтися з першими двома.

    Тип потрібен там, де рядок уже покинув базу: у навантаженні для каналу
    (`app/channels/base.py`), у фактах сповіщення (`app/notifications/
    content.py`) і у відповіді історії (`app/schemas/notification.py`). Скрізь
    там від нього залежить, що саме показати людині — «Фільтр «Смартфони»» чи
    «Стеження», — і вгадувати це за текстом назви було б крихко. Той самий
    прийом, що й `seller_is_business` у `ListingView` та `failure` у
    `notification_deliveries`: машинам — значення, людям — текст поруч.
    """

    #: Подію породив фільтр (`notifications.filter_id`).
    FILTER = "filter"
    #: Подію породило стеження за окремим оголошенням (`notifications.watch_id`).
    WATCH = "watch"


class PollRunStatus(StrEnum):
    """Чим закінчився похід по фільтру — рядок у `poll_runs`.

    Дзеркалить `PollStatus` (`app/services/polling.py`) і додає одне значення,
    якого в ньому немає й бути не може: **`busy`**. Брак вільного слота
    (`OlxRequestSlot`) — це рішення координації, а не результат опитування:
    сервіс у цей момент навіть не запускався, тож повертати такий стан із
    `FilterPoller.poll()` немає звідки (`app/tasks/polling.py`).

    Два переліки замість одного — саме через цю асиметрію. Щоб вони не
    розійшлися мовчки, `tests/test_polling.py` тримає перевірку, що кожне
    значення `PollStatus` є й тут.

    ⚠️ **`skipped` тут ширший, ніж у `PollStatus`.** Крім «фільтр зник або
    вимкнений» він означає ще й «фільтр на бекофі після невдач», і розрізняє
    ці випадки колонка `backoff`, а не окреме значення типу: бекоф — це не
    підсумок походу, а причина, з якої походу не було.
    """

    #: Пройшли й записали.
    OK = "ok"
    #: Прохід не відбувся: фільтр зник, вимкнений, чужого користувача — або
    #: стояв на бекофі (`backoff = true`).
    SKIPPED = "skipped"
    #: Попереднє опитування цього фільтра ще тривало.
    LOCKED = "locked"
    #: Похід був, але провалився: OLX не відповів як треба, параметри невалідні,
    #: видача не записалася.
    FAILED = "failed"
    #: Вільного слота запиту до OLX не знайшлося — в OLX не ходили взагалі.
    BUSY = "busy"


class DeliveryFailure(StrEnum):
    """Чому доставка не вдалася — машиночитно, щоб UI не парсив текст помилки.

    Розрізняти ці два випадки важливо: `no_channel` — це не збій сервісу, а
    «ви ще не підключили жодного каналу», і показувати його червоним означає
    лякати користувача власною ж недоробленою настройкою.
    """

    #: Надсилати нікуди: жодного активного каналу доставки немає.
    NO_CHANNEL = "no_channel"
    #: Канал був, але відправка не вдалася — деталі в `error`.
    SEND_FAILED = "send_failed"


#: Імена типів у БД. Винесені в константи, бо потрібні ще й у міграції.
CHANNEL_TYPE_ENUM = "notification_channel_type"
LISTING_STATUS_ENUM = "listing_status"
WATCH_STATUS_ENUM = "watch_status"
DELIVERY_STATUS_ENUM = "notification_delivery_status"
NOTIFICATION_TYPE_ENUM = "notification_type"
DELIVERY_FAILURE_ENUM = "notification_delivery_failure"
POLL_RUN_STATUS_ENUM = "poll_run_status"


def pg_enum(python_enum: type[StrEnum], name: str) -> SAEnum:
    """Нативний PG-enum, що зберігає `value` (а не `name`) членів."""
    return SAEnum(
        python_enum,
        name=name,
        native_enum=True,
        values_callable=lambda enum_cls: [member.value for member in enum_cls],
    )
