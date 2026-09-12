"""Схема звіту про авто: що реєстр МВС знає про VIN з оголошення.

Місія М99, критерій 1 — контракт **читача** сховища хвилі 2
(`vehicle_registrations`, `stolen_vehicles`). Сама відповідь збирається в
`app/services/vehicle_report.py`; тут — те, як вона виглядає назовні, і чому
саме так.

За зразком `app/schemas/price_benchmark.py`, і зразок тут не декоративний:
головна думка та сама — **порожнеча має ім'я**. Різниця лише в тому, що станів
«нічого не знайшли» тут не один, а чотири, і плутати їх не можна.

🔴 **`not_found` — це НЕ «авто чисте».** Найважливіше речення цього модуля.
Набір МВС починається з 2021 року; авто, яке після 2021-го не міняло власника,
не перереєстровували й не знімали з обліку, у вивантаженні просто відсутнє —
21,1 % валідних VIN-ів (§2.5.6). Клієнт, який надрукує на цьому місці «перевірка
пройдена», збреше користувачу. Тому стан називається `not_found` («у реєстрі не
знайшли»), а не `clean`, і його опис починається з того, чим він **не** є.

🔴 **`no_vin` — теж відповідь, а не помилка.** 73 % оголошень не мають VIN
(§2.5.5 п. 2), тобто це найчастіший стан звіту, а не крайній випадок. Ні 404, ні
порожній об'єкт, ні `null` замість звіту: названий стан, з якого UI будує
«продавець не вказав VIN», а не спіннер, що крутиться вічно.

🔴 **«Дій у реєстрі», а не «власників».** Повнота набору не перевірена (межа 1
§2.5.6): якщо якийсь клас дій не потрапляє у вивантаження, ланцюжок тихо
неповний. Тому поля названі `registry_actions` і `owner_changes_since_2021`, а
описи кажуть «у реєстрі з 2021 року — N», і жодне не дає клієнту надрукувати
«авто мало N власників» — це твердження, якого дані не витримують.

⚠️ **Пробігу й ДТП тут немає й не буде.** Критерій 6: безкоштовного джерела
немає, а колонки пробігу немає в самому наборі МВС. Полів під них у схемі не
заведено **навмисно** — `null` у полі `mileage` UI прочитав би як «ще не
завантажилось» і намалював би спіннер замість чесного «ми цього не знаємо».
Відсутнє поле не бреше; порожнє — бреше.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import VehicleOperGroup

#: Назва джерела для атрибуції. CC-BY вимагає називати правовласника, і назва
#: їде **в схемі**, щоб UI не вигадував її сам і не написав «за даними OLX».
REGISTRY_ATTRIBUTION: str = (
    "Дані реєстру МВС України та реєстру розшуку Національної поліції України, "
    "опубліковані на порталі відкритих даних data.gov.ua (CC BY 4.0)"
)


class VehicleReportStatus(StrEnum):
    """Чому звіт саме такий. Головне поле відповіді — і станів більше двох."""

    #: Продавець не вказав VIN. 73 % оголошень — найчастіший стан, не помилка.
    NO_VIN = "no_vin"
    #: VIN вказано, але він не проходить `^[A-HJ-NPR-Z0-9]{17}$` — 13 % тих, де
    #: поле заповнене. Там трапляється і `1111111`, і номер кузова радянського
    #: авто. Шукати за таким «VIN» не можна: саме м'яке зіставлення дало
    #: 1,7 % хибних звинувачень (§2.5.5 п. 4).
    INVALID_VIN = "invalid_vin"
    #: Оголошення не про авто — VIN шукати нема де. Окремий стан, бо «немає
    #: VIN у пральної машини» і «продавець авто не вказав VIN» — різні речі.
    NOT_A_VEHICLE = "not_a_vehicle"
    #: 🔴 VIN валідний, у реєстрі його немає. **Не «авто чисте»**: набір
    #: починається з 2021 року, і 21,1 % валідних VIN-ів просто не міняли
    #: статусу відтоді.
    NOT_FOUND = "not_found"
    #: У реєстрі є хоча б одна дія за цим VIN.
    FOUND = "found"


class WantedVerdict(StrEnum):
    """Чи є VIN у реєстрі розшуку Нацполіції."""

    #: Точний збіг повного 17-знакового VIN у знімку розшуку.
    WANTED = "wanted"
    #: Збігу немає, **і знімок розшуку в нас є** — інакше `unknown`.
    NOT_WANTED = "not_wanted"
    #: 🔴 Сказати нічого не можемо: VIN невалідний/відсутній або знімок розшуку
    #: жодного разу не заливався. Порожня таблиця — це «ми не перевіряли», а не
    #: «не в розшуку», і мовчазне `not_wanted` тут було б обіцянкою, якої ми не
    #: давали.
    UNKNOWN = "unknown"


class RegistryAction(BaseModel):
    """Одна реєстраційна дія: коли, що і до якої групи належить."""

    registered_on: date = Field(
        description="Дата дії за реєстром.",
        examples=["2023-04-17"],
    )
    oper_code: int = Field(
        description="Код операції з реєстру МВС.",
        examples=[315],
    )
    name: str | None = Field(
        default=None,
        description=(
            "Людська назва операції — дослівна цитата з довідника реєстру. "
            "`null` — коду немає в довіднику (набір містить коди, яких МВС не "
            "розшифровує); тоді єдине, що про дію відомо, — її код і дата."
        ),
        examples=["ПЕРЕРЕЄСТРАЦІЯ ТЗ НА НОВ. ВЛАСН. ПО ДОГОВОРУ УКЛАДЕНОМУ В ТСЦ"],
    )
    group: VehicleOperGroup = Field(
        description=(
            "Клас дії: `owner_change` — зміна власника, `first_registration` — "
            "первинна реєстрація чи ввезення, `technical` — технічна дія без "
            "зміни власника, `deregistration` — зняття з обліку, `unknown` — "
            "код не класифіковано. У лічильник власників іде **лише** "
            "`owner_change`."
        ),
        examples=["owner_change"],
    )


class VehicleAttributes(BaseModel):
    """Атрибути авто — як їх бачить один бік (реєстр або оголошення)."""

    brand: str | None = Field(default=None, description="Марка.", examples=["VOLKSWAGEN"])
    model: str | None = Field(default=None, description="Модель.", examples=["PASSAT"])
    make_year: int | None = Field(default=None, description="Рік випуску.", examples=[2008])
    color: str | None = Field(default=None, description="Колір.", examples=["СІРИЙ"])
    body: str | None = Field(default=None, description="Тип кузова.", examples=["УНІВЕРСАЛ"])
    fuel: str | None = Field(default=None, description="Тип пального.", examples=["ДИЗЕЛЬНЕ"])
    capacity: int | None = Field(
        default=None,
        description="Об'єм двигуна, **см³** (не літри).",
        examples=[1968],
    )


class VehicleReportRead(BaseModel):
    """Те, що реєстр знає про авто з оголошення."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "found",
                    "vin": "WVWZZZ1JZ3W386752",
                    "registry": {
                        "brand": "VOLKSWAGEN",
                        "model": "PASSAT",
                        "make_year": 2008,
                        "color": "СІРИЙ",
                        "body": "УНІВЕРСАЛ",
                        "fuel": "ДИЗЕЛЬНЕ",
                        "capacity": 1968,
                    },
                    "listing": {
                        "brand": "Volkswagen",
                        "model": "Passat",
                        "make_year": 2008,
                        "color": None,
                        "body": None,
                        "fuel": "дизель",
                        "capacity": None,
                    },
                    "registry_actions": [
                        {
                            "registered_on": "2021-03-02",
                            "oper_code": 254,
                            "name": "НАЛЕЖНИЙ КОРИСТУВАЧ. РЕЄСТРАЦІЯ",
                            "group": "technical",
                        },
                        {
                            "registered_on": "2023-04-17",
                            "oper_code": 315,
                            "name": (
                                "ПЕРЕРЕЄСТРАЦІЯ ТЗ НА НОВ. ВЛАСН. ПО ДОГОВОРУ УКЛАДЕНОМУ В ТСЦ"
                            ),
                            "group": "owner_change",
                        },
                    ],
                    "owner_changes_since_2021": 1,
                    "scrapped": False,
                    "wanted": "not_wanted",
                    "registry_updated_at": "2026-08-30T00:00:00Z",
                    "imported_at": "2026-09-10T02:15:00Z",
                    "attribution": REGISTRY_ATTRIBUTION,
                },
                {
                    "status": "no_vin",
                    "vin": None,
                    "registry": None,
                    "listing": None,
                    "registry_actions": [],
                    "owner_changes_since_2021": None,
                    "scrapped": None,
                    "wanted": "unknown",
                    "registry_updated_at": None,
                    "imported_at": None,
                    "attribution": REGISTRY_ATTRIBUTION,
                },
            ]
        }
    )

    status: VehicleReportStatus = Field(
        description=(
            "Чому звіт саме такий: `no_vin` — продавець не вказав VIN, "
            "`invalid_vin` — вказане не є VIN-ом, `not_a_vehicle` — оголошення "
            "не про авто, `not_found` — VIN валідний, але в реєстрі його немає, "
            "`found` — є хоча б одна дія. 🔴 `not_found` **не означає «авто "
            "чисте»**: реєстр веде дії з 2021 року."
        ),
        examples=["found"],
    )
    vin: str | None = Field(
        default=None,
        description=(
            "Нормалізований VIN, за яким шукали. `null` при `no_vin`, "
            "`invalid_vin` і `not_a_vehicle` — шукати не було за чим."
        ),
        examples=["WVWZZZ1JZ3W386752"],
    )
    registry: VehicleAttributes | None = Field(
        default=None,
        description=(
            "Атрибути авто **як їх бачить реєстр** — з найсвіжішої дії за цим "
            "VIN. `null`, коли записів немає."
        ),
    )
    listing: VehicleAttributes | None = Field(
        default=None,
        description=(
            "Те саме **як каже оголошення** — поруч, щоб клієнт показав "
            "розбіжність. Цінність саме в ній: реєстр каже «СІРИЙ», оголошення "
            "«білий» — привід придивитися. Порожні поля означають, що продавець "
            "їх не заповнив; ми нічого не домальовуємо."
        ),
    )
    registry_actions: list[RegistryAction] = Field(
        default_factory=list,
        description=(
            "🔴 **Дії в реєстрі з 2021 року**, від найдавнішої до найновішої — "
            "це не повна історія авто, а рівно те, що є у вивантаженні. "
            "Порядок наш: у файлі 25,9 % історій лежать не за датою."
        ),
    )
    owner_changes_since_2021: int | None = Field(
        default=None,
        description=(
            "🔴 Скільки дій **групи `owner_change`** у реєстрі з 2021 року. "
            "Це **не** «скільки власників було в авто»: реєстр веде дії з 2021 "
            "року, а повнота набору не перевірена. Технічні дії (`254` "
            "«належний користувач», `410` заміна номера, `440` втрата "
            "свідоцтва) сюди не входять — інакше одна господиня перетворилася "
            "б на шістьох власників. Некласифіковані коди (`unknown`) теж не "
            "рахуються. `null` — коли рахувати нема чого (`no_vin`, "
            "`invalid_vin`, `not_a_vehicle`, `not_found`)."
        ),
        examples=[1],
    )
    scrapped: bool | None = Field(
        default=None,
        description=(
            "⚠️ У реєстрі є дія «зняття з обліку через ВИБРАКОВКУ» (код `540`). "
            "Найсильніший негативний сигнал для покупця, тому окремим полем, а "
            "не рядком у списку дій. `null` — коли реєстр мовчить."
        ),
        examples=[False],
    )
    wanted: WantedVerdict = Field(
        description=(
            "Реєстр розшуку: `wanted` — точний збіг повного VIN, `not_wanted` — "
            "збігу немає **і знімок розшуку в нас є**, `unknown` — перевірити "
            "не було як (немає валідного VIN) або знімок жодного разу не "
            "заливався. Зіставлення лише за точною рівністю 17 знаків: пошук "
            "підрядком чи за маркою дає 1,7 % хибних звинувачень."
        ),
        examples=["not_wanted"],
    )
    registry_updated_at: datetime | None = Field(
        default=None,
        description=(
            "Коли МВС востаннє оновило сам ресурс. ⚠️ Лаг публікації — **від 11 "
            "днів**, тож це не «актуально на сьогодні»: дія, вчинена цього "
            "тижня, у відповіді ще не з'явиться."
        ),
        examples=["2026-08-30T00:00:00Z"],
    )
    imported_at: datetime | None = Field(
        default=None,
        description="Коли ми востаннє залили цей набір до себе.",
        examples=["2026-09-10T02:15:00Z"],
    )
    attribution: str = Field(
        default=REGISTRY_ATTRIBUTION,
        description=(
            "Атрибуція джерела — вимога ліцензії CC BY 4.0. Їде в схемі, щоб "
            "клієнт показав її дослівно, а не вигадував формулювання сам."
        ),
    )
