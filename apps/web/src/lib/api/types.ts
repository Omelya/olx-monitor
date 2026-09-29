/**
 * Зручні псевдоніми до типів зі згенерованої схеми.
 *
 * `schema.d.ts` руками не правиться — він перегенеровується з `/openapi.json`
 * (`pnpm generate:api`). Цей файл лише дає коротші імена, щоб решта коду не
 * писала `components["schemas"]["FilterRead"]` у кожному рядку.
 */

import type { components } from "./schema";

export type FilterRead = components["schemas"]["FilterRead"];
export type FilterCreate = components["schemas"]["FilterCreate"];
export type FilterUpdate = components["schemas"]["FilterUpdate"];
export type FilterParams = components["schemas"]["FilterParams"];
export type FilterWarning = components["schemas"]["FilterWarning"];
export type FilterListingPage = components["schemas"]["FilterListingPage"];
export type FilterListingRead = components["schemas"]["FilterListingRead"];
export type FilterWarningReason = components["schemas"]["FilterWarningReason"];
export type Currency = components["schemas"]["Currency"];
export type ItemState = components["schemas"]["ItemState"];
export type OwnerType = components["schemas"]["OwnerType"];
export type SortBy = components["schemas"]["SortBy"];
export type NotificationChannelRead = components["schemas"]["NotificationChannelRead"];
export type NotificationPage = components["schemas"]["NotificationPage"];
export type NotificationListingPage = components["schemas"]["NotificationListingPage"];
export type NotificationListingRead = components["schemas"]["NotificationListingRead"];
export type NotificationRead = components["schemas"]["NotificationRead"];
export type NotificationDeliveryRead = components["schemas"]["NotificationDeliveryRead"];
export type NotificationListing = components["schemas"]["NotificationListing"];
export type NotificationPriceDrop = components["schemas"]["NotificationPriceDrop"];
export type NotificationCheapPrice = components["schemas"]["NotificationCheapPrice"];
export type NotificationVersion = components["schemas"]["NotificationVersion"];
export type NotificationSourceRef = components["schemas"]["NotificationSourceRef"];
export type NotificationSourceKind = components["schemas"]["NotificationSourceKind"];
export type NotificationType = components["schemas"]["NotificationType"];
export type ListingStatus = components["schemas"]["ListingStatus"];
export type PriceBenchmarkRead = components["schemas"]["PriceBenchmarkRead"];
export type BenchmarkVerdict = components["schemas"]["BenchmarkVerdict"];
export type SegmentScope = components["schemas"]["SegmentScope"];
export type BenchmarkPrecision = components["schemas"]["BenchmarkPrecision"];
export type VehicleReportRead = components["schemas"]["VehicleReportRead"];
export type VehicleReportStatus = components["schemas"]["VehicleReportStatus"];
export type VehicleAttributes = components["schemas"]["VehicleAttributes"];
export type RegistryAction = components["schemas"]["RegistryAction"];
/** Клас реєстраційної дії — закритий словник, на ньому будуються повні `Record<…>`. */
export type VehicleOperGroup = components["schemas"]["VehicleOperGroup"];
export type WantedVerdict = components["schemas"]["WantedVerdict"];
export type AuctionReportRead = components["schemas"]["AuctionReportRead"];
export type AuctionLotRead = components["schemas"]["AuctionLotRead"];
/** 🔴 Стан аукціонного блоку. `no_data` — «ми не дивилися», а не «лотів немає». */
export type AuctionStatus = components["schemas"]["AuctionStatus"];
/** Одиниця пробігу з аукціону. Без неї число показувати не можна. */
export type OdometerUnit = components["schemas"]["OdometerUnit"];
export type ListingChange = components["schemas"]["ListingChange"];
export type ListingType = components["schemas"]["ListingType"];
export type ChannelType = components["schemas"]["ChannelType"];
export type DeliveryStatus = components["schemas"]["DeliveryStatus"];
export type DeliveryFailure = components["schemas"]["DeliveryFailure"];
export type ChannelDeliveryState = components["schemas"]["ChannelDeliveryState"];
export type TelegramLinkRead = components["schemas"]["TelegramLinkRead"];
export type EmailConfirmationRead = components["schemas"]["EmailConfirmationRead"];
export type EmailConfirmResult = components["schemas"]["EmailConfirmResult"];
export type EmailVerificationRead = components["schemas"]["EmailVerificationRead"];
export type EmailVerificationResult = components["schemas"]["EmailVerificationResult"];
export type EmailUnsubscribeResult = components["schemas"]["EmailUnsubscribeResult"];
export type WatchRead = components["schemas"]["WatchRead"];
export type WatchCreate = components["schemas"]["WatchCreate"];
export type WatchUpdate = components["schemas"]["WatchUpdate"];
export type WatchListing = components["schemas"]["WatchListing"];
export type WatchStatus = components["schemas"]["WatchStatus"];
export type WebPushKeyRead = components["schemas"]["WebPushKeyRead"];
export type WebPushSubscriptionCreate = components["schemas"]["WebPushSubscriptionCreate"];
export type WebPushUnsubscribeResult = components["schemas"]["WebPushUnsubscribeResult"];
export type WebhookChannelCreate = components["schemas"]["WebhookChannelCreate"];
export type WebhookChannelCreated = components["schemas"]["WebhookChannelCreated"];
export type RegionRead = components["schemas"]["RegionRead"];
export type CityRead = components["schemas"]["CityRead"];
export type DistrictRead = components["schemas"]["DistrictRead"];
export type CategoryRead = components["schemas"]["CategoryRead"];
export type CategoryFilterRead = components["schemas"]["CategoryFilterRead"];
export type CategoryFilterList = components["schemas"]["CategoryFilterList"];
export type CategoryFilterKind = components["schemas"]["CategoryFilterKind"];
export type CategoryFilterValueRead = components["schemas"]["CategoryFilterValueRead"];
export type RegionList = components["schemas"]["RegionList"];
export type CityList = components["schemas"]["CityList"];
export type DistrictList = components["schemas"]["DistrictList"];
export type CategoryList = components["schemas"]["CategoryList"];
export type DictionarySource = components["schemas"]["DictionarySource"];
export type TokenPair = components["schemas"]["TokenPair"];
/** Друга форма відповіді логіна: челендж замість токенів (`mfa_required: true`). */
export type MfaChallenge = components["schemas"]["MfaChallenge"];
export type MfaStatusRead = components["schemas"]["MfaStatusRead"];
export type MfaSetupRead = components["schemas"]["MfaSetupRead"];
export type MfaRecoveryCodes = components["schemas"]["MfaRecoveryCodes"];
export type PasswordChangeRequest = components["schemas"]["PasswordChangeRequest"];
export type AdminOverviewRead = components["schemas"]["AdminOverviewRead"];
export type PollingOverviewRead = components["schemas"]["PollingOverviewRead"];
export type PollHealthRead = components["schemas"]["PollHealthRead"];
export type OlxOverviewRead = components["schemas"]["OlxOverviewRead"];
export type QueueOverviewRead = components["schemas"]["QueueOverviewRead"];
export type AdminUserPage = components["schemas"]["AdminUserPage"];
export type AdminUserRead = components["schemas"]["AdminUserRead"];
export type AdminUserCard = components["schemas"]["AdminUserCard"];
export type UserAggregatesRead = components["schemas"]["UserAggregatesRead"];
export type UserLoadRead = components["schemas"]["UserLoadRead"];
export type UserContentPage = components["schemas"]["UserContentPage"];
export type ContentFilterRead = components["schemas"]["ContentFilterRead"];
export type ContentListingRead = components["schemas"]["ContentListingRead"];
export type AdminAuditPage = components["schemas"]["AdminAuditPage"];
export type AdminAuditRead = components["schemas"]["AdminAuditRead"];
/** Закритий словник дій журналу — на ньому будуються повні `Record<…>` підписів. */
export type AdminAction = components["schemas"]["AdminAction"];
export type SourcesStatus = components["schemas"]["SourcesStatus"];
export type SourceToggle = components["schemas"]["SourceToggle"];
export type SuspiciousPageRead = components["schemas"]["SuspiciousPageRead"];
export type SuspiciousAccountRead = components["schemas"]["SuspiciousAccountRead"];
export type SuspiciousSignalRead = components["schemas"]["SuspiciousSignalRead"];
export type UserRead = components["schemas"]["UserRead"];
/** Роль в адмініструванні сервісу — те саме об'єднання, що в `UserRead.role`. */
export type UserRole = UserRead["role"];
export type PlanList = components["schemas"]["PlanList"];
export type PlanRead = components["schemas"]["PlanRead"];
/** Машинна назва полиці — те саме об'єднання, що в `UserRead.plan` і `PlanRead.name`. */
export type PlanName = PlanRead["name"];
export type ErrorResponse = components["schemas"]["ErrorResponse"];
export type ErrorDetail = components["schemas"]["ErrorDetail"];
