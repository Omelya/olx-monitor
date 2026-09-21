"""SQLAlchemy-моделі.

Кожну нову модель треба імпортувати сюди, інакше вона не потрапить у
`Base.metadata` і Alembic autogenerate її не побачить.

Опис сутностей і зв'язків — у `docs/schema.md`.
"""

from app.models.admin_audit_log import AdminAuditLog
from app.models.auction_lot import (
    AUCTION_MAX_LENGTH,
    LOT_NUMBER_MAX_LENGTH,
    SOURCE_URL_MAX_LENGTH,
    AuctionLot,
)
from app.models.auth_event import (
    IP_MAX_LENGTH,
    USER_AGENT_MAX_LENGTH,
    AuthEvent,
)
from app.models.base import Base
from app.models.email_address import EMAIL_MAX_LENGTH, EmailAddress
from app.models.enums import (
    AdminAction,
    AuthEventType,
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    ListingSource,
    ListingStatus,
    NotificationSourceKind,
    NotificationType,
    OdometerUnit,
    PollRunStatus,
    VehicleOperGroup,
    WatchStatus,
)
from app.models.filter import Filter
from app.models.filter_match import FilterMatch
from app.models.listing import Listing
from app.models.listing_photo import ListingPhoto
from app.models.listing_snapshot import ListingSnapshot
from app.models.listing_watch import (
    DEFAULT_CHECK_INTERVAL_SECONDS as WATCH_DEFAULT_CHECK_INTERVAL_SECONDS,
)
from app.models.listing_watch import (
    REMOVED_GRACE_PERIOD,
    REMOVED_GRACE_PERIOD_SECONDS,
    ListingWatch,
)
from app.models.notification import Notification
from app.models.notification_channel import NotificationChannel
from app.models.notification_delivery import NotificationDelivery
from app.models.poll_run import PollRun
from app.models.price_aggregate import PriceAggregate
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES, RegistryImport
from app.models.runtime_setting import (
    RUNTIME_AUTORIA_ENABLED,
    RUNTIME_SETTING_KEY_MAX_LENGTH,
    RUNTIME_SETTING_VALUE_MAX_LENGTH,
    RuntimeSetting,
)
from app.models.stolen_vehicle import StolenVehicle
from app.models.telegram_account import TelegramAccount
from app.models.user import User
from app.models.user_mfa import UserRecoveryCode, UserTotp
from app.models.vehicle_oper_code import SEED_OPER_CODES, VehicleOperCode
from app.models.vehicle_registration import VehicleRegistration
from app.models.vehicle_registry_import import VehicleRegistryImport

__all__ = [
    "AUCTION_MAX_LENGTH",
    "EMAIL_MAX_LENGTH",
    "IP_MAX_LENGTH",
    "LOT_NUMBER_MAX_LENGTH",
    "REGISTRY_STOLEN_VEHICLES",
    "REMOVED_GRACE_PERIOD",
    "REMOVED_GRACE_PERIOD_SECONDS",
    "RUNTIME_AUTORIA_ENABLED",
    "RUNTIME_SETTING_KEY_MAX_LENGTH",
    "RUNTIME_SETTING_VALUE_MAX_LENGTH",
    "SEED_OPER_CODES",
    "SOURCE_URL_MAX_LENGTH",
    "USER_AGENT_MAX_LENGTH",
    "WATCH_DEFAULT_CHECK_INTERVAL_SECONDS",
    "AdminAction",
    "AdminAuditLog",
    "AuctionLot",
    "AuthEvent",
    "AuthEventType",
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
    "ListingSource",
    "ListingStatus",
    "ListingWatch",
    "Notification",
    "NotificationChannel",
    "NotificationDelivery",
    "NotificationSourceKind",
    "NotificationType",
    "OdometerUnit",
    "PollRun",
    "PollRunStatus",
    "PriceAggregate",
    "RegistryImport",
    "RuntimeSetting",
    "StolenVehicle",
    "TelegramAccount",
    "User",
    "UserRecoveryCode",
    "UserTotp",
    "VehicleOperCode",
    "VehicleOperGroup",
    "VehicleRegistration",
    "VehicleRegistryImport",
    "WatchStatus",
]
