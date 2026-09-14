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

Режим `--from-url` (задача 3 хвилі) додає до цього ще один шар, у якого межа
така сама: тут підміняється `BidfaxClient`, тож перевіряються **коди виходу й
розбір аргументів**, а не поведінка сервісу M12 (вона — у `test_client.py`) і
тим більше не поведінка bidfax.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

from app.bidfax import BidfaxBlockedError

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


# ────────────────────────── режим --from-url ──────────────────────────
#
# 🔴 Мережі тут немає, і сервісу M12 теж: підміняється `BidfaxClient` у самому
# модулі команди. Межа та сама, що й вище — перевіряється розбір аргументів і
# **словник кодів виходу**, а не те, що bidfax колись відповість. Наживо
# 13.09.2026 цей режим упирався в `BidfaxBlockedError`, тобто в гілку
# `test_a_blocked_page_gets_its_own_exit_code`.


class _FakeClient:
    """Підставний `BidfaxClient`: віддає задану сторінку або кидає задане."""

    def __init__(self, page: object = None, error: BaseException | None = None) -> None:
        self._page = page
        self._error = error
        self.calls: list[tuple[str, bool]] = []

    def __call__(self) -> _FakeClient:
        # Команда створює клієнт без аргументів (`BidfaxClient()`), тож сам
        # екземпляр і є «класом» для підміни.
        return self

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def fetch_lot(self, url: str, *, force: bool = False) -> object:
        self.calls.append((url, force))
        if self._error is not None:
            raise self._error
        return self._page


def test_a_source_is_required(cli: ModuleType) -> None:
    """Ні файла, ні адреси — argparse зупиняє це сам, до будь-якої роботи."""
    with pytest.raises(SystemExit):
        cli._build_parser().parse_args([])


def test_a_file_and_a_url_are_mutually_exclusive(cli: ModuleType) -> None:
    """«І файл, і адреса» — теж зупинка: джерело HTML мусить бути одне.

    Інакше довелося б вигадувати пріоритет, а мовчазний вибір одного з двох
    заданих джерел — це рівно та тиха брехня, проти якої написаний увесь модуль.
    """
    with pytest.raises(SystemExit):
        cli._build_parser().parse_args(
            [str(FIXTURES / "lot-full.html"), "--from-url", "https://bidfax.info/x.html"]
        )


def test_the_file_mode_still_takes_a_bare_path(cli: ModuleType) -> None:
    """Старий найкоротший виклик лишився дослівно таким, як був."""
    args = cli._build_parser().parse_args([str(FIXTURES / "lot-full.html")])
    assert args.path.name == "lot-full.html"
    assert args.from_url is None
    assert args.force is False


def test_the_url_mode_passes_the_address_through_untouched(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """🔴 Адреса, яку попросили, і є `source_url` — з частин вона не збирається.

    Тут же видно й головний шов задачі: HTML приносить клієнт, а розбирає його
    той самий `parse_lot_page`, що й у файловому режимі.
    """
    from app.bidfax.client import FetchedPage

    url = "https://bidfax.info/tesla/model-s/25493205-x-vin-5yjsa1e47lf415653.html"
    fake = _FakeClient(
        page=FetchedPage(
            url=url,
            html=(FIXTURES / "lot-full.html").read_text(encoding="utf-8"),
            status=200,
            fetched_at=datetime(2026, 9, 13, 10, 0, tzinfo=UTC),
            cached=False,
        )
    )
    monkeypatch.setattr(cli, "BidfaxClient", fake)
    captured: list[object] = []

    async def fake_store(data: object) -> str:
        captured.append(data)
        return "додано: тест"

    monkeypatch.setattr(cli, "_store", fake_store)

    assert cli.main(["--from-url", url]) == 0
    assert fake.calls == [(url, False)]
    assert captured[0].source_url == url  # type: ignore[attr-defined]
    assert "додано" in capsys.readouterr().out


def test_a_cache_hit_is_said_out_loud(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Видимо, бо це головний важіль ввічливості до чужого продакшену.

    Людина, яка бачить «з кеша», знає, що повторний прогін нічого назовні не
    коштував — саме на цьому стоїть критерій 5 М100.
    """
    from app.bidfax.client import FetchedPage

    url = "https://bidfax.info/tesla/model-s/25493205-x-vin-5yjsa1e47lf415653.html"
    monkeypatch.setattr(
        cli,
        "BidfaxClient",
        _FakeClient(
            page=FetchedPage(
                url=url,
                html=(FIXTURES / "lot-full.html").read_text(encoding="utf-8"),
                status=200,
                fetched_at=datetime(2026, 9, 13, 10, 0, tzinfo=UTC),
                cached=True,
            )
        ),
    )

    async def fake_store(_: object) -> str:
        return "оновлено: тест"

    monkeypatch.setattr(cli, "_store", fake_store)

    assert cli.main(["--from-url", url]) == 0
    assert "кеша" in capsys.readouterr().out


def test_a_blocked_page_gets_its_own_exit_code(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """🔴 Код 3, а не 2: «сторінки в нас немає» ≠ «сторінка не та».

    Саме ця гілка спрацьовує сьогодні на живому bidfax. Зливати її з кодом 2
    означало б змусити людину читати текст помилки, щоб зрозуміти, чи має сенс
    перезберігати файл (не має — сторінку взагалі не віддали).
    """
    monkeypatch.setattr(
        cli,
        "BidfaxClient",
        _FakeClient(
            error=BidfaxBlockedError(
                "bidfax віддав сторінку перевірки Cloudflare замість лоту", status=403
            )
        ),
    )

    assert cli.main(["--from-url", "https://bidfax.info/x/y/1-z-vin-5yjsa1e47lf415653.html"]) == 3
    assert "не прочитано" in capsys.readouterr().err
