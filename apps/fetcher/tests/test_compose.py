"""Сторож compose: сервіс не стирчить назовні й підключений до стека.

🔴 Головне тут — `ports:` у сервісу `fetcher` бути НЕ повинно. Це не стильова
вимога, а межа безпеки: сервіс за задумом ходить куди скажуть, тому
опублікований назовні `POST /fetch` — це відкритий проксі. Такий рядок легко
додати «щоб подивитись» і легко забути прибрати, і помітити його в ревʼю
складно — тому за ним стоїть тест, а не коментар.

Читаємо YAML руками (тридцять рядків розбору відступів), а не `pyyaml`:
тягнути залежність у рантайм-образ заради одного тесту не варто, а `docker
compose config` вимагав би докера всередині прогону.
"""

from __future__ import annotations

from pathlib import Path

import pytest

#: Корінь репозиторію: `apps/fetcher/tests/` → на три рівні вгору.
REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE = REPO_ROOT / "docker-compose.yml"


def service_block(name: str, *, compose: Path = COMPOSE) -> list[str]:
    """Рядки блоку одного сервісу — від `  <name>:` до наступного сусіда.

    Сусід — це рядок з рівно двома пробілами відступу, тобто інший сервіс.
    Коментарі й порожні рядки в блок входять: вони не заважають перевіркам
    нижче, а вирізати їх означало б ускладнити розбір без користі.
    """
    lines = compose.read_text(encoding="utf-8").splitlines()
    try:
        start = lines.index(f"  {name}:")
    except ValueError:  # pragma: no cover — падає разом із тестом нижче
        pytest.fail(f"у {compose.name} немає сервісу {name!r}")

    block: list[str] = []
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if stripped and not line.startswith("    ") and line.startswith("  "):
            break  # наступний сервіс або кінець секції services
        if stripped and not line.startswith(" "):
            break  # верхньорівневий ключ (volumes, networks)
        block.append(line)
    return block


def test_fetcher_service_exists() -> None:
    assert COMPOSE.exists(), f"не знайшов {COMPOSE}"
    assert service_block("fetcher"), "сервіс `fetcher` має бути в docker-compose.yml"


def test_fetcher_port_is_not_published() -> None:
    """🔴 Головний сторож: жодного `ports:` у сервісу `fetcher`.

    Відкритий `POST /fetch` у світ — це відкритий проксі. Сервіс доступний
    рівно з мережі `backend`, за іменем `http://fetcher:8100`.
    """
    keys = [
        line.strip().split(":", 1)[0]
        for line in service_block("fetcher")
        if line.startswith("    ") and not line.strip().startswith("#") and line.strip()
    ]
    assert "ports" not in keys, (
        "у сервісу `fetcher` з'явився `ports:` — він публікує внутрішній "
        "`POST /fetch` назовні, тобто робить з нього відкритий проксі. "
        "Якщо треба подивитись руками: `docker compose exec api python -c ...` "
        "або `docker compose run --rm --no-deps fetcher`, але не публікація порту."
    )


@pytest.mark.parametrize("overlay", ["docker-compose.override.yml", "docker-compose.prod.yml"])
def test_overlays_do_not_publish_the_port_either(overlay: str) -> None:
    """Оверлеї теж не мають права відкрити цей порт — ні dev, ні прод.

    dev-оверлей публікує postgres і redis (для psql і redis-cli), і спокуса
    дописати сюди ж fetcher цілком реальна. Порт не потрібен: `/docs` сервісу
    дивляться зсередини мережі.
    """
    path = REPO_ROOT / overlay
    if not path.exists():  # pragma: no cover
        pytest.skip(f"{overlay} немає")
    if "  fetcher:" not in path.read_text(encoding="utf-8"):
        return  # оверлей цього сервісу взагалі не згадує — публікувати нічого
    block = service_block("fetcher", compose=path)
    keys = [
        line.strip().split(":", 1)[0]
        for line in block
        if line.startswith("    ") and not line.strip().startswith("#") and line.strip()
    ]
    assert "ports" not in keys, f"{overlay} публікує порт fetcher назовні"


def test_fetcher_is_on_the_backend_network() -> None:
    """Без мережі `backend` сервіс не побачить ні Redis, ні його не побачить `api`."""
    block = "\n".join(service_block("fetcher"))
    assert "networks: [backend]" in block


def test_fetcher_waits_for_redis() -> None:
    """Redis — єдина залежність: у ньому живуть і черга домену, і кеш."""
    block = "\n".join(service_block("fetcher"))
    assert "depends_on:" in block
    assert "redis:" in block
    assert "service_healthy" in block


def test_compose_keeps_ports_parameterized() -> None:
    """Конвенція репозиторію: жодного числа порту насмерть.

    5432/6379 у цьому середовищі бувають зайняті чужим стеком, тому всі
    публікації портів у compose параметризовані змінними з дефолтом. Сервіс
    `fetcher` порт не публікує взагалі, але сторож дивиться на файл цілком —
    щоб конвенція не поїхала в сусідньому сервісі.
    """
    for line in COMPOSE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith('- "') or ":" not in stripped:
            continue
        assert "${" in stripped, f"порт прописаний насмерть: {stripped}"
