"""SQLAlchemy-моделі.

Кожну нову модель треба імпортувати сюди, інакше вона не потрапить у
`Base.metadata` і Alembic autogenerate її не побачить.

Опис сутностей і зв'язків — у `docs/schema.md`.
"""

from app.models.base import Base
from app.models.email_address import EMAIL_MAX_LENGTH, EmailAddress
from app.models.enums import (
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    ListingStatus,
    NotificationType,
)
from app.models.filter import Filter
from app.models.filter_match import FilterMatch
from app.models.listing import Listing
from app.models.listing_photo import ListingPhoto
from app.models.listing_snapshot import ListingSnapshot
from app.models.notification import Notification
from app.models.notification_channel import NotificationChannel
from app.models.notification_delivery import NotificationDelivery
from app.models.telegram_account import TelegramAccount
from app.models.user import User

__all__ = [
    "EMAIL_MAX_LENGTH",
    "Base",
    "ChannelType",
    "DeliveryFailure",
    "DeliveryStatus",
    "EmailAddress",
    "Filter",
    "FilterMatch",
    "Listing",
    "ListingPhoto",
    "ListingSnapshot",
    "ListingStatus",
    "Notification",
    "NotificationChannel",
    "NotificationDelivery",
    "NotificationType",
    "TelegramAccount",
    "User",
]
