"""Відсів карток AUTO.RIA на нашому боці — `app/autoria/matching.py`.

Усі тести стоять на **збереженій живій розмітці** (`fixtures/feed-used-cars.html`),
а не на зліплених `Offer`: відсів має спрацювати на тому, що справді віддає
стрічка, а не на тому, що ми про неї думаємо. Мережі тут немає.

У фікстурі три справжні картки (четверта — клієнтський шаблон, він відсівається
парсером):

| id | що це | рік | пробіг, тис. км | ціна |
|---|---|---|---|---|
| 39879481 | Iveco Daily, Тернопіль | 2021 | 258 | 23 500 USD |
| 40213930 | JCB 531-70, Київ | 2020 | 1 | 57 000 **EUR** |
| 2075973 | Volkswagen Touareg, Житомир | 2026 | *без пробігу* | 85 500 USD |

Три властивості цього набору й роблять його придатним, і жодну з них не можна
загубити при оновленні фікстури: там є **дві різні валюти**, є картка **без
однієї з ознак** (пробігу) і **немає жодної Skoda** — саме та скарга, з якої
почалась задача.

🔴 **Головний тест файла — `test_olx_path_is_untouched`.** Відсів є властивістю
джерела AUTO.RIA, а не полінгу взагалі: OLX фільтрує на своєму боці, і другий
відсів над його видачею був би і зайвим, і небезпечним (у його відповіді інші
поля). Цей тест і є та межа.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.autoria import FEED_PAGE_SIZE, apply_filter, matches, parse_feed
from app.models import Listing, ListingSource
from app.olx.models import Offer, OfferPrice
from app.schemas.filter import FilterParams
from app.services.polling import FilterPoller, PollStatus
from tests.autoria.conftest import html_response
from tests.test_polling import FakeOlx, make_filter, make_user, offer_payload, search_payload

#: id карток фікстури — щоб тести читались, а не розшифровувались.
IVECO = 39879481
JCB = 40213930
TOUAREG = 2075973

#: Категорія «Легкові автомобілі» OLX. Потрібна тут лише тому, що `FilterParams`
#: вимагає хоч одного звужувального поля, а перевіряємо ми не її.
CARS = 108


def _ids(offers: list[Offer]) -> set[int]:
    return {offer.id for offer in offers}


def _feed(feed_html: str) -> list[Offer]:
    return parse_feed(feed_html)[0]


# ─────────────────────────── ціна ───────────────────────────


def test_price_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    """Діапазон ціни пропускає лише те, що справді в нього потрапило.

    20 000–30 000 USD: Iveco (23 500 USD) — так, Touareg (85 500 USD) — ні.
    JCB відпадає з іншої причини (євро) і має власний тест нижче.
    """
    params = FilterParams(category_id=CARS, price_from=20_000, price_to=30_000, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {IVECO}


def test_price_bounds_are_inclusive(feed_html: str) -> None:
    """Межі включні — як і в OLX (`filter_float_price:from/:to`)."""
    params = FilterParams(category_id=CARS, price_from=23_500, price_to=23_500, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {IVECO}


def test_open_upper_bound_works(feed_html: str) -> None:
    """Задана лише нижня межа — верхньої немає, і це не «немає фільтра».

    JCB тут теж проходить, і це правильно: його картка сама надрукована й у
    доларах — «66 476 $» поряд із 57 000 €, — а 66 476 ≥ 50 000. Жодного
    перерахунку ми при цьому не робимо, лише читаємо друге число картки
    (задача #1057, `_offer_prices`).
    """
    params = FilterParams(category_id=CARS, price_from=50_000, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {TOUAREG, JCB}


# ─────────────────── 🔴 валюта: числа різних валют не порівнюються ───────────────────


def test_different_currencies_are_never_compared_as_numbers(feed_html: str) -> None:
    """🔴 57 000 EUR не є «в діапазоні 50 000–60 000 USD».

    Конвертації в клієнті немає й бути не може — курс це зовнішні дані з
    власним часом життя. Тому різні валюти означають «не можу порівняти», а
    «не можу порівняти» означає **не збіг** (напрямок помилки модуля).

    Тест побудований так, що помилка була б видимою: якби валюту не звіряли,
    JCB із його 57 000 потрапив би в діапазон **за числом**.
    """
    jcb = next(offer for offer in _feed(feed_html) if offer.id == JCB)
    assert jcb.price is not None and jcb.price.currency == "EUR"
    assert jcb.price.value == 57_000  # число всередині діапазону нижче

    params = FilterParams(category_id=CARS, price_from=50_000, price_to=60_000, currency="USD")
    assert JCB not in _ids(apply_filter(_feed(feed_html), params))


def test_matching_currency_lets_the_same_number_through(feed_html: str) -> None:
    """Зворотний бік того самого: та сама валюта — і те саме число проходить.

    Без цієї пари попередній тест доводив би лише «JCB не проходить ніколи».
    """
    params = FilterParams(category_id=CARS, price_from=50_000, price_to=60_000, currency="EUR")
    assert _ids(apply_filter(_feed(feed_html), params)) == {JCB}


def test_price_filter_without_currency_means_any_currency(feed_html: str) -> None:
    """🔴 Межа є, валюти немає — це «будь-яка валюта», а не «не можу порівняти».

    **Тест перевернуто задачею #1057, і ось чому.** Раніше тут стояло
    `== []`, тобто «жодної картки». Але «валюта не задана» — це не брак
    відомостей: у формі фільтра це пункт **«будь-яка»**, він стоїть першим і
    типовим, а порожнє значення взагалі прибирається з `params`
    (`apps/web/src/lib/filters/params.ts`). Тобто найчастіший фільтр із ціною
    відсівав геть усе.

    Вимір на живій стрічці (70 карток, 3 сторінки, 29.09.2026) давав 0/70 за
    будь-якої межі — і за `price_to=1 000 000` теж, де правильна відповідь
    «усі 70». Саме це й була причина «увімкнув AUTO.RIA і не отримав нічого»:
    перше джерело валюту ігнорує (`app/olx/params.py`), тож той самий фільтр
    в OLX працював, а тут мовчав.
    """
    params = FilterParams(category_id=CARS, price_to=100_000)
    assert _ids(apply_filter(_feed(feed_html), params)) == {IVECO, JCB, TOUAREG}


def test_any_currency_uses_the_cheapest_denomination_available(feed_html: str) -> None:
    """«Будь-яка» — це «підходить хоч в одній із валют картки», не «в головній».

    Межа 60 000 у гривні не проходить нікого (там мільйони), у доларах —
    лише Iveco за 23 500. Але JCB має ще й цінник у євро (57 000), і саме
    через нього він і лишається. Без перебору всіх валют картки цей тест
    віддав би тільки Iveco.
    """
    params = FilterParams(category_id=CARS, price_to=60_000)
    assert _ids(apply_filter(_feed(feed_html), params)) == {IVECO, JCB}


def test_price_in_a_currency_the_card_does_not_name_is_not_invented(feed_html: str) -> None:
    """🔴 Межа у валюті, якої в картці немає, — не збіг. Курсу ми не заводимо.

    Iveco і Touareg надруковані лише в доларах і гривні; фільтр у євро їх не
    бачить. Це та сама заборона на конвертацію, що й була, — вона нікуди не
    поділася: читати друге число картки можна, вигадувати третє — ні.
    """
    params = FilterParams(category_id=CARS, price_to=10_000_000, currency="EUR")
    assert _ids(apply_filter(_feed(feed_html), params)) == {JCB}


def test_hryvnia_filter_reads_the_hryvnia_price_printed_on_the_card(feed_html: str) -> None:
    """Фільтр у гривні працює, бо гривневу ціну друкує саме джерело.

    Це найдорожчий випадок задачі #1057: у стрічці **всі** картки основною
    валютою мають USD (70 із 70 у вимірі), тож фільтр «до 300 000 грн» проти
    `data-main-currency` не збігався б ніколи. Але поряд у блоці ціни стоїть
    «… грн», і беремо ми саме її.
    """
    assert _ids(
        apply_filter(
            _feed(feed_html), FilterParams(category_id=CARS, price_to=1_500_000, currency="UAH")
        )
    ) == {IVECO}


# ─────────────────────────── рік ───────────────────────────


def test_year_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    """Рік від/до — категорійний фільтр OLX `filter_float_motor_year`."""
    params = FilterParams(
        category_id=CARS,
        **{"filter_float_motor_year:from": 2020, "filter_float_motor_year:to": 2021},
    )
    assert _ids(apply_filter(_feed(feed_html), params)) == {IVECO, JCB}


def test_year_from_alone_narrows(feed_html: str) -> None:
    """Лише «рік від» — верхньої межі немає."""
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": 2026})
    assert _ids(apply_filter(_feed(feed_html), params)) == {TOUAREG}


def test_year_to_alone_narrows(feed_html: str) -> None:
    """Лише «рік до»."""
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:to": 2020})
    assert _ids(apply_filter(_feed(feed_html), params)) == {JCB}


def test_year_range_accepts_string_values(feed_html: str) -> None:
    """Значення з JSONB може приїхати рядком — і це та сама умова.

    `Filter.params` лежить у JSONB, а форма веба пише туди те, що ввела людина.
    Тип тут не інформація, а випадковість зберігання.
    """
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": "2026"})
    assert _ids(apply_filter(_feed(feed_html), params)) == {TOUAREG}


# ─────────────────────────── пробіг ───────────────────────────


def test_mileage_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    """⚠️ Пробіг у **тисячах** кілометрів — `filter_float_motor_mileage_thou`.

    «До 50» означає «до 50 000 км»: Iveco з його 258 тис. км не проходить, JCB
    з 1 тис. км — проходить. Якби одиниці переплутали, відповідь була б
    протилежною, і саме це тут і ловиться.
    """
    params = FilterParams(category_id=CARS, **{"filter_float_motor_mileage_thou:to": 50})
    assert _ids(apply_filter(_feed(feed_html), params)) == {JCB}


# ─────────────── 🔴 текстовий запит: саме та скарга власника ───────────────


def test_query_for_a_brand_absent_from_the_feed_yields_nothing(feed_html: str) -> None:
    """🔴 «skoda» на стрічці без жодної Skoda → **нуль** оголошень.

    Саме цей випадок і був зламаний: `q=skoda` стрічка ігнорувала, віддавала
    загальний список, і людина, яка шукає Skoda, діставала сповіщення про
    Iveco, JCB і Volkswagen. Тепер відсів робимо ми.
    """
    assert "skoda" not in feed_html.lower()  # інакше тест перевіряв би не те
    params = FilterParams(query="skoda")
    assert apply_filter(_feed(feed_html), params) == []


def test_query_matches_the_brand_in_the_title(feed_html: str) -> None:
    """Зворотний бік: марка, яка у стрічці є, проходить.

    Без цієї пари попередній тест був би зеленим і в разі «відсіває все».
    """
    assert _ids(apply_filter(_feed(feed_html), FilterParams(query="iveco"))) == {IVECO}


def test_query_is_case_insensitive(feed_html: str) -> None:
    """Регістр нормалізується — тією самою `normalize_text`, що й усюди."""
    assert _ids(apply_filter(_feed(feed_html), FilterParams(query="IVECO"))) == {IVECO}


def test_query_words_are_conjunctive(feed_html: str) -> None:
    """⚠️ «iveco touareg» — це «і те, і те», а не «або».

    Напрямок помилки той самий: вужче краще. «skoda octavia» має означати Skoda
    Octavia, а не будь-яку Skoda плюс будь-яку Octavia.
    """
    assert apply_filter(_feed(feed_html), FilterParams(query="iveco touareg")) == []
    assert _ids(apply_filter(_feed(feed_html), FilterParams(query="iveco daily"))) == {IVECO}


def test_query_matches_whole_tokens_only(feed_html: str) -> None:
    """Збіг за цілим токеном, а не підрядком — як у виключних словах.

    «ive» не має означати «Iveco»: підрядкове порівняння вбило б «шини» через
    «машини», і тут воно так само ні до чого.
    """
    assert apply_filter(_feed(feed_html), FilterParams(query="ive")) == []


def test_query_is_not_matched_against_the_description(feed_html: str) -> None:
    """Шукаємо в назві, а не в описі — інакше чужа проза давала б збіги.

    В описі Iveco є слово «Нідерландів»; у назві його немає, і запит за ним
    збігу давати не має: людина шукає авто, а не згадку про країну.
    """
    iveco = next(offer for offer in _feed(feed_html) if offer.id == IVECO)
    assert "нідерланд" in iveco.description.lower()
    assert "нідерланд" not in iveco.title.lower()
    assert apply_filter(_feed(feed_html), FilterParams(query="нідерландів")) == []


# ─────────── 🔴 напрямок помилки: немає ознаки → не збіг ───────────


def test_offer_without_the_attribute_is_dropped_not_kept(feed_html: str) -> None:
    """🔴 Картка без ознаки, за якою фільтруємо, відсівається.

    Touareg у стрічці — нове авто, пробігу в картці немає взагалі («без
    пробігу», числа там не буває). Фільтр «пробіг до 200 тис. км» його **не**
    пропускає, хоча спокуса «ну він же точно менше» велика: ми цього не
    виміряли, а сповіщення про чуже дорожче за ненадіслане.
    """
    touareg = next(offer for offer in _feed(feed_html) if offer.id == TOUAREG)
    assert all(param["key"] != "motor_mileage_thou" for param in touareg.raw.get("params", []))

    params = FilterParams(category_id=CARS, **{"filter_float_motor_mileage_thou:to": 200})
    assert TOUAREG not in _ids(apply_filter(_feed(feed_html), params))


def test_offer_without_price_is_dropped_when_filtering_by_price() -> None:
    """Те саме для ціни: «договірна» не проходить фільтр із межею.

    Картка збирається тут вручну — у фікстурі всі три з цінами, а випадок
    «ціни немає» стрічка дає (договірна). Це єдиний тест файла на
    сконструйованому `Offer`, і саме тому, що живої такої картки в нас немає.
    """
    priceless = Offer(id=1, url="https://auto.ria.com/x", title="Iveco Daily 2021")
    params = FilterParams(category_id=CARS, price_to=100_000, currency="USD")
    assert matches(priceless, params) is False


def test_price_without_currency_in_the_card_is_dropped() -> None:
    """Число без валюти — теж «не можу порівняти», теж не збіг."""
    nameless = Offer(
        id=1,
        url="https://auto.ria.com/x",
        title="Iveco Daily 2021",
        price=OfferPrice(value=1000, currency=None),
    )
    params = FilterParams(category_id=CARS, price_to=100_000, currency="USD")
    assert matches(nameless, params) is False


def test_missing_attribute_is_irrelevant_when_not_filtering_by_it(feed_html: str) -> None:
    """⚠️ Але відсутня ознака шкодить лише тоді, коли нею фільтрують.

    Без фільтра за пробігом Touareg проходить спокійно — інакше «немає ознаки →
    не збіг» перетворилося б на «картка без пробігу не існує».
    """
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": 2026})
    assert _ids(apply_filter(_feed(feed_html), params)) == {TOUAREG}


# ─────────── порожній фільтр не має вирізати все підряд ───────────


def test_filter_without_comparable_conditions_keeps_everything(feed_html: str) -> None:
    """Фільтр «усі легкові авто» лишає стрічку такою, якою вона прийшла.

    Фільтр за самою категорією — законний і поширений: «показуй мені все свіже
    в легкових». Вирізати за ним усе підряд означало б зламати правильний
    фільтр, і це та помилка, яку найлегше зробити, ставлячи «немає ознаки → не
    збіг» глобально, а не по кожній заданій умові окремо.
    """
    offers = _feed(feed_html)
    assert len(offers) == 3
    assert apply_filter(offers, FilterParams(category_id=CARS)) == offers


def test_unmappable_conditions_do_not_narrow_anything(feed_html: str) -> None:
    """⚠️ Чого ми зіставити не вміємо — тим і не фільтруємо.

    `region_id` — це id **таксономії OLX**, а в картці стоїть «Тернопіль»
    рядком; таблиці відповідностей у нас немає, і вгадана відповідність гірша
    за відсутню. Тому такий фільтр звужує рівно нічого — і це чесніше, ніж
    відсіяти все «про всяк випадок» або пропустити не те.

    📌 Якщо колись з'явиться вимірений довідник міст — цей тест має змінитись
    разом із кодом, і це буде видно.
    """
    offers = _feed(feed_html)
    params = FilterParams(category_id=CARS, region_id=25, city_id=268)
    assert apply_filter(offers, params) == offers


def test_order_is_preserved(feed_html: str) -> None:
    """Порядок стрічки змістовний (найсвіжіше згори) — відсів його не чіпає.

    На ньому стоїть догортання: `FilterPoller` дивиться на `page.oldest_offer`.
    """
    offers = _feed(feed_html)
    kept = apply_filter(offers, FilterParams(category_id=CARS))
    assert [offer.id for offer in kept] == [offer.id for offer in offers]


# ─────────────── клієнт: відсів справді ввімкнений у search() ───────────────


async def test_client_applies_the_filter_to_the_page(make_client: Any, feed_html: str) -> None:
    """Відсів працює не «в модулі», а на шляху, яким ходить `FilterPoller`."""
    client, _ = make_client(html_response(200, feed_html))
    page = await client.search(FilterParams(query="skoda"))
    assert page.offers == ()


async def test_client_no_longer_sends_q(make_client: Any, feed_html: str) -> None:
    """🔴 `q` більше не їде в стрічку — вона його ігнорує (вимір #980).

    Параметр, який нічого не робить, бреше читачеві коду: саме на цій брехні
    трималося переконання, що друге джерело фільтрує текстом. У запиті лишились
    рівно два параметри, які на стрічку впливають.
    """
    client, fake = make_client(html_response(200, feed_html))
    await client.search(FilterParams(query="iveco daily"), page=2)
    assert dict(fake.last_request.url.params) == {
        "page": "2",
        "size": str(FEED_PAGE_SIZE),
    }


async def test_has_next_does_not_depend_on_the_filter(make_client: Any, feed_html: str) -> None:
    """⚠️ «Є наступна сторінка» — властивість стрічки, а не нашого відсіву.

    Інакше перша ж сторінка без збігів зупиняла б догортання, і фільтр за
    рідкісною маркою не бачив би далі двадцяти найсвіжіших карток.
    """
    client, _ = make_client(html_response(200, feed_html))
    page = await client.search(FilterParams(query="skoda"))
    assert page.offers == ()
    assert page.has_next is True


# ─────────────────── 🔴 шлях OLX лишився недоторканим ───────────────────


async def test_olx_path_is_untouched(db_session: AsyncSession) -> None:
    """🔴 Над видачею OLX другого відсіву немає — ті самі оголошення, що й були.

    Це **обов'язкова** властивість, а не побажання. OLX фільтрує на своєму
    боці й робить це краще за нас: він знає свою таксономію, свої категорійні
    фільтри і свої одиниці. Накласти зверху наш відсів означало б відрізати
    законну видачу — у відповіді OLX інші поля (ціна в `params[]`, гео-id
    замість назв міст, жодного `data-year`), і `matching.py` побачив би «ознаки
    немає» там, де вона є, і чесно викинув би все.

    Саме тому відсів живе в `AutoRiaClient.search`, а не у `FilterPoller`: межа
    проходить по джерелу, а не по полінгу.

    Фільтр тут узятий **найнезручніший з можливих**: авто-фільтр із роком,
    пробігом і ціною в USD — тобто рівно той набір умов, який відсів уміє
    застосувати, — а оголошення OLX жодної з цих ознак у своєму `raw` не
    несуть. Якби відсів колись переїхав у `FilterPoller`, цей прохід повернув
    би нуль, і тест упав би.
    """
    user = await make_user(db_session, "olx-untouched@example.com")
    instance = await make_filter(
        db_session,
        user,
        params={
            "query": "passat b7",
            "category_id": CARS,
            "price_from": 1_000,
            "price_to": 9_000,
            "currency": "USD",
            "filter_float_motor_year:from": 2010,
            "filter_float_motor_mileage_thou:to": 200,
        },
    )
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.OK
    # Прийшли всі — відсіву над OLX немає.
    assert result.offers == 2
    assert sorted(await db_session.scalars(select(Listing.olx_id))) == [1001, 1002]
    # І все, що лягло, лягло саме як OLX: другого джерела цей прохід не чіпав.
    assert set(await db_session.scalars(select(Listing.source))) == {ListingSource.OLX}


async def test_olx_request_params_are_unchanged(db_session: AsyncSession) -> None:
    """Те саме з іншого боку: у OLX питаємо рівно те, що питали й раніше.

    Попередній тест дивиться на відповідь, цей — на **запит**. Разом вони
    закривають обидва способи зачепити чужий шлях: відрізати видачу після
    відповіді й зіпсувати умови до неї.
    """
    user = await make_user(db_session, "olx-params@example.com")
    params = {"query": "passat b7", "category_id": CARS, "price_to": 9_000}
    instance = await make_filter(db_session, user, params=params)
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    await FilterPoller(db_session, olx).poll(instance.id)

    assert olx.calls == 1
    asked = olx.searches[0]
    assert asked.query == "passat b7"
    assert asked.category_id == CARS
    assert asked.price_to == 9_000
