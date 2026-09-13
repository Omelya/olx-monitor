"""Конфіг: порожня змінна оточення — це «не задано», а не значення.

🔴 Цей файл існує через справжній баг, знайдений живим прогоном у compose, а не
міркуванням. Конвенція репозиторію — роздавати необов'язкові змінні як
`FETCHER_PROXY_URL: ${FETCHER_PROXY_URL:-}`, тобто в контейнер приїжджає
**порожній рядок**, а не відсутня змінна. Pydantic приймає його як валідний
`str`, і далі `httpx.AsyncClient(proxy="")` падає з
`ValueError: Unknown scheme for proxy URL URL('')` — кожен `POST /fetch` віддавав
500 на **штатній** конфігурації стека.

⚠️ Юніт-тести це пропустили за побудовою: вони будують транспорт напряму й
порожнього рядка з env не бачать. Тому перевірка тут — не про `if value.strip()`,
а про те, що дефолтна конфігурація compose справді дає робочий сервіс.
"""

from __future__ import annotations

import pytest

from fetcher.config import Settings


@pytest.mark.parametrize("field", ["proxy_url", "auth_token"])
@pytest.mark.parametrize("raw", ["", "   ", "\t"])
def test_blank_env_value_becomes_none(
    field: str, raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Порожнє (і з самих пробілів) значення — це `None`."""
    monkeypatch.setenv(f"FETCHER_{field.upper()}", raw)
    assert getattr(Settings(), field) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("proxy_url", "http://proxy.local:3128"), ("auth_token", "s3cret")],
)
def test_real_value_survives(field: str, value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Задане значення не чіпаємо — інакше «полагодили» б порожнє разом із робочим."""
    monkeypatch.setenv(f"FETCHER_{field.upper()}", value)
    assert getattr(Settings(), field) == value


def test_compose_defaults_build_a_working_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """🔴 Сам баг: з дефолтами compose транспорт мусить будуватися, а не падати.

    Саме тут ловиться `ValueError: Unknown scheme for proxy URL URL('')`, який
    робив `POST /fetch` п'ятисоткою на штатній конфігурації.
    """
    from fetcher.transport import HttpxTransport

    # Рівно те, що роздає `docker-compose.yml` для необов'язкових змінних.
    monkeypatch.setenv("FETCHER_PROXY_URL", "")
    monkeypatch.setenv("FETCHER_AUTH_TOKEN", "")
    settings = Settings()

    transport = HttpxTransport(
        user_agent=settings.user_agent,
        timeout_seconds=settings.timeout_seconds,
        max_response_bytes=settings.max_response_bytes,
        proxy_url=settings.proxy_url,
    )
    assert transport is not None


def test_redis_url_is_assembled_from_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redis адресується тими самими іменами, що й решта стека — без префікса."""
    monkeypatch.setenv("REDIS_HOST", "redis")
    monkeypatch.setenv("REDIS_PORT", "6379")
    monkeypatch.setenv("REDIS_DB", "3")
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    assert Settings().redis_url == "redis://redis:6379/3"


def test_cache_ttl_zero_means_forever_by_default() -> None:
    """Дефолт `0` — «назавжди». Не змінювати без причини: на ньому критерій 5 М100."""
    assert Settings().cache_ttl_seconds == 0
    assert Settings().negative_cache_ttl_seconds == 30 * 24 * 60 * 60


def test_min_interval_default_is_the_slower_of_the_two_known() -> None:
    """3 с — від AUTO.RIA, а не 2 с від OLX: про цільові домени М12 не відомо нічого."""
    assert Settings().min_request_interval_seconds == 3.0
