"""Сторож термінології в публічній доці API: жодної «полиці» у видимому тексті.

**Навіщо.** Власник продукту прибрав «полицю» на користь «тарифу» з усього, що
бачить людина. `description=`/`summary=`/`title=` — це саме такий текст: вони
їдуть у `/docs`, в `/openapi.json` і далі в згенерований
`apps/web/src/lib/api/schema.d.ts`. Докстрінги модулів і класів — ні: вони
пояснюють код тим, хто його читає, і там «полиця» лишається навмисно, бо це
історія рішення, а не підпис на екрані. Межа проходить рівно тут, і саме її
цей тест стереже.

🔴 **Чому AST, а не grep.** Пастка самозбігу: прозу *про* слово «полиця» повний
текстовий пошук знаходить у docstring'ах цього ж дерева (їх зараз 39) і в
`app/olx/data/categories.json`, де лежить **справжня** категорія OLX «Задні
полиці» (id 2402) — її чіпати не можна взагалі, бо на ній тримається зіставлення
категорій із живим OLX. Тому шукаємо не за формою літерала й не за відступом, а
за `ast.keyword` з `arg` у {description, summary, title}: це і є та сама межа,
але виражена структурою, а не збігом символів.

⚠️ **Значенням такого keyword буває не лише `ast.Constant`.** Неявна
конкатенація кількох літералів у дужках — `description=("…" "…")` — панівна
форма в цьому дереві, і вона ж свого часу проїхала повз розбір, який дивився
тільки на форму літерала: у `apps/web/src/lib/api/schema.d.ts` тоді лишилося
69 згадок замість очікуваних дев'яти. `_literals()` нижче навмисно обходить
`JoinedStr` (f-рядки), `BinOp` (`"…" + "…"`), кортежі/списки й аргументи
вкладених викликів (`"".join([...])`, `dedent("…")`), щоб та історія не
повторилася.
"""

from __future__ import annotations

import ast

from tests.conftest import API_ROOT

#: Дерево застосунку. Тести й скрипти навмисно поза межами: «полиця» у назві
#: тесту чи в його фікстурі нікому не видима.
APP_DIR = API_ROOT / "app"

#: Корінь слова в усіх відмінках: полиця, полиці, полицю, полиць, полицею.
FORBIDDEN = "полиц"

#: Аргументи виклику, зміст яких доходить до людини через `/docs` і OpenAPI.
#: `Field(...)`, `Query(...)`, `Path(...)`, декоратори маршрутів, `FastAPI(...)`
#: та елементи `openapi_tags` — усі вони іменують текст однаково, тож перевірка
#: за ім'ям аргументу покриває їх скопом і не потребує списку викликів.
VISIBLE_KEYWORDS = frozenset({"description", "summary", "title"})


def _literals(node: ast.expr) -> list[tuple[int, str]]:
    """Усі рядкові літерали всередині виразу — `(рядок, текст)`.

    Неявну конкатенацію (`"а" "б"`) парсер згортає в один `Constant` ще до нас,
    а от явну (`"а" + "б"`), f-рядки, кортежі й аргументи вкладених викликів
    доводиться обходити руками — саме на них спіткнувся попередній розбір.
    """
    match node:
        case ast.Constant(value=str() as text):
            return [(node.lineno, text)]
        case ast.JoinedStr(values=values):
            return [hit for value in values for hit in _literals(value)]
        case ast.FormattedValue(value=value):
            return _literals(value)
        case ast.BinOp(left=left, right=right):
            return _literals(left) + _literals(right)
        case ast.Tuple(elts=elts) | ast.List(elts=elts):
            return [hit for element in elts for hit in _literals(element)]
        case ast.IfExp(body=body, orelse=orelse):
            return _literals(body) + _literals(orelse)
        case ast.Call(args=args):
            return [hit for argument in args for hit in _literals(argument)]
        case _:
            return []


def test_public_api_docs_do_not_say_shelf() -> None:
    """У `description=`/`summary=`/`title=` немає «полиці» — лише «тариф».

    Падіння означає, що нове поле чи маршрут приніс слово в `/openapi.json`, а
    звідти — у `/docs` і в `schema.d.ts` наступною ж `make generate-api`.
    Лікується текстом, а не виключенням: перейменувати на «тариф» і **узгодити
    рід** — «полиця» жіночого, «тариф» чоловічого («на найширшій полиці» → «на
    найширшому тарифі», «змінює її» → «змінює його»).
    """
    offenders: list[str] = []

    for path in sorted(APP_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if FORBIDDEN not in source.lower():
            continue
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg not in VISIBLE_KEYWORDS:
                    continue
                for lineno, text in _literals(keyword.value):
                    if FORBIDDEN in text.lower():
                        relative = path.relative_to(API_ROOT).as_posix()
                        offenders.append(f"{relative}:{lineno} ({keyword.arg}=)")

    assert offenders == [], (
        "«Полиця» лишилася в публічній доці API: "
        f"{offenders}. Ці рядки читає людина — у `/docs`, в `/openapi.json` і "
        "в згенерованому `apps/web/src/lib/api/schema.d.ts`, — а продукт цю "
        "назву прибрав на користь «тарифу». Перейменуй і узгодь рід "
        "(«тариф» чоловічого роду), далі `make generate-api`. Докстрінги й "
        "`#`-коментарі чіпати НЕ треба: вони поза цією межею й тут не ловляться."
    )
