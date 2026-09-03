"""Тести до `scripts/check_doc_anchors.py` — сторожа якорів `файл:рядок`.

Скрипт стереже головний деліверабл місії (роадмап як джерело правди), а сам
досі не мав жодного тесту: `apps/api/scripts/` не покрито в принципі
(`docs/roadmap.md`, розділ 7.9, п. 3).

**Чому дерево тимчасове, а не справжнє.** Скрипт запускається на хості й читає
всю `docs/`, а `pytest` бачить лише `apps/api` (в образ `api` більше нічого не
змонтовано). Але навіть якби бачив — тест на справжніх файлах падав би від
будь-якої правки документації, тобто сторожив би не скрипт, а редактора. Тому
кожен тест будує власне мініатюрне дерево з `docs/` і кодом.

**Чому скрипт вантажиться файлом.** Його запускають як файл, а не імпортують,
і робити з `scripts/` пакет заради тестів — зайве (та сама причина, що в
`tests/test_telemetry_watchdog.py`).
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


def _load_checker() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_doc_anchors.py"
    spec = importlib.util.spec_from_file_location("check_doc_anchors", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Без реєстрації в `sys.modules` `@dataclass` не може розкрити рядкові
    # анотації (`from __future__ import annotations`) і падає ще на імпорті.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def build(tmp_path: Path, docs: dict[str, str], sources: dict[str, str]) -> Path:
    """Мініатюрний репозиторій: `docs/` з документами й код поруч із ними."""
    for name, body in docs.items():
        path = tmp_path / "docs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    for name, body in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return tmp_path


def anchors_of(tree: Path, doc: str = "doc.md", *, outside_ticks: bool = False) -> list[Any]:
    """Якорі одного документа — так, як їх бачить скрипт."""
    found = checker.extract_anchors(tree / "docs" / doc, tree, outside_ticks=outside_ticks)
    assert isinstance(found, list)
    return found


def revision_of(tree: Path, snapshot: dict[str, str]) -> Callable[[Path], list[str] | None]:
    """Фальшива ревізія: що в якому файлі лежало «тоді».

    Підмінює `git show`, і саме тому найцінніші тести не потребують ні git,
    ні репозиторію: у образі `api` git не встановлено, а логіка звірки має
    перевірятись усюди, а не лише на хості.
    """

    def read(path: Path) -> list[str] | None:
        body = snapshot.get(path.relative_to(tree).as_posix())
        return None if body is None else body.splitlines()

    return read


def use_revision(monkeypatch: pytest.MonkeyPatch, tree: Path, snapshot: dict[str, str]) -> None:
    def factory(root: Path, revision: str) -> Callable[[Path], list[str] | None]:
        return revision_of(tree, snapshot)

    monkeypatch.setattr(checker, "revision_reader", factory)


CONFIG = "\n".join(f"line {number}" for number in range(1, 21)) + "\n"


# ───────────────────── розбір: чотири форми якоря ──────────────────────


def test_a_full_anchor_is_read_as_path_and_line(tmp_path: Path) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Полиця тут (`apps/api/app/core/config.py:12`).\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    (anchor,) = anchors_of(tree)

    assert (anchor.path, anchor.line) == ("apps/api/app/core/config.py", 12)
    assert anchor.doc_line == 1


def test_a_shortened_anchor_is_found_by_the_tail_of_the_path(tmp_path: Path) -> None:
    """Документи пишуть шлях повністю раз, а далі згадують хвостом."""
    tree = build(
        tmp_path,
        {"doc.md": "Полиця тут (`core/config.py:12`).\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    verdict = checker.judge(anchors_of(tree)[0], tree, checker.walk_sources(tree), {})

    assert verdict.status == "ok"
    assert verdict.resolved == tree / "apps/api/app/core/config.py"


def test_a_comma_list_becomes_one_anchor_per_number(tmp_path: Path) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Обидва місця: `watches.py:3,7`.\n"},
        {"apps/api/app/services/watches.py": CONFIG},
    )

    found = anchors_of(tree)

    assert [anchor.line for anchor in found] == [3, 7]
    assert {anchor.raw for anchor in found} == {"watches.py:3,7"}


def test_a_continuation_anchor_borrows_the_previous_path(tmp_path: Path) -> None:
    """«самі числа — `config.py:3` і `:7`» — без цієї форми пропадав би кожен третій."""
    tree = build(
        tmp_path,
        {"doc.md": "Спершу `config.py:3`, а поруч `:7`.\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    found = anchors_of(tree)

    assert [(anchor.path, anchor.line) for anchor in found] == [
        ("config.py", 3),
        ("config.py", 7),
    ]


def test_a_continuation_without_a_previous_anchor_is_ignored(tmp_path: Path) -> None:
    """`:52` ні до чого прив'язати — це друкарська помилка або час, а не якір."""
    tree = build(tmp_path, {"doc.md": "Просто `:52` на початку документа.\n"}, {})

    assert anchors_of(tree) == []


def test_a_range_anchor_is_checked_by_its_first_line(tmp_path: Path) -> None:
    """Кінець діапазону — це вже про зміст; адреса — початок."""
    tree = build(
        tmp_path,
        {"doc.md": "Схема фільтра (`filter.py:3-9`).\n"},
        {"apps/api/app/schemas/filter.py": CONFIG},
    )

    (anchor,) = anchors_of(tree)

    assert (anchor.line, anchor.ranged) == (3, True)


# ──────────────────── розбір: що якорем не вважається ────────────────────


def test_anchors_inside_fenced_blocks_are_skipped(tmp_path: Path) -> None:
    """У блоках лежать команди, а не посилання: `pytest tests/test_dedup.py::...`."""
    tree = build(
        tmp_path,
        {"doc.md": "Приклад:\n\n```bash\npytest `config.py:12`\n```\n\nІ все.\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    assert anchors_of(tree) == []


def test_ports_and_addresses_are_not_anchors(tmp_path: Path) -> None:
    """Білий список розширень існує рівно заради цих двох рядків."""
    tree = build(
        tmp_path,
        {"doc.md": "Слухає `127.0.0.1:8010`, пошта на `SMTP_PORT:587`.\n"},
        {},
    )

    assert anchors_of(tree) == []


# ─────────────────── перевірка існування й код виходу ────────────────────


def test_a_live_anchor_leaves_the_exit_code_at_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Ось воно: `config.py:12`.\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    assert checker.main(["docs/doc.md"], root=tree) == 0
    assert "битих: 0" in capsys.readouterr().out


def test_a_missing_file_is_reported_and_fails_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = build(tmp_path, {"doc.md": "Було тут: `gone.py:12`.\n"}, {})

    assert checker.main(["docs/doc.md"], root=tree) == 1
    assert "НЕМА ФАЙЛА" in capsys.readouterr().out


def test_a_line_past_the_end_of_the_file_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Далеко внизу: `config.py:900`.\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    assert checker.main(["docs/doc.md"], root=tree) == 1
    assert "НЕМА РЯДКА" in capsys.readouterr().out


def test_an_ambiguous_shortcut_shows_every_candidate_and_guesses_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`polling.py` є і в `services/`, і в `tasks/` — вибір за людиною."""
    tree = build(
        tmp_path,
        {"doc.md": "Прохід (`polling.py:12`).\n"},
        {
            "apps/api/app/services/polling.py": CONFIG,
            "apps/api/app/tasks/polling.py": CONFIG,
        },
    )

    assert checker.main(["docs/doc.md"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "НЕОДНОЗНАЧНО" in printed
    assert "app/services/polling.py" in printed
    assert "app/tasks/polling.py" in printed


def test_a_missing_document_is_a_usage_error(tmp_path: Path) -> None:
    tree = build(tmp_path, {"doc.md": "порожньо\n"}, {})

    assert checker.main(["docs/nope.md"], root=tree) == 2


def test_nothing_to_check_is_a_usage_error(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()

    assert checker.main([], root=tmp_path) == 2


# ────────────────────── посилання поза лапками ───────────────────────


def test_a_link_outside_backticks_is_invisible_by_default(tmp_path: Path) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Уже в «Що далі» (README.md:12).\n"},
        {"README.md": CONFIG},
    )

    assert anchors_of(tree) == []


def test_a_link_outside_backticks_shows_up_with_the_flag(tmp_path: Path) -> None:
    tree = build(
        tmp_path,
        {"doc.md": "Уже в «Що далі» (README.md:12).\n"},
        {"README.md": CONFIG},
    )

    (anchor,) = anchors_of(tree, outside_ticks=True)

    assert (anchor.path, anchor.line, anchor.in_ticks) == ("README.md", 12, False)


def test_the_flag_only_adds_anchors_and_never_changes_the_others(tmp_path: Path) -> None:
    """Посилання без лапок не задає файл для наступного `:NNN` — інакше хибне
    спрацювання тягло б за собою чужі якорі."""
    tree = build(
        tmp_path,
        {"doc.md": "Спершу `config.py:3`, потім README.md:12, потім `:7`.\n"},
        {"apps/api/app/core/config.py": CONFIG, "README.md": CONFIG},
    )

    strict = [(anchor.path, anchor.line) for anchor in anchors_of(tree)]
    loose = [
        (anchor.path, anchor.line)
        for anchor in anchors_of(tree, outside_ticks=True)
        if anchor.in_ticks
    ]

    assert strict == [("config.py", 3), ("config.py", 7)]
    assert loose == strict


def test_a_bare_number_outside_backticks_is_not_an_anchor(tmp_path: Path) -> None:
    """Без лапок `:509` — це двокрапка з числом, а не адреса."""
    tree = build(
        tmp_path,
        {"doc.md": "Спершу `config.py:3`, а далі просто :7 у тексті.\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )

    found = anchors_of(tree, outside_ticks=True)

    assert [anchor.line for anchor in found] == [3]


# ───────────────────── звірка вмісту проти ревізії ─────────────────────


def test_an_untouched_line_is_reported_as_the_same_text() -> None:
    drift = checker.trace(2, ["a", "b", "c"], ["a", "b", "c"])

    assert drift.status == "same"


def test_a_line_that_moved_is_found_at_its_new_number() -> None:
    """Клас «код переїхав, документ лишився» — рівно те, що коштувало трьох хвиль."""
    drift = checker.trace(2, ["new", "a", "b", "c"], ["a", "b", "c"])

    assert (drift.status, drift.moved_to) == ("moved", (3,))
    assert drift.was == "b"


def test_a_line_that_moved_but_only_changed_indent_is_still_the_same_line() -> None:
    """Блок заїхав усередину класу — це переїзд, а не переписаний рядок."""
    drift = checker.trace(2, ["a", "x", "    b"], ["a", "b", "c"])

    assert (drift.status, drift.moved_to) == ("moved", (3,))


def test_two_identical_lines_are_left_to_a_human() -> None:
    """Неоднозначність не вгадуємо — так само, як зі скороченими шляхами."""
    drift = checker.trace(1, ["x", "a", "y", "a"], ["a", "b"])

    assert (drift.status, drift.moved_to) == ("ambiguous", (2, 4))


def test_a_rewritten_line_is_not_traced_anywhere() -> None:
    drift = checker.trace(2, ["a", "зовсім інше", "c"], ["a", "b", "c"])

    assert drift.status == "rewritten"


def test_a_blank_line_is_not_traceable() -> None:
    """Порожній рядок збігається з сотнею інших — простежити нема за чим."""
    drift = checker.trace(2, ["a", "x", "c"], ["a", "   ", "c"])

    assert drift.status == "blank"


def test_a_file_that_did_not_exist_then_gives_nothing_to_compare() -> None:
    drift = checker.trace(2, ["a", "b"], None)

    assert drift.status == "no-file"


def test_a_line_that_did_not_exist_then_says_the_anchor_was_already_broken() -> None:
    drift = checker.trace(9, ["a", "b"], ["a", "b"])

    assert drift.status == "no-line"


def test_a_moved_anchor_fails_the_run_although_the_line_still_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Головне число задачі: перевірка існування ловила 0 із 65 таких."""
    doc = "Полиця 180 с (`config.py:5`).\n"
    tree = build(
        tmp_path,
        {"doc.md": doc},
        {"apps/api/app/core/config.py": "полиця\nа\nб\nв\nг\n"},
    )
    use_revision(
        monkeypatch,
        tree,
        {"docs/doc.md": doc, "apps/api/app/core/config.py": "а\nб\nв\nг\nполиця\n"},
    )

    assert checker.main(["docs/doc.md", "--dead-only", "--since", "старе"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "ПЕРЕЇХАВ: 5 → 1" in printed
    assert "зсунутих: 1" in printed


def test_an_anchor_younger_than_the_revision_is_not_compared_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Інакше кожна щойно дописана хвилею згадка світилася б як «переписано»."""
    tree = build(
        tmp_path,
        {"doc.md": "Дописано цією хвилею (`config.py:2`).\n"},
        {"apps/api/app/core/config.py": CONFIG},
    )
    use_revision(
        monkeypatch,
        tree,
        {
            "docs/doc.md": "Тут раніше нічого не було.\n",
            "apps/api/app/core/config.py": "зовсім\nінше\n",
        },
    )

    assert checker.main(["docs/doc.md", "--since", "старе"], root=tree) == 0
    assert "МОЛОДШИЙ ЗА РЕВІЗІЮ" in capsys.readouterr().out


# ───────────────────────── --fix: тільки номери ─────────────────────────


def test_fix_without_a_revision_is_a_usage_error(tmp_path: Path) -> None:
    tree = build(tmp_path, {"doc.md": "порожньо\n"}, {})

    assert checker.main(["docs/doc.md", "--fix"], root=tree) == 2


def test_fix_moves_the_number_and_touches_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = "Полиця 180 с (`config.py:5`), а ще число 5 у тексті.\n"
    tree = build(
        tmp_path,
        {"doc.md": doc},
        {"apps/api/app/core/config.py": "полиця\nа\nб\nв\nг\n"},
    )
    use_revision(
        monkeypatch,
        tree,
        {"docs/doc.md": doc, "apps/api/app/core/config.py": "а\nб\nв\nг\nполиця\n"},
    )

    assert checker.main(["docs/doc.md", "--dead-only", "--since", "старе", "--fix"], root=tree) == 0

    assert (tree / "docs/doc.md").read_text(encoding="utf-8") == (
        "Полиця 180 с (`config.py:1`), а ще число 5 у тексті.\n"
    )


def test_fix_keeps_its_hands_off_an_ambiguous_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = "Полиця (`config.py:1`).\n"
    tree = build(tmp_path, {"doc.md": doc}, {"apps/api/app/core/config.py": "x\nsame\nsame\n"})
    use_revision(
        monkeypatch, tree, {"docs/doc.md": doc, "apps/api/app/core/config.py": "same\nx\n"}
    )

    assert checker.main(["docs/doc.md", "--since", "старе", "--fix"], root=tree) == 1
    assert (tree / "docs/doc.md").read_text(encoding="utf-8") == doc


def test_fix_leaves_a_comma_list_alone_unless_every_number_is_decided(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`371,934` з одним переїздом і однією неоднозначністю правиться цілком або ніяк."""
    doc = "Обидва місця: `watches.py:1,2`.\n"
    tree = build(tmp_path, {"doc.md": doc}, {"apps/api/app/services/watches.py": "b\nsame\nsame\n"})
    use_revision(
        monkeypatch,
        tree,
        {"docs/doc.md": doc, "apps/api/app/services/watches.py": "same\nb\n"},
    )

    assert checker.main(["docs/doc.md", "--since", "старе", "--fix"], root=tree) == 1
    assert (tree / "docs/doc.md").read_text(encoding="utf-8") == doc


def test_fix_never_renumbers_a_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Зсунути початок і лишити кінець означає зробити з діапазону нісенітницю."""
    doc = "Схема (`filter.py:1-2`).\n"
    tree = build(tmp_path, {"doc.md": doc}, {"apps/api/app/schemas/filter.py": "x\na\nb\n"})
    use_revision(
        monkeypatch, tree, {"docs/doc.md": doc, "apps/api/app/schemas/filter.py": "a\nb\n"}
    )

    assert checker.main(["docs/doc.md", "--since", "старе", "--fix"], root=tree) == 1
    assert (tree / "docs/doc.md").read_text(encoding="utf-8") == doc


def test_a_moved_range_says_out_loud_that_it_stays_for_a_human(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Вирок той самий, що й був, — інакше про нього сказано.

    `--fix` діапазон не чіпає (тест вище), і в підсумку «полагоджено N із M»
    такий якір досі мовчки лежав в одній купі з ПЕРЕПИСАНО. Різниця істотна:
    там потрібне око, тут — руки.
    """
    doc = "Схема (`filter.py:1-2`).\n"
    tree = build(tmp_path, {"doc.md": doc}, {"apps/api/app/schemas/filter.py": "x\na\nb\n"})
    use_revision(
        monkeypatch, tree, {"docs/doc.md": doc, "apps/api/app/schemas/filter.py": "a\nb\n"}
    )

    assert checker.main(["docs/doc.md", "--dead-only", "--since", "старе"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "ПЕРЕЇХАВ: 1 → 2" in printed
    assert "ДІАПАЗОН" in printed


def test_a_moved_single_line_is_not_marked_as_a_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Позначка стоїть рівно на діапазонах, а не на кожному переїзді."""
    doc = "Схема (`filter.py:1`).\n"
    tree = build(tmp_path, {"doc.md": doc}, {"apps/api/app/schemas/filter.py": "x\na\nb\n"})
    use_revision(
        monkeypatch, tree, {"docs/doc.md": doc, "apps/api/app/schemas/filter.py": "a\nb\n"}
    )

    assert checker.main(["docs/doc.md", "--dead-only", "--since", "старе"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "ПЕРЕЇХАВ: 1 → 2" in printed
    assert "ДІАПАЗОН" not in printed


def test_fix_never_touches_a_link_outside_backticks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ці посилання ніколи не перевірялись; переставити в них номер — ручатися за чуже."""
    doc = "Уже в «Що далі» (README.md:1).\n"
    tree = build(tmp_path, {"doc.md": doc}, {"README.md": "x\nа ось і рядок\n"})
    use_revision(monkeypatch, tree, {"docs/doc.md": doc, "README.md": "а ось і рядок\nx\n"})

    exit_code = checker.main(
        ["docs/doc.md", "--outside-ticks", "--since", "старе", "--fix"], root=tree
    )

    assert exit_code == 1
    assert (tree / "docs/doc.md").read_text(encoding="utf-8") == doc


# ─────────────────────── та сама звірка, але з git ───────────────────────


def git(tree: Path, *command: str) -> None:
    subprocess.run(["git", "-C", str(tree), *command], check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git є на хості, а в образі api його нема")
def test_the_revision_reader_really_reads_git(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Решта тестів підміняє `git show`; цей перевіряє саму сантехніку."""
    tree = build(
        tmp_path,
        {"doc.md": "Полиця 180 с (`config.py:1`).\n"},
        {"apps/api/app/core/config.py": "полиця 180 с\nхвіст\n"},
    )
    git(tree, "init", "-q")
    git(tree, "config", "user.email", "anchors@example.test")
    git(tree, "config", "user.name", "anchors")
    git(tree, "add", "-A")
    git(tree, "-c", "commit.gpgsign=false", "commit", "-qm", "було")

    (tree / "apps/api/app/core/config.py").write_text(
        "новий рядок згори\nполиця 180 с\nхвіст\n", encoding="utf-8"
    )
    git(tree, "add", "-A")
    git(tree, "-c", "commit.gpgsign=false", "commit", "-qm", "стало")

    assert checker.main(["docs/doc.md", "--dead-only", "--since", "HEAD~1"], root=tree) == 1
    assert "ПЕРЕЇХАВ: 1 → 2" in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("git") is None, reason="git є на хості, а в образі api його нема")
def test_an_unknown_revision_stops_the_run_instead_of_saying_nothing_changed(
    tmp_path: Path,
) -> None:
    """`--since mian` не має виглядати як «усе на місці»."""
    tree = build(tmp_path, {"doc.md": "порожньо\n"}, {})
    git(tree, "init", "-q")

    with pytest.raises(SystemExit):
        checker.main(["docs/doc.md", "--since", "такої-ревізії-немає"], root=tree)
