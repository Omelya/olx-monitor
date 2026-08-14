"""Налаштування застосунку.

Усе читається з environment. У коді й у комітах немає жодного секрету —
дефолти тут придатні лише для локального `docker compose up`.
"""

from __future__ import annotations

import logging
import secrets
from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

Environment = Literal["local", "dev", "staging", "prod"]

#: Оточення, у яких відсутній JWT_SECRET_KEY — це помилка розгортання, а не
#: дрібна незручність: без сталого секрету всі видані токени вмирають на
#: рестарті, а два процеси API не приймають токени один одного.
_SECRET_REQUIRED_ENVIRONMENTS: frozenset[str] = frozenset({"staging", "prod"})


class Settings(BaseSettings):
    """Конфіг, зібраний з env-змінних (див. `.env.example` у корені репо)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Застосунок ───────────────────────────────────────────────────
    app_name: str = "OLX Monitor API"
    app_version: str = "0.1.0"
    environment: Environment = "local"
    log_level: str = "INFO"

    #: Origin-и фронтенду, яким дозволено ходити в API. Приймає як
    #: "http://a,http://b", так і JSON-масив.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )

    # ── PostgreSQL ───────────────────────────────────────────────────
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "olx"
    postgres_password: str = "olx"
    postgres_db: str = "olx_monitor"

    db_echo: bool = False
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # ── Redis ────────────────────────────────────────────────────────
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str | None = None

    # ── Воркер: опитування фільтрів ──────────────────────────────────
    #: Як часто beat питає «кому вже пора». Це НЕ періодичність перевірки
    #: фільтра (вона своя в кожного) — лише крок сітки планувальника.
    filter_scheduler_interval_seconds: int = 10
    #: Скільки фільтрів планувальник бере за один тік. Стеля потрібна, щоб
    #: після довгого простою в чергу не полетіли одразу тисячі задач.
    filter_scheduler_batch_size: int = 200
    #: Крок, з яким задачі розводяться в часі: i-й фільтр піде через i×крок
    #: секунд. Без цього всі фільтри однієї секунди стукають в OLX разом.
    filter_poll_spread_seconds: float = 2.0
    #: Стеля рознесення: далі затримка не росте, інакше останній фільтр у
    #: великій пачці чекав би довше за власний інтервал.
    filter_poll_max_spread_seconds: float = 60.0
    #: TTL локу на фільтр. Верхня оцінка тривалості одного опитування:
    #: 3 сторінки × (пауза 2 с + ретраї) з великим запасом. Якщо воркер помре,
    #: фільтр застрягне не більше ніж на цей час.
    filter_lock_ttl_seconds: int = 300
    #: Стеля бекофу після серії невдалих опитувань (1 година).
    filter_backoff_max_seconds: int = 3600
    #: Скільки сторінок видачі максимум дочитувати за один прохід, поки
    #: найстаріше оголошення сторінки лишається невідомим. 3 × 50 = 150
    #: оголошень — із запасом перекриває найшвидшу категорію за 5 хв (§6.4).
    olx_max_pages_per_poll: int = 3
    #: Скільки запитів до OLX воркер може виконувати одночасно — на ВСІ
    #: процеси разом. Пауза в клієнті тримається лише в межах свого
    #: екземпляра, а прифорковий пул Celery запускає їх стільки, скільки ядер.
    olx_max_concurrent_requests: int = 2
    #: TTL слота одночасного запиту: страховка від процесу, який помер,
    #: не звільнивши слот.
    olx_request_slot_ttl_seconds: int = 120
    #: Вторинна відсічка новизни: оголошення, створене давніше, сповіщення не
    #: спричиняє, навіть якщо цей фільтр бачить його вперше. Без неї підняте
    #: оголошення трирічної давнини прилетить як «нове» (§6.1: половина
    #: «найновішої» видачі — саме такі).
    listing_max_age_days: int = 3

    # ── Воркер: трекінг стану відомих оголошень ──────────────────────
    #: Як часто beat запускає прохід трекінгу. 5 хв: разом із бюджетом це й є
    #: стеля трафіку задачі — див. `LISTING_TRACKER_BATCH_SIZE`.
    listing_tracker_interval_seconds: int = 300
    #: ⚠️ Бюджет проходу: скільки оголошень трекінг перевіряє за раз. Тут
    #: **один запит на кожне оголошення** (на відміну від опитування, де один
    #: запит покриває 50), тож ця цифра — пряма ціна задачі в запитах до OLX.
    #: 25 на 5 хвилин — це ~5 запитів/хв, тобто менше за одне опитування
    #: фільтра з догортанням. Піднімати тільки разом із заміром реального
    #: трафіку.
    listing_tracker_batch_size: int = 25
    #: TTL локу проходу. Дорівнює `task_time_limit` Celery (`app/worker.py`):
    #: задачу, яка перевищила межу, вбиває воркер, і лок має звільнитися разом
    #: із нею, а не тримати трекінг зупиненим до кінця доби.
    listing_tracker_lock_ttl_seconds: int = 600

    # ── Telegram ─────────────────────────────────────────────────────
    #: Токен бота від @BotFather. Порожній — штатний стан: бот тоді не
    #: запускається (див. `app/bot.py`), доставка мовчки пропускає цикл, а
    #: решта стека працює як завжди.
    telegram_bot_token: SecretStr | None = None
    #: @username бота — потрібен рівно для deep link `https://t.me/<bot>?start=`.
    #: Якщо не заданий, а токен є, застосунок дізнається його сам через `getMe`
    #: і запам'ятає (`app/telegram/identity.py`).
    telegram_bot_username: str | None = None
    #: Скільки живе одноразовий код прив'язки. 15 хв: посилання відкривають
    #: одразу, а прострочений код — це просто «попроси нове».
    telegram_link_token_ttl_seconds: int = 15 * 60
    #: Скільки разів повторити відправку після мережевого збою або 5xx.
    telegram_send_max_retries: int = 3
    telegram_retry_backoff_seconds: float = 1.0
    telegram_retry_backoff_max_seconds: float = 30.0
    #: Стеля очікування за `retry_after` з 429. Якщо Telegram просить чекати
    #: довше — тримати процес воркера цим не можна: сповіщення лишається
    #: `pending` і піде наступним циклом.
    telegram_max_retry_after_seconds: float = 30.0
    #: Мінімальна пауза між повідомленнями в ОДИН чат. Ліміт Telegram —
    #: приблизно одне повідомлення на секунду на чат; беремо з запасом.
    telegram_min_interval_per_chat_seconds: float = 1.5
    #: Скільки повідомлень максимум піде в один чат за один прохід доставки.
    #: Пачка з тридцяти новинок інакше перетворилася б на обстріл; решта
    #: лишається `pending` і поїде наступним циклом.
    telegram_max_messages_per_chat_per_run: int = 10
    #: Скільки символів опису лишати в повідомленні.
    telegram_description_max_chars: int = 220

    # ── Доставка сповіщень ───────────────────────────────────────────
    #: Як часто beat запускає доставку `pending`-сповіщень.
    notification_delivery_interval_seconds: int = 15
    #: Скільки сповіщень задача бере за один прохід.
    notification_delivery_batch_size: int = 50
    #: TTL локу доставки: захист від двох задач, які шлють ту саму чергу.
    notification_delivery_lock_ttl_seconds: int = 300

    # ── Автентифікація ───────────────────────────────────────────────
    #: Секрет для підпису JWT. У коді його немає і бути не може: значення
    #: приходить лише з env (`make env` генерує його при створенні .env).
    #: Порожнє значення допускається тільки локально — див. `_check_jwt_secret`.
    jwt_secret_key: SecretStr | None = None
    jwt_algorithm: str = "HS256"
    #: `iss`/`aud` у токенах — щоб токен від сусіднього сервісу з тим самим
    #: секретом не вважався нашим.
    jwt_issuer: str = "olx-monitor"
    jwt_audience: str = "olx-monitor-api"

    #: Access живе коротко: його не можна відкликати миттєво без звернення до
    #: Redis на кожен запит, тому головний захист — короткий строк життя.
    access_token_ttl_seconds: int = 15 * 60
    #: Refresh довгий, але одноразовий: кожне оновлення ротує пару й гасить
    #: попередній refresh (див. `AuthService.refresh`).
    refresh_token_ttl_seconds: int = 30 * 24 * 60 * 60

    #: Мінімальна довжина пароля. Без екзотики на кшталт «обов'язковий
    #: спецсимвол»: довжина працює краще, а складність люди обходять «Password1!».
    password_min_length: int = 8
    #: Верхня межа — захист від DoS: argon2 на 10 МБ вводу рахується довго.
    password_max_length: int = 128

    # ── Фільтри ──────────────────────────────────────────────────────
    #: Скільки одночасно активних фільтрів дозволено одному користувачу.
    #: Захист і від зловживання, і від навантаження на OLX.
    max_active_filters_per_user: int = 20
    #: Нижня межа періодичності перевірки. 180 с — домовленість ходити в OLX
    #: консервативно (див. `docs/olx-api/README.md`, §10: інтервал 3–5 хв).
    min_check_interval_seconds: int = 180
    #: Верхня межа — доба; більше означає, що моніторинг уже не моніторинг.
    max_check_interval_seconds: int = 24 * 60 * 60

    # ── OLX ──────────────────────────────────────────────────────────
    #: Базовий URL внутрішнього API OLX. Виносимо в конфіг не «про всяк
    #: випадок», а щоб тести могли підставити локальний стенд.
    olx_base_url: str = "https://www.olx.ua"
    #: Таймаут на читання відповіді. Живі заміри — 0.23–0.28 с
    #: (`docs/olx-api/README.md`, §2.4), тож 15 с — це вже «щось зламалося».
    olx_timeout_seconds: float = 15.0
    #: Пауза між запитами одного клієнта. Реальний ліміт OLX невідомий
    #: (§«Відкриті питання», п.1), тому 2 с — свідомо консервативно.
    olx_min_request_interval_seconds: float = 2.0
    #: Скільки разів повторити запит після 5xx/429/мережевого збою.
    #: На 4xx (крім 429) ретраїв немає — повторювати нічого.
    olx_max_retries: int = 3
    #: База експоненційного бекофу: 1 с → 2 с → 4 с (плюс джитер).
    olx_retry_backoff_seconds: float = 1.0
    #: Стеля бекофу — щоб ретрай не перетворився на багатохвилинне очікування.
    olx_retry_backoff_max_seconds: float = 30.0
    #: ⚠️ Реалістичний UA **обов'язковий**: з `python-httpx/...` WAF віддає 403
    #: (перевірено наживо; таблиця замірів — у докстрінгу `app/olx/tls.py`).
    #: Розвідка вважала UA необов'язковим — для urllib так і було.
    olx_user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )

    # ── Довідники OLX ────────────────────────────────────────────────
    #: Скільки запис у кеші вважається свіжим. Тиждень: області, міста й
    #: категорії змінюються раз на місяці, а дерево категорій — це розбір
    #: HTML-сторінки на 3.3 МБ, і робити його частіше немає жодної причини.
    dictionary_cache_ttl_seconds: int = 7 * 24 * 60 * 60
    #: Скільки той самий запис фізично лежить у Redis. Навмисно набагато
    #: більше за строк свіжості: протухлий довідник — це те, що ми покажемо,
    #: коли OLX недоступний, замість порожнього селекта (див.
    #: `app/services/dictionaries.py`).
    dictionary_cache_retention_seconds: int = 90 * 24 * 60 * 60
    #: Час життя замка на оновлення. Має перекривати найдовше оновлення
    #: (категорії: ~3.3 МБ + розбір), інакше замок спаде посеред роботи й
    #: сусідній процес почне те саме заново.
    dictionary_refresh_lock_seconds: int = 120
    #: Ретраїв на **один** запит довідника — менше, ніж у fetcher-а (`OLX_MAX_RETRIES`),
    #: і це навмисно. Тут по той бік чекає людина з відкритою формою: три спроби
    #: з бекофом — це 7 секунд, після яких вона однаково побачить снімок.
    #: Наступне відкриття форми спробує ще раз, нічого не втрачено.
    dictionary_fetch_max_retries: int = 1

    # ── Health ───────────────────────────────────────────────────────
    #: Скільки чекати на відповідь від БД/Redis у `GET /health`.
    health_check_timeout_seconds: float = 5.0

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):  # JSON-масив
                import json

                return json.loads(raw)
            return [origin.strip() for origin in raw.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _check_jwt_secret(self) -> Settings:
        """Секрет обов'язковий на staging/prod; локально — генерується разовий.

        Свідомий компроміс: `docker compose up` без жодних налаштувань має
        працювати, але «працювати» тут означає «токени живуть до рестарту» і
        супроводжується гучним попередженням у логах.
        """
        if self.jwt_secret_key and self.jwt_secret_key.get_secret_value().strip():
            return self
        if self.environment in _SECRET_REQUIRED_ENVIRONMENTS:
            raise ValueError(
                f"JWT_SECRET_KEY обов'язковий при ENVIRONMENT={self.environment}. "
                "Згенеруй: openssl rand -hex 32"
            )
        object.__setattr__(self, "jwt_secret_key", SecretStr(secrets.token_urlsafe(64)))
        logger.warning(
            "JWT_SECRET_KEY не заданий — згенеровано тимчасовий секрет. Усі видані "
            "токени стануть невалідними після рестарту й не працюватимуть між "
            "процесами. Для нормальної роботи: make env або openssl rand -hex 32."
        )
        return self

    @property
    def jwt_secret(self) -> str:
        """Секрет підпису у відкритому вигляді.

        Після `_check_jwt_secret` він завжди заданий; перевірка тут — щоб
        помилка була зрозумілою, якщо валідатор колись обійдуть.
        """
        if self.jwt_secret_key is None:  # pragma: no cover — знято валідатором
            raise RuntimeError("JWT_SECRET_KEY не налаштований")
        return self.jwt_secret_key.get_secret_value()

    @property
    def telegram_token(self) -> str | None:
        """Токен бота у відкритому вигляді або `None`, якщо він не заданий."""
        if self.telegram_bot_token is None:
            return None
        token = self.telegram_bot_token.get_secret_value().strip()
        return token or None

    @property
    def database_url(self) -> str:
        """DSN для async SQLAlchemy (asyncpg)."""
        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        credentials = f":{quote(self.redis_password, safe='')}@" if self.redis_password else ""
        return f"redis://{credentials}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def celery_broker_url(self) -> str:
        return self.redis_url

    @property
    def celery_result_backend(self) -> str:
        return self.redis_url

    @property
    def is_production(self) -> bool:
        return self.environment == "prod"


@lru_cache
def get_settings() -> Settings:
    """Кешований синглтон налаштувань (зручно як FastAPI-залежність)."""
    return Settings()


settings = get_settings()
