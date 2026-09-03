#!/usr/bin/env python
"""Перевірити якорі `файл:рядок` у документації — мертві й ті, що збрехали.

```bash
python apps/api/scripts/check_doc_anchors.py                  # усі якорі всіх docs/*.md
python apps/api/scripts/check_doc_anchors.py --dead-only      # тільки биті
python apps/api/scripts/check_doc_anchors.py docs/roadmap.md  # один документ
python apps/api/scripts/check_doc_anchors.py --context 2      # ±2 рядки навколо цілі
python apps/api/scripts/check_doc_anchors.py --outside-ticks  # і посилання без лапок
python apps/api/scripts/check_doc_anchors.py --since "$(git merge-base main HEAD)"
python apps/api/scripts/check_doc_anchors.py --since main --fix   # переставити номери
```

Запускається **на хості**, не в контейнері: перевіряє посилання з `docs/` на
`apps/api`, `apps/web` і `apps/e2e` разом, а в образ `api` змонтовано лише
`apps/api`. Тому тут нема жодного імпорту з `app` — сама стандартна бібліотека.

**Навіщо.** Роадмап у цьому проєкті — джерело правди, і тримається він на
посиланнях виду `apps/api/app/core/config.py:482`. Номери рядків гниють від
будь-якої правки вище по файлу, мовчки: посилання лишається валідним на вигляд
і показує сусідній рядок.

**Дві різні перевірки.** Перша дивиться, чи ціль узагалі існує, і не потребує
нічого, крім робочого дерева:

- `НЕМА ФАЙЛА` — шляху не існує (файл перейменували або прибрали);
- `НЕМА РЯДКА` — файл коротший за вказаний номер (рядок відрізали);
- `НЕОДНОЗНАЧНО` — скороченню відповідає кілька файлів.

Цього мало, і це виміряно: зведення хвилі 4 зсунуло **65** якорів по всій
`docs/`, а перевірка існування спіймала **0 із 65** — файли просто не
вкоротшали (`docs/roadmap.md`, розділ 7.9, п. 18). Тому є друга, `--since`:
звірка **вмісту** проти ревізії. Для кожного якоря вона бере текст цільового
рядка **тоді** (`git show <ревізія>:<файл>`) і шукає, де цей текст лежить
**зараз**:

- `ПЕРЕЇХАВ` — знайдено рівно в одному місці, видно куди: `523 → 530`;
- `НЕОДНОЗНАЧНО` — той самий текст тепер трапляється кілька разів; скрипт
  показує всіх кандидатів і не вгадує (так само, як зі скороченими шляхами);
- `ПЕРЕПИСАНО` — колишнього тексту у файлі немає взагалі; це вже не механіка.

Переїзд діапазону (`enums.py:96-111`) додатково помічений як `ДІАПАЗОН`: початок
знайдено, а кінця скрипт не відстежує, тому `--fix` його не чіпає. Без позначки
такий якір у виводі не відрізнявся від `ПЕРЕПИСАНО`, і різниця губилась: там
потрібне око, а тут — механічна правка, яку просто ніхто не зробив.

Метод чесний рівно настільки, наскільки якір був правдивий **на тій ревізії**:
скрипт стежить за переїздом рядка, а не за змістом підпису. Тому якорі, чий
рядок у самому документі з'явився після ревізії, він не звіряє й каже про це
(`МОЛОДШИЙ ЗА РЕВІЗІЮ`) — інакше кожна щойно дописана хвилею згадка світилася б
як «переписано».

**`--fix`** переставляє номери — і тільки номери, і тільки там, де відповідність
однозначна: `ПЕРЕЇХАВ` в одне місце, весь якір розібраний до кінця, форма не
діапазон і не поза лапками. Усе інше лишається людині: правити номер там, де
скрипт вагається, означає ручатися за чуже твердження.

Результат `--fix` читають діфом, а не приймають на віру, і на те є свій клас
промахів: у роадмапі трапляється проза **про** номери («`config.py:446` був
чинним у день написання, хвиля 1 зсунула його на 470»). Для скрипта це
звичайний якір, і він слухняно його переставить — а це вже переписування
історії. Відрізнити твердження від згадки про твердження механічно неможливо,
тому прапорець і не вмикається сам.

Код виходу — 1, якщо лишився бодай один битий або зсунутий якір, інакше 0;
2 — помилка виклику (нема документа, невідома ревізія, `--fix` без `--since`).

**Які якорі розпізнає.** Типово — тільки те, що стоїть у зворотних лапках і поза
блоками ```-коду (у блоках лежать команди, а не посилання):

- повний — `` `apps/api/app/core/config.py:482` ``;
- скорочений — `` `config.py:482` `` або `` `core/config.py:482` ``: документи
  пишуть шлях повністю раз, а далі згадують хвостом. Такий якір шукається як
  суфікс шляху по всьому дереву; якщо хвіст підходить кільком файлам (`polling.py`
  є і в `services/`, і в `tasks/`), скрипт каже `НЕОДНОЗНАЧНО` і показує рядок
  у кожному кандидаті — вибір за людиною, вгадувати тут нічого;
- кілька рядків одного файлу — `` `watches.py:371,934` ``;
- діапазон — `` `telemetry.py:235-238` ``: перевіряється **початок** діапазону,
  бо кінець — це вже про зміст, а не про адресу. `--fix` діапазони не чіпає;
- продовження — `` `:509` ``, тобто інший рядок того самого файлу, що й у
  попередньому якорі документа. Форма часта («самі числа — `config.py:237` і
  `:242`»), і без неї перевірка пропускала б кожен третій якір.

**`--outside-ticks`** додає до цього посилання **без** зворотних лапок —
«(README.md:2101)» просто в тексті. Таких у `docs/` дев'ять, і жодне з них
ніколи не перевірялось (розділ 7.9, п. 19). За замовчуванням вимкнено навмисно:
без лапок легше сплутати адресу з чимось стороннім. Розпізнається лише **повна**
форма: `:509` без лапок — це двокрапка з числом, а не якір. Такий якір не
задає файл для наступних `` `:NNN` `` — прапорець лише **додає** знахідки,
не змінюючи жодного вироку, який скрипт виносить без нього.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable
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

# Скільки кандидатів показувати, коли той самий рядок трапляється багато разів:
# «}» знайдеться сотнею місць, і список на сотню рядків — це не звіт.
CANDIDATE_LIMIT = 5

_EXT = "|".join(sorted(SOURCE_SUFFIXES))
# Номери: одне число, діапазон `235-238` або перелік через кому — у будь-якій суміші.
_LINES = r"\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*"
# Повний якір: шлях із розширенням із білого списку, двокрапка, номери рядків.
_FULL_RE = re.compile(rf"^(?P<path>[\w./-]+\.(?:{_EXT})):(?P<lines>{_LINES})$")
# Якір-продовження: сама двокрапка з номером, файл береться з попереднього.
_BARE_RE = re.compile(rf"^:(?P<lines>{_LINES})$")
# Те саме, але посеред тексту, без лапок навколо (`--outside-ticks`).
_LOOSE_RE = re.compile(rf"(?P<path>[\w./-]+\.(?:{_EXT})):(?P<lines>{_LINES})")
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
    ranged: bool = False
    """Якір записано діапазоном (`235-238`); перевіряється початок."""
    in_ticks: bool = True
    """Якір стояв у зворотних лапках, а не просто в тексті."""


@dataclass(frozen=True)
class Drift:
    """Що сталося з **умістом** цільового рядка від певної ревізії."""

    status: str
    """`same`, `moved`, `ambiguous`, `rewritten`, `no-file`, `no-line`, `blank`, `new`."""
    was: str | None
    """Текст цільового рядка на тій ревізії."""
    moved_to: tuple[int, ...] = ()
    """Де цей текст лежить зараз — одне місце або кілька."""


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
    drift: Drift | None = None
    """Результат звірки вмісту — лише в режимі `--since`."""


# Читач ревізії: віддає рядки файла, яким той був на ревізії, або None, якщо
# файла тоді не існувало. Окремий тип, бо в тестах його підміняють без git.
Revision = Callable[[Path], list[str] | None]

# Зсуви, які означають «документ бреше»: рядок є, але вже не той. Решта
# станів — «звіряти нема з чим», і докоряти за них документу нема за що.
DRIFTED = frozenset({"moved", "ambiguous", "rewritten"})


def find_repo_root(start: Path) -> Path:
    """Піднятися від скрипта до кореня — каталогу, де лежать `docs/` і `apps/`."""
    for candidate in (start, *start.parents):
        if (candidate / "docs").is_dir() and (candidate / "apps").is_dir():
            return candidate
    raise SystemExit(f"не знайшов корінь репозиторію вгору від {start}")


def _numbers(spec: str) -> list[tuple[int, bool]]:
    """Розібрати `371,934` або `235-238` на пари (номер, чи це діапазон)."""
    return [(int(one.split("-", 1)[0]), "-" in one) for one in spec.split(",")]


def extract_anchors(doc: Path, root: Path, outside_ticks: bool = False) -> list[Anchor]:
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

        # (шлях, номери, як записано, чи в лапках) — розгортаємо після рядка,
        # бо один запис `371,934` дає два якорі, а порядок має лишитись такий,
        # як у документі.
        found: list[tuple[str, str, str, bool]] = []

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
            found.append((last_path, numbers, span, True))

        # Посилання без лапок шукаються по тому ж рядку з вирізаними лапками —
        # інакше кожен якір у лапках порахувався б удвічі.
        if outside_ticks:
            masked = _TICKS_RE.sub(lambda span: " " * len(span[0]), text)
            for loose in _LOOSE_RE.finditer(masked):
                found.append((loose["path"], loose["lines"], loose[0], False))

        anchors.extend(
            Anchor(
                doc=doc.relative_to(root),
                doc_line=number,
                caption=text.strip(),
                raw=raw,
                path=path,
                line=one,
                ranged=ranged,
                in_ticks=in_ticks,
            )
            for path, spec, raw, in_ticks in found
            for one, ranged in _numbers(spec)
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


def revision_reader(root: Path, revision: str) -> Revision:
    """Читач файлів на ревізії — `git show`, по одному виклику на файл.

    Ревізію перевіряємо один раз наперед: помилитись у ній легко (`--since
    mian`), а сорок безмовних `git show` поспіль виглядали б як «нічого не
    змінилось». Відсутній git — теж помилка виклику, а не порожній результат.
    """
    try:
        checked = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        raise SystemExit(
            "для --since потрібен git у PATH — на хості він є, у образі api його нема"
        ) from None
    if checked.returncode != 0:
        raise SystemExit(f"невідома ревізія: {revision}")

    cache: dict[Path, list[str] | None] = {}

    def read(path: Path) -> list[str] | None:
        if path not in cache:
            done = subprocess.run(
                ["git", "-C", str(root), "show", f"{revision}:{path.relative_to(root).as_posix()}"],
                capture_output=True,
                check=False,
            )
            text = done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None
            cache[path] = text.splitlines() if text is not None else None
        return cache[path]

    return read


def trace(line: int, now: list[str], then: list[str] | None) -> Drift:
    """Порівняти вміст цільового рядка тоді й зараз і сказати, куди він переїхав.

    Порівнюємо по обрізаних краях: переїзд рядка разом зі зміною відступу (блок
    заїхав усередину класу) — це той самий рядок, а не переписаний. Порожній
    рядок не простежується взагалі: він збігається з сотнею інших.
    """
    if then is None:
        return Drift(status="no-file", was=None)
    if not 1 <= line <= len(then):
        return Drift(status="no-line", was=None)

    was = then[line - 1]
    if 1 <= line <= len(now) and now[line - 1].strip() == was.strip():
        return Drift(status="same", was=was)
    if not was.strip():
        return Drift(status="blank", was=was)

    hits = tuple(number for number, text in enumerate(now, start=1) if text.strip() == was.strip())
    if not hits:
        return Drift(status="rewritten", was=was)
    return Drift(status="moved" if len(hits) == 1 else "ambiguous", was=was, moved_to=hits)


def judge(
    anchor: Anchor,
    root: Path,
    index: list[Path],
    cache: dict[Path, list[str]],
    revision: Revision | None = None,
    fresh: frozenset[str] | None = None,
) -> Verdict:
    """Сказати, чи якір показує на наявний рядок, дістати його вміст і зсув."""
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

    drift = None
    if revision is not None:
        # `fresh` — підписи, яких на ревізії в документі ще не було. Такий якір
        # молодший за ревізію, і звіряти його з нею нема сенсу.
        if fresh is not None and anchor.caption in fresh:
            drift = Drift(status="new", was=None)
        else:
            drift = trace(anchor.line, lines, revision(resolved))

    alive = 1 <= anchor.line <= len(lines)
    return Verdict(
        anchor=anchor,
        status="ok" if alive else "no-line",
        target=lines[anchor.line - 1] if alive else None,
        resolved=resolved,
        drift=drift,
    )


def fresh_captions(doc: Path, revision: Revision) -> frozenset[str]:
    """Рядки документа, яких на ревізії в ньому не було, — по обрізаних краях.

    Дешевий спосіб відрізнити «якір зсунувся» від «якір щойно дописали»: той
    самий трюк із умістом рядка, тільки застосований до самого документа. Якщо
    документа тоді не було зовсім, молоді в ньому геть усі якорі.
    """
    now = {text.strip() for text in doc.read_text(encoding="utf-8").splitlines()}
    then = revision(doc)
    if then is None:
        return frozenset(now)
    return frozenset(now - {text.strip() for text in then})


def is_problem(verdict: Verdict) -> bool:
    """Чи є на що дивитися людині: битий якір або зсунутий вміст."""
    return verdict.status != "ok" or (verdict.drift is not None and verdict.drift.status in DRIFTED)


def report(verdict: Verdict, root: Path, context: int, cache: dict[Path, list[str]]) -> None:
    """Надрукувати якір: підпис із документа, а під ним — те, що в коді."""
    anchor = verdict.anchor
    mark = "✗ " if is_problem(verdict) else "  "
    tail = "" if anchor.in_ticks else "   (без лапок)"
    print(f"{mark}{anchor.doc}:{anchor.doc_line}  →  {anchor.path}:{anchor.line}{tail}")
    print(f"    док  │ {anchor.caption}")

    def show(path: Path, prefix: str = "") -> None:
        lines = cache.setdefault(path, path.read_text(encoding="utf-8").splitlines())
        if not 1 <= anchor.line <= len(lines):
            print(f"    {prefix}код  │ НЕМА РЯДКА (у файлі всього {len(lines)})")
            return
        first = max(1, anchor.line - context)
        last = min(len(lines), anchor.line + context)
        for number in range(first, last + 1):
            edge = "код  │" if number == anchor.line else "     │"
            print(f"    {prefix}{edge} {lines[number - 1]}")

    if verdict.status == "no-file":
        print(f"    код  │ НЕМА ФАЙЛА (шукав під {', '.join(SEARCH_ROOTS)} і по суфіксу)")
    elif verdict.status == "ambiguous":
        print(f"    код  │ НЕОДНОЗНАЧНО — {len(verdict.candidates)} файли підходять:")
        for candidate in verdict.candidates:
            print(f"        {candidate.relative_to(root)}")
            show(candidate, prefix="    ")
    else:
        assert verdict.resolved is not None
        show(verdict.resolved)

    if verdict.drift is not None:
        report_drift(verdict.drift, anchor)
    print()


def report_drift(drift: Drift, anchor: Anchor) -> None:
    """Друга половина звіту: що було на ревізії й куди воно переїхало."""
    if drift.was is not None and drift.status != "same":
        print(f"    було │ {drift.was}")

    if drift.status == "same":
        print("    звір │ той самий текст, що й на ревізії")
    elif drift.status == "moved":
        # Діапазон `enums.py:96-111` скрипт лагодити не буде — він стежить за
        # одним рядком і кінця діапазону не знає (див. `fixable`). Це не
        # вагання, а межа методу, і в підсумку «полагоджено 71 із 75» такий
        # якір досі виглядав так само, як чесне ПЕРЕПИСАНО. Позначаємо явно:
        # переставити кінець руками — механічна робота, а не судження.
        tail = "   ДІАПАЗОН — кінець переставити руками, --fix його не чіпає"
        print(
            f"    звір │ ПЕРЕЇХАВ: {anchor.line} → {drift.moved_to[0]}"
            f"{tail if anchor.ranged else ''}"
        )
    elif drift.status == "ambiguous":
        shown = ", ".join(str(number) for number in drift.moved_to[:CANDIDATE_LIMIT])
        rest = len(drift.moved_to) - CANDIDATE_LIMIT
        more = f" і ще {rest}" if rest > 0 else ""
        print(f"    звір │ НЕОДНОЗНАЧНО — той самий текст тепер у рядках {shown}{more}")
    elif drift.status == "rewritten":
        print("    звір │ ПЕРЕПИСАНО — колишнього тексту у файлі немає, тут потрібне око")
    elif drift.status == "no-file":
        print("    звір │ ФАЙЛА НЕ БУЛО на цій ревізії — звіряти нема з чим")
    elif drift.status == "no-line":
        print("    звір │ РЯДКА НЕ БУЛО на цій ревізії — якір був битий уже тоді")
    elif drift.status == "blank":
        print("    звір │ РЯДОК БУВ ПОРОЖНІЙ — простежити нема за чим")
    elif drift.status == "new":
        print("    звір │ МОЛОДШИЙ ЗА РЕВІЗІЮ — цього рядка в документі тоді не було")


def fixable(verdict: Verdict) -> bool:
    """Чи можна переставити номер машинально — без жодного «мабуть».

    Чотири умови, і кожна прибирає свій клас здогадок: живий однозначний файл;
    рядок знайшовся рівно в одному місці; якір у лапках (посилання без лапок
    ніколи не перевірялись — переставити в них номер значить ручатися за чуже
    твердження, розділ 7.9, п. 19); не діапазон (кінець діапазону скрипт не
    відстежує, і зсунути лише початок означає зробити з нього нісенітницю).
    """
    return (
        verdict.status in {"ok", "no-line"}
        and verdict.drift is not None
        and verdict.drift.status == "moved"
        and verdict.anchor.in_ticks
        and not verdict.anchor.ranged
    )


def rewrite(raw: str, moves: dict[int, int]) -> str | None:
    """Зібрати новий запис якоря з тими самими номерами, крім переїхалих.

    `None` — якщо бодай один номер у записі лишився нез'ясованим: `371,934`
    з одним переїздом і однією неоднозначністю правиться цілком або ніяк.
    """
    match = _FULL_RE.match(raw) or _BARE_RE.match(raw)
    if match is None:
        return None
    head = raw[: match.start("lines")]
    parts = []
    for one in match["lines"].split(","):
        if "-" in one or int(one) not in moves:
            return None
        parts.append(str(moves[int(one)]))
    fixed = head + ",".join(parts)
    return fixed if fixed != raw else None


def fix(verdicts: list[Verdict], root: Path) -> int:
    """Переставити номери в документах. Повертає, скільки якорів полагоджено."""
    # (документ, рядок, запис якоря) → {було: стало}. Ключ саме такий, бо той
    # самий запис може стояти у двох різних місцях документа з різною долею,
    # а в одному місці — двічі, і тоді правка має бути та сама.
    decided: dict[tuple[Path, int, str], dict[int, int]] = {}
    movers: set[tuple[Path, int, str]] = set()
    for verdict in verdicts:
        anchor = verdict.anchor
        drift = verdict.drift
        if drift is None or not anchor.in_ticks:
            continue
        key = (anchor.doc, anchor.doc_line, anchor.raw)
        if fixable(verdict):
            decided.setdefault(key, {})[anchor.line] = drift.moved_to[0]
            movers.add(key)
        elif drift.status == "same":
            decided.setdefault(key, {})[anchor.line] = anchor.line

    fixed = 0
    for doc in sorted({key[0] for key in movers}):
        path = root / doc
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        touched = False
        for key in sorted(one for one in movers if one[0] == doc):
            _, number, raw = key
            fresh = rewrite(raw, decided[key])
            if fresh is None:
                continue
            # Міняємо тільки те, що стоїть у зворотних лапках: той самий текст
            # може трапитись у рядку і як частина прози.
            pattern = re.compile(rf"(?<=`){re.escape(raw)}(?=`)")
            replaced, count = pattern.subn(fresh, lines[number - 1])
            if not count:
                continue
            lines[number - 1] = replaced
            touched = True
            fixed += count * sum(was != now for was, now in decided[key].items())
            print(f"    ~ {doc}:{number}  `{raw}` → `{fresh}`")
        if touched:
            path.write_text("".join(lines), encoding="utf-8")
            print(f"  полагоджено {doc}")
    return fixed


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    root = root if root is not None else find_repo_root(Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(
        description="Перевірити якорі `файл:рядок` у документації.",
        epilog="Биті й зсунуті якорі позначені ✗; код виходу 1, якщо такі є.",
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
        help="друкувати лише биті й зсунуті якорі, без справних",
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
    parser.add_argument(
        "--outside-ticks",
        action="store_true",
        help="розпізнавати й посилання без зворотних лапок (типово — ні)",
    )
    parser.add_argument(
        "--since",
        metavar="РЕВІЗІЯ",
        help="звірити вміст цільових рядків із цією ревізією (git merge-base main HEAD)",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="переставити номери там, де переїзд однозначний (тільки із --since)",
    )
    args = parser.parse_args(argv)

    if args.fix and not args.since:
        print(
            "--fix працює тільки разом із --since: без ревізії нема з чим звіряти",
            file=sys.stderr,
        )
        return 2

    documents = sorted(args.docs) if args.docs else sorted((root / "docs").glob("*.md"))
    if not documents:
        print("нема чого перевіряти", file=sys.stderr)
        return 2

    revision = revision_reader(root, args.since) if args.since else None
    index = walk_sources(root)
    cache: dict[Path, list[str]] = {}
    verdicts: list[Verdict] = []
    loose = 0

    for doc in documents:
        path = doc if doc.is_absolute() else (root / doc)
        if not path.is_file():
            print(f"нема документа: {doc}", file=sys.stderr)
            return 2

        fresh = fresh_captions(path, revision) if revision is not None else None
        for anchor in extract_anchors(path, root, outside_ticks=args.outside_ticks):
            if not args.first <= anchor.doc_line <= args.last:
                continue
            if not anchor.in_ticks:
                loose += 1
            verdicts.append(judge(anchor, root, index, cache, revision, fresh))

    for verdict in verdicts:
        if is_problem(verdict) or not args.dead_only:
            report(verdict, root, args.context, cache)

    dead = sum(verdict.status != "ok" for verdict in verdicts)
    drifted = sum(
        verdict.drift is not None and verdict.drift.status in DRIFTED for verdict in verdicts
    )
    # Якір буває водночас битим і зсунутим (рядок відрізали, а текст його
    # знайшовся вище) — у підсумку він має важити один раз.
    problems = sum(is_problem(verdict) for verdict in verdicts)
    fixed = fix(verdicts, root) if args.fix else 0

    counted = f"якорів: {len(verdicts)}, справних: {len(verdicts) - problems}, битих: {dead}"
    if args.outside_ticks:
        counted += f" (з них {loose} без лапок)"
    if revision is not None:
        counted += f", зсунутих: {drifted}"
        skipped = sum(
            verdict.drift is not None and verdict.drift.status == "new" for verdict in verdicts
        )
        if skipped:
            counted += f", молодших за ревізію: {skipped}"
    if fixed:
        counted += f", полагоджено: {fixed}"
    print(counted)

    left = problems - fixed
    if left <= 0:
        print("Битих і зсунутих нема. Чи каже кожен якір те, що обіцяє підпис, — очима.")
    return 1 if left > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
