"""`GET /plans` — довідник тарифів: одне джерело чисел і жодної другої копії.

Окремий файл, а не розділ у `tests/test_plans.py`: той уже 754 рядки й
перевіряє **застосування** полиці (ліміти на створенні, поріг періодичності,
що для наявних не змінилося нічого). Тут — інша властивість: що сітка
**віддається назовні** й віддається без спотворень.

🔴 **Головний тест файлу — `test_every_field_of_every_plan_matches_resolve`.**
Він і є гейтом «одне джерело чисел»: параметризований по полицях **і** по
осях, тож нова п'ята вісь у `PlanLimits`, не додана в схему, роняє тест, а не
тихо не доїжджає до клієнта. Решта — сторожі меж: повнота переліку полиць,
публічність і відсутність ціни.

⚠️ Ніде в цьому файлі немає жодного числа сітки, виписаного руками, і це
навмисно: тест, який порівнює відповідь із переліченими константами, ловить
лише те, що хтось зламав ендпоінт, — але перестає ловити розходження двох
джерел, заради якого пишеться. Числа беруться з `PlanLimits.resolve()`, тобто
з тієї ж функції, що й у продукті. Комірки сітки як продуктове рішення
(3/3/6 год і 10/20/3 хв) пінить `tests/test_plans.py`, і це його робота.
"""

from __future__ import annotations

import dataclasses

import pytest
from httpx import AsyncClient

from app.models.user import PLANS, Plan
from app.services.plans import PlanLimits

#: Осі полиці — імена полів `PlanLimits`, взяті з самого датакласу.
#:
#: 🔴 Не переліком руками: інакше п'ята вісь, додана в `PlanLimits`, просто не
#: потрапила б у параметризацію, і тест мовчки перевіряв би чотири поля з
#: п'яти — тобто зелений тест перестав би означати те, заради чого написаний.
PLAN_LIMIT_FIELDS: tuple[str, ...] = tuple(field.name for field in dataclasses.fields(PlanLimits))


async def get_catalog(client: AsyncClient) -> list[dict[str, object]]:
    """Довідник полиць у вигляді списку, з перевіркою коду відповіді."""
    response = await client.get("/plans")
    assert response.status_code == 200, response.text
    plans = response.json()["plans"]
    assert isinstance(plans, list)
    return plans


async def get_plan(client: AsyncClient, plan: Plan) -> dict[str, object]:
    """Одна полиця з довідника — падає зрозуміло, якщо її там немає."""
    by_name: dict[str, dict[str, object]] = {
        str(item["name"]): item for item in await get_catalog(client)
    }
    assert plan.value in by_name, f"полиці {plan.value!r} немає у відповіді: {sorted(by_name)}"
    return by_name[plan.value]


# ═══ 1. Повнота: усі полиці й жодної зайвої ══════════════════════════


async def test_catalog_lists_every_plan_and_nothing_else(client: AsyncClient) -> None:
    """🔴 У довіднику рівно ті полиці, що є в `PLANS` — не менше й не більше.

    Пара до `test_plans.py::test_every_plan_has_limits`, але з іншого боку:
    там перевіряється, що в кожної полиці є числа, тут — що кожна полиця
    доїжджає до клієнта. Третя полиця, додана в `Plan` і забута в схемі,
    інакше з'явилася б у профілях (`GET /me` віддає `user.plan` як є), але не
    в прайс-листі — тобто людина бачила б назву полиці, якої «не існує».

    Зайвого теж не має бути: полиця у відповіді, якої немає в `PLANS`, — це
    обіцянка того, чого продукт не вміє видати.
    """
    names = [item["name"] for item in await get_catalog(client)]

    assert names == [plan.value for plan in PLANS]


async def test_catalog_has_no_duplicate_plans(client: AsyncClient) -> None:
    """Кожна полиця у відповіді рівно один раз.

    Сторож на дурну помилку в побудові списку: дубль із різними числами
    клієнт розібрав би як «остання виграла», і сторінка тарифів показала б
    те, що трапиться першим у циклі відмальовки.
    """
    names = [item["name"] for item in await get_catalog(client)]

    assert len(names) == len(set(names))


# ═══ 2. Одне джерело чисел ═══════════════════════════════════════════


@pytest.mark.parametrize("plan", PLANS, ids=[plan.value for plan in PLANS])
@pytest.mark.parametrize("field", PLAN_LIMIT_FIELDS)
async def test_every_field_of_every_plan_matches_resolve(
    client: AsyncClient, plan: Plan, field: str
) -> None:
    """🔴 Головний тест задачі: відповідь по кожній осі дорівнює `resolve()`.

    Це і є гейт «одне джерело чисел». Параметризація подвійна — по полицях
    **і** по осях — рівно для того, щоб п'ята вісь, додана в `PlanLimits` і
    забута в `app/schemas/plan.py`, зробила цей тест червоним. Типізація цього
    не зловить — у роуті поля перелічені явно, тож пропущена вісь не є
    помилкою типів, — і цей тест тут єдиний сторож.

    ⚠️ Порівняння саме з `PlanLimits.resolve()`, а не з `PLAN_LIMITS`, — це не
    дрібниця стилю, а та сама властивість, яку роут обрав свідомо: словник
    заморожений на імпорті модуля, і тест проти нього не помітив би, що
    довідник віддає застарілу стелю (див. докстрінг `list_plans`).
    """
    limits = PlanLimits.resolve(plan)
    payload = await get_plan(client, plan)

    assert field in payload, f"осі {field!r} немає у відповіді — забули додати в схему?"
    assert payload[field] == getattr(limits, field)


@pytest.mark.parametrize("plan", PLANS, ids=[plan.value for plan in PLANS])
async def test_plan_carries_exactly_the_four_axes_and_its_name(
    client: AsyncClient, plan: Plan
) -> None:
    """Полиця у відповіді — це її назва плюс усі осі `PlanLimits`, і нічого ще.

    Зворотний бік попереднього тесту. Той стежить, щоб ось із `PlanLimits` не
    загубилася по дорозі; цей — щоб у відповіді не завелося поля, якого в
    сітці немає. Обидва напрямки потрібні: allowlist лише «зверху» дозволив би
    тихо додати п'яте поле з числом, узятим бозна-звідки, — рівно та друга
    копія, проти якої задача.
    """
    payload = await get_plan(client, plan)

    assert set(payload) == {"name", *PLAN_LIMIT_FIELDS}


async def test_catalog_reflects_a_moved_ceiling(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Зсунута стеля в конфігу видна в довіднику того ж запиту.

    Це той тест, який відрізняє чесний довідник від замороженого: він
    червоніє, якщо роут почне читати `PLAN_LIMITS` (словник обчислений на
    імпорті модуля, тож `monkeypatch` на `settings` його не зрушить), і
    зелений, поки роут кличе `PlanLimits.resolve()` на кожен запит.

    Полиця тут лише `paid`: тільки її числа читаються з `settings`, у `free`
    вони власні константи модуля (`app/services/plans.py`), і зсув стелі на
    неї не впливає — що перевіряє другий `assert`.
    """
    monkeypatch.setattr("app.core.config.settings.max_active_filters_per_user", 4242)

    paid = await get_plan(client, Plan.PAID)
    free = await get_plan(client, Plan.FREE)

    assert paid["max_active_filters"] == 4242
    assert free["max_active_filters"] == PlanLimits.resolve(Plan.FREE).max_active_filters


# ═══ 3. Публічність ══════════════════════════════════════════════════


async def test_catalog_is_public(client: AsyncClient) -> None:
    """🔴 200 **без** токена: це прайс-лист, і його видно до реєстрації.

    Якщо цей тест колись почервоніє з `401`, це не «оновіть очікування»:
    сторінка тарифів на лендінгу лишиться без чисел, і найпростіший спосіб її
    полагодити для веба — захардкодити їх удруге, тобто відтворити рівно ту
    помилку, заради усунення якої ендпоінт зроблено (`docs/roadmap.md`,
    §7.9 п. 31; місія 75).

    ⚠️ Фікстура `client` анонімна за побудовою — токен у цьому проєкті
    додається заголовком на конкретний запит (`auth_headers`), тож відсутність
    `headers=` тут і є перевіркою.
    """
    response = await client.get("/plans")

    assert response.status_code == 200, response.text


async def test_catalog_ignores_a_broken_token(client: AsyncClient) -> None:
    """Сміття в `Authorization` не перетворює публічний роут на 401.

    ⚠️ Сміття навмисно латиницею: HTTP-заголовки кодуються ASCII, і кирилиця
    впала б у самому `httpx`, не дійшовши до застосунку — тест перевіряв би
    клієнта замість роута.

    Не причіпка: якби обробник колись отримав `CurrentUser` (навіть
    опційного, навіть «щоб показати поточну полицю»), зіпсований заголовок
    почав би валити прайс-лист у людини зі старим токеном у localStorage —
    тобто рівно в того, хто вже наш користувач.
    """
    response = await client.get("/plans", headers={"Authorization": "Bearer not-a-real-token"})

    assert response.status_code == 200, response.text


# ═══ 4. Ціни немає ═══════════════════════════════════════════════════

#: Підрядки, яких не має бути в іменах полів відповіді.
#:
#: Це другий, грубший невід поверх точного `set(payload) == {...}` вище: той
#: ловить будь-яке зайве поле, а цей називає **чому** саме це поле зайве —
#: щоб автор майбутньої правки прочитав причину в тексті падіння, а не пішов
#: механічно дописувати ім'я в allowlist.
FORBIDDEN_PRICE_FRAGMENTS: tuple[str, ...] = (
    "price",
    "cost",
    "currency",
    "uah",
    "amount",
    "billing",
    "payment",
    "checkout",
    "trial",
)


@pytest.mark.parametrize("fragment", FORBIDDEN_PRICE_FRAGMENTS)
async def test_catalog_says_nothing_about_money(client: AsyncClient, fragment: str) -> None:
    """🔴 Ціни у відповіді немає — ані поля, ані значення.

    Сторож на те, що її не додали мимохідь. Причина, чому цього не можна
    робити, — не в приватності, а в обіцянці: білінгу немає, платіжного
    провайдера не підключено, полиця виставляється `UPDATE`-ом у БД руками.
    Прайс в API, за яким неможливо заплатити, змусив би клієнта намалювати
    кнопку «Оплатити 199 ₴», яка нікуди не веде, — і невідповідність побачив
    би не розробник, а людина з карткою в руці.

    ⚠️ Це **не** «ціни не буде ніколи». Коли з'явиться те, чим платити, цей
    тест треба свідомо переписати одним рухом разом із схемою — саме тому він
    падає з поясненням, а не мовчазним `assert False`.

    Перевіряється й сирий текст відповіді, а не лише імена полів: `199` у
    значенні поля з нейтральною назвою (`note`, `label`) було б тією самою
    обіцянкою.
    """
    body = (await client.get("/plans")).text.lower()

    assert fragment not in body, (
        f"у відповіді /plans з'явилося {fragment!r} — схоже, до довідника додали ціну. "
        "Поки в сервісі немає білінгу, прайс в API — обіцянка, якої продукт не тримає; "
        "див. докстрінг app/schemas/plan.py."
    )
