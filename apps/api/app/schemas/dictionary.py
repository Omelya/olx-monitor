"""Схеми довідників OLX — те, що бачить фронтенд у `/dictionaries/*`.

Кожна відповідь — не голий масив, а конверт із полем `source`. Це не
церемонія: довідник може приїхати з чотирьох різних місць, і різниця між
«свіжі дані з OLX» та «снімок, закомічений місяць тому» користувачу видима.
Масив сам по собі цього не розповість, а заголовок відповіді загубився б у
згенерованому TypeScript-клієнті.

Чотири конкретні конверти замість одного generic-а — навмисно: Pydantic-generic
дав би в OpenAPI імена на кшталт `DictionaryResponse_RegionRead_`, і рівно
такі ж типи з'явилися б у `schema.d.ts`.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class DictionarySource(StrEnum):
    """Звідки взялися дані у цій конкретній відповіді."""

    #: Щойно з OLX.
    OLX = "olx"
    #: З кешу Redis, у межах строку свіжості.
    CACHE = "cache"
    #: З кешу, але строк свіжості минув: OLX недоступний, а порожній селект
    #: гірший за трохи застарілий.
    STALE_CACHE = "stale_cache"
    #: Зі снімка в репозиторії. Останній рубіж — див. `app/olx/data/`.
    SNAPSHOT = "snapshot"


class RegionRead(BaseModel):
    """Область України."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор області в OLX", examples=[25])
    name: str = Field(description="Назва українською", examples=["Київська область"])
    normalized_name: str | None = Field(default=None, description="Слаг OLX", examples=["ko"])


class CityRead(BaseModel):
    """Місто або село."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор міста в OLX", examples=[268])
    name: str = Field(description="Назва українською", examples=["Київ"])
    normalized_name: str | None = Field(default=None, description="Слаг OLX", examples=["kiev"])
    has_districts: bool = Field(
        default=False,
        description="Чи є сенс питати райони. `true` лише у 13 міст із ~30 тисяч.",
        examples=[True],
    )


class DistrictRead(BaseModel):
    """Район міста."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор району в OLX", examples=[1])
    city_id: int = Field(description="Місто, якому належить район", examples=[268])
    name: str = Field(description="Назва українською", examples=["Голосіївський"])


class CategoryRead(BaseModel):
    """Вузол дерева категорій.

    Дерево передається **плоским списком**: 2202 вузли з `parent_id` важать
    менше за вкладену структуру, а зібрати з них ієрархію на клієнті — це один
    прохід по масиву.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор категорії в OLX", examples=[85])
    name: str = Field(description="Назва українською", examples=["Смартфони / мобільні телефони"])
    parent_id: int | None = Field(
        default=None,
        description="Батьківська категорія; `null` — категорія верхнього рівня",
        examples=[44],
    )
    level: int = Field(default=1, description="Глибина у дереві, 1..4", examples=[3])


class DictionaryMeta(BaseModel):
    """Спільна частина всіх конвертів: звідки й коли."""

    source: DictionarySource = Field(
        description="Джерело саме цієї відповіді", examples=[DictionarySource.CACHE]
    )
    fetched_at: datetime | None = Field(
        default=None,
        description="Коли дані востаннє приїхали з OLX. `null` — походження невідоме.",
        examples=["2026-08-13T18:30:00Z"],
    )


class RegionList(DictionaryMeta):
    """Відповідь `GET /dictionaries/regions`."""

    items: list[RegionRead] = Field(description="Області, за абеткою")


class CityList(DictionaryMeta):
    """Відповідь `GET /dictionaries/regions/{region_id}/cities`."""

    items: list[CityRead] = Field(description="Міста області, за абеткою")


class DistrictList(DictionaryMeta):
    """Відповідь `GET /dictionaries/cities/{city_id}/districts`."""

    items: list[DistrictRead] = Field(
        description="Райони міста, за абеткою. Порожній список — районів немає."
    )


class CategoryList(DictionaryMeta):
    """Відповідь `GET /dictionaries/categories`."""

    items: list[CategoryRead] = Field(description="Плоский список вузлів дерева категорій")
