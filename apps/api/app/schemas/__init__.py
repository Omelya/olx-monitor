"""Pydantic-схеми: контракт HTTP-шару.

Моделі SQLAlchemy назовні не віддаються ніколи — між БД і клієнтом завжди
стоїть схема з цього пакета. Так у відповідь не потрапить `password_hash`
навіть якщо хтось додасть його в модель.
"""

from app.schemas.auth import (
    LoginRequest,
    LoginResult,
    LogoutRequest,
    MfaChallenge,
    MfaLoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.channel import (
    ChannelTestResult,
    NotificationChannelRead,
    TelegramLinkRead,
)
from app.schemas.dictionary import (
    CategoryFilterKind,
    CategoryFilterList,
    CategoryFilterRead,
    CategoryFilterValueRead,
    CategoryFilterValueType,
    CategoryList,
    CategoryRead,
    CityList,
    CityRead,
    DictionarySource,
    DistrictList,
    DistrictRead,
    RegionList,
    RegionRead,
)
from app.schemas.filter import (
    FilterActiveUpdate,
    FilterCreate,
    FilterParams,
    FilterRead,
    FilterUpdate,
    ItemState,
    OwnerType,
    SortBy,
)
from app.schemas.mfa import (
    MfaConfirmRequest,
    MfaDisableRequest,
    MfaRecoveryCodes,
    MfaSetupRead,
    MfaStatusRead,
)
from app.schemas.notification import (
    ListingChange,
    NotificationDeliveryRead,
    NotificationListing,
    NotificationPage,
    NotificationRead,
    NotificationSourceRef,
)
from app.schemas.price_benchmark import (
    BenchmarkVerdict,
    PriceBenchmarkRead,
    SegmentScope,
)
from app.schemas.user import UserRead
from app.schemas.watch import (
    CHECK_INTERVAL_PRESETS,
    WatchCreate,
    WatchListing,
    WatchRead,
    WatchUpdate,
)

__all__ = [
    "CHECK_INTERVAL_PRESETS",
    "BenchmarkVerdict",
    "CategoryFilterKind",
    "CategoryFilterList",
    "CategoryFilterRead",
    "CategoryFilterValueRead",
    "CategoryFilterValueType",
    "CategoryList",
    "CategoryRead",
    "ChannelTestResult",
    "CityList",
    "CityRead",
    "DictionarySource",
    "DistrictList",
    "DistrictRead",
    "FilterActiveUpdate",
    "FilterCreate",
    "FilterParams",
    "FilterRead",
    "FilterUpdate",
    "ItemState",
    "ListingChange",
    "LoginRequest",
    "LoginResult",
    "LogoutRequest",
    "MfaChallenge",
    "MfaConfirmRequest",
    "MfaDisableRequest",
    "MfaLoginRequest",
    "MfaRecoveryCodes",
    "MfaSetupRead",
    "MfaStatusRead",
    "NotificationChannelRead",
    "NotificationDeliveryRead",
    "NotificationListing",
    "NotificationPage",
    "NotificationRead",
    "NotificationSourceRef",
    "OwnerType",
    "PriceBenchmarkRead",
    "RefreshRequest",
    "RegionList",
    "RegionRead",
    "RegisterRequest",
    "SegmentScope",
    "SortBy",
    "TelegramLinkRead",
    "TokenPair",
    "UserRead",
    "WatchCreate",
    "WatchListing",
    "WatchRead",
    "WatchUpdate",
]
