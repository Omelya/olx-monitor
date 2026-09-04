"""Тести до `scripts/check_wave_merged.py` — сторожа повноти хвилі.

Скрипт відповідає на єдине питання: чи кожна гілка хвилі справді є предком
гілки, у якій стоїть воротар (`docs/roadmap.md`, розділ 7.9, п. 12). Ціна
хибної відповіді асиметрична: «все на місці» замість «бракує трьох задач»
означає запис у роадмапі про код, якого в дереві немає.

**Чому тут справжній git, а не підміна.** У `test_check_doc_anchors.py`
`git show` підмінюють фальшивим читачем — і правильно, бо там перевіряється
логіка звірки тексту. Тут перевіряти нема чого, крім самої відповіді git:
весь скрипт — це `merge-base --is-ancestor` і `merge-tree`. Підмінити їх
означало б перевірити, що фальшивка повертає те, що в неї поклали. Тому кожен
тест будує мініатюрний репозиторій із справжніми комітами й гілками, а в
образі `api`, де git не встановлено, вони пропускаються (`shutil.which`) —
так само, як два останні тести сусіднього файла.

**Чому скрипт вантажиться файлом.** Його запускають як файл, а не імпортують,
і робити з `scripts/` пакет заради тестів — зайве (та сама причина, що в
`tests/test_check_doc_anchors.py` і `tests/test_telemetry_watchdog.py`).
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_checker() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_wave_merged.py"
    spec = importlib.util.spec_from_file_location("check_wave_merged", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Без реєстрації в `sys.modules` `@dataclass` не може розкрити рядкові
    # анотації (`from __future__ import annotations`) і падає ще на імпорті.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()

needs_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git є на хості, а в образі api його нема"
)


def git(tree: Path, *command: str) -> None:
    subprocess.run(["git", "-C", str(tree), *command], check=True, capture_output=True)


def commit(tree: Path, name: str, body: str, message: str) -> None:
    """Коміт одного файла — рівно те, з чого складаються гілки задач у тестах."""
    (tree / name).write_text(body, encoding="utf-8")
    git(tree, "add", "-A")
    git(tree, "-c", "commit.gpgsign=false", "commit", "-qm", message)


def wave(tmp_path: Path) -> Path:
    """Дерево воротаря з однією задачею, вже змердженою в `main`.

    Далі кожен тест доростає до нього ту ситуацію, яку перевіряє: гілку, що
    чисто зливається, або гілку, що конфліктує з тим, що вже в дереві.
    """
    tree = tmp_path / "repo"
    tree.mkdir()
    git(tree, "init", "-q", "-b", "main")
    git(tree, "config", "user.email", "wave@example.test")
    git(tree, "config", "user.name", "wave")
    commit(tree, "README.md", "спільний предок\n", "предок")

    git(tree, "checkout", "-q", "-b", "task-765")
    commit(tree, "listing.py", "життєвий цикл\n", "765")
    git(tree, "checkout", "-q", "main")
    git(
        tree, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "task-765", "-m", "звести 765"
    )
    return tree


def branch_from(tree: Path, name: str, start: str, file: str, body: str) -> None:
    """Гілка задачі від спільного предка — та, яку хвиля забула привезти."""
    git(tree, "checkout", "-q", "-b", name, start)
    commit(tree, file, body, name)
    git(tree, "checkout", "-q", "main")


@needs_git
def test_a_wave_that_is_wholly_in_the_tree_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Єдиний випадок, у якому воротарю можна писати в роадмап."""
    tree = wave(tmp_path)

    assert checker.main(["task-765"], root=tree) == 0

    printed = capsys.readouterr().out
    assert "У ДЕРЕВІ" in printed
    assert "Уся хвиля в дереві HEAD" in printed


@needs_git
def test_a_missing_branch_that_merges_cleanly_is_named_together_with_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Найчастіший випадок за вісім хвиль: гілки немає, конфліктів немає.

    Скрипт має не просто впасти, а назвати гілку й команду — інакше воротар
    дізнається, що щось не так, але не дізнається, що саме робити.
    """
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "webhook.py", "канал\n")

    assert checker.main(["task-765", "task-766"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "МЕРДЖ ЧИСТИЙ" in printed
    assert "git merge --no-ff task-766" in printed
    # Про присутню гілку теж сказано — інакше не видно, що перевірка її бачила.
    assert "У ДЕРЕВІ" in printed
    assert "гілок: 2, у дереві: 1, немає: 1" in printed


@needs_git
def test_a_missing_branch_that_conflicts_asks_for_a_human(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Другий стан, і саме його плутанина з першим коштувала хвилі 1 місії 73.

    Різниця в ціні: чистий мердж робить воротар однією командою, конфліктний
    зводить людина. Скрипт мусить назвати ще й файл, у якому впаде.
    """
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "listing.py", "інший життєвий цикл\n")

    assert checker.main(["task-766"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "КОНФЛІКТ" in printed
    assert "listing.py" in printed
    assert "розібрати конфлікт руками" in printed
    assert "Конфліктні гілки зводить людина" in printed


@needs_git
def test_a_conflict_and_a_clean_merge_are_never_reported_as_the_same_thing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Обидві відсутні — але вироки різні, і в підсумку конфліктні пораховані."""
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "listing.py", "інший життєвий цикл\n")
    branch_from(tree, "task-767", "main~1", "webhook.py", "канал\n")

    assert checker.main(["task-766", "task-767"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "КОНФЛІКТ" in printed
    assert "МЕРДЖ ЧИСТИЙ" in printed
    assert "гілок: 2, у дереві: 0, немає: 2 (з них конфліктних: 1)" in printed


@needs_git
def test_an_unknown_branch_is_a_usage_error_and_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`task-76` замість `task-766` — помилка виклику, а не вирок «немає в дереві».

    Це різні речі з різною ціною: друге змусило б воротаря мерджити те, чого
    не існує. Код 2, як і в `check_doc_anchors.py`.
    """
    tree = wave(tmp_path)

    assert checker.main(["task-765", "такої-гілки-немає"], root=tree) == 2

    assert "невідома гілка: такої-гілки-немає" in capsys.readouterr().err


@needs_git
def test_every_unknown_branch_is_named_at_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Впасти на першій помилці — значить приховати решту; їх називають усі."""
    tree = wave(tmp_path)

    assert checker.main(["немає-1", "task-765", "немає-2"], root=tree) == 2

    printed = capsys.readouterr().err
    assert "невідома гілка: немає-1" in printed
    assert "невідома гілка: немає-2" in printed


@needs_git
def test_an_unknown_target_revision_stops_the_run(tmp_path: Path) -> None:
    """`--into mision/73` не має виглядати як «уся хвиля на місці»."""
    tree = wave(tmp_path)

    assert checker.main(["task-765", "--into", "такої-ревізії-немає"], root=tree) == 2


@needs_git
def test_the_target_tree_can_be_someone_elses_branch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--into` дає перевірити гілку воротаря, не переходячи на неї."""
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "webhook.py", "канал\n")

    # З погляду самої `task-766` вона, звісно, у дереві.
    assert checker.main(["task-766", "--into", "task-766"], root=tree) == 0
    assert "Уся хвиля в дереві task-766" in capsys.readouterr().out


@needs_git
def test_branches_are_read_from_stdin_the_way_git_branch_prints_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git branch --list ... | check_wave_merged.py` має працювати без `sed`.

    `git branch` друкує з відступом, а поточну гілку — із зірочкою; якби
    скрипт цього не зрізав, кожна гілка з конвеєра читалась би як невідома.
    """
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "webhook.py", "канал\n")
    monkeypatch.setattr(checker.sys, "stdin", _Piped("* task-765\n  task-766\n"))

    assert checker.main([], root=tree) == 1

    printed = capsys.readouterr().out
    assert "гілок: 2, у дереві: 1, немає: 1" in printed


@needs_git
def test_nothing_to_check_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Порожній список гілок — не «все гаразд»: перевірка просто не відбулась."""
    tree = wave(tmp_path)
    monkeypatch.setattr(checker.sys, "stdin", _Piped(""))

    assert checker.main([], root=tree) == 2

    assert "нема чого перевіряти" in capsys.readouterr().err


@needs_git
def test_quiet_prints_only_what_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Хвиля на десять задач: у звіті мають лишитись самі проблемні."""
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "webhook.py", "канал\n")

    assert checker.main(["task-765", "task-766", "--quiet"], root=tree) == 1

    printed = capsys.readouterr().out
    assert "task-766" in printed
    assert "У ДЕРЕВІ" not in printed
    # Підсумок лишається завжди — інакше не видно, скільки гілок перевірено.
    assert "гілок: 2, у дереві: 1, немає: 1" in printed


def test_a_directory_without_git_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Запуск не з кореня репозиторію — помилка виклику, а не порожній звіт."""
    assert checker.main(["task-765"], root=tmp_path) == 2

    assert "не репозиторій" in capsys.readouterr().err


@needs_git
def test_the_script_never_touches_the_working_tree(tmp_path: Path) -> None:
    """Скрипт діагностує, не лікує: після нього дерево й гілка ті самі.

    Автоматичний мердж у гілку воротаря — рівно те місце, де вже вісім разів
    щось пішло не так, тож перевірка не має права нічого змінити навіть
    у випадку, коли злиття чисте.
    """
    tree = wave(tmp_path)
    branch_from(tree, "task-766", "main~1", "webhook.py", "канал\n")
    before = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, check=True
    ).stdout

    assert checker.main(["task-766"], root=tree) == 1

    after = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, check=True
    ).stdout
    assert before == after
    status = subprocess.run(
        ["git", "-C", str(tree), "status", "--porcelain"], capture_output=True, check=True
    ).stdout
    assert status == b""
    assert not (tree / "webhook.py").exists()


class _Piped:
    """Мінімальний stdin: скрипт питає лише `isatty` і `read`."""

    def __init__(self, text: str) -> None:
        self._text = text

    def isatty(self) -> bool:
        return False

    def read(self) -> str:
        return self._text
