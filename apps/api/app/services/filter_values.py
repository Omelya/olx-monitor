"""Звірка значень `filter_enum_*` з довідником категорії — проти тихої відмови.

**Навіщо це існує.** OLX валідує **імена** фільтрів строго (одруківка → 400
`Dynamic filters not applicable for category N`), а **значення — мовчки**:
`filter_enum_fuel_type[0]=diezel` дає **200 і порожню видачу**
(`docs/olx-api/README.md`, §4.3.1). Для користувача це виглядає як «фільтр
працює, просто нічого немає» — і він чекатиме сповіщень роками. Мовчазний нуль
гірший за помилку, і назвати його помилкою можемо тільки ми.

Три різні перевірки, три різні відповідальні, і жодна не дублює інші:

| Що перевіряється | Хто | Як |
|---|---|---|
| **форма** ключа | `FilterParams._EXTRA_KEY_RE` | офлайн, регулярка |
| **існування** фільтра в категорії | сам OLX | 400 на запит |
| **значення** enum | цей модуль | довідник категорії |

## Чотири ситуації — чотири різні реакції

| Ситуація | Реакція | Чому саме так |
|---|---|---|
| Значення відоме | пропустити | нема про що говорити |
| Невідоме, довідник є | **422** з переліком | помилка користувача, і ми знаємо правильні варіанти |
| Невідоме, довідника немає | **прийняти** | не блокувати наш запис через чужу аварію |
| OLX **прибрав** значення | **прийняти й попередити** | фільтр чужий, і його не міняли |

Ключове слово в другому рядку — **помилка користувача**. Звіряється те, що
людина в цьому запиті справді **обрала**; значення, яке вже лежить у фільтрі й
не змінилося, перевірку проходить (`check_on_save(params, previous)`). Інакше
четвертий рядок сам собою перетворювався б на пастку — див. нижче.

### Про третій рядок: fail-open — це рішення, а не недогляд

Щоб звірити значення, треба знати список — тобто **сходити в OLX усередині
`POST /filters`**. Якщо на недоступному довіднику відповідати 422, то падіння
чужого сервісу зупиняє наш CRUD: людина не може створити фільтр, бо OLX лежить.
Це погана угода — ми міняємо надійність власного запису на чужу доступність.

Той самий принцип уже застосовано двічі: denylist токенів пропускає перевірку
відкликання, коли Redis мовчить, і обмеження частоти теж (README,
«Автентифікація»). Ціна пропуску тут ще нижча: у найгіршому разі збережеться
фільтр із невірним значенням — рівно те, що було до цієї задачі.

### Про четвертий рядок: чому при читанні не відхиляємо

Це найделікатніший випадок, і він **настане неминуче**: OLX перейменовує
значення enum (моделі авто, типи опалення) частіше, ніж змінює дерево
категорій. Одного дня `filter_enum_heating=solid_fuel` просто зникне з
довідника, а в чиємусь збереженому фільтрі він лишиться.

Відхилити при читанні не можна: фільтр уже збережений, він **чужий**, і
користувач його не змінював — змінився OLX. 422 на `GET /filters` означав би
«ми зламали твій робочий фільтр чужими руками», і полагодити його людина не
змогла б, бо форма редагування теж читає через цей самий ендпоінт.

Тихо прийняти теж не можна: фільтр перетворився на такий, що ніколи нічого не
знайде, — та сама тиха відмова, проти якої вся ця задача.

Тому — **прийняти й зробити видимим**: `FilterRead.warnings` із машиночитним
`reason`. Прецедент у проєкті вже є: `DeliveryFailure.NO_CHANNEL` — це теж «не
помилка сервісу, а стан, який треба пояснити людині», і саме тому він
машиночитний, а не текст у логах.

⚠️ **Збережені `params` не чіпаються.** Автоматично «полагодити» чужий фільтр,
викинувши значення, означає тихо **розширити** його: людина підписалася на
дизельні BMW, а отримає всі. Показати проблему й дати виправити самому —
єдиний чесний варіант.

### Пастка, яку четвертий рядок створював, і чому звіряється лише зміна

Спершу `PUT` звіряв **усі** значення, що приїхали в запиті, — і фільтр із
`warnings` через це не можна було навіть перейменувати: форма надсилає `params`
цілком, тож незмінене `filter_enum_heating=solid_fuel` поверталося 422 про
поле, якого людина не чіпала. Задум був «полагодити можна лише свідомо», але
вийшла гучна відмова без шляху вперед — та сама тиха відмова навпаки.

Тому звіряються лише **нові або змінені** значення. Це не послаблення правила,
а його точне формулювання: 422 каже «ти обрав неіснуюче значення», і сказати це
можна тільки про вибір. Значення, яке лежить у БД з тих часів, коли воно було
дійсним, — не вибір, зроблений у цьому запиті, а стан, про який уже є
`warnings`.

Перевірка не зникає, а зсувається на реальну дію: варто людині торкнутися того
самого поля й обрати неіснуюче значення — 422 повертається. Прибрати мертву
умову теж можна лише свідомо, надіславши `params` без неї; сам бекенд її не
викидає **ніколи** (див. абзац вище — тихе розширення чужої підписки).

Альтернативу — лишити 422 і навчити форму підсвічувати поле з кнопкою «прибрати
цю умову» — відкинуто: вона робить кожного клієнта API співучасником обходу
помилки, яку бекенд не мав видавати. Форма однаково показує попередження й дає
прибрати умову в один клац, але тепер це зручність, а не єдиний спосіб зберегти
назву.

## Що НЕ валідується

**Імена фільтрів.** Їх звіряє сам OLX, і робить це краще за нас: він знає, які
фільтри належать саме цій категорії. Дублювати означало б підтримувати другий,
завжди відстаючий довідник.

**Значення `text`, `range` і `bool`.** У `text` (`filter_enum_vin_number`) OLX
шукає за підрядком — допустимого переліку там немає взагалі; у `range` і `bool`
`values` описує щось інше (період зарплати, лейбл прапорця), і звіряти з ним
означало б відхиляти правильні запити (`app/olx/category_filters.py`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from app.core.errors import APIError, ErrorDetail, ValidationError
from app.olx import OlxError
from app.olx.labels import load_labels
from app.schemas.dictionary import CategoryFilterKind
from app.schemas.filter import FilterParams, FilterWarning, FilterWarningReason
from app.services.dictionaries import DictionaryService

logger = logging.getLogger(__name__)

#: Скільки допустимих значень показати в тексті помилки. Повний перелік буває
#: на 59 записів (марки телефонів), і вивалювати його в повідомлення — це
#: зробити помилку нечитабельною. Решта є в `/dictionaries/.../filters`.
_MAX_SUGGESTIONS: Final = 10

#: Де перелік значень справді обмежує параметр. Збігається з
#: `_KINDS_WITH_VALUES` у `app/olx/category_filters.py`, і це не випадковість:
#: там вирішується, куди `values` взагалі кладеться.
_CHECKED_KINDS: Final = frozenset({CategoryFilterKind.SELECT, CategoryFilterKind.MULTISELECT})


@dataclass(frozen=True, slots=True)
class _Allowed:
    """Допустимі значення одного фільтра плюс його лейбл — для тексту помилки."""

    label: str
    values: frozenset[str]
    #: У порядку OLX: у повідомленні «Дизель» має стояти там, де його чекають.
    ordered: tuple[str, ...]


class FilterValueValidator:
    """Звірка `filter_enum_*` з довідником категорії.

    Довідник береться тим самим `DictionaryService`, що обслуговує
    `/dictionaries/*`, — тобто зі сходинкою деградації «кеш → OLX →
    протухлий кеш → снімок». Практично це означає, що звичайне збереження
    фільтра **в OLX не ходить**: опис категорії вже лежить у Redis, бо форма
    щойно його показала.
    """

    def __init__(self, dictionaries: DictionaryService) -> None:
        self._dictionaries = dictionaries
        #: Пам'ять на час життя валідатора, тобто на один HTTP-запит (він
        #: створюється залежністю FastAPI). Потрібна саме списку фільтрів:
        #: двадцять фільтрів однієї категорії інакше дали б двадцять походів
        #: у Redis по той самий запис. `None` у значенні — «довідника немає»,
        #: і повторювати невдалу спробу теж не варто.
        self._cache: dict[int, dict[str, _Allowed] | None] = {}

    async def check_on_save(
        self, params: FilterParams, previous: FilterParams | None = None
    ) -> None:
        """Перед збереженням: невідоме значення → 422 з переліком допустимих.

        Довідник недоступний → **мовчки пропускаємо** (fail-open, див.
        докстрінг модуля). Без `category_id` перевіряти нема з чим: набір
        фільтрів і їхні значення визначає саме категорія.

        `previous` — `params`, які вже збережені (тобто редагування, а не
        створення). Значення, які людина **не чіпала**, у звірку не потрапляють:
        див. `_unchanged` нижче.
        """
        offenders = await self._offenders(params, unchanged=_unchanged(params, previous))
        if not offenders:
            return
        raise ValidationError(
            "Значення категорійного фільтра немає в довіднику OLX",
            details=[_detail(offender) for offender in offenders],
        )

    async def warnings_for(self, params: FilterParams) -> list[FilterWarning]:
        """Після збереження: що в цьому фільтрі більше не існує в OLX.

        Порожній список — і «все гаразд», і «звірити не було з чим». Розрізняти
        ці два стани в API немає сенсу: показувати «ми не перевірили» — це
        тривога без дії.
        """
        offenders = await self._offenders(params)
        labels = load_labels()
        warnings: list[FilterWarning] = []
        for offender in offenders:
            # Назву зниклого значення бере словник перекладу, а не довідник:
            # у довіднику його вже немає — саме тому воно й потрапило сюди.
            # Тому ж її не може знайти й фронтенд, і віддати її мусимо ми.
            value_label = labels.value_label(offender.name, offender.value)
            shown = value_label or offender.value
            warnings.append(
                FilterWarning(
                    param=offender.param,
                    value=offender.value,
                    value_label=value_label,
                    param_label=offender.allowed.label,
                    reason=FilterWarningReason.VALUE_GONE,
                    message=(
                        f"Значення «{shown}» більше немає в довіднику OLX для фільтра "
                        f"«{offender.allowed.label}». Фільтр працює, але, найімовірніше, "
                        "нічого не знайде — оберіть значення заново."
                    ),
                )
            )
        return warnings

    # ────────────────────────────── механіка ──────────────────────────────

    async def _offenders(
        self, params: FilterParams, unchanged: frozenset[tuple[str, str]] = frozenset()
    ) -> list[_Offender]:
        """Значення, яких немає в довіднику. Довідника немає — порожній список.

        `unchanged` — пари `(ім'я фільтра, значення)`, які вже лежать у
        збереженому фільтрі й до яких людина не торкалася. Вони пропускаються:
        сенс звірки — не дати **обрати** неіснуюче значення, а не блокувати
        редагування назви через те, що OLX змінився під чужим фільтром.
        """
        used = _enum_values(params.model_extra or {})
        if params.category_id is None or not used:
            return []

        allowed = await self._allowed(params.category_id)
        if allowed is None:
            return []

        offenders: list[_Offender] = []
        for param, name, values in used:
            known = allowed.get(name)
            # Фільтра немає в довіднику — це не «значення невірне». Довідник
            # обмежений (снімок на 15 категорій), а набір фільтрів накопичується
            # вниз по дереву; відхиляти тут означало б ламати робочі фільтри
            # через дірку у **нашому** резерві. Існування фільтра однаково
            # перевірить OLX своєю 400-ю.
            if known is None:
                continue
            offenders.extend(
                _Offender(param=param, name=name, value=value, allowed=known)
                for value in values
                if value not in known.values and (name, value) not in unchanged
            )
        return offenders

    async def _allowed(self, category_id: int) -> dict[str, _Allowed] | None:
        """Довідник категорії → «ім'я фільтра → допустимі значення».

        `None` означає рівно одне: **звірити нема з чим**. Тому тут
        перехоплюється все, що може завадити довіднику приїхати:
        `ServiceUnavailableError` (OLX мовчить, кеш і снімок порожні),
        `NotFoundError` (категорії немає — це скаже сам OLX, 400-ю на пошук) і
        `OlxError` на випадок, якщо сервіс колись перестане його загортати.
        Виняток звідси поклав би `POST /filters` через чужу аварію.
        """
        if category_id in self._cache:
            return self._cache[category_id]
        resolved = await self._fetch_allowed(category_id)
        self._cache[category_id] = resolved
        return resolved

    async def _fetch_allowed(self, category_id: int) -> dict[str, _Allowed] | None:
        try:
            listing = await self._dictionaries.category_filters(category_id)
        except (APIError, OlxError) as exc:
            logger.warning(
                "Довідник категорії %s недоступний (%s) — значення не звіряю",
                category_id,
                type(exc).__name__,
            )
            return None

        return {
            item.name: _Allowed(
                label=item.label_uk or item.label,
                values=frozenset(value.value for value in item.values),
                ordered=tuple(value.label_uk or value.label for value in item.values),
            )
            for item in listing.items
            if item.kind in _CHECKED_KINDS and item.values
        }


@dataclass(frozen=True, slots=True)
class _Offender:
    """Одне значення, якого немає в довіднику."""

    #: Ключ так, як його задав користувач: `filter_enum_fuel_type[0]` або без індексу.
    param: str
    #: Ім'я фільтра без індексу — під ним він лежить у довіднику.
    name: str
    value: str
    allowed: _Allowed


def _detail(offender: _Offender) -> ErrorDetail:
    """Помилка про одне значення — з переліком того, що натомість можна."""
    shown = offender.allowed.ordered[:_MAX_SUGGESTIONS]
    suffix = "…" if len(offender.allowed.ordered) > _MAX_SUGGESTIONS else ""
    return ErrorDetail(
        field=f"params.{offender.param}",
        message=(
            f"«{offender.value}» — невідоме значення фільтра «{offender.allowed.label}». "
            f"Допустимі: {', '.join(shown)}{suffix}"
        ),
    )


def _unchanged(params: FilterParams, previous: FilterParams | None) -> frozenset[tuple[str, str]]:
    """Пари `(ім'я фільтра, значення)`, які людина в цьому запиті не міняла.

    Порівнюємо **значення**, а не ключі: `filter_enum_heating` і
    `filter_enum_heating[0]` — той самий фільтр (`_strip_index`), і людина, яка
    зберігає форму, надішле ту форму ключа, яку згенерував її клієнт, а не ту,
    що колись лягла в БД. Порівняння по ключу тут ламалося б рівно на тому
    випадку, заради якого воно існує.

    **Категорію теж звіряємо.** Ті самі `(ім'я, значення)` в іншій категорії —
    це вже інший вибір: набір значень enum у сестринських категоріях різний
    (у BMW 32 моделі, у Ford — 68), тож «не змінилося» при зміні `category_id`
    означало б пропустити значення, якого в новій категорії ніколи не було.
    """
    if previous is None or previous.category_id != params.category_id:
        return frozenset()
    return frozenset(
        (name, value)
        for _, name, values in _enum_values(previous.model_extra or {})
        for value in values
    )


def _enum_values(extra: Mapping[str, Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    """Додаткові ключі → `(ключ як заданий, ім'я фільтра, значення)`.

    Індекс з ключа знімається (`filter_enum_fuel_type[0]` → `…fuel_type`): у
    довіднику фільтр лежить під ім'ям без індексу, а `[0]` — це спосіб передати
    список, а не інший фільтр. Це важливо саме тому, що наш власний
    `params.py` генерує зі списку рівно таку індексовану форму.
    """
    result: list[tuple[str, str, tuple[str, ...]]] = []
    for key, value in extra.items():
        name = _strip_index(key)
        if not name.startswith("filter_enum_"):
            continue
        result.append((key, name, tuple(_scalars(value))))
    return result


def _strip_index(key: str) -> str:
    """`filter_enum_fuel_type[0]` → `filter_enum_fuel_type`; решта — як є."""
    head, bracket, _ = key.partition("[")
    return head if bracket else key


def _scalars(value: Any) -> Iterable[str]:
    """Значення параметра → рядки, у яких воно поїде в OLX.

    `str()`, а не сам об'єкт: `filter_enum_color=1` і `"1"` для OLX — те саме,
    і розрізняти їх у звірці означало б відхиляти правильний запит через тип
    у JSON.
    """
    items = value if isinstance(value, list) else [value]
    return [str(item) for item in items if item is not None and not isinstance(item, bool)]
