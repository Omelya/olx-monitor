#!/usr/bin/env python
"""Перевірити якорі `файл:рядок` у документації — які з них мертві.

```bash
python apps/api/scripts/check_doc_anchors.py                  # усі якорі всіх docs/*.md
python apps/api/scripts/check_doc_anchors.py --dead-only      # тільки мертві
python apps/api/scripts/check_doc_anchors.py docs/roadmap.md  # один документ
python apps/api/scripts/check_doc_anchors.py --context 2      # ±2 рядки навколо цілі
```

Запускається **на хості**, не в контейнері: перевіряє посилання з `docs/` на
`apps/api`, `apps/web` і `apps/e2e` разом, а в образ `api` змонтовано лише
`apps/api`. Тому тут нема жодного імпорту з `app` — сама стандартна бібліотека.

**Навіщо.** Роадмап у цьому проєкті — джерело правди, і тримається він на
посиланнях виду `apps/api/app/core/config.py:482`. Номери рядків гниють від
будь-якої правки вище по файлу, мовчки: посилання лишається валідним на вигляд
і показує сусідній рядок. Одного разу це вже коштувало двох хвиль поспіль —
«найшвидша дозволена межа 180 с» вказувала на ліміт спроб відновити акаунт
(`docs/roadmap.md`, розділ 7.9, п. 8).

**Чого скрипт не робить.** Він **не звіряє зміст**: чи справді в рядку 482 те,
про що написано поруч, — питання не механічне. Тому скрипт друкує цільовий
рядок поруч із підписом із документа й лишає рішення людині. Механічно він
ловить лише два випадки, зате без хибних спрацювань:

- `НЕМА ФАЙЛА` — шляху не існує (файл перейменували або прибрали);
- `НЕМА РЯДКА` — файл коротший за вказаний номер (рядок відрізали).

- `НЕОДНОЗНАЧНО` — скороченню відповідає кілька файлів.

Код виходу — 1, якщо знайдено бодай один мертвий якір, інакше 0.

**Які якорі розпізнає.** Тільки те, що стоїть у зворотних лапках і поза блоками
```-коду (у блоках лежать команди, а не посилання):

- повний — `` `apps/api/app/core/config.py:482` ``;
- скорочений — `` `config.py:482` `` або `` `core/config.py:482` ``: документи
  пишуть шлях повністю раз, а далі згадують хвостом. Такий якір шукається як
  суфікс шляху по всьому дереву; якщо хвіст підходить кільком файлам (`polling.py`
  є і в `services/`, і в `tasks/`), скрипт каже `НЕОДНОЗНАЧНО` і показує рядок
  у кожному кандидаті — вибір за людиною, вгадувати тут нічого;
- кілька рядків одного файлу — `` `watches.py:371,934` ``;
- продовження — `` `:509` ``, тобто інший рядок того самого файлу, що й у
  попередньому якорі документа. Форма часта («самі числа — `config.py:237` і
  `:242`»), і без неї перевірка пропускала б кожен третій якір.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Розширення, на які взагалі буває схожий якір. Білий список, а не «крапка й
# щось» навмисно: інакше в якорі перетворюються `127.0.0.1:8010` з розділу про
# прод і `SMTP_PORT:587` — обидва стоять у лапках і мають крапку перед цифрами.
SOURCE_SUFFIXES = frozenset(
    {
        "py", "pyi", "ts", "tsx", "js", "jsx", "mjs", "cjs", "md", "sql", "sh",
        "yml", "yaml", "json", "toml", "ini", "cfg", "css", "html", "txt", "example",
    }
)  # fmt: skip

# Корені, відносно яких шукається шлях якоря, у порядку спроб. `apps/api` —
# другий, бо документи посилаються на тести коротко: `tests/test_dedup.py:485`.
SEARCH_ROOTS = (".", "apps/api")

# Куди не заглядати, шукаючи файл за скороченим шляхом.
PRUNED = frozenset({".git", "node_modules", ".next", ".venv", "__pycache__", ".nightworker"})

_EXT = "|".join(sorted(SOURCE_SUFFIXES))
# Повний якір: шлях із розширенням із білого списку, двокрапка, номери рядків
# через кому (`watches.py:371,934` — два посилання в один файл).
_FULL_RE = re.compile(rf"^(?P<path>[\w./-]+\.(?:{_EXT})):(?P<lines>\d+(?:,\d+)*)$")
# Якір-продовження: сама двокрапка з номером, файл береться з попереднього.
_BARE_RE = re.compile(r"^:(?P<lines>\d+(?:,\d+)*)$")
# Уміст зворотних лапок: одинарних або подвійних (`` `:52` `` теж трапляється).
_TICKS_RE = re.compile(r"`{1,2}([^`]+)`{1,2}")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Anchor:
    """Одне посилання `файл:рядок` із документа."""

    doc: Path
    doc_line: int
    caption: str
    """Рядок документа, у якому стоїть якір, — те, з чим людина звіряє ціль."""
    raw: str
    """Як якір записано в документі: `config.py:482` або `:509`."""
    path: str
    line: int


@dataclass(frozen=True)
class Verdict:
    """Що механічна перевірка може сказати про якір."""

    anchor: Anchor
    status: str
    """`ok`, `no-file`, `no-line` або `ambiguous`."""
    target: str | None
    """Уміст цільового рядка — є лише коли `ok`."""
    resolved: Path | None
    candidates: tuple[Path, ...] = ()
    """Кандидати, коли скорочення неоднозначне."""


def find_repo_root(start: Path) -> Path:
    """Піднятися від скрипта до кореня — каталогу, де лежать `docs/` і `apps/`."""
    for candidate in (start, *start.parents):
        if (candidate / "docs").is_dir() and (candidate / "apps").is_dir():
            return candidate
    raise SystemExit(f"не знайшов корінь репозиторію вгору від {start}")


def extract_anchors(doc: Path, root: Path) -> list[Anchor]:
    """Витягти з документа всі якорі, по порядку.

    Блоки ```-коду пропускаються цілком: у них команди (`pytest
    tests/test_dedup.py::...`), і хибний якір звідти зашумив би звіт.
    """
    anchors: list[Anchor] = []
    last_path: str | None = None
    in_fence = False

    for number, text in enumerate(doc.read_text(encoding="utf-8").splitlines(), start=1):
        if _FENCE_RE.match(text):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        for span in _TICKS_RE.findall(text):
            span = span.strip()
            full = _FULL_RE.match(span)
            bare = _BARE_RE.match(span)
            if full:
                last_path = full["path"]
                numbers = full["lines"]
            # Без попереднього повного якоря `:52` ні до чого прив'язати —
            # це або друкарська помилка, або час (у нас такого нема). Мовчимо.
            elif bare and last_path is not None:
                numbers = bare["lines"]
            else:
                continue

            anchors.extend(
                Anchor(
                    doc=doc.relative_to(root),
                    doc_line=number,
                    caption=text.strip(),
                    raw=span,
                    path=last_path,
                    line=int(one),
                )
                for one in numbers.split(",")
            )

    return anchors


def walk_sources(root: Path) -> list[Path]:
    """Усі файли дерева, крім службових каталогів, — база для скорочень."""
    found: list[Path] = []
    stack = [root]
    while stack:
        for entry in stack.pop().iterdir():
            if entry.name in PRUNED:
                continue
            if entry.is_dir():
                stack.append(entry)
            elif entry.suffix[1:] in SOURCE_SUFFIXES:
                found.append(entry)
    return found


def resolve(path: str, root: Path, index: list[Path]) -> list[Path]:
    """Знайти файли, яким відповідає шлях якоря.

    Спершу — точний шлях від кореня пошуку. Якщо такого нема, шлях вважається
    скороченим і шукається як **суфікс** (`core/config.py` → `apps/api/app/core/
    config.py`). Повертає всіх кандидатів: обирати з кількох — не справа скрипта.
    """
    for prefix in SEARCH_ROOTS:
        candidate = root / prefix / path
        if candidate.is_file():
            return [candidate]

    tail = f"/{path}"
    return sorted(p for p in index if p.as_posix().endswith(tail))


def judge(anchor: Anchor, root: Path, index: list[Path], cache: dict[Path, list[str]]) -> Verdict:
    """Сказати, чи якір показує на наявний рядок, і дістати його вміст."""
    found = resolve(anchor.path, root, index)
    if not found:
        return Verdict(anchor=anchor, status="no-file", target=None, resolved=None)
    if len(found) > 1:
        return Verdict(
            anchor=anchor,
            status="ambiguous",
            target=None,
            resolved=None,
            candidates=tuple(found),
        )

    resolved = found[0]
    if resolved not in cache:
        cache[resolved] = resolved.read_text(encoding="utf-8").splitlines()
    lines = cache[resolved]

    if not 1 <= anchor.line <= len(lines):
        return Verdict(anchor=anchor, status="no-line", target=None, resolved=resolved)

    return Verdict(anchor=anchor, status="ok", target=lines[anchor.line - 1], resolved=resolved)


def report(verdict: Verdict, root: Path, context: int, cache: dict[Path, list[str]]) -> None:
    """Надрукувати якір: підпис із документа, а під ним — те, що в коді."""
    anchor = verdict.anchor
    mark = "  " if verdict.status == "ok" else "✗ "
    print(f"{mark}{anchor.doc}:{anchor.doc_line}  →  {anchor.path}:{anchor.line}")
    print(f"    док │ {anchor.caption}")

    def show(path: Path, prefix: str = "") -> None:
        lines = cache.setdefault(path, path.read_text(encoding="utf-8").splitlines())
        if not 1 <= anchor.line <= len(lines):
            print(f"    {prefix}код │ НЕМА РЯДКА (у файлі всього {len(lines)})")
            return
        first = max(1, anchor.line - context)
        last = min(len(lines), anchor.line + context)
        for number in range(first, last + 1):
            edge = "код │" if number == anchor.line else "    │"
            print(f"    {prefix}{edge} {lines[number - 1]}")

    if verdict.status == "no-file":
        print(f"    код │ НЕМА ФАЙЛА (шукав під {', '.join(SEARCH_ROOTS)} і по суфіксу)")
    elif verdict.status == "ambiguous":
        print(f"    код │ НЕОДНОЗНАЧНО — {len(verdict.candidates)} файли підходять:")
        for candidate in verdict.candidates:
            print(f"        {candidate.relative_to(root)}")
            show(candidate, prefix="    ")
    else:
        assert verdict.resolved is not None
        show(verdict.resolved)
    print()


def main() -> int:
    root = find_repo_root(Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(
        description="Перевірити якорі `файл:рядок` у документації.",
        epilog="Мертві якорі позначені ✗; код виходу 1, якщо такі є.",
    )
    parser.add_argument(
        "docs",
        nargs="*",
        type=Path,
        help="документи для перевірки (типово — усі docs/*.md)",
    )
    parser.add_argument(
        "--dead-only",
        action="store_true",
        help="друкувати лише мертві якорі, без живих",
    )
    parser.add_argument(
        "--context",
        type=int,
        default=0,
        metavar="N",
        help="показати ±N рядків навколо цільового (типово 0)",
    )
    # Документи тут великі, а звіряють їх розділами: «розділи 2-5 роадмапу» —
    # це рядки 118-696, і решту в такому проході дивитися нема сенсу.
    parser.add_argument(
        "--first", type=int, default=1, metavar="N", help="брати якорі з рядка документа N"
    )
    parser.add_argument(
        "--last",
        type=int,
        default=sys.maxsize,
        metavar="N",
        help="брати якорі до рядка документа N включно",
    )
    args = parser.parse_args()

    documents = sorted(args.docs) if args.docs else sorted((root / "docs").glob("*.md"))
    if not documents:
        print("нема чого перевіряти", file=sys.stderr)
        return 2

    index = walk_sources(root)
    cache: dict[Path, list[str]] = {}
    total = 0
    dead = 0

    for doc in documents:
        path = doc if doc.is_absolute() else (root / doc)
        if not path.is_file():
            print(f"нема документа: {doc}", file=sys.stderr)
            return 2

        for anchor in extract_anchors(path, root):
            if not args.first <= anchor.doc_line <= args.last:
                continue
            total += 1
            verdict = judge(anchor, root, index, cache)
            if verdict.status != "ok":
                dead += 1
            if verdict.status != "ok" or not args.dead_only:
                report(verdict, root, args.context, cache)

    alive = total - dead
    print(f"якорів: {total}, живих: {alive}, мертвих: {dead}")
    if dead == 0:
        print("Мертвих нема. Чи показує кожен якір те, що обіцяє підпис, — очима.")
    return 1 if dead else 0


if __name__ == "__main__":
    raise SystemExit(main())
