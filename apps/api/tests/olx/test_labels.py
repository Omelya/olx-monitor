"""Український словник лейблів: підстановка, деградація і цілість самих даних.

Головне, що тут перевіряється, — **деградація нічого не ламає**. Українських
лейблів від OLX не існує (13 способів перевірено, `docs/olx-api/README.md`,
§4.3.5), словник наш і свідомо неповний, тож «перекладу немає» — це штатний
стан, а не збій. Форма показує `label_uk ?? label`, і дірка в словнику коштує
рівно одного російського рядка.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.olx.category_filters import parse_category_filters
from app.olx.labels import EMPTY_DICTIONARY, LABELS_PATH, LabelDictionary, _build, load_labels
from app.olx.snapshots import CATEGORY_FILTERS_SNAPSHOT_PATH

#: Той самий фільтр OLX віддає то «Опалення», то «Отопление» — залежно від
#: категорії (§4.3.5). Саме тому словник ключований **іменем**, а не лейблом.
HEATING = "filter_enum_heating"


@pytest.fixture(scope="module")
def labels() -> LabelDictionary:
    return load_labels()


# ──────────────────────────── підстановка ────────────────────────────


def test_known_filter_is_translated(labels: LabelDictionary) -> None:
    assert labels.filter_label(HEATING) == "Опалення"
    assert labels.filter_label("filter_float_motor_year") == "Рік випуску"


def test_known_value_is_translated(labels: LabelDictionary) -> None:
    assert labels.value_label(HEATING, "solid_fuel") == "Твердопаливне"
    assert labels.value_label("filter_enum_fuel_type", "543") == "Дизель"


def test_unknown_filter_degrades_to_none(labels: LabelDictionary) -> None:
    """`None` — це не збій, а «показуй те, що дав OLX»."""
    assert labels.filter_label("filter_enum_no_such_filter_at_all") is None


def test_unknown_value_degrades_to_none(labels: LabelDictionary) -> None:
    assert labels.value_label(HEATING, "no_such_value") is None


def test_value_is_translated_within_its_filter(labels: LabelDictionary) -> None:
    """Пара «фільтр + значення», а не саме значення.

    `other` — це і «Інше» в опаленні, і «Інший» у типі кузова; словник,
    ключований лише значенням, показував би одне замість іншого.
    """
    assert labels.value_label(HEATING, "other") == "Інше"
    assert labels.value_label("filter_enum_car_body", "other") == "Інший"
    # Значення чужого фільтра не «протікає» в сусідній.
    assert labels.value_label(HEATING, "sedan") is None


def test_brands_are_deliberately_absent(labels: LabelDictionary) -> None:
    """Samsung і ABS перекладати нема чого — і рядка про них у словнику немає.

    Це не дірка: `label_uk = null` тут означає «показуй Samsung», що й треба.
    """
    assert labels.value_label("filter_enum_mobile_phone_manufacturer", "2101") is None
    assert labels.value_label("filter_enum_safety", "abs") is None


# ──────────────────────────── деградація ────────────────────────────


def test_missing_dictionary_file_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    """Немає файла — немає перекладу, і жодного винятку.

    Переклад — прикраса; падати через нього означало б покласти довідник
    фільтрів цілком (той самий принцип, що в `app/olx/snapshots.py`).
    """
    monkeypatch.setattr("app.olx.labels.LABELS_PATH", Path("/no/such/labels.json"))
    load_labels.cache_clear()
    try:
        dictionary = load_labels()
    finally:
        load_labels.cache_clear()

    assert len(dictionary) == 0
    assert dictionary.filter_label(HEATING) is None


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"filters": []},
        {"filters": "не об'єкт"},
        None,
    ],
    ids=["без ключа", "список замість об'єкта", "рядок", "не об'єкт узагалі"],
)
def test_broken_document_degrades_to_empty(document: object) -> None:
    dictionary = _build(document)

    assert len(dictionary) == 0
    assert dictionary.filter_label(HEATING) is None


def test_broken_entries_do_not_take_down_the_rest() -> None:
    """Один битий запис коштує одного перекладу, а не всього словника."""
    dictionary = _build(
        {
            "filters": {
                HEATING: {"label": "Опалення", "values": {"other": "Інше", "bad": 42}},
                "filter_enum_broken": "не об'єкт",
                "filter_enum_blank": {"label": "   "},
            }
        }
    )

    assert dictionary.filter_label(HEATING) == "Опалення"
    assert dictionary.value_label(HEATING, "other") == "Інше"
    assert dictionary.value_label(HEATING, "bad") is None
    assert dictionary.filter_label("filter_enum_broken") is None
    assert dictionary.filter_label("filter_enum_blank") is None, "порожній лейбл — не переклад"


def test_empty_dictionary_is_usable() -> None:
    """Порожній словник — робочий словник, а не пастка з `None`."""
    assert EMPTY_DICTIONARY.filter_label(HEATING) is None
    assert EMPTY_DICTIONARY.value_label(HEATING, "other") is None
    assert len(EMPTY_DICTIONARY) == 0


# ─────────────────────── цілість самих даних ───────────────────────


def test_dictionary_is_valid_json_with_the_expected_shape() -> None:
    document = json.loads(LABELS_PATH.read_text(encoding="utf-8"))

    assert isinstance(document["filters"], dict)
    for name, entry in document["filters"].items():
        assert name.startswith(("filter_enum_", "filter_float_", "filter_bool_")), name
        assert set(entry) <= {"label", "values"}, name


def test_every_filter_in_the_snapshot_has_a_ukrainian_name(labels: LabelDictionary) -> None:
    """Назви фільтрів покриті **повністю** — їх лише 67 на 15 категорій снімка.

    Значення покриті не повністю, і це навмисно: 78 із 463 — це марки,
    моделі й абревіатури (Samsung, ABS, Bluetooth), перекладати які нема чого.
    Тому цей тест — саме про назви.
    """
    snapshot = json.loads(CATEGORY_FILTERS_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    untranslated = {
        item["name"]
        for items in snapshot["categories"].values()
        for item in items
        if labels.filter_label(item["name"]) is None
    }

    assert untranslated == set(), "у снімку з'явився фільтр без перекладу назви"


def test_translated_values_exist_in_the_snapshot(labels: LabelDictionary) -> None:
    """Словник не має перекладати те, чого в OLX немає.

    Мертвий рядок сам по собі нешкідливий, але він приховує помилку: якщо
    `centralised` замість `centralized`, переклад просто ніколи не спрацює, і
    помітити це без такої перевірки неможливо.
    """
    snapshot = json.loads(CATEGORY_FILTERS_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    real: set[tuple[str, str]] = set()
    for items in snapshot["categories"].values():
        for item in items:
            for value in item.get("values") or []:
                real.add((item["name"], str(value["value"])))

    document = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    ours = {
        (name, value)
        for name, entry in document["filters"].items()
        for value in (entry.get("values") or {})
    }

    assert ours - real == set(), "у словнику є значення, якого немає в жодній категорії снімка"


def test_translation_reaches_the_parsed_filter(labels: LabelDictionary) -> None:
    """Ключ словника — сире ім'я OLX, тобто те саме, що дає розбір відповіді.

    Перевіряється саме стик: розбір і словник живуть у різних модулях, і
    розійтися в тому, що вважати ключем, вони можуть мовчки.
    """
    (parsed,) = parse_category_filters(
        {
            "metadata": {
                "filters": [
                    {
                        "name": HEATING,
                        "type": "select",
                        "label": "Отопление",
                        "values": [{"value": "solid_fuel", "label": "Твердотопливное"}],
                    }
                ]
            }
        }
    )

    assert labels.filter_label(parsed.name) == "Опалення"
    assert labels.value_label(parsed.name, parsed.values[0].value) == "Твердопаливне"
