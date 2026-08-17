"""Український словник лейблів фільтрів OLX — переклад, якого OLX не дає.

**Чому це наш словник, а не заголовок запиту.** Розвідка перевірила
**13 способів** попросити українську (`Accept-Language`, `?lang=`, `?locale=`,
`Cookie: lang`, `X-Language`, `Referer: /uk/`, шлях `/uk/api/…`) — жоден не
змінив жодного лейбла. Найпереконливіший доказ — HTML: сторінки
`/uk/nedvizhimost/doma/prodazha-domov/` і `/ru/…` віддають у
`__PRERENDERED_STATE__` **байт у байт однакові** лейбли фільтрів
(`docs/olx-api/README.md`, §4.3.5). Тобто навіть власний фронтенд OLX показує
їх такими, як є, і українського варіанту в природі не існує.

Гірше того: мова **змішана всередині однієї відповіді**. Категорія 1757
«Квартири» віддає `filter_enum_heating` як «Опалення», а її ж дочірня 1602 —
як «Отопление». Це не мова відповіді, а стан таблиці перекладів на боці OLX:
частину рядків вони переклали, частину — ні. Саме тому словник ключований
**іменем фільтра**, а не лейблом: ім'я стабільне, лейбл — ні.

**Деградація, а не порожнеча.** `label_uk` — це `str | None`, і `None` тут
нормальний стан, а не збій: форма показує `label_uk ?? label`. Фільтр
російською кращий за відсутній, тому жодна дірка в словнику нічого не ламає.

**Словник — дані, а не код.** Він лежить у `data/labels-uk.json`, і дописати
переклад можна, не чіпаючи цей модуль. Формат простий навмисно:

```jsonc
{
  "filters": {
    "filter_enum_heating": {
      "label": "Опалення",                  // назва фільтра
      "values": {"centralized": "Централізоване"}  // значення enum
    }
  }
}
```

Ключі `values` — це **сирі `value` від OLX** (`centralized`, `543`, `2065`), а
не лейбли: саме вони їдуть у query-параметр і саме вони стабільні. Лейбл OLX
може змінитися з «Отопление» на «Опалення» будь-якого дня, і словник за
лейблом почав би мовчки промахуватися.

⚠️ **Обсяг свідомо обмежений.** Покриті категорії зі снімка
(`SNAPSHOT_CATEGORY_IDS`) — нерухомість, авто, електроніка, робота, тобто
цільові сценарії місії. Повний словник по всіх 2202 категоріях — це ~150 назв
фільтрів і ~1000 значень (§4.3.5), і робити його «про запас» немає сенсу:
непокрите й так показується мовою OLX.

Марки, моделі й технічні абревіатури (`Samsung`, `ABS`, `Bluetooth`, `Trade-in`)
у словнику **відсутні навмисно** — перекладати їх нема чого, і кожен такий
рядок був би шумом, який доводиться підтримувати.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

#: Словник лежить поруч зі снімками довідників — там само, звідки беруться
#: лейбли, які він перекладає.
LABELS_PATH: Final = Path(__file__).resolve().parent / "data" / "labels-uk.json"


class LabelDictionary:
    """Переклади лейблів: назви фільтрів і значень enum.

    Порожній словник — робочий словник: усі методи повертають `None`, і
    споживач бачить рівно те, що показав би без перекладу взагалі.
    """

    __slots__ = ("_filters", "_values")

    def __init__(self, filters: dict[str, str], values: dict[tuple[str, str], str]) -> None:
        self._filters = filters
        self._values = values

    def filter_label(self, name: str) -> str | None:
        """Переклад назви фільтра; `None` — у словнику його немає."""
        return self._filters.get(name)

    def value_label(self, filter_name: str, value: str) -> str | None:
        """Переклад значення enum у межах конкретного фільтра.

        Пара «фільтр + значення», а не саме значення: `other` — це і «Інше»
        в опаленні, і «Другой» у типі кузова, а `no` в різних фільтрах то
        «Без меблів», то «Ні».
        """
        return self._values.get((filter_name, value))

    def __len__(self) -> int:
        """Скільки перекладів усього — зручно для тестів і логів."""
        return len(self._filters) + len(self._values)


#: Порожній словник — резерв на випадок, коли файла немає або він зіпсований.
EMPTY_DICTIONARY: Final = LabelDictionary({}, {})


@lru_cache(maxsize=1)
def load_labels() -> LabelDictionary:
    """Словник із `data/labels-uk.json`, розібраний один раз на процес.

    Будь-яка проблема з файлом — це **порожній словник і попередження**, а не
    виняток: переклад — прикраса, і падати через нього означало б покласти
    довідник фільтрів цілком. Той самий принцип, що й у снімках
    (`app/olx/snapshots.py`).
    """
    try:
        document = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("Словника перекладів немає (%s) — лейбли лишаться як в OLX", LABELS_PATH)
        return EMPTY_DICTIONARY
    except (OSError, ValueError):
        logger.exception(
            "Словник перекладів %s не читається — лейбли лишаться як в OLX", LABELS_PATH
        )
        return EMPTY_DICTIONARY
    return _build(document)


def _build(document: Any) -> LabelDictionary:
    """Розібраний JSON → словник. Битий запис пропускається, решта працює."""
    raw = document.get("filters") if isinstance(document, dict) else None
    if not isinstance(raw, dict):
        logger.warning("Словник %s: немає об'єкта `filters` — переклад вимкнено", LABELS_PATH.name)
        return EMPTY_DICTIONARY

    filters: dict[str, str] = {}
    values: dict[tuple[str, str], str] = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            logger.warning("Словник %s: запис %r пропущено", LABELS_PATH.name, name)
            continue
        label = entry.get("label")
        if isinstance(label, str) and label.strip():
            filters[name] = label.strip()
        for value, translated in (entry.get("values") or {}).items():
            if isinstance(value, str) and isinstance(translated, str) and translated.strip():
                values[(name, value)] = translated.strip()
    return LabelDictionary(filters, values)
