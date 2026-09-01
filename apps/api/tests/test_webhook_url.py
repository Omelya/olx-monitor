"""Перевірка адреси вебхука — та сама, що стоїть між нами і SSRF.

Тести тут навмисно дрібні й численні: кожен named-діапазон, який ми
забороняємо, — це окремий спосіб потрапити всередину, і «загалом приватні
адреси відхиляються» не є твердженням, яке щось гарантує. Якщо колись хтось
спростить `forbidden_reason` до одного `is_private`, впасти має конкретний
рядок із конкретною адресою, а не абстрактний тест.

Мережі тут немає ніде: `validate_url` чиста, а `assert_public_host` дістає
резолвер параметром.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from app.webhook import (
    WebhookUrlEmptyError,
    WebhookUrlMalformedError,
    WebhookUrlPrivateHostError,
    WebhookUrlSchemeError,
    WebhookUrlUnresolvableError,
    assert_public_host,
    forbidden_reason,
    validate_url,
)
from app.webhook.url import Resolver


def resolver(*addresses: str) -> Resolver:
    """Резолвер, який завжди віддає ці адреси."""

    async def resolve(_host: str, _port: int) -> Sequence[str]:
        return list(addresses)

    return resolve


# ─────────────────────────── схема й форма рядка ───────────────────────────


def test_https_url_passes() -> None:
    assert validate_url("https://hooks.example.com/olx") == "https://hooks.example.com/olx"


def test_url_is_trimmed() -> None:
    """Пробіли по краях — наслідок копіювання, а не помилка людини."""
    assert validate_url("  https://hooks.example.com/olx  ").startswith("https://")


def test_query_survives_but_fragment_does_not() -> None:
    """Фрагмент на сервер не їде ніколи, тож і зберігати його немає сенсу."""
    assert validate_url("https://ex.com/h?a=1#frag") == "https://ex.com/h?a=1"


def test_empty_url_is_rejected() -> None:
    with pytest.raises(WebhookUrlEmptyError):
        validate_url("   ")


@pytest.mark.parametrize("raw", ["http://hooks.example.com/x", "ftp://ex.com", "hooks.example.com"])
def test_only_https_by_default(raw: str) -> None:
    with pytest.raises(WebhookUrlSchemeError):
        validate_url(raw)


def test_http_allowed_only_when_asked() -> None:
    """Ручка для локального стенда — і вона нічого не каже про приватні хости."""
    assert validate_url("http://hooks.example.com/x", allow_http=True).startswith("http://")


def test_http_does_not_unlock_private_hosts() -> None:
    """⚠️ Головне твердження про `WEBHOOK_ALLOW_HTTP`: воно не про SSRF.

    Схема відповідає за те, чи прочитає хтось тіло дорогою; перевірка хоста —
    за те, чи ходить наш воркер туди, куди не можна. Друге не пом'якшується.
    """
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url("http://127.0.0.1:8080/x", allow_http=True)


def test_url_without_host_is_rejected() -> None:
    with pytest.raises(WebhookUrlMalformedError):
        validate_url("https:///just-a-path")


def test_bad_port_is_rejected() -> None:
    with pytest.raises(WebhookUrlMalformedError):
        validate_url("https://ex.com:99999/x")


# ────────────────────── імена, що ведуть усередину ──────────────────────


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "metadata.google.internal",
        "printer.local",
        "anything.localhost",
        "db.home.arpa",
    ],
)
def test_private_names_are_rejected(host: str) -> None:
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url(f"https://{host}/hook")


@pytest.mark.parametrize("host", ["postgres", "redis", "api", "mailpit"])
def test_compose_service_names_are_rejected(host: str) -> None:
    """Дослівно імена сервісів із нашого ж `docker-compose.yml`.

    Це не абстрактна загроза: у мережі compose вони резолвляться, і саме через
    них вебхук перетворився б на проксі в наш Postgres і Redis. Ловить їх
    правило «хоча б одна крапка», ще до DNS.
    """
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url(f"https://{host}:5432/hook")


def test_trailing_dot_does_not_bypass() -> None:
    """`localhost.` — той самий localhost, лише з кореневою крапкою."""
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url("https://localhost./hook")


def test_uppercase_does_not_bypass() -> None:
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url("https://LOCALHOST/hook")


# ──────────────────────────── літерали адрес ────────────────────────────


@pytest.mark.parametrize(
    ("address", "why"),
    [
        ("127.0.0.1", "loopback"),
        ("127.0.0.53", "loopback у systemd-resolved"),
        ("0.0.0.0", "невизначена адреса"),
        ("10.0.0.5", "приватна 10/8"),
        ("172.16.0.1", "приватна 172.16/12"),
        ("192.168.1.1", "приватна 192.168/16"),
        ("169.254.169.254", "метадані хмари"),
        ("169.254.0.1", "link-local"),
        ("100.64.0.1", "CGNAT"),
        ("224.0.0.1", "multicast"),
        ("::1", "loopback IPv6"),
        ("fe80::1", "link-local IPv6"),
        ("fc00::1", "unique-local IPv6"),
        ("::ffff:127.0.0.1", "IPv4-mapped loopback"),
        ("::ffff:169.254.169.254", "IPv4-mapped метадані"),
    ],
)
def test_forbidden_addresses(address: str, why: str) -> None:
    assert forbidden_reason(address) is not None, why


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700::1111"])
def test_public_addresses_pass(address: str) -> None:
    assert forbidden_reason(address) is None


def test_ip_literal_in_url_is_checked_without_dns() -> None:
    with pytest.raises(WebhookUrlPrivateHostError):
        validate_url("https://169.254.169.254/latest/meta-data/")


def test_public_ip_literal_is_allowed() -> None:
    assert validate_url("https://8.8.8.8/hook") == "https://8.8.8.8/hook"


# ───────────────────────────── резолв перед POST ─────────────────────────────


async def test_public_name_resolves_and_passes() -> None:
    await assert_public_host("hooks.example.com", 443, resolve=resolver("93.184.216.34"))


async def test_name_pointing_at_loopback_is_rejected() -> None:
    """Класичний обхід: рядок бездоганний, а в DNS — `127.0.0.1`."""
    with pytest.raises(WebhookUrlPrivateHostError):
        await assert_public_host("evil.example.com", 443, resolve=resolver("127.0.0.1"))


async def test_one_bad_address_among_good_is_enough() -> None:
    """⚠️ «Хоч одна», а не «всі»: два A-записи — це не наполовину безпечно."""
    with pytest.raises(WebhookUrlPrivateHostError):
        await assert_public_host(
            "evil.example.com", 443, resolve=resolver("93.184.216.34", "10.0.0.1")
        )


async def test_empty_answer_is_rejected() -> None:
    with pytest.raises(WebhookUrlUnresolvableError):
        await assert_public_host("ghost.example.com", 443, resolve=resolver())


async def test_dns_failure_is_rejected() -> None:
    async def broken(_host: str, _port: int) -> Sequence[str]:
        raise OSError("Name or service not known")

    with pytest.raises(WebhookUrlUnresolvableError):
        await assert_public_host("ghost.example.com", 443, resolve=broken)


async def test_name_check_runs_before_dns() -> None:
    """`localhost` не має дійти до резолвера взагалі."""

    async def never(_host: str, _port: int) -> Sequence[str]:
        raise AssertionError("резолвер не мав викликатися")

    with pytest.raises(WebhookUrlPrivateHostError):
        await assert_public_host("localhost", 443, resolve=never)
