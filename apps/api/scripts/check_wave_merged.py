#!/usr/bin/env python
"""Перевірити, що кожна гілка хвилі справді є предком гілки, у якій я стою.

```bash
python apps/api/scripts/check_wave_merged.py olx-monitor/feature/766-1 olx-monitor/feature/767-2
git branch --list 'olx-monitor/feature/76*' | python apps/api/scripts/check_wave_merged.py
python apps/api/scripts/check_wave_merged.py --into mission/73 olx-monitor/feature/765-4
python apps/api/scripts/check_wave_merged.py --quiet olx-monitor/feature/765-4   # тільки проблемні
```

Запускається **на хості** з голого git: ні імпорту з `app`, ні звернення до
NightWorker API. Це навмисно — перевірка потрібна саме тоді, коли зламався
NightWorker, і мусить працювати без нього.

**Навіщо.** Інтеграція хвилі приїжджає в гілку воротаря неповною — вісім разів
поспіль (розділ 7.9, п. 12; лік у наративах хвиль збитий, унікальних випадків
вісім). Це найдорожчий клас помилки в проєкті, бо він
не проявляється як помилка: воротар пише в роадмап «пункт X закрито»,
спираючись на звіти задач; звіти правдиві — код справді написаний, у **своїй**
гілці; тести зелені, бо міряють інший об'єкт. Документ починає стверджувати
про код, якого в дереві немає, і жоден наявний гейт цього не ловить.

**Питання, на яке відповідає скрипт, рівно одне:**

```
git merge-base --is-ancestor <гілка-задачі> HEAD
```

Код виходу 0 — гілка в дереві, 1 — немає. Це найдешевша й найнадійніша
перевірка з можливих, бо питає про **вміст дерева**, а не про статуси задач у
базі, не про звіти й не про те, що мердж «мав відбутися».

**Три вироки, і різниця між двома останніми — головне, що дає скрипт:**

- `У ДЕРЕВІ` — гілка є предком, її коміти на місці;
- `НЕМА — МЕРДЖ ЧИСТИЙ` — гілки в дереві немає, але злиття не конфліктує:
  досить виконати названу команду;
- `НЕМА — КОНФЛІКТ` — гілки немає й злиття конфліктує: тут потрібна людина,
  і скрипт перелічує файли, у яких вона впаде.

Плутанина саме цих двох станів коштувала хвилі 1 місії 73 (04.09.2026): у
дереві опинилась лише 765 із чотирьох задач, бо інтеграція впала на конфлікті
в 766, а гілка воротаря 768 — яка вже вбирала 766 і 767 — не змерджилась через
це зовсім. До моменту перевірки конфлікт **розсмоктався**, і стан «просто
змерджити» був неотличним від «була біда». Різницю дає `git merge-tree
--write-tree`, який відповідає, не чіпаючи робочої теки.

**Скрипт нічого не мерджить.** Він діагностує, не лікує: називає гілку й
команду, якою її взяти, — і зупиняється. Автоматичний мердж у гілку воротаря
— це рівно те місце, де вже вісім разів щось пішло не так, і додавати туди ще
одну автоматику без людини не треба.

Код виходу — 1, якщо бодай однієї гілки в дереві немає, інакше 0;
2 — помилка виклику (не названо жодної гілки, невідома гілка, не репозиторій).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Скільки конфліктних файлів показувати: злиття гілки, що розійшлася з
# основною на місяць, дає їх десятками, а список на сотню рядків — не звіт.
CONFLICT_LIMIT = 10


@dataclass(frozen=True)
class Verdict:
    """Що git може сказати про одну гілку хвилі."""

    branch: str
    """Як гілку назвали у виклику — саме це піде в команду мерджу."""
    status: str
    """`merged`, `clean` або `conflict`."""
    head: str | None
    """Скорочений SHA вершини гілки — щоб було видно, про що йдеться."""
    conflicts: tuple[str, ...] = ()
    """Файли, у яких злиття конфліктує; лише для `conflict`."""


def git(root: Path, *command: str) -> subprocess.CompletedProcess[bytes]:
    """Виклик git у заданому дереві. Відсутній git — помилка виклику, не мовчання."""
    try:
        return subprocess.run(["git", "-C", str(root), *command], capture_output=True, check=False)
    except FileNotFoundError:
        raise SystemExit("потрібен git у PATH — на хості він є, у образі api його нема") from None


def resolve(root: Path, ref: str) -> str | None:
    """Скорочений SHA коміта, на який показує посилання, або None, якщо такого нема."""
    done = git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if done.returncode != 0:
        return None
    return done.stdout.decode().strip()[:12]


def is_ancestor(root: Path, branch: str, into: str) -> bool:
    """Та сама перевірка, якою це щоразу робили руками."""
    return git(root, "merge-base", "--is-ancestor", branch, into).returncode == 0


def conflicts_of(root: Path, branch: str, into: str) -> tuple[str, ...]:
    """Файли, у яких злиття конфліктує, — без жодної зміни робочої теки.

    `git merge-tree --write-tree` зливає в об'єктну базу й друкує спершу SHA
    дерева, а далі — імена конфліктних файлів (`--name-only`). Код виходу 1
    означає конфлікт, але **не тільки** його: невідоме посилання дає той самий
    код. Тому гілки резолвляться раніше (`resolve`), і сюди доходять лише живі.
    """
    done = git(root, "merge-tree", "--write-tree", "--name-only", into, branch)
    if done.returncode == 0:
        return ()
    lines = done.stdout.decode("utf-8", errors="replace").splitlines()
    # Перший рядок — SHA дерева злиття, решта до порожнього — імена файлів.
    names = []
    for line in lines[1:]:
        if not line.strip():
            break
        names.append(line.strip())
    return tuple(names)


def judge(root: Path, branch: str, into: str) -> Verdict:
    """Один вирок на гілку: у дереві, чисто зливається або конфліктує."""
    head = resolve(root, branch)
    if is_ancestor(root, branch, into):
        return Verdict(branch=branch, status="merged", head=head)
    found = conflicts_of(root, branch, into)
    status = "conflict" if found else "clean"
    return Verdict(branch=branch, status=status, head=head, conflicts=found)


def report(verdict: Verdict, into: str) -> None:
    """Надрукувати вирок — і, коли гілки немає, що саме з нею робити."""
    mark = "  " if verdict.status == "merged" else "✗ "
    head = f"  ({verdict.head})" if verdict.head else ""
    print(f"{mark}{verdict.branch}{head}")

    if verdict.status == "merged":
        print(f"    стан │ У ДЕРЕВІ — коміти гілки є предками {into}")
        return

    if verdict.status == "clean":
        print(f"    стан │ НЕМА — МЕРДЖ ЧИСТИЙ: гілки в {into} немає, злиття не конфліктує")
        print(f"    роби │ git merge --no-ff {verdict.branch}")
        return

    shown = verdict.conflicts[:CONFLICT_LIMIT]
    rest = len(verdict.conflicts) - len(shown)
    more = f" і ще {rest}" if rest > 0 else ""
    print(f"    стан │ НЕМА — КОНФЛІКТ: гілки в {into} немає, і злиття конфліктує")
    print(f"    файл │ {', '.join(shown)}{more}")
    print(f"    роби │ git merge --no-ff {verdict.branch}   — і розібрати конфлікт руками")


def branches_from(argv_branches: list[str]) -> list[str]:
    """Гілки з аргументів або, коли їх нема, зі stdin — по одній на рядок.

    `git branch --list` друкує з відступом і зірочкою на поточній; зрізаємо їх,
    щоб конвеєр із нього працював без `sed` посередині.
    """
    if argv_branches:
        return argv_branches
    if sys.stdin.isatty():
        return []
    return [
        stripped
        for line in sys.stdin.read().splitlines()
        if (stripped := line.strip().lstrip("*+ ").strip())
    ]


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    root = root if root is not None else Path.cwd()
    parser = argparse.ArgumentParser(
        description="Перевірити, що всі гілки хвилі є предками поточної гілки.",
        epilog="Відсутні гілки позначені ✗; код виходу 1, якщо такі є. Скрипт нічого не мерджить.",
    )
    parser.add_argument(
        "branches",
        nargs="*",
        help="гілки задач хвилі (типово — читаються зі stdin, по одній на рядок)",
    )
    parser.add_argument(
        "--into",
        default="HEAD",
        metavar="РЕВІЗІЯ",
        help="у чиє дерево дивитись (типово HEAD — гілка, у якій я стою)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="друкувати лише відсутні гілки, без тих, що вже в дереві",
    )
    args = parser.parse_args(argv)

    if git(root, "rev-parse", "--git-dir").returncode != 0:
        print(f"не репозиторій: {root}", file=sys.stderr)
        return 2

    branches = branches_from(args.branches)
    if not branches:
        print(
            "нема чого перевіряти: назвіть гілки аргументами або подайте їх у stdin",
            file=sys.stderr,
        )
        return 2

    into = resolve(root, args.into)
    if into is None:
        print(f"невідома ревізія: {args.into}", file=sys.stderr)
        return 2

    # Гілки резолвимо всі наперед і всі разом: помилитись у назві легко
    # (`olx-monitor/feature/766` замість `766-1`), а впасти на четвертій із
    # шести — значить приховати три інші. Та сама причина, що в
    # `check_doc_anchors.py`: невідоме посилання — помилка виклику, не вирок.
    unknown = [branch for branch in branches if resolve(root, branch) is None]
    if unknown:
        for branch in unknown:
            print(f"невідома гілка: {branch}", file=sys.stderr)
        return 2

    verdicts = [judge(root, branch, args.into) for branch in branches]

    for verdict in verdicts:
        if verdict.status != "merged" or not args.quiet:
            report(verdict, args.into)
            print()

    missing = sum(verdict.status != "merged" for verdict in verdicts)
    conflicting = sum(verdict.status == "conflict" for verdict in verdicts)

    counted = f"гілок: {len(verdicts)}, у дереві: {len(verdicts) - missing}, немає: {missing}"
    if conflicting:
        counted += f" (з них конфліктних: {conflicting})"
    print(counted)

    if missing == 0:
        print(f"Уся хвиля в дереві {args.into}. Можна писати в роадмап.")
    elif conflicting:
        print("Не писати в роадмап про відсутнє. Конфліктні гілки зводить людина.")
    else:
        print("Не писати в роадмап про відсутнє. Змерджити названі гілки й перевірити ще раз.")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
