"""Звіт про авто: що реєстри знають про VIN з оголошення.

Читач сховища хвилі 2 — `vehicle_registrations`, `vehicle_oper_codes`,
`stolen_vehicles` — і єдиний, хто зводить їх в одну відповідь (М99, критерій 1).
Нічого не пише й не ходить у мережу: усе потрібне вже залили імпортери.

За зразком `app/services/price_benchmark.py`: видимість оголошення береться
спільною `listing_is_visible`, а не другою копією умови, і чуже чи неіснуюче
оголошення дає той самий `ListingNotFoundError` → 404. Розрізняти їх не можна
навмисно — інакше перебором `listing_id` можна дізнатися, що чуже оголошення
існує.

🔴 **Порожнеча тут має чотири різні імені, і плутати їх не можна.** Це головна
відмінність від бенчмарку, де станів було два. `no_vin` (73 % оголошень),
`invalid_vin` (13 % тих, де VIN є), `not_found` (21,1 % валідних VIN-ів) і
`found` — це чотири різні твердження про світ, і звести їх до «даних немає»
означало б збрехати в найважливішому: `not_found` **не означає «авто чисте»**,
бо реєстр веде дії лише з 2021 року.

🔴 **`not_wanted` кажемо лише тоді, коли знімок розшуку в нас є.** Порожня
таблиця `stolen_vehicles` — це «ми не перевіряли», а не «не в розшуку». Мітку
заливання дає `stolen_vehicles.last_import_at()`; без неї вердикт `unknown`.
Зіставлення — **лише точна рівність повного 17-знакового VIN**, обидва боки
через `normalize_vin`: пошук підрядком чи м'яке зіставлення за маркою дало
1,7 % хибних звинувачень (§2.5.5 п. 4), а обвинуватити невинного продавця
дорожче, ніж проґавити винного.

🔴 **Категорія перевіряється по гілці, і `None` — це не «не авто».** Ворота
перед звітом пропускають 108 «Легкові автомобілі» **разом із 96 марками під
нею** (`app/olx/taxonomy.is_passenger_car_category`); оголошення завжди лежить
у листку-марці, тож рівність кореню 108 закривала б звіт майже для всіх авто.
Оголошення **без** категорії (`category_id is None`) ворота проходить: невідома
категорія — це «не знаємо», і мовчки вимикати звіт ще для одного класу
оголошень дорожче, ніж показати його там, де предмет не авто (VIN усе одно
має пройти `parse_vin`, а без валідного VIN звіт нічого не стверджує).
Помічник на `None` відповідає «ні», тому умова тут перевіряє `None` окремо —
це навмисно, а не забута ланка.

⚠️ **Якщо снімок категорій недоступний, ворота звужуються до самої 108.**
Дерево читається з файла в пакеті (`app/olx/data/categories.json`), тобто в
проді воно є завжди, поки є образ; порожній снімок означав би зламану збірку.
Але якщо це станеться, підйом по `parent_id` дасть «ні» для всіх марок, і звіт
повернеться до `not_a_vehicle` — рівно до тієї поведінки, яку ця правка й
лікує. Помиляємось у бік «не показали зайвого», а не «показали чуже».

🔴 **Аукціонний блок читається звідси ж, але його порожнеча — найслабша з
усіх.** `auction_lots` наповнюється поштучно й вручну (див. модель), а не
знімком джерела: відсутність лоту за VIN не означає ні «авто не з аукціону»,
ні «аварій не було» — вона не означає навіть того, що ми дивилися. Тому стан
там `no_data` («не дивилися»), а не `not_found` («прочитали джерело, збігу
немає»), і цим він відрізняється від однойменного на вигляд стану реєстру.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auction_lot import AuctionLot
from app.models.enums import OdometerUnit, VehicleOperGroup
from app.models.listing import Listing
from app.models.stolen_vehicle import StolenVehicle
from app.models.vehicle_oper_code import VehicleOperCode
from app.models.vehicle_registration import VehicleRegistration
from app.models.vehicle_registry_import import VehicleRegistryImport
from app.olx import is_passenger_car_category
from app.olx.models import parse_vin, raw_vin
from app.schemas.vehicle_report import AuctionStatus, VehicleReportStatus, WantedVerdict
from app.services.listings import listing_is_visible
from app.services.price_benchmark import ListingNotFoundError
from app.services.stolen_vehicles import last_import_at

__all__ = [
    "AuctionLotView",
    "AuctionReport",
    "RegistryAction",
    "VehicleAttributes",
    "VehicleReport",
    "VehicleReportService",
]

#: Код операції «ЗНЯТТЯ З ОБЛІКУ У ЗВ`ЯЗКУ З ВИБРАКОВКОЮ» (§2.5.6). Окремою
#: константою, бо це єдиний код, який ми називаємо поіменно: для покупця він
#: означає, що авто офіційно списане, і ховати його в списку дій не можна.
SCRAPPED_OPER_CODE: Final = 540

#: Ключі `params[]` з атрибутами авто, як їх пише продавець. ⚠️ Без префіксів
#: `filter_enum_`/`filter_float_` — ті належать простору імен фільтрів пошуку,
#: а в тілі оголошення ключі короткі (див. `VIN_PARAM_KEY`).
BRAND_PARAM_KEY: Final = "car_brand"
MODEL_PARAM_KEY: Final = "car_model"
YEAR_PARAM_KEY: Final = "motor_year"
COLOR_PARAM_KEY: Final = "color"
BODY_PARAM_KEY: Final = "car_body"
FUEL_PARAM_KEY: Final = "fuel_type"
#: ⚠️ **У літрах**, тоді як реєстр зберігає см³ (`vehicle_registrations.capacity`).
ENGINE_PARAM_KEY: Final = "motor_engine_size_litre"

#: Скільки см³ в одному літрі — для приведення оголошення до одиниць реєстру.
CM3_PER_LITRE: Final = 1000

#: Стеля об'єму двигуна, вище якої значення — вочевидь не об'єм (найбільші
#: серійні двигуни легкових авто — близько 8 л). Захист від сміття в
#: `listings.raw`, а не бізнес-правило.
MAX_CAPACITY_CM3: Final = 100_000


@dataclass(frozen=True, slots=True)
class VehicleAttributes:
    """Атрибути авто з одного боку — реєстру або оголошення."""

    brand: str | None = None
    model: str | None = None
    make_year: int | None = None
    color: str | None = None
    body: str | None = None
    fuel: str | None = None
    #: Об'єм двигуна в **см³**, в одиницях реєстру.
    capacity: int | None = None

    def is_empty(self) -> bool:
        """Жодного заповненого поля — показувати нічого."""
        return all(
            value is None
            for value in (
                self.brand,
                self.model,
                self.make_year,
                self.color,
                self.body,
                self.fuel,
                self.capacity,
            )
        )


@dataclass(frozen=True, slots=True)
class RegistryAction:
    """Одна реєстраційна дія.

    Атрибути авто їдуть разом із дією (`attributes`), а не окремим запитом:
    у реєстрі вони лежать у тому самому рядку, і другий похід у базу за ними
    був би запитом по вже прочитаних даних.
    """

    registered_on: date
    oper_code: int
    name: str | None
    group: VehicleOperGroup
    #: Атрибути авто, як їх записали в цій конкретній дії. У технічних діях
    #: часто порожні — тому звірка збирається по полю, а не по останньому рядку.
    attributes: VehicleAttributes = field(default=VehicleAttributes())


@dataclass(frozen=True, slots=True)
class AuctionLotView:
    """Один аукціонний лот так, як його побачить клієнт.

    Копія рядка `auction_lots`, а не сам рядок: сервіс не віддає назовні
    об'єкти сесії (той самий підхід, що й для `RegistryAction`). Полів під
    фото тут немає — і не через те, що їх «ще не додали»: їх немає в моделі за
    рішенням власника продукту, тож `source_url` — єдина точка виходу на
    деталі.
    """

    source_url: str
    fetched_at: datetime
    lot_number: str | None = None
    auction: str | None = None
    sold_at: date | None = None
    sale_price: Decimal | None = None
    currency: str | None = None
    #: 🔴 Показ одометра — неповний без `odometer_unit`. Разом вони або є, або
    #: числа не існує: див. `has_odometer`.
    odometer_value: int | None = None
    odometer_unit: OdometerUnit | None = None
    primary_damage: str | None = None
    secondary_damage: str | None = None
    title_status: str | None = None
    make: str | None = None
    model: str | None = None
    year: int | None = None
    color: str | None = None

    def has_odometer(self) -> bool:
        """🔴 Чи можна взагалі показувати пробіг цього лота.

        Обидва поля або нічого. Число без одиниці в інтерфейсі, де всюди
        кілометри, читається як кілометри — а на аукціонах США це милі, тобто
        помилка в 1,6 раза на головному числі картки (45 000 mi = 72 400 км).
        У самих даних цю помилку не видно: обидва числа однаково правдоподібні.
        """
        return self.odometer_value is not None and self.odometer_unit is not None


@dataclass(frozen=True, slots=True)
class AuctionReport:
    """Аукціонний блок звіту: стан і лоти.

    🔴 Стан окремим полем, а не «порожній список = нічого немає»: порожній
    список клієнт прочитає як добру новину, а тут вона не заслужена.
    """

    status: AuctionStatus
    #: Усі лоти за VIN, від найсвіжішого продажу до найдавнішого.
    lots: tuple[AuctionLotView, ...] = ()


@dataclass(frozen=True, slots=True)
class VehicleReport:
    """Відповідь звіту: стан, звірка, ланцюжок дій і вердикт розшуку."""

    status: VehicleReportStatus
    vin: str | None = None
    registry: VehicleAttributes | None = None
    listing: VehicleAttributes | None = None
    actions: tuple[RegistryAction, ...] = ()
    #: 🔴 Скільки дій групи `owner_change`, а **не** «скільки власників».
    #: `None`, коли рахувати нема чого.
    owner_changes: int | None = None
    scrapped: bool | None = None
    wanted: WantedVerdict = WantedVerdict.UNKNOWN
    registry_updated_at: datetime | None = None
    imported_at: datetime | None = None
    #: Аукціонний блок. Присутній **завжди**: у станів без VIN він
    #: `AuctionStatus.NO_VIN` із порожнім списком, а не `None`, бо порожнеча
    #: тут теж має ім'я.
    auction: AuctionReport = field(default=AuctionReport(status=AuctionStatus.NO_VIN))


class VehicleReportService:
    """Читач реєстрів: що відомо про авто з оголошення."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_listing(self, user_id: int, listing_id: int) -> VehicleReport:
        """Звіт для одного оголошення, видимого цій людині.

        Чуже або неіснуюче оголошення — `ListingNotFoundError` (404), однаково
        для обох випадків.
        """
        listing = await self._visible_listing(user_id, listing_id)
        return await self.for_listing_row(listing)

    async def for_listing_row(self, listing: Listing) -> VehicleReport:
        """Те саме, але від уже здобутого оголошення — щоб не ходити в базу двічі.

        Виділено окремо за зразком `PriceBenchmarkService.for_price`: сюди ж
        прийде майбутній читач, у якого оголошення вже на руках.
        """
        params = listing.raw.get("params") if isinstance(listing.raw, dict) else None
        claimed = _listing_attributes(params)

        # 🔴 Категорію перевіряємо ДО VIN, а не лише коли VIN не знайшовся.
        # У запчастин і причепів у `vin_number` цілком може лежати справжній
        # VIN донорського авто — і звіт про нього був би звітом не про той
        # предмет: ланцюжок чужих власників, а в найгіршому разі й
        # «авто в розшуку» на оголошенні про двері.
        #
        # 🔴 **По гілці, а не рівністю 108.** Оголошення живуть у листках-марках
        # (Kia — 1037, BMW — 973; під 108 їх 96), а в самій 108 не лежить жодне.
        # Рівність кореню відкидала б як «не авто» практично кожне справжнє
        # автооголошення, і звіт для них не малювався б ніколи (задача #1041).
        # Питання про гілку ставимо тим самим помічником, що й полінг
        # (`app/tasks/polling.py`, `_autoria_suits_filter`), — другого читача
        # `categories.json` у проєкті бути не повинно.
        if listing.category_id is not None and not is_passenger_car_category(listing.category_id):
            return VehicleReport(
                status=VehicleReportStatus.NOT_A_VEHICLE,
                listing=None if claimed.is_empty() else claimed,
            )

        vin = parse_vin(params)
        if vin is None:
            status = _empty_status(params)
            # Без валідного VIN шукати нема за чим, і розшук теж мовчить:
            # м'яке зіставлення за маркою тут заборонене свідомо.
            return VehicleReport(
                status=status,
                listing=None if claimed.is_empty() else claimed,
            )

        actions = await self._actions(vin)
        wanted = await self._wanted(vin)
        auction = await self._auction(vin)
        updated_at, imported_at = await self._freshness()

        if not actions:
            # 🔴 Не «авто чисте»: набір починається з 2021 року.
            return VehicleReport(
                status=VehicleReportStatus.NOT_FOUND,
                vin=vin,
                listing=None if claimed.is_empty() else claimed,
                wanted=wanted,
                registry_updated_at=updated_at,
                imported_at=imported_at,
                # 🔴 Аукціонний блок живе незалежно від реєстру МВС: це різні
                # джерела й різні питання. `not_found` у реєстрі цілком
                # сумісний із знайденим лотом — авто, ввезене після аукціону й
                # відтоді не перереєстроване, виглядає саме так.
                auction=auction,
            )

        return VehicleReport(
            status=VehicleReportStatus.FOUND,
            vin=vin,
            registry=_registry_attributes(actions),
            listing=None if claimed.is_empty() else claimed,
            actions=actions,
            owner_changes=sum(
                1 for action in actions if action.group is VehicleOperGroup.OWNER_CHANGE
            ),
            scrapped=any(action.oper_code == SCRAPPED_OPER_CODE for action in actions),
            wanted=wanted,
            registry_updated_at=updated_at,
            imported_at=imported_at,
            auction=auction,
        )

    async def _visible_listing(self, user_id: int, listing_id: int) -> Listing:
        """Оголошення, якщо людина його бачить: знайшов фільтр або вона стежить."""
        listing = await self._session.scalar(_visible(user_id, listing_id))
        if listing is None:
            raise ListingNotFoundError
        return listing

    async def _actions(self, vin: str) -> tuple[RegistryAction, ...]:
        """Ланцюжок дій за VIN — 🔴 відсортований **нами**, за `registered_on`.

        У файлі МВС 25,9 % історій лежать не за датою, і індекс
        `ix_vehicle_registrations_vin_registered_on` існує саме для цього
        сортування. Покладатися на порядок рядків у таблиці не можна.

        Довідник підчеплюється `LEFT JOIN`-ом навмисно: `oper_code` не є
        зовнішнім ключем, і код, якого МВС не розшифровує, має лишитися в
        ланцюжку з `name: null`, а не зникнути з нього.
        """
        statement = (
            select(VehicleRegistration, VehicleOperCode)
            .outerjoin(
                VehicleOperCode,
                VehicleOperCode.code == VehicleRegistration.oper_code,
            )
            .where(VehicleRegistration.vin == vin)
            .order_by(
                VehicleRegistration.registered_on.asc(),
                VehicleRegistration.oper_code.asc(),
            )
        )
        rows = await self._session.execute(statement)
        return tuple(
            RegistryAction(
                registered_on=registration.registered_on,
                oper_code=registration.oper_code,
                name=code.name if code is not None else None,
                group=code.group if code is not None else VehicleOperGroup.UNKNOWN,
                attributes=VehicleAttributes(
                    brand=registration.brand,
                    model=registration.model,
                    make_year=registration.make_year,
                    color=registration.color,
                    body=registration.body,
                    fuel=registration.fuel,
                    capacity=registration.capacity,
                ),
            )
            for registration, code in rows
        )

    async def _wanted(self, vin: str) -> WantedVerdict:
        """Вердикт розшуку — лише за точною рівністю повного VIN.

        ⚠️ `not_wanted` можна казати **лише якщо знімок узагалі заливався**:
        порожня таблиця означає «не перевіряли», а не «не в розшуку».
        """
        if await last_import_at(self._session) is None:
            return WantedVerdict.UNKNOWN
        found = await self._session.scalar(
            select(StolenVehicle.id).where(StolenVehicle.vin == vin).limit(1)
        )
        return WantedVerdict.WANTED if found is not None else WantedVerdict.NOT_WANTED

    async def _auction(self, vin: str) -> AuctionReport:
        """Аукціонні лоти за VIN — 🔴 **усі**, від найсвіжішого продажу.

        **Чому всі, а не найсвіжіший.** Одне авто цілком могли продати на
        аукціоні двічі: розбили, відновили, розбили знову. Саме ця
        послідовність і є аукціонною історією, заради якої сховище заведене, —
        показати лише останній лот означало б приховати від покупця рівно
        найцікавіше («два роки тому це авто вже було в тоталі»). Тому в таблиці
        й унікальність стоїть на `source_url`, а не на `vin`: склеювати лоти
        нема за чим і нема навіщо.

        **Порядок — від найновішого продажу до найдавнішого.** Читач дивиться
        на «що з ним було востаннє» першим; це протилежно до реєстрових дій,
        де ланцюжок читається від початку, бо там важлива послідовність, а не
        останній стан. `sold_at` nullable, тож лоти без дати йдуть у кінець
        (`NULLS LAST`): «дату не розпізнали» не має вдавати найсвіжішу подію.
        Друга колонка сортування — `id`, щоб порядок був стабільним між
        запитами, коли дати збігаються.

        ⚠️ **Порожня вибірка — це «ми не дивилися цей VIN», а не «лотів
        немає».** Сховище наповнюється поштучно; про це — `AuctionStatus.NO_DATA`
        і докстрінг моделі.
        """
        rows = await self._session.scalars(
            select(AuctionLot)
            .where(AuctionLot.vin == vin)
            .order_by(AuctionLot.sold_at.desc().nullslast(), AuctionLot.id.desc())
        )
        lots = tuple(
            AuctionLotView(
                source_url=lot.source_url,
                fetched_at=lot.fetched_at,
                lot_number=lot.lot_number,
                auction=lot.auction,
                sold_at=lot.sold_at,
                sale_price=lot.sale_price,
                currency=lot.currency,
                odometer_value=lot.odometer_value,
                odometer_unit=lot.odometer_unit,
                primary_damage=lot.primary_damage,
                secondary_damage=lot.secondary_damage,
                title_status=lot.title_status,
                make=lot.make,
                model=lot.model,
                year=lot.year,
                color=lot.color,
            )
            for lot in rows
        )
        if not lots:
            return AuctionReport(status=AuctionStatus.NO_DATA)
        return AuctionReport(status=AuctionStatus.FOUND, lots=lots)

    async def _freshness(self) -> tuple[datetime | None, datetime | None]:
        """Свіжість набору МВС: коли МВС оновило ресурс і коли залили ми.

        Береться найновіший рік — саме він задає, наскільки свіжа відповідь
        загалом. ⚠️ Лаг публікації — від 11 днів, тому відповідь не має
        обіцяти «актуально на сьогодні»; про це каже опис поля в схемі.
        """
        row = (
            await self._session.execute(
                select(
                    VehicleRegistryImport.resource_modified_at,
                    VehicleRegistryImport.imported_at,
                )
                .order_by(VehicleRegistryImport.source_year.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return None, None
        return row[0], row[1]


def _empty_status(params: Any) -> VehicleReportStatus:
    """Чому VIN-а немає: продавець не вказав його чи вказав не VIN.

    Категорію тут уже не перевіряють — це зробив викликач, до пошуку VIN.
    """
    # Значення в полі є, але `normalize_vin` його відкинув — 13 % тих, де VIN
    # заповнений: там і `1111111`, і номери кузова радянських авто.
    if raw_vin(params) is not None:
        return VehicleReportStatus.INVALID_VIN
    return VehicleReportStatus.NO_VIN


def _registry_attributes(actions: tuple[RegistryAction, ...]) -> VehicleAttributes | None:
    """Атрибути авто за реєстром — з найсвіжішої дії, у якій вони заповнені.

    Поле за полем, а не «останній рядок цілком»: у частині дій атрибути
    порожні, і брати рядок цілком означало б втратити марку через те, що
    остання дія була технічною.
    """
    picked: dict[str, Any] = {}
    for action in reversed(actions):
        for name in ("brand", "model", "make_year", "color", "body", "fuel", "capacity"):
            if picked.get(name) is None:
                picked[name] = getattr(action.attributes, name)
    attributes = VehicleAttributes(**picked)
    return None if attributes.is_empty() else attributes


def _listing_attributes(params: Any) -> VehicleAttributes:
    """Те, що про авто каже саме оголошення, — для звірки з реєстром."""
    return VehicleAttributes(
        brand=_param_text(params, BRAND_PARAM_KEY),
        model=_param_text(params, MODEL_PARAM_KEY),
        make_year=_param_int(params, YEAR_PARAM_KEY),
        color=_param_text(params, COLOR_PARAM_KEY),
        body=_param_text(params, BODY_PARAM_KEY),
        fuel=_param_text(params, FUEL_PARAM_KEY),
        capacity=_param_capacity(params),
    )


def _param_value(params: Any, key: str) -> Any:
    """Сире значення параметра: і голий рядок, і `{"key"|"label": …}`."""
    if not isinstance(params, list):
        return None
    for param in params:
        if isinstance(param, dict) and param.get("key") == key:
            value = param.get("value")
            if isinstance(value, dict):
                return value.get("label") or value.get("key")
            return value
    return None


def _param_text(params: Any, key: str) -> str | None:
    value = _param_value(params, key)
    if isinstance(value, str):
        return value.strip() or None
    return None


def _param_int(params: Any, key: str) -> int | None:
    value = _param_value(params, key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _param_capacity(params: Any) -> int | None:
    """Об'єм двигуна оголошення → **см³**, в одиницях реєстру.

    ⚠️ OLX пише літри (`1.968`), реєстр зберігає см³ (`1968`). Без приведення
    звірка показувала б «1.9 проти 1968» і виглядала б як розбіжність там, де
    її немає.
    """
    value = _param_value(params, ENGINE_PARAM_KEY)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        litres = Decimal(str(value).strip().replace(",", "."))
        # ⚠️ `Decimal` мовчки приймає `Infinity` і `1e10000`, а `int()` на них
        # падає (`OverflowError` / `ValueError`). Значення приходить із
        # `listings.raw`, тобто з чужих рук, і через об'єм двигуна — поле,
        # без якого звіт цілком осмислений, — весь маршрут віддавав би 500.
        if not litres.is_finite() or litres <= 0:
            return None
        capacity = int(litres * CM3_PER_LITRE)
    except (InvalidOperation, ArithmeticError, ValueError):
        return None
    return capacity if 0 < capacity <= MAX_CAPACITY_CM3 else None


def _visible(user_id: int, listing_id: int) -> Select[tuple[Listing]]:
    """Оголошення, видиме цій людині. Умова — спільна, з `services/listings.py`."""
    return select(Listing).where(
        Listing.id == listing_id,
        listing_is_visible(user_id, listing_id),
    )
