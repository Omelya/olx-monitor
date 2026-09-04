"""Схема бенчмарку ціни: «ця ціна вища / нижча / у межах типової для сегмента».

Місія М8, критерій 5 — контракт **читача** сховища `price_aggregates`. Сама
відповідь збирається в `app/services/price_benchmark.py`; тут — те, як вона
виглядає назовні, і чому саме так.

🔴 **Медіана віддається двома межами, а не одним числом.** У сховищі лежить
гістограма кошиків, і медіана відома з точністю до кошика — діапазону
`[median_low, median_high)`. Поля навмисно два, і назовні йдуть саме вони: одне
«медіанне число» (середина кошика, округлення, «приблизно 24 000») було б
твердженням про точність, якої в даних немає. Клієнт, якому потрібен рядок для
людини, складе його сам — «зазвичай 24 000–32 000 ₴», — і це буде правда, а не
переказ вигаданого числа.

`median_high: null` — не «немає верхньої межі даних», а **останній кошик
шкали**: «і вище». Так само `median_low`/`median_high` разом дорівнюють `null`
рівно тоді, коли вердикт `unknown`.

🔴 **`unknown` — це відповідь, а не помилка й не порожнеча.** Сегмент без даних
(або з даними, яких замало — `MIN_SEGMENT_LISTINGS`) не дає ні нуля, ні
порожнього діапазону, ні 404: він дає названий стан «не знаю», з `listings: 0`
і `scope: null`. Нуль тут був би числом, тобто твердженням про ринок, якого ми
не робимо.

**`scope` каже, наскільки широко довелося брати зріз.** Відповідь по місту й
відповідь по країні — різні за вагою, і клієнт має бачити різницю, а не
здогадуватись: «типова ціна в Києві» і «типова ціна в Україні» — це два різні
твердження, надруковані однаково.

⚠️ **`currency` — валюта оголошення, і іншої тут не буде.** Розподіли валют не
зводяться (`app/services/price_aggregates.py`), тож відповідь завжди в тій
валюті, у якій виставлена сама ціна; замало даних саме в ній — `unknown`, а не
перерахунок.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class BenchmarkVerdict(StrEnum):
    """Де стоїть ціна оголошення відносно кошика, у якому лежить медіана."""

    #: Нижча за нижню межу медіанного кошика.
    BELOW = "below"
    #: Усередині медіанного кошика — «у межах типової». Не вимушений вибір між
    #: «вище» й «нижче»: кошик і є та точність, з якою медіана відома.
    WITHIN = "within"
    #: Від верхньої межі медіанного кошика й вище.
    ABOVE = "above"
    #: Даних для висновку немає або замало. Окремий названий стан.
    UNKNOWN = "unknown"


class SegmentScope(StrEnum):
    """Наскільки широкий зріз довелося взяти, щоб набрати даних."""

    #: Категорія + місто — найточніший зріз.
    CITY = "city"
    #: Категорія + область, без міста.
    REGION = "region"
    #: Категорія по всій країні, без гео.
    COUNTRY = "country"


class PriceBenchmarkRead(BaseModel):
    """Ціна оголошення проти типової для його сегмента."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "verdict": "below",
                    "price": "18000.00",
                    "currency": "UAH",
                    "median_low": 23713.74,
                    "median_high": 31622.78,
                    "listings": 214,
                    "scope": "city",
                    "window_days": 30,
                },
                {
                    "verdict": "unknown",
                    "price": "18000.00",
                    "currency": "UAH",
                    "median_low": None,
                    "median_high": None,
                    "listings": 0,
                    "scope": None,
                    "window_days": 30,
                },
            ]
        }
    )

    verdict: BenchmarkVerdict = Field(
        description=(
            "Вердикт: `below` — дешевше за типову, `above` — дорожче, "
            "`within` — у межах типової, `unknown` — даних замало для висновку."
        ),
        examples=["below"],
    )
    price: Decimal | None = Field(
        default=None,
        description="Ціна самого оголошення — те, що порівнювали. `null` — ціни немає (договірна).",
        examples=["18000.00"],
    )
    currency: str | None = Field(
        default=None,
        description=(
            "Валюта (ISO-4217) — вона ж валюта оголошення. Розподіли різних валют "
            "не зводяться, тож іншої тут не буває."
        ),
        examples=["UAH"],
    )
    median_low: float | None = Field(
        default=None,
        description=(
            "Нижня межа кошика, у якому лежить медіана сегмента. `null` — коли `verdict: unknown`."
        ),
        examples=[23713.74],
    )
    median_high: float | None = Field(
        default=None,
        description=(
            "Верхня межа того самого кошика, **виключна**. `null` означає «і вище» — "
            "останній кошик шкали не має стелі; при `verdict: unknown` — теж `null`."
        ),
        examples=[31622.78],
    )
    listings: int = Field(
        description="Скільки оголошень сегмента стоїть за цією відповіддю. `0` — при `unknown`.",
        examples=[214],
    )
    scope: SegmentScope | None = Field(
        default=None,
        description=(
            "Ширина зрізу: `city` — категорія в місті, `region` — в області, "
            "`country` — по країні. `null` — коли жоден зріз не набрав даних."
        ),
        examples=["city"],
    )
    window_days: int = Field(
        description="Скільки останніх днів увійшло в розподіл.",
        examples=[30],
    )
