"""Довідники OLX для фронтенду: кеш, деградація й українська абетка.

Дані самі по собі беруться в `app/olx/` — тут вирішується, **коли** по них
ходити і що віддавати, коли сходити не вдалося.

**Чому взагалі кеш.** Довідники змінюються раз на місяці, а дерево категорій
живе в HTML-сторінці на 3.3 МБ, яку ще й треба розібрати. Ходити туди на
кожне відкриття форми — це і повільно, і неввічливо щодо чужого продакшну.
Тому кеш у Redis із довгим строком свіжості (`DICTIONARY_CACHE_TTL_SECONDS`,
7 днів) і ще довшим зберіганням (`DICTIONARY_CACHE_RETENTION_SECONDS`, 90 днів).

**Чому строк свіжості й строк зберігання — різні числа.** Якби запис просто
помирав за TTL, то в момент «кеш протух + OLX недоступний» ми лишалися б ні з
чим. Тому запис живе набагато довше за свою свіжість, а `fetched_at` усередині
каже, чи він ще свіжий. Протухлий кеш — це погана відповідь, але порожній
селект гірший.

**Сходинки деградації** (`DictionarySource` у відповіді показує, на якій ми):

1. `cache` — свіжий запис у Redis;
2. `olx` — сходили в OLX і поклали в кеш;
3. `stale_cache` — OLX не відповів, віддаємо протухле;
4. `snapshot` — і кешу немає: закомічений файл (`app/olx/snapshots.py`);
5. 503 — не спрацювало нічого. Реально лишається для міст (їх у снімку немає:
   29 798 записів — не файл для git) і для фільтрів категорій поза коротким
   списком `SNAPSHOT_CATEGORY_IDS`.

**Замок на оновлення.** Одна сторінка категорій — 3.3 МБ і кілька секунд
розбору. Без замка десять користувачів, що відкрили форму одночасно на
холодному кеші, дали б десять таких завантажень. `SET NX EX` пускає одного,
решта отримують протухле або снімок — миттєво. Виняток — холодний старт без
жодного резерву: тоді краще зачекати на OLX, ніж відповісти 503.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Protocol

from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.errors import NotFoundError, ServiceUnavailableError
from app.olx import (
    OlxCategory,
    OlxCategoryFilter,
    OlxCity,
    OlxClient,
    OlxDistrict,
    OlxError,
    OlxRegion,
)
from app.olx import snapshots as snapshot_files
from app.olx.dictionaries import OlxDictionaryModel
from app.olx.errors import OlxBadRequestError
from app.olx.labels import LabelDictionary, load_labels
from app.olx.snapshots import Snapshot
from app.schemas.dictionary import (
    CategoryFilterList,
    CategoryFilterRead,
    CategoryFilterValueRead,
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

logger = logging.getLogger(__name__)

#: Префікс ключів кешу. `v1` — щоб зміна формату запису не вимагала пояснювати
#: продакшну, чому в нього в Redis лежить щось несумісне: досить збільшити число.
_CACHE_PREFIX: Final = "dict:v1:"
_LOCK_PREFIX: Final = "dict:lock:v1:"

#: Українська абетка. Сортувати назви за кодами символів не можна: `і`, `ї`,
#: `є`, `ґ` живуть у блоці Cyrillic Supplement (U+0450+) і за кодом опиняються
#: **перед** `а` — «Ірпінь» ставав би першим містом Київщини. `locale.strxfrm`
#: тут не варіант: у python:3.12-slim локалі uk_UA просто немає.
_ALPHABET: Final = "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя"
_LETTER_RANK: Final = {letter: index for index, letter in enumerate(_ALPHABET)}
#: Усе, чого немає в абетці (латиниця, цифри, апостроф), — після українських
#: літер, у власному порядку.
_UNKNOWN_RANK: Final = len(_ALPHABET)


def cache_key(name: str) -> str:
    """Ключ запису довідника в Redis.

    Публічний навмисно: на ці ключі дивляться і тести, і людина з `redis-cli`,
    коли треба зрозуміти, чому в селекті старі дані.
    """
    return f"{_CACHE_PREFIX}{name}"


@dataclass(frozen=True, slots=True)
class _Resolved[T]:
    """Довідник плюс відповідь на питання «звідки він тут узявся»."""

    items: tuple[T, ...]
    source: DictionarySource
    fetched_at: datetime | None


def _default_client() -> OlxClient:
    """Клієнт для довідників: як звичайний, але з коротшим бюджетом ретраїв.

    По той бік цих запитів — людина з відкритою формою, а не фоновий воркер.
    Три спроби з бекофом (дефолт fetcher-а) — це сім секунд очікування, після
    яких вона однаково побачить снімок; краще показати його одразу.
    """
    return OlxClient(max_retries=settings.dictionary_fetch_max_retries)


class DictionaryService:
    """Довідники OLX із кешем і деградацією замість помилки.

    `client_factory` існує заради тестів: підставивши фабрику, можна перевірити
    і шлях «OLX відповів», і шлях «OLX упав», не чіпаючи мережу.
    """

    def __init__(
        self, redis: Redis, client_factory: Callable[[], OlxClient] = _default_client
    ) -> None:
        self._redis = redis
        self._client_factory = client_factory

    # ──────────────────────────────── гео ────────────────────────────────

    async def regions(self) -> RegionList:
        resolved = await self._resolve(
            key="regions",
            model=OlxRegion,
            fetch=lambda client: client.fetch_regions(),
            snapshot=snapshot_files.load_regions,
        )
        items = [RegionRead.model_validate(region) for region in _by_name(resolved.items)]
        return RegionList(items=items, source=resolved.source, fetched_at=resolved.fetched_at)

    async def cities(self, region_id: int) -> CityList:
        resolved = await self._resolve(
            key=f"cities:{region_id}",
            model=OlxCity,
            fetch=lambda client: client.fetch_cities(region_id),
            # Снімка міст немає навмисно — див. докстрінг `app/olx/snapshots.py`.
            snapshot=lambda: None,
        )
        items = [CityRead.model_validate(city) for city in _by_name(resolved.items)]
        return CityList(items=items, source=resolved.source, fetched_at=resolved.fetched_at)

    async def districts(self, city_id: int) -> DistrictList:
        resolved = await self._resolve(
            key=f"districts:{city_id}",
            model=OlxDistrict,
            fetch=lambda client: client.fetch_districts(city_id),
            snapshot=lambda: snapshot_files.load_districts(city_id),
        )
        items = [DistrictRead.model_validate(district) for district in _by_name(resolved.items)]
        return DistrictList(items=items, source=resolved.source, fetched_at=resolved.fetched_at)

    # ───────────────────────────── категорії ─────────────────────────────

    async def categories(self) -> CategoryList:
        resolved = await self._resolve(
            key="categories",
            model=OlxCategory,
            fetch=lambda client: client.fetch_categories(),
            snapshot=snapshot_files.load_categories,
        )
        # Дерево віддається плоским списком, упорядкованим за рівнем і назвою:
        # так клієнт може будувати ієрархію одним проходом, не сортуючи сам.
        ordered = sorted(resolved.items, key=lambda item: (item.level, _collate(item.name)))
        items = [CategoryRead.model_validate(category) for category in ordered]
        return CategoryList(items=items, source=resolved.source, fetched_at=resolved.fetched_at)

    async def category_filters(self, category_id: int) -> CategoryFilterList:
        """Опис фільтрів **однієї** категорії — те, з чого форма будує додаткові поля.

        ⚠️ **Ключ кешу параметризований, і піддерева тут немає.** Набір фільтрів
        накопичується вниз по дереву, але значення в сестринських категоріях
        різні: у BMW 32 моделі, у Ford — 68 (§4.3.6). Тобто «узяти набір
        батька для всіх дітей» дало б форму з чужими значеннями — саме тому
        кожен вузол питається й кешується окремо. Записів у Redis стане
        стільки, скільки категорій реально відкривали; це природний LRU за
        попитом, і він робить те, чого не може обмежений снімок.

        Порожній список — нормальна відповідь: у частини категорій фільтрів
        немає взагалі (§4.3.6). Неіснуюча категорія — 404, а не 503: OLX
        валідує `category_id` строго, і вигадувати власну перевірку не треба.
        """
        resolved = await self._resolve(
            key=f"category-filters:{category_id}",
            model=OlxCategoryFilter,
            fetch=lambda client: _fetch_category_filters(client, category_id),
            snapshot=lambda: snapshot_files.load_category_filters(category_id),
        )
        # Порядок — як віддав OLX: він же й порядок полів у формі самого OLX
        # (`option.order`). Абетка тут була б гіршою за будь-який осмислений
        # порядок: «Ціна» має стояти першою, а не між «Опаленням» і «Поверхом».
        labels = load_labels()
        items = [_translated(item, labels) for item in resolved.items]
        return CategoryFilterList(
            category_id=category_id,
            items=items,
            source=resolved.source,
            fetched_at=resolved.fetched_at,
        )

    # ────────────────────────────── механіка ──────────────────────────────

    async def _resolve[T: OlxDictionaryModel](
        self,
        *,
        key: str,
        model: type[T],
        fetch: Callable[[OlxClient], Awaitable[tuple[T, ...]]],
        snapshot: Callable[[], Snapshot[T] | None],
    ) -> _Resolved[T]:
        cached = await self._read_cache(key, model)
        if cached is not None and _is_fresh(cached.fetched_at):
            return _Resolved(cached.items, DictionarySource.CACHE, cached.fetched_at)

        fallback = _fallback(cached, snapshot)
        # Замок пропускає одного — решта отримують резерв миттєво, замість того
        # щоб паралельно тягнути ту саму сторінку на 3.3 МБ. Виняток — коли
        # резерву немає взагалі: тоді краще зачекати на OLX, ніж віддати 503.
        locked = await self._acquire_refresh_lock(key)
        if not locked and fallback is not None:
            logger.debug("Довідник %s уже оновлює хтось інший — віддаю %s", key, fallback.source)
            return fallback

        try:
            async with self._client_factory() as client:
                items = await fetch(client)
        except OlxError as exc:
            # Це не «внутрішня помилка сервера»: чужий сервіс не відповів, а в
            # нас на такий випадок є що показати.
            logger.warning("Довідник %s не оновився з OLX (%s): %s", key, type(exc).__name__, exc)
            if fallback is not None:
                return fallback
            raise ServiceUnavailableError(
                "Довідник OLX зараз недоступний. Спробуйте пізніше або введіть ідентифікатор "
                "вручну."
            ) from exc
        finally:
            # Тільки свій замок: інакше запит, який пішов в OLX без замка (гілка
            # вище), знімав би чужий і пускав до OLX ще одного.
            if locked:
                await self._release_refresh_lock(key)

        fetched_at = datetime.now(UTC)
        await self._write_cache(key, items, fetched_at)
        logger.info("Довідник %s оновлено з OLX: %s записів", key, len(items))
        return _Resolved(items, DictionarySource.OLX, fetched_at)

    # ─────────────────────────────── Redis ───────────────────────────────
    # Redis тут — прискорювач, а не джерело правди: будь-яка його помилка
    # означає «сходи в OLX», а не «віддай 500».

    async def _read_cache[T: OlxDictionaryModel](
        self, key: str, model: type[T]
    ) -> _Resolved[T] | None:
        try:
            raw = await self._redis.get(cache_key(key))
        except RedisError:
            logger.warning(
                "Redis недоступний — читаю довідник %s напряму з OLX", key, exc_info=True
            )
            return None
        if not isinstance(raw, str):
            return None

        try:
            document = json.loads(raw)
            items = tuple(model.model_validate(item) for item in document["items"])
        except (ValueError, KeyError, TypeError, ValidationError):
            logger.warning("Запис кешу %s зіпсований — ігнорую", key, exc_info=True)
            return None
        fetched_at = _parse_datetime(document.get("fetched_at"))
        return _Resolved(items, DictionarySource.CACHE, fetched_at)

    async def _write_cache(
        self, key: str, items: Iterable[BaseModel], fetched_at: datetime
    ) -> None:
        document = {
            "fetched_at": fetched_at.isoformat(),
            "items": [item.model_dump(mode="json") for item in items],
        }
        try:
            await self._redis.setex(
                cache_key(key),
                settings.dictionary_cache_retention_seconds,
                json.dumps(document, ensure_ascii=False),
            )
        except RedisError:
            # Не фатально: користувач свою відповідь уже отримає, наступний
            # просто сходить в OLX ще раз.
            logger.warning("Не вдалося записати довідник %s у кеш", key, exc_info=True)

    async def _acquire_refresh_lock(self, key: str) -> bool:
        try:
            return bool(
                await self._redis.set(
                    f"{_LOCK_PREFIX}{key}",
                    "1",
                    nx=True,
                    ex=settings.dictionary_refresh_lock_seconds,
                )
            )
        except RedisError:
            # Без Redis замка немає — це прийнятно: гірше, ніж зайвий запит в
            # OLX, буде тільки відмова довідника.
            logger.warning("Redis недоступний — оновлюю довідник %s без замка", key, exc_info=True)
            return True

    async def _release_refresh_lock(self, key: str) -> None:
        try:
            await self._redis.delete(f"{_LOCK_PREFIX}{key}")
        except RedisError:
            # Замок помре сам за `ex`; писати про це в лог гучніше немає сенсу.
            logger.debug("Не вдалося зняти замок довідника %s", key, exc_info=True)


# ──────────────────────────── допоміжне ────────────────────────────


async def _fetch_category_filters(
    client: OlxClient, category_id: int
) -> tuple[OlxCategoryFilter, ...]:
    """Фільтри категорії з OLX; 400 від OLX → наш 404.

    `category_id` — єдиний параметр, який OLX валідує строго (§3.2), і в цьому
    запиті він єдиний змістовний. Тобто 400 тут означає рівно одне: такої
    категорії немає. Віддати замість цього 503 («сервіс недоступний») було б
    неправдою — сервіс якраз відповів, і відповів осмислено.

    `NotFoundError` — не `OlxError`, тому `_resolve` його не перехоплює й не
    підмінює резервом: показувати снімок для неіснуючої категорії нема сенсу.
    """
    try:
        return await client.fetch_category_filters(category_id)
    except OlxBadRequestError as exc:
        raise NotFoundError(f"Категорії {category_id} немає в OLX") from exc


def _translated(item: OlxCategoryFilter, labels: LabelDictionary) -> CategoryFilterRead:
    """Опис фільтра плюс `label_uk` зі словника.

    ⚠️ Переклад **додається, а не замінює**: `label` лишається таким, як його
    віддав OLX. Форма показує `label_uk ?? label`, тобто дірка в словнику
    коштує рівно одного російського рядка, а не порожнього поля. Українських
    лейблів від самого OLX не існує — доведено 13 способами (§4.3.5,
    `app/olx/labels.py`).
    """
    return CategoryFilterRead(
        name=item.name,
        label=item.label,
        label_uk=labels.filter_label(item.name),
        kind=item.kind,
        value_type=item.value_type,
        unit=item.unit,
        values=[
            CategoryFilterValueRead(
                value=value.value,
                label=value.label,
                label_uk=labels.value_label(item.name, value.value),
            )
            for value in item.values
        ],
        suggested_ranges=list(item.suggested_ranges),
        multiple=item.multiple,
        form_provided=item.form_provided,
    )


def _fallback[T: OlxDictionaryModel](
    cached: _Resolved[T] | None, snapshot: Callable[[], Snapshot[T] | None]
) -> _Resolved[T] | None:
    """Що показати, коли свіжих даних немає: протухлий кеш, потім снімок."""
    if cached is not None:
        return _Resolved(cached.items, DictionarySource.STALE_CACHE, cached.fetched_at)
    from_file = snapshot()
    if from_file is not None:
        return _Resolved(from_file.items, DictionarySource.SNAPSHOT, from_file.generated_at)
    return None


def _is_fresh(fetched_at: datetime | None) -> bool:
    """Свіжий — це молодший за `DICTIONARY_CACHE_TTL_SECONDS`.

    Запис без часу вважається протухлим: він однаково лишається придатним як
    резерв, але провокувати на ньому нескінченне «свіжо» не варто.
    """
    if fetched_at is None:
        return False
    age = (datetime.now(UTC) - fetched_at).total_seconds()
    return 0 <= age < settings.dictionary_cache_ttl_seconds


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class _Named(Protocol):
    """Усе, що має назву. Протокол, а не спільний базовий клас: сортування за
    абеткою не потребує від моделі більше нічого."""

    @property
    def name(self) -> str: ...


def _by_name[T: _Named](items: Iterable[T]) -> list[T]:
    """За українською абеткою — див. `_collate`."""
    return sorted(items, key=lambda item: _collate(item.name))


def _collate(name: str) -> tuple[tuple[int, str], ...]:
    """Ключ сортування за українською абеткою.

    Кожна літера перетворюється на пару «позиція в абетці, сам символ». Друга
    складова розводить символи з однаковою позицією (усе неукраїнське має
    ранг `_UNKNOWN_RANK`), тож сортування лишається стабільним і однозначним.
    """
    return tuple(
        (_LETTER_RANK.get(char, _UNKNOWN_RANK), char)
        for char in name.casefold()
        if not char.isspace()
    )
