"""Контракт `POST /fetch` — навмисно вузький.

§2.6 описує його одним рядком: `POST /fetch {url}` → `{status, html, fetched_at}`.
Усе, що додано понад це (`cached`, `host`, `attempts`, `waited_seconds`), —
телеметрія, без якої не видно головного: чи був похід назовні взагалі.

⚠️ Ні заголовків, ні методу, ні тіла запиту в контракті немає — і не має бути.
Сервіс, який уміє надіслати довільний запит куди завгодно, це вже проксі, а не
інструмент читання сторінок; межа проведена саме тут (пор. «назовні порт не
публікується» в `docker-compose.yml`).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class FetchRequest(BaseModel):
    """Тіло `POST /fetch`."""

    url: str = Field(
        description="Повний http(s)-URL сторінки.",
        examples=["https://example.com/lot/12345"],
        min_length=1,
        max_length=2048,
    )
    max_age_seconds: float | None = Field(
        default=None,
        ge=0,
        description=(
            "Наскільки старою може бути відповідь із кеша. `null` (дефолт) — "
            "будь-якою: історія проданого лоту не міняється, і саме на цьому "
            "стоїть критерій 5 М100."
        ),
    )
    force: bool = Field(
        default=False,
        description=(
            "Не читати кеш. Чергу домену **не** пропускає: примусове оновлення "
            "лишається таким самим ввічливим, як звичайний запит."
        ),
    )


class FetchResponse(BaseModel):
    """Відповідь `POST /fetch`."""

    status: int = Field(description="HTTP-статус, який віддав цільовий сайт.")
    html: str = Field(description="Тіло відповіді як текст.")
    fetched_at: datetime = Field(
        description="Коли сторінку прочитали назовні. Для відповіді з кеша — час того походу."
    )
    cached: bool = Field(description="`true` — відповідь із кеша, зовнішнього запиту НЕ було.")
    host: str = Field(description="Домен, на черзі якого стояв запит.")
    waited_seconds: float = Field(default=0.0, description="Скільки запит простояв у черзі домену.")
    attempts: int = Field(default=0, description="Скільки зовнішніх запитів знадобилося.")


class HealthResponse(BaseModel):
    """Відповідь `GET /health`."""

    status: str
    version: str
    engine: str
    redis: str
    min_request_interval_seconds: float
