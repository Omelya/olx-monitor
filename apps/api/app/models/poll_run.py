"""Слід одного походу по одному фільтру.

Перший вимір у проєкті взагалі: до цієї таблиці підсумок опитування жив рівно
один рядок логу (`app/services/polling.py`) і зникав разом із ним. Питання
«скільки відсотків походів у OLX вдалося за минулий тиждень» відповіді не мало.

**Чому таблиця, а не лічильники в пам'яті чи Prometheus.** Воркер Celery
багатопроцесний і ефемерний: лічильник у пам'яті обнуляється на кожному
рестарті й живе окремо в кожному прифорковому процесі. Наскрізну затримку
(p50/p90/p99) усе одно доводиться рахувати SQL-ом із `listings` і
`notification_deliveries` — тобто в БД, — а нової інфраструктури в
`docker-compose` при цьому не з'являється взагалі. `/metrics` немає й не
планується.

**Рядок пишеться і про похід, якого не було.** Лок зайнятий, вільного слота
запиту немає, фільтр на бекофі після невдач — усе це причини, з яких прохід не
відбувся, і без них частка невдач брехала б у кращий бік: у знаменнику
лишилися б тільки ті проходи, які дійшли до OLX.

**Рядок незмінний.** Він створюється один раз, після того як усе вже сталося,
і більше не оновлюється — тому тут немає ні `updated_at`, ні `created_at`:
момент створення факту — це `started_at`, і третя копія тієї ж правди могла б
розійтися з першими двома. За тим самим `started_at` іде й прибирання старого
(`app/services/poll_runs.py`).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import POLL_RUN_STATUS_ENUM, PollRunStatus, pg_enum
from app.models.mixins import IdMixin


class PollRun(IdMixin, Base):
    """Один прохід по одному фільтру: коли, скільки тривав і чим закінчився."""

    __tablename__ = "poll_runs"
    __table_args__ = (
        # Головна вибірка звіту — «за останні N днів»; вона ж потрібна
        # прибиранню старого, яке ходить рівно за цією колонкою.
        Index("ix_poll_runs_started_at", "started_at"),
        # Другий вимір того самого звіту — «по фільтру». Складений, бо сам по
        # собі `filter_id` майже завжди йде в парі з вікном часу, а окремий
        # індекс за `started_at` уже є вище.
        Index("ix_poll_runs_filter_id_started_at", "filter_id", "started_at"),
    )

    #: ⚠️ Nullable і `ON DELETE SET NULL`, а не `CASCADE`: видалення фільтра не
    #: має стирати історію вимірів. Інакше частка невдач заднім числом
    #: покращувалася б щоразу, коли хтось видаляє зламаний фільтр, — а це саме
    #: той фільтр, який найбільше псував статистику.
    filter_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("filters.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[PollRunStatus] = mapped_column(
        pg_enum(PollRunStatus, POLL_RUN_STATUS_ENUM), nullable=False
    )

    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]
    #: Скільки тривав прохід. Дублює різницю двох міток вище навмисно: звіт
    #: рахує по ній перцентилі, і робити це відніманням timestamptz у кожному
    #: запиті — зайва арифметика на мільйонах рядків.
    duration_ms: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)

    #: Тихий перший прохід: збіги записані, сповіщення не створювались.
    seeding: Mapped[bool] = mapped_column(Boolean, server_default="false", nullable=False)
    #: ⚠️ Прохід не відбувся, бо фільтр стояв на бекофі після серії невдач
    #: (`FilterBackoff`, `app/core/locks.py`). Не окреме значення `status`, а
    #: прапорець: бекоф — це причина, з якої походу не було, а не його підсумок.
    backoff: Mapped[bool] = mapped_column(Boolean, server_default="false", nullable=False)

    # ── підсумок проходу: те саме, що бачить `PollResult` ───────────────
    pages: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    offers: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    listings_created: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    listings_changed: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    matches: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    notifications: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    duplicates: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    suppressed: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    price_drops: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    #: Періодичність фільтра на момент проходу. Зберігається тут, бо в
    #: `filters` лежить лише її поточне значення: людина міняє період, і вся
    #: минула статистика затримок почала б порівнюватися не з тим числом.
    interval_seconds: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)

    # ── сам похід у OLX: те, чого в `PollResult` немає ──────────────────
    #: Скільки HTTP-запитів клієнт зробив за цей прохід — разом із тими, що
    #: провалилися й пішли на ретрай. Знаменник частки успіху.
    requests: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    #: Скільки з них WAF зарізав 403-ю (`OlxBlockedError`). Окремим числом, а
    #: не всередині `error`: це головний показник здоров'я походів у OLX, і
    #: рахувати його `LIKE '%403%'` по тексту помилки — не вимір.
    blocked: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)
    #: Скільки разів клієнт повторював запит після 5xx/429/мережевого збою.
    retries: Mapped[int] = mapped_column(server_default=text("0"), nullable=False)

    #: Текст помилки для `failed` — рівно той, що поїхав у `PollResult.error`.
    error: Mapped[str | None]

    def __repr__(self) -> str:
        return (
            f"<PollRun id={self.id} filter_id={self.filter_id} "
            f"status={self.status} duration_ms={self.duration_ms}>"
        )
