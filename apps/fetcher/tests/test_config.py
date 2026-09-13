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


# ───────────────────────── другий рушій ─────────────────────────


def test_engine_default_stays_httpx() -> None:
    """🔴 Дефолт — легкий рушій, і це не стильова вимога.

    Важкий коштує ~12 с на запит проти часток секунди й піднімає Chromium на
    600+ МБ (вимір #940). Зробити його дефолтним означало б віддати цю ціну
    всім споживачам сервісу, включно з тими, кому вистачає `httpx`.
    """
    assert Settings().engine == "httpx"


def test_flaresolverr_timeout_is_separate_and_covers_the_measured_challenge() -> None:
    """Окремий таймаут, і він із запасом над виміряними ~12 с.

    Спільні з `httpx` 20 с лишали б запас 8 с — перший же ускладнений челендж
    віддавав би таймаут замість сторінки, і платили б ми за це повторним
    походом у чужий сайт.
    """
    settings = Settings()
    assert settings.flaresolverr_timeout_seconds == 90.0
    assert settings.flaresolverr_timeout_seconds > settings.timeout_seconds
    # Вимір #936/#940: ~12 с на проходження челенджу.
    assert settings.flaresolverr_timeout_seconds >= 12.0 * 3


def test_flaresolverr_session_is_off_by_default() -> None:
    """Сесія пришвидшує вдесятеро, але тримає Chromium резидентно на ~571 МБ.

    На 8-ГБ вузлі (ризик № 1 §2.6) це вмикають свідомо, а не за замовчуванням.
    """
    assert Settings().flaresolverr_session is False


@pytest.mark.parametrize("raw", ["", "   "])
def test_blank_flaresolverr_url_becomes_none(raw: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Той самий капкан, що з `proxy_url`: у compose змінна приїжджає порожнім рядком.

    `${FETCHER_FLARESOLVERR_URL:-}` дає `""`, і без цього перетворення рушій
    пішов би будувати клієнт на порожній базовій адресі замість зрозумілої
    помилки конфігурації.
    """
    monkeypatch.setenv("FETCHER_FLARESOLVERR_URL", raw)
    assert Settings().flaresolverr_url is None


def test_flaresolverr_engine_without_url_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Обраний важкий рушій без адреси — це помилка конфігурації, а не тихий відкат.

    🔴 Мовчки повернутись на `httpx` було б гірше: рушій обрали саме тому, що
    легкий цю ціль не пробиває, тож відкат дав би 403 замість причини.
    """
    from fetcher.config import settings as live_settings
    from fetcher.deps import build_transport

    # Патчимо той самий екземпляр, який читає `deps` — він імпортує його з
    # `fetcher.config`, тож джерело правди одне.
    monkeypatch.setattr(live_settings, "engine", "flaresolverr")
    monkeypatch.setattr(live_settings, "flaresolverr_url", None)
    with pytest.raises(RuntimeError, match="FETCHER_FLARESOLVERR_URL"):
        build_transport()


def test_engine_choice_builds_the_named_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """`FETCHER_ENGINE` справді перемикає рушій — інакше вся конфігурація декоративна."""
    from fetcher.config import settings as live_settings
    from fetcher.deps import build_transport
    from fetcher.transport import FlareSolverrTransport, HttpxTransport

    monkeypatch.setattr(live_settings, "engine", "flaresolverr")
    monkeypatch.setattr(live_settings, "flaresolverr_url", "http://flaresolverr:8191")
    assert isinstance(build_transport(), FlareSolverrTransport)

    monkeypatch.setattr(live_settings, "engine", "httpx")
    assert isinstance(build_transport(), HttpxTransport)
