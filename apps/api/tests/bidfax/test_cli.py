"""Команда `scripts/import_bidfax_lot.py`: коди виходу й те, що вона каже людині.

⚠️ **Межа цього файла названа навмисно.** Команда відкриває **власну** сесію
(`session_factory`, як і решта ручних команд), а тестова сесія живе в транзакції,
яку в кінці відкочують (`tests/conftest.py`). Тобто перевірити тут запис у базу
означало б або писати в тестову базу повз ізоляцію, або підмінити пів команди
моком — і в обох випадках тест перевіряв би себе, а не команду.

Тому поділ такий:

* **запис і ідемпотентність** — `test_import.py`, на справжній сесії, через
  `import_lot()`, який команда й викликає;
* **тут** — усе до й після бази: розбір аргументів, коди виходу, і 🔴 головне —
  що два різні збої названі **різними словами**. «Це не та сторінка» і «сторінка
  та, але VIN невалідний» ведуть людину до різних дій, і сплутати їх означає
  відправити її шукати не ту проблему.

Прохід «файл → база → повторний запуск» перевірявся руками на живій команді;
як саме — у `NIGHTWORKER_REPORT.md` і в докстрінгу самого скрипта.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load() -> ModuleType:
    """Підвантажити скрипт як модуль — так само, як `test_check_wave_merged.py`."""
    path = SCRIPTS / "import_bidfax_lot.py"
    spec = importlib.util.spec_from_file_location("import_bidfax_lot", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    return _load()


def test_a_missing_file_is_reported_before_any_database_work(
    cli: ModuleType, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Немає файла — код 2 і зрозуміле повідомлення, без походу в базу.

    Порядок тут той самий, що в `grant_role.py`: помилка в шляху має коштувати
    рядка на stderr, а не підняття пулу з'єднань.
    """
    assert cli.main([str(tmp_path / "nope.html")]) == 2
    assert "немає" in capsys.readouterr().err


def test_a_page_that_is_not_a_lot_says_so(
    cli: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """🔴 Заглушка Cloudflare → код 2 і «це не сторінка лоту», а не «0 лотів».

    Найважливіше повідомлення команди. Мовчазний порожній результат тут означав
    би, що людина прочитає «імпортовано 0» і вирішить, що авто немає в базі
    аукціонів, — а насправді вона просто зберегла капчу (§2.5.8 п. 5).
    """
    assert cli.main([str(FIXTURES / "not-a-lot.html")]) == 2

    error = capsys.readouterr().err
    assert "не схоже на сторінку" in error
    # ⚠️ І це має бути НЕ повідомлення про VIN: діагноз тут інший.
    assert "відкинуто" not in error


def test_an_invalid_vin_is_reported_as_a_rejected_row(
    cli: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """🔴 Невалідний VIN → код 2 і **інші** слова: «рядок відкинуто».

    Сторінка правильна, розмітку зрозуміли — але зчепити лот з оголошенням
    нічим (колонка `vin` NOT NULL, §2.5.5 п. 4). Людині це каже «файл той, шукай
    VIN», а не «зберігай сторінку ще раз».
    """
    assert cli.main([str(FIXTURES / "lot-broken-vin.html")]) == 2

    error = capsys.readouterr().err
    assert "відкинуто" in error
    assert "не VIN за формою" in error


def test_a_page_without_a_url_asks_for_one(
    cli: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """Без canonical і без `--url` команда просить адресу, а не вигадує її.

    §2.5.8 п. 3: здогадана адреса веде на чужу сторінку. Тому єдина правильна
    поведінка — зупинитись і сказати, чого бракує.
    """
    assert cli.main([str(FIXTURES / "lot-no-canonical.html")]) == 2
    assert "адресу" in capsys.readouterr().err


def test_the_parser_is_given_the_explicit_url(cli: ModuleType) -> None:
    """`--url` доходить до парсера — перевіряємо без бази, на самому розборі."""
    args = cli._build_parser().parse_args(
        [
            str(FIXTURES / "lot-no-canonical.html"),
            "--url",
            "https://bidfax.info/x/y/1-z-vin-" + "1g11c5sl2ff123456" + ".html",
        ]
    )
    assert args.url is not None and args.path.name == "lot-no-canonical.html"
