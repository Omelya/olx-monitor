"""SQLAlchemy-моделі.

Кожну нову модель треба імпортувати сюди, інакше вона не потрапить у
`Base.metadata` і Alembic autogenerate її не побачить.

Опис сутностей і зв'язків — у `docs/schema.md`.
"""

from app.models.base import Base
from app.models.enums import ChannelType, DeliveryStatus, ListingStatus
from app.models.filter import Filter
from app.models.filter_match import FilterMatch
from app.models.listing import Listing
from app.models.listing_photo import ListingPhoto
from app.models.listing_snapshot import ListingSnapshot
from app.models.notification import Notification
from app.models.notification_channel import NotificationChannel
from app.models.telegram_account import TelegramAccount
from app.models.user import User

__all__ = [
    "Base",
    "ChannelType",
    "DeliveryStatus",
    "Filter",
    "FilterMatch",
    "Listing",
    "ListingPhoto",
    "ListingSnapshot",
    "ListingStatus",
    "Notification",
    "NotificationChannel",
    "TelegramAccount",
    "User",
]
