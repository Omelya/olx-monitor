"""Перелічувані типи схеми.

Скрізь використовуємо **нативні PostgreSQL enum**, а не varchar + CHECK:

* значення валідує сама БД, тож жоден скрипт чи ручний INSERT не покладе
  в колонку сміття на кшталт `"Sent"` або `"telegramm"`;
* enum займає 4 байти й порівнюється як int, а не як рядок;
* набори тут майже статичні, а те, що очікувано розширюватиметься
  (`notification_channel_type`), уже заведене з усіма значеннями наперед —
  MVP реалізує лише `telegram`, але `email` і `webpush` уже існують у типі,
  тож нових DDL при їх увімкненні не буде.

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


class ListingStatus(StrEnum):
    """Стан оголошення на боці OLX.

    `unknown` — коли перевірку зробити не вдалося (мережа, 5xx, бан):
    це не те саме, що «знято», і затирати ним `removed` не можна.
    """

    ACTIVE = "active"
    REMOVED = "removed"
    UNKNOWN = "unknown"


class DeliveryStatus(StrEnum):
    """Стан доставки одного сповіщення."""

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


#: Імена типів у БД. Винесені в константи, бо потрібні ще й у міграції.
CHANNEL_TYPE_ENUM = "notification_channel_type"
LISTING_STATUS_ENUM = "listing_status"
DELIVERY_STATUS_ENUM = "notification_delivery_status"


def pg_enum(python_enum: type[StrEnum], name: str) -> SAEnum:
    """Нативний PG-enum, що зберігає `value` (а не `name`) членів."""
    return SAEnum(
        python_enum,
        name=name,
        native_enum=True,
        values_callable=lambda enum_cls: [member.value for member in enum_cls],
    )
