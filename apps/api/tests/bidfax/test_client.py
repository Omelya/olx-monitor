"""`BidfaxClient` — транспорт до сторінки лоту крізь сервіс M12.

🔴 **Межа цього файла названа навмисно, і вона вужча, ніж хочеться.**
`httpx.MockTransport` підставлений у той самий клієнт, який пішов би в мережу,
тож тут перевіряється рівно те, як клієнт **розмовляє з нашим сервісом M12**:
що він шле, як читає відповідь, як розрізняє чотири різні способи не отримати
сторінку. Підставний сервіс віддає те, що описує контракт
`apps/fetcher/fetcher/schemas.py`, — і нічого про живий bidfax ці тести не
доводять.

⚠️ Це не формальна обмовка. Вимір 13.09.2026 (звіт задачі 3 хвилі М100): сервіс
M12 сходив на справжню сторінку лоту і **не пройшов** — Cloudflare віддав
JS-перевірку «Just a moment…» замість розмітки, і на адресу лоту, і на
`/robots.txt`. Тобто зелений цей файл рівно тому, що підставний сервіс слухняно
віддає HTML; на живому джерелі проходить гілка `test_a_cloudflare_challenge…`,
і саме вона сьогодні відповідає реальності.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.bidfax import (
    BidfaxBlockedError,
    BidfaxClient,
    BidfaxFetcherError,
    BidfaxRateLimitError,
    BidfaxTransportError,
)

LOT_URL = "https://bidfax.info/tesla/model-s/25493205-2020-tesla-model-s-vin-5yjsa1e47lf415653.html"

#: Урізана «Just a moment…» — дослівні ознаки з тіла, яке віддав живий
#: `bidfax.info` 13.09.2026 через сервіс M12.
CHALLENGE_HTML = (
    '<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title>'
    '<meta http-equiv="content-security-policy" content="script-src '
    "'nonce-x' https://challenges.cloudflare.com\"></head><body>"
    '<div id="challenge-error-text">Enable JavaScript and cookies to continue</div>'
    '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'
    "</body></html>"
)


#: 🔴 Тіло «звичайної успішної відповіді» для тестів, яким сама сторінка
#: байдужа. Заглушкою в один рядок тут обійтися **не можна**: з задачі #939
#: `_looks_like_challenge` вважає блокуванням коротке тіло без ознак лоту
#: («не впевнені → не пускаємо»), і `<html><body>лот</body></html>` під це
#: правило чесно підпадає. Тому мінімум, який має бути присутній, — опис із
#: VIN і розмір, більший за `_LIVE_PAGE_MIN_BYTES`.
LOT_HTML = (
    "<html><head><title>Історія автомобіля Tesla Model S vin: 5YJSA1E47LF415653</title>"
    '<meta name="description" content="Tesla Model S 2020 vin: 5YJSA1E47LF415653 '
    'проданий на аукціоні IAAI"></head><body>лот' + "&nbsp;" * 6000 + "</body></html>"
)


def fetch_response(**overrides: Any) -> httpx.Response:
    """Відповідь підставного `POST /fetch` — за контрактом `FetchResponse`."""
    body: dict[str, Any] = {
        "status": 200,
        "html": LOT_HTML,
        "fetched_at": datetime(2026, 9, 13, 10, 30, tzinfo=UTC).isoformat(),
        "cached": False,
        "host": "bidfax.info",
        "waited_seconds": 0.0,
        "attempts": 1,
    }
    body.update(overrides)
    return httpx.Response(200, json=body)


def client_for(handler: Any, **kwargs: Any) -> BidfaxClient:
    return BidfaxClient(
        base_url="http://fetcher:8100",
        auth_token=kwargs.pop("auth_token", ""),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


# ─────────────────────────── що клієнт шле ───────────────────────────


async def test_the_request_goes_to_the_fetcher_service_not_to_bidfax() -> None:
    """🔴 Головне: назовні клієнт не ходить — він ходить у свій же сервіс.

    Перевіряється саме адреса запиту, а не результат: якщо колись сюди
    заповзе прямий `GET` на bidfax, цей тест — єдине, що це помітить.
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return fetch_response()

    async with client_for(handler) as client:
        await client.fetch_lot(LOT_URL)

    assert len(seen) == 1
    assert str(seen[0].url) == "http://fetcher:8100/fetch"
    assert seen[0].method == "POST"


async def test_the_lot_url_is_passed_through_untouched() -> None:
    """🔴 Адреса передається як дане — не нормалізується й не перескладається.

    §2.5.8 п. 3 зберігає живий провал зворотного: `bid.cars` на здогадану
    адресу віддав 200, VIN мовчки викинув і показав чужий каталог.
    """
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return fetch_response()

    async with client_for(handler) as client:
        page = await client.fetch_lot(LOT_URL)

    assert seen[0]["url"] == LOT_URL
    assert page.url == LOT_URL


async def test_freshness_is_not_requested_by_default() -> None:
    """`max_age_seconds` не шлеться взагалі, доки його не попросили явно.

    Дефолт сервісу — «кеш будь-якого віку», і саме на ньому стоїть критерій 5
    М100: повторний показ того самого VIN не породжує зовнішнього запиту.
    Надіслати сюди своє число означало б тихо цей критерій зламати.
    """
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return fetch_response()

    async with client_for(handler) as client:
        await client.fetch_lot(LOT_URL)
        await client.fetch_lot(LOT_URL, max_age_seconds=3600, force=True)

    assert "max_age_seconds" not in seen[0]
    assert seen[0]["force"] is False
    assert seen[1]["max_age_seconds"] == 3600
    assert seen[1]["force"] is True


async def test_the_token_header_is_sent_only_when_configured() -> None:
    """Порожній токен — заголовка немає зовсім, а не порожній рядок.

    Порожній заголовок при заданому на сервісі секреті дав би 401 з приводом,
    у якому важко впізнати «а токен просто не налаштований».
    """
    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return fetch_response()

    async with client_for(handler, auth_token="") as client:
        await client.fetch_lot(LOT_URL)
    async with client_for(handler, auth_token="s3cret") as client:
        await client.fetch_lot(LOT_URL)

    assert "X-Fetcher-Token" not in seen[0]
    assert seen[1]["X-Fetcher-Token"] == "s3cret"


# ─────────────────────── що клієнт читає з відповіді ───────────────────────


async def test_a_successful_page_carries_the_service_telemetry() -> None:
    """Успіх — це HTML плюс те, чи був похід назовні взагалі."""
    async with client_for(lambda _: fetch_response(cached=True, waited_seconds=2.5)) as client:
        page = await client.fetch_lot(LOT_URL)

    assert page.html == LOT_HTML
    assert page.status == 200
    assert page.cached is True
    assert page.waited_seconds == 2.5
    assert page.fetched_at == datetime(2026, 9, 13, 10, 30, tzinfo=UTC)


async def test_a_site_403_inside_a_200_body_is_a_block_not_a_success() -> None:
    """🔴 Найімовірніша перша помилка читача цього коду — і вона тут накрита.

    `POST /fetch` віддає **200** і тоді, коли bidfax відповів 403: статус цілі
    лежить у полі `status`, щоб споживач бачив те, що бачили ми. Клієнт, який
    перевірив би лише код HTTP, передав би парсеру заглушку як сторінку лоту.
    """
    async with client_for(lambda _: fetch_response(status=403, html="forbidden")) as client:
        with pytest.raises(BidfaxBlockedError) as exc:
            await client.fetch_lot(LOT_URL)

    assert exc.value.status == 403
    assert exc.value.url == LOT_URL


async def test_a_cloudflare_challenge_with_status_200_is_still_a_block() -> None:
    """🔴 200 ще не означає «сторінка» — і саме це сталося наживо.

    Вимір 13.09.2026: bidfax віддав сервісу M12 «Just a moment…». Пустити таке
    далі означало б віддати парсеру заглушку: він її зупинить (`not-a-lot.html`
    — окрема фікстура), але скаже «це не сторінка лоту», тоді як справжній
    діагноз — «нас не пустили». Різниця не косметична: перше веде людину
    перезберігати файл, друге — до розмови про М12.
    """
    async with client_for(lambda _: fetch_response(status=200, html=CHALLENGE_HTML)) as client:
        with pytest.raises(BidfaxBlockedError) as exc:
            await client.fetch_lot(LOT_URL)

    assert "Cloudflare" in str(exc.value)
    assert "JavaScript" in str(exc.value)


async def test_a_site_404_is_an_ordinary_failure_not_a_block() -> None:
    """«Такого лоту немає» — це не «нас не пустили», і типи різні.

    Сплутати їх означало б порадити людині чекати там, де чекати нічого:
    404 сервіс ще й кешує на 30 діб як негативну відповідь.
    """
    async with client_for(lambda _: fetch_response(status=404, html="not found")) as client:
        with pytest.raises(BidfaxFetcherError) as exc:
            await client.fetch_lot(LOT_URL)

    assert not isinstance(exc.value, BidfaxBlockedError)
    assert exc.value.status == 404


# ──────────────────── коли не відповів сам сервіс M12 ────────────────────


async def test_the_service_queue_limit_is_told_apart_from_a_site_refusal() -> None:
    """🔴 429 від M12 — це **наш власний** rate limit, а не відмова bidfax.

    Різниця у висновку: цей випадок лікується терпінням, і сервіс сам каже,
    скільки чекати. Вигадувати замість нього власний бекоф нічим не краще за
    здогадку про чужу чергу.
    """

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, json={"detail": "черга до bidfax.info переповнена"}, headers={"Retry-After": "42"}
        )

    async with client_for(handler) as client:
        with pytest.raises(BidfaxRateLimitError) as exc:
            await client.fetch_lot(LOT_URL)

    assert exc.value.retry_after == 42.0
    assert not isinstance(exc.value, BidfaxBlockedError)
    assert "черга" in str(exc.value)


async def test_the_service_own_errors_carry_its_detail() -> None:
    """400/401 від сервісу — про наш запит, і текст сервісу має дійти до людини."""

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "невірний або відсутній X-Fetcher-Token"})

    async with client_for(handler) as client:
        with pytest.raises(BidfaxFetcherError) as exc:
            await client.fetch_lot(LOT_URL)

    assert exc.value.status == 401
    assert "X-Fetcher-Token" in str(exc.value)


async def test_an_unreachable_service_is_a_transport_error() -> None:
    """Сервіс не піднятий — це наш стек, а не чужий сайт, і тип інший."""

    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    async with client_for(handler) as client:
        with pytest.raises(BidfaxTransportError) as exc:
            await client.fetch_lot(LOT_URL)

    assert "M12" in str(exc.value)


async def test_a_body_that_is_not_a_fetch_response_is_refused() -> None:
    """Не-JSON або чужа форма тіла — помилка, а не `status`-за-замовчуванням.

    Домислити тут `200` означало б віддати парсеру що завгодно (сторінку
    помилки самого сервісу, відповідь чужого проксі) як прочитану сторінку.
    """
    async with client_for(lambda _: httpx.Response(200, text="<html>не JSON</html>")) as client:
        with pytest.raises(BidfaxTransportError):
            await client.fetch_lot(LOT_URL)

    async with client_for(lambda _: httpx.Response(200, json={"html": "щось"})) as client:
        with pytest.raises(BidfaxTransportError):
            await client.fetch_lot(LOT_URL)


async def test_the_default_timeout_outlasts_the_domain_queue() -> None:
    """🔴 Найімовірніша перша помилка налаштування — і сторож на неї.

    Сервіс тримає запит у черзі домену до `FETCHER_MAX_QUEUE_WAIT_SECONDS`
    (60 с) і лише потім віддає 429, плюс до 20 с на сам зовнішній запит.
    Клієнтський таймаут у звичні 15–30 с рвав би рівно ту чергу, заради якої
    сервіс і заведений, показуючи ввічливе очікування як збій транспорту.
    """
    async with client_for(lambda _: fetch_response()) as client:
        timeout = client._client.timeout

    assert timeout.read is not None
    assert timeout.read >= 80.0


async def test_a_challenge_marker_far_into_the_body_is_still_seen() -> None:
    """🔴 Сторож на вікно пошуку ознак — і він стоїть на живому вимірі.

    У знятій 13.09.2026 заглушці ознаки лежали на позиціях 47, 2268, 2790 і
    **5686**. Звичне «дивимось перші 4 КБ» пропустило б і `__cf_chl` із форми,
    і шлях інтерстиціалу; лишилися б заголовок та `enable javascript`, але
    покладатись на це не можна — заглушка з однією далекою ознакою пройшла б
    повз, і парсер дістав би її як сторінку лоту.
    """
    html = (
        "<html><head><title>x</title></head><body>"
        + "&nbsp;" * 1200
        + '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'
        + "</body></html>"
    )
    assert html.index("orchestrate/chl_page") > 4096

    async with client_for(lambda _: fetch_response(status=200, html=html)) as client:
        with pytest.raises(BidfaxBlockedError):
            await client.fetch_lot(LOT_URL)


async def test_an_ordinary_lot_page_is_not_mistaken_for_a_challenge() -> None:
    """Зворотний бік того самого вікна: сторінка лоту має пройти.

    Ознакою сторінки тут є не відсутність технічних рядків, а **наявність**
    розмітки лоту — опис із VIN і розмір, якого в 6-кілобайтного інтерстиціалу
    не буває.
    """
    html = (
        "<html><head><title>2020 TESLA MODEL S vin: 5YJSA1E47LF415653</title>"
        '<meta name="description" content="Tesla Model S 2020 vin: 5YJSA1E47LF415653 '
        'проданий на аукціоні IAAI"></head><body>'
        "<script>var x=1;</script><p>Enable cookies in your browser</p>"
        "<div>VIN: 5YJSA1E47LF415653</div>" + "x" * 40_000 + "</body></html>"
    )
    async with client_for(lambda _: fetch_response(status=200, html=html)) as client:
        page = await client.fetch_lot(LOT_URL)
    assert page.status == 200


# ─────────── сукупність ознак замість голої наявності рядка (#939) ───────────


async def test_the_live_lot_page_is_not_mistaken_for_a_challenge(lot_real: str) -> None:
    """🔴 Головний сторож задачі #939 — і він стоїть на **живій** сторінці.

    `lot-real-39160062.html` — справжня відповідь bidfax (`200`, 201 767 Б,
    повна розмітка, знята патченим браузером у #936). У ній є **обидва** рядки,
    на яких зупинялась перша версія перевірки: `__cf_chl` у кодованому
    `ref=`-посиланні й `cdn-cgi/challenge-platform` у пасивному маячку
    Cloudflare. Якщо цей тест почервонів — клієнт знову відкидає справжні лоти
    як «блокування», і в логах стоятиме брехливе «нас не пустили».
    """
    lowered = lot_real.lower()
    assert "__cf_chl" in lowered
    assert "cdn-cgi/challenge-platform" in lowered

    async with client_for(lambda _: fetch_response(status=200, html=lot_real)) as client:
        page = await client.fetch_lot(LOT_URL)

    assert page.status == 200
    assert page.html == lot_real


async def test_a_success_page_with_an_encoded_cf_chl_link_is_not_a_challenge() -> None:
    """🔴 Регресійний сторож рівно на ту помилку, яку полагодила #939.

    `%3F__cf_chl_tk%3D` — це **URL-кодований параметр у зворотному посиланні**
    (`ref=…`), слід колись пройденого челенджу, а не челендж зараз. Вимір #936
    знайшов його на успішних відповідях; стара перевірка бачила підрядок
    `__cf_chl` і оголошувала блокування.
    """
    html = (
        "<html><head><title>Історія автомобіля Tesla Model S vin: 5YJSA1E25GF130731</title>"
        '<meta name="description" content="Автомобіль Tesla Model S 2016 '
        'vin: 5YJSA1E25GF130731 проданий на аукціоні IAAI за $4250"></head><body>'
        '<iframe src="https://ads.example/x?ref=https%3A%2F%2Fbidfax.info%2Ftesla%2F'
        'model-s%2F39160062.html%3F__cf_chl_tk%3DKlxKlBWmOk22jUCBr7YdPYxKPgiQBVwK"></iframe>'
        + "лот" * 15_000
        + "</body></html>"
    )
    assert "__cf_chl" in html

    async with client_for(lambda _: fetch_response(status=200, html=html)) as client:
        page = await client.fetch_lot(LOT_URL)

    assert page.status == 200


async def test_the_real_cloudflare_stub_is_a_block(challenge_real: str) -> None:
    """Другий бік межі: **справжня** заглушка, знята одним `curl` 13.09.2026.

    403, 5 986 Б, `<title>Just a moment...</title>`, жодного
    `<meta name="description">`. Сюди її пускати не можна ні за яких обставин:
    парсер записав би в базу мовчазні `None` замість того, щоб людина почула
    «нас не пустили».
    """
    async with client_for(lambda _: fetch_response(status=200, html=challenge_real)) as client:
        with pytest.raises(BidfaxBlockedError) as exc:
            await client.fetch_lot(LOT_URL)

    assert "Cloudflare" in str(exc.value)


async def test_the_ukrainian_stub_is_a_block(not_a_lot: str) -> None:
    """Та сама заглушка на локалі `uk` — «Трохи зачекайте…» замість «Just a moment».

    Ознака — заголовок, а не мова: реконструкція `not-a-lot.html` не має ні
    `__cf_chl`, ні `cdn-cgi`, і саме тому вона тут корисна.
    """
    assert "__cf_chl" not in not_a_lot.lower()

    async with client_for(lambda _: fetch_response(status=200, html=not_a_lot)) as client:
        with pytest.raises(BidfaxBlockedError):
            await client.fetch_lot(LOT_URL)


@pytest.mark.parametrize("body", ["", "   ", "<html><body></body></html>"])
async def test_a_short_empty_body_is_treated_as_a_block(body: str) -> None:
    """⚠️ Обережний бік: «не впевнені → вважаємо блокуванням».

    Порожнє чи урізане тіло не несе ані ознак заглушки, ані ознак лоту.
    Пустити його означало б віддати парсеру порожнечу й отримати тихий
    зіпсований рядок у базі; відкинути — гучну помилку, яка коштує повторного
    походу. Друге дешевше, і функція помиляється саме в цей бік свідомо.
    """
    async with client_for(lambda _: fetch_response(status=200, html=body)) as client:
        with pytest.raises(BidfaxBlockedError):
            await client.fetch_lot(LOT_URL)


async def test_a_small_page_that_still_names_a_vin_is_let_through() -> None:
    """Межа обережного боку: маленька, але це сторінка, а не заглушка.

    Розмір сам по собі нічого не вирішує. `<meta name="description">` із VIN у
    Cloudflare-заглушки взятися нізвідки — вона несе рівно п'ять `<meta>` і
    жодного опису, — тож коротке тіло з таким описом це радше урізана або
    бідна сторінка лоту, і відкидати її як «блокування» означало б брехати в
    логах у другий бік.
    """
    html = (
        "<html><head><title>Історія автомобіля vin: 5YJSA1E25GF130731</title>"
        '<meta name="description" content="Tesla Model S vin: 5YJSA1E25GF130731 '
        'проданий на IAAI"></head><body><div>Лот 39160062</div></body></html>'
    )
    assert len(html) < 32_768

    async with client_for(lambda _: fetch_response(status=200, html=html)) as client:
        page = await client.fetch_lot(LOT_URL)

    assert page.status == 200
