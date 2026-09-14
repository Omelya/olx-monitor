"""Рушій і розбір URL: те, що лишилось поза чергою та кешем."""

from __future__ import annotations

import json
import ssl

import httpx
import pytest

from fetcher.service import UnsupportedUrlError, host_of
from fetcher.tls import BROWSER_CIPHERS, NoAlpnSSLContext, build_ssl_context
from fetcher.transport import (
    FetchFailedError,
    FlareSolverrTransport,
    HttpxTransport,
    backoff_delay,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/lot/1", "example.com"),
        # Порт відкидається: `example.com` і `example.com:8443` — один чужий
        # сервер, і дві черги до нього дали б подвійну частоту.
        ("https://example.com:8443/lot/1", "example.com"),
        ("HTTPS://WWW.Example.COM/x", "www.example.com"),
        ("http://example.com", "example.com"),
        ("https://example.com/?vin=1#frag", "example.com"),
        # Піддомени НЕ згортаються — свідомо, розбір у докстрінгу `host_of`.
        ("https://a.example.com/x", "a.example.com"),
    ],
)
def test_host_of_normalizes_the_queue_key(url: str, expected: str) -> None:
    assert host_of(url) == expected


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "ftp://example.com/x", "not-a-url", "https://", ""],
)
def test_host_of_rejects_what_has_no_queue(url: str) -> None:
    """Без хоста немає ключа черги — а отже й rate limit. Такий URL не пускаємо."""
    with pytest.raises(UnsupportedUrlError):
        host_of(url)


def test_ssl_context_swallows_alpn_and_keeps_verification() -> None:
    """Прибраний ALPN і browser-подібні шифри — але перевірка сертифікатів на місці.

    Обходимо ми фінгерпринт, а не безпеку: сервіс, який ходить у чужі домени з
    `verify=False`, — це вже не інструмент, а вразливість.
    """
    context = build_ssl_context()
    assert isinstance(context, NoAlpnSSLContext)

    context.set_alpn_protocols(["http/1.1"])
    assert context.ignored_alpn_protocols == ("http/1.1",)

    assert context.check_hostname is True
    assert context.verify_mode is ssl.CERT_REQUIRED

    negotiated = {cipher["name"] for cipher in context.get_ciphers()}
    assert set(BROWSER_CIPHERS.split(":")) <= negotiated


async def test_transport_reports_network_failure_as_fetch_failed() -> None:
    """Мережевий збій — свій тип винятку, а не httpx-івський назовні."""

    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with HttpxTransport(
        user_agent="test",
        timeout_seconds=1.0,
        max_response_bytes=1 << 20,
        transport=httpx.MockTransport(refuse),
    ) as transport:
        with pytest.raises(FetchFailedError):
            await transport.get("https://example.com/x")


async def test_transport_truncates_oversized_body() -> None:
    """Завелика сторінка обрізається, а не валить сервіс.

    Половина сторінки, з якої парсер візьме потрібне, корисніша за помилку —
    але стеля потрібна, щоб один запит не з'їв пам'ять сервісу.
    """
    limit = 1024

    def huge(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="a" * (limit * 4))

    async with HttpxTransport(
        user_agent="test",
        timeout_seconds=1.0,
        max_response_bytes=limit,
        transport=httpx.MockTransport(huge),
    ) as transport:
        result = await transport.get("https://example.com/big")

    assert len(result.html) == limit
    assert result.status == 200


async def test_transport_sends_a_browser_like_user_agent() -> None:
    """UA, який зізнається, що він бібліотека, — це 403. Перевіряємо, що шлемо свій."""
    seen: dict[str, str] = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, text="ok")

    async with HttpxTransport(
        user_agent="Mozilla/5.0 (test-agent)",
        timeout_seconds=1.0,
        max_response_bytes=1 << 20,
        transport=httpx.MockTransport(capture),
    ) as transport:
        await transport.get("https://example.com/x")

    assert seen["user-agent"] == "Mozilla/5.0 (test-agent)"
    assert "python-httpx" not in seen["user-agent"]
    # Фон браузерних заголовків: без нього набір виглядає як у скрапера навіть
    # при правильному UA.
    assert seen["sec-fetch-mode"] == "navigate"


def test_backoff_grows_and_stays_under_the_ceiling() -> None:
    """Експонента з розмиванням, але зі стелею — форма з клієнтів `apps/api`."""
    for attempt in range(1, 8):
        delay = backoff_delay(attempt, base=2.0, maximum=30.0)
        assert 0 < delay <= 30.0
    # Розмивання справді розмиває: без нього N споживачів, що отримали 429
    # одночасно, повторили б теж одночасно.
    delays = {backoff_delay(3, base=2.0, maximum=30.0) for _ in range(20)}
    assert len(delays) > 1


# ──────────────────────── рушій flaresolverr ────────────────────────
# Патчений Chromium за HTTP-API. Тут перевіряється рівно наш бік розмови:
# форма запиту, розбір відповіді й те, що сесія не стає обов'язковою умовою
# роботи. Сам обхід челенджу перевіряється лише живим запитом (вимір #940).


def _flaresolverr(handler: object, **kwargs: object) -> FlareSolverrTransport:
    """Рушій на підставному HTTP-клієнті — той самий прийом, що з `HttpxTransport`."""
    return FlareSolverrTransport(
        base_url="http://flaresolverr:8191",
        timeout_seconds=90.0,
        max_response_bytes=1 << 20,
        client=httpx.AsyncClient(
            base_url="http://flaresolverr:8191",
            transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        ),
        **kwargs,  # type: ignore[arg-type]
    )


async def test_flaresolverr_sends_the_command_and_parses_the_solution() -> None:
    """Форма запиту — чужого API, а не нашого: `cmd`, `url`, `maxTimeout` у мс."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        assert request.url.path == "/v1"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "message": "Challenge solved!",
                "solution": {"status": 200, "response": "<html>лот</html>"},
            },
        )

    transport = _flaresolverr(handler)
    result = await transport.get("https://bidfax.info/x.html")
    await transport.aclose()

    assert seen["cmd"] == "request.get"
    assert seen["url"] == "https://bidfax.info/x.html"
    # Мілісекунди — одиниця чужого API. 90 с у конфізі → 90000 тут.
    assert seen["maxTimeout"] == 90_000
    # Без сесії ключа `session` у запиті бути не повинно.
    assert "session" not in seen
    assert result.status == 200
    assert result.html == "<html>лот</html>"


async def test_flaresolverr_passes_through_the_sites_own_status() -> None:
    """404 сайту — це результат, а не збій: віддаємо як є, як і `HttpxTransport`."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "ok", "solution": {"status": 404, "response": "<html>404</html>"}},
        )

    transport = _flaresolverr(handler)
    result = await transport.get("https://bidfax.info/gone.html")
    await transport.aclose()
    assert result.status == 404


async def test_flaresolverr_without_solution_is_a_failure() -> None:
    """Челендж не пройдено — відповіді немає взагалі, тобто `FetchFailedError`.

    Саме цей тип дає `service.py` право повторити; повертати «порожню сторінку
    зі статусом 0» означало б покласти таку відповідь у кеш назавжди.
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "error", "message": "Challenge not solved!"})

    transport = _flaresolverr(handler)
    with pytest.raises(FetchFailedError, match="Challenge not solved"):
        await transport.get("https://bidfax.info/x.html")
    await transport.aclose()


async def test_flaresolverr_engine_failure_is_not_a_page() -> None:
    """500 від самого рушія — це «немає відповіді», а не відповідь сайту."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    transport = _flaresolverr(handler)
    with pytest.raises(FetchFailedError):
        await transport.get("https://bidfax.info/x.html")
    await transport.aclose()


async def test_flaresolverr_session_is_created_once_and_destroyed() -> None:
    """Сесія піднімається раз на рушій, а не раз на запит, і знімається на закритті.

    🔴 Знищення — не косметика: поки сесія жива, на тому боці стоїть Chromium на
    571 МБ (вимір #940).
    """
    commands: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        commands.append(payload["cmd"])
        if payload["cmd"] == "request.get":
            assert payload["session"] == "fetcher"
            return httpx.Response(
                200, json={"status": "ok", "solution": {"status": 200, "response": "<html/>"}}
            )
        return httpx.Response(200, json={"status": "ok", "message": "Session created."})

    transport = _flaresolverr(handler, use_session=True)
    await transport.get("https://bidfax.info/a.html")
    await transport.get("https://bidfax.info/b.html")
    await transport.aclose()

    assert commands == [
        "sessions.create",
        "request.get",
        "request.get",
        "sessions.destroy",
    ]


async def test_flaresolverr_survives_a_session_that_will_not_start() -> None:
    """Сесія — оптимізація, а не умова роботи: не піднялась — ідемо без неї.

    Ціна відмови — 12 с замість 1.26 с (вимір #940), і це незрівнянно краще за
    зірваний запит.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload["cmd"] == "sessions.create":
            return httpx.Response(200, json={"status": "error", "message": "already exists"})
        assert "session" not in payload
        return httpx.Response(
            200, json={"status": "ok", "solution": {"status": 200, "response": "<html/>"}}
        )

    transport = _flaresolverr(handler, use_session=True)
    result = await transport.get("https://bidfax.info/x.html")
    await transport.aclose()
    assert result.status == 200


async def test_flaresolverr_truncates_an_oversized_page() -> None:
    """Стеля на тіло діє й тут — рушій не дає обійти ліміт пам'яті сервісу."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "ok", "solution": {"status": 200, "response": "я" * 5000}}
        )

    transport = FlareSolverrTransport(
        base_url="http://flaresolverr:8191",
        timeout_seconds=90.0,
        max_response_bytes=1000,
        client=httpx.AsyncClient(
            base_url="http://flaresolverr:8191", transport=httpx.MockTransport(handler)
        ),
    )
    result = await transport.get("https://bidfax.info/big.html")
    await transport.aclose()
    assert len(result.html.encode("utf-8")) <= 1000
