"""Налаштування застосунку.

Усе читається з environment. У коді й у комітах немає жодного секрету —
дефолти тут придатні лише для локального `docker compose up`.
"""

from __future__ import annotations

import logging
import secrets
from decimal import Decimal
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

    # ── Телеметрія опитування (`poll_runs`) ──────────────────────────
    #: Скільки днів живуть сліди проходів опитування. Рядок на прохід на
    #: фільтр — це ~288 рядків на фільтр на добу, тож без строку зберігання
    #: таблиця росла б безмежно. 30 днів — компроміс: місяця вистачає, щоб
    #: побачити тренд і порівняти тиждень із тижнем, а більше все одно ніхто
    #: не читає (звіт дивиться на останні дні).
    poll_run_retention_days: int = 30
    #: Як часто beat прибирає прострочені сліди. Раз на добу: строк
    #: зберігання міряється днями, і частіше — це той самий результат за
    #: більшу кількість запитів.
    poll_run_purge_interval_seconds: int = 24 * 60 * 60

    # ── Сторож частки успішних походів ───────────────────────────────
    #: Як часто beat перевіряє частку успішних походів. 5 хв: частіше — це
    #: той самий висновок про те саме вікно, бо вікно рухається повільніше.
    poll_health_check_interval_seconds: int = 300
    #: Ширина вікна, за яке рахується частка. Година, а не доба: за добу
    #: падіння, що почалося годину тому, розчиниться в здорових проходах і
    #: сторож промовчить саме тоді, коли він потрібен.
    poll_health_window_minutes: int = 60
    #: ⚠️ Мінімальна вибірка: менше проходів у вікні — сторож мовчить і не
    #: рухає лічильники серій. Три проходи, з яких один провалився, дають
    #: 67% — і це не падіння, а мала вибірка. Година при дефолтному періоді
    #: 300 с — це 12 проходів на фільтр, тобто 20 набирається вже на двох.
    poll_health_min_samples: int = Field(default=20, ge=1)
    #: Нижній поріг: частка успішних під ним — вікно «погане».
    poll_health_min_success_rate: float = Field(default=0.80, ge=0.0, le=1.0)
    #: Верхній поріг: тільки з нього вікно вважається «добрим». Зазор між
    #: порогами і є гістерезис — стан на межі не перемикається щотіку, бо
    #: між 0.80 і 0.90 вікно не доводить нічого й лише скидає обидві серії.
    poll_health_recovery_success_rate: float = Field(default=0.90, ge=0.0, le=1.0)
    #: Скільки поспіль однакових вікон потрібно, щоб перемкнути стан — в
    #: обидва боки. Одне вікно — це один невдалий тік планувальника; два —
    #: це вже те, що триває.
    poll_health_consecutive_windows: int = Field(default=2, ge=1)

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

    # ── Воркер: перевірка стежень за окремими оголошеннями ────────────
    #: Як часто beat запускає прохід перевірки стежень. Часто й дешево: сам
    #: прохід бере рівно тих, кому пора за ОБРАНИМ ЛЮДИНОЮ періодом, тож
    #: частий тік лише зменшує затримку між «пора» і «перевірено».
    watch_check_interval_seconds: int = 60
    #: ⚠️ Бюджет проходу: скільки стежень перевіряється за раз. Тут **один
    #: запит в OLX на кожне стеження** — та сама ціна, що в трекінгу, тож і
    #: цифра того ж порядку. Решта дочекається наступного проходу.
    watch_check_batch_size: int = 25
    #: TTL локу проходу. Дорівнює `task_time_limit` Celery (`app/worker.py`) з
    #: тієї ж причини, що й у трекінгу: задачу, яка перевищила межу, вбиває
    #: воркер, і лок має померти разом із нею.
    watch_check_lock_ttl_seconds: int = 600

    # ── Воркер: хешування фотографій ─────────────────────────────────
    #: Як часто beat запускає прохід хешування фото.
    photo_hash_interval_seconds: int = 60
    #: Скільки фото задача бере за прохід. 200 при паузі 0.25 с — це приблизно
    #: хвилина роботи, після якої воркер вільний для опитувань.
    photo_hash_batch_size: int = 200
    #: Скільки картинок вантажимо одночасно.
    photo_hash_concurrency: int = 4
    #: Пауза між запитами до CDN у межах одного клієнта. Це не API OLX, а
    #: статика за CloudFront, тож можна частіше, ніж 2 с, — але не «як вийде».
    photo_min_request_interval_seconds: float = 0.25
    photo_timeout_seconds: float = 15.0
    #: Сторона квадрата, у який CDN вписує картинку. Пропорції зберігаються
    #: (перевірено: `s=200x200` на фото 4:3 → 200×150), полів не додається.
    #: Для хеша 9×8 більший розмір нічого не дає, а трафік росте вдесятеро.
    photo_hash_size: int = 200
    #: Стеля на розмір відповіді. `Content-Length` чужого сервера — обіцянка,
    #: а не факт, тому тіло читається потоком і обривається на перевищенні.
    photo_max_bytes: int = 2 * 1024 * 1024
    #: Скільки разів пробувати похешувати фото, перш ніж лишити його без хеша.
    photo_hash_max_attempts: int = 3
    #: TTL локу проходу хешування — щоб два воркери не тягли ті самі картинки.
    photo_hash_lock_ttl_seconds: int = 600

    # ── Дедуплікація ─────────────────────────────────────────────────
    #: Максимальна відстань Гемінга, за якої фото ще вважаються тим самим.
    #: Каліброване на реальних даних (див. NIGHTWORKER_REPORT.md): перепости
    #: дають рівно 0, а найближча пара різних фото — 12.
    dedup_phash_max_distance: int = 6
    #: Нижній поріг trigram-схожості описів. Він же — поріг пошуку кандидатів
    #: (`SET LOCAL pg_trgm.similarity_threshold`), тому опускати його нижче
    #: 0.3 без потреби не варто: вибірка кандидатів різко подорожчає.
    dedup_description_similar: float = 0.55
    dedup_description_very_similar: float = 0.80
    #: Практично той самий текст. За цим порогом працює єдине правило, яке
    #: обходиться без фотографій узагалі.
    dedup_description_identical: float = 0.92
    #: Поріг схожості заголовків — підтверджувальна ознака при збігу фото.
    dedup_title_similar: float = 0.60
    #: Практично той самий заголовок. Потрібен єдиному правилу, яке працює без
    #: фотографій: на реальних даних магазини пишуть однаковий шаблонний опис
    #: до різних товарів, і без цієї умови «Захисне скло Xiaomi» злипалося б
    #: із «Захисне скло iPhone». Заміряно: у хибних пар заголовок ≤ 0.78,
    #: у справжніх перепостів — 1.00.
    dedup_title_identical: float = 0.90
    #: Коротший за це опис ознакою не вважається: «Продам» проти «Продам» —
    #: це similarity 1.0 і нуль інформації.
    dedup_min_description_length: int = 60
    #: Скільки фото має зійтися, щоб докази вважалися сильними.
    dedup_strong_photo_matches: int = 2
    #: І яку частку меншого з двох наборів вони мають складати. Два збіги з
    #: десяти — це пара банерів магазину серед восьми різних фото, а не той
    #: самий товар.
    dedup_strong_photo_coverage: float = 0.75
    #: Скільки різних оголошень має містити картинку, щоб вона перестала бути
    #: доказом. ⚠️ Головний захист від хибних спрацювань: магазини вставляють
    #: той самий банер у кожне оголошення. Заміряно на базі хвилі 2 — 990
    #: хешів із 1021 унікальні, а один трапився в 17 оголошеннях одного
    #: продавця, від «iPhone 15 Pro 128 GB» до «iPhone 16 Pro Max 256 GB».
    dedup_common_photo_min_listings: int = 3
    #: Стеля кандидатів на кожну з трьох вибірок пошуку.
    dedup_max_candidates: int = 20

    # ── Сповіщення про зниження ціни ─────────────────────────────────
    #: Наскільки має подешевшати оголошення, щоб про це варто було написати.
    #: Пороги два, і спрацьовує **будь-який** — див. `app/services/price_drop.py`.
    #: 5% ловить дешеві товари, де гривні мало важать (200 → 190 помітно),…
    price_drop_min_percent: Decimal = Decimal("5")
    #: …а 500 ₴ — дорогі, де мало важать відсотки: справжнє зниження з хвилі 3
    #: (33 500 → 32 000) — це лише 4.5%, але півтори тисячі гривень. Поріг
    #: рахується у валюті оголошення: курсів у сервісі немає, тож для $ і € він
    #: виходить суворішим — тобто помилка в бік мовчання.
    price_drop_min_amount: Decimal = Decimal("500")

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

    # ── Пошта: SMTP ──────────────────────────────────────────────────
    #: ⚠️ Транспорт — SMTP, і це навмисно, хоч провайдер і Resend. У Resend є
    #: SMTP-шлюз, тож вибір провайдера від цього не змінюється, а виграш —
    #: локальна перевірка наживо: у dev-стеку піднятий Mailpit, і різниця між
    #: dev і продом зводиться до цих чотирьох змінних. Жодного `if provider ==`
    #: у коді немає й бути не повинно.
    #:
    #:   dev  — SMTP_HOST=mailpit,          порт 1025, SMTP_SECURITY=none
    #:   prod — SMTP_HOST=smtp.resend.com,  порт 587,  SMTP_SECURITY=starttls,
    #:          SMTP_USERNAME=resend, SMTP_PASSWORD=<API-ключ Resend>
    #:
    #: Порожній хост — штатний стан, як порожній токен бота: канал `email`
    #: тоді недоступний із зрозумілим поясненням, решта стека працює.
    smtp_host: str | None = None
    smtp_port: int = 587
    #: У Resend логін завжди буквально `resend`, а пароль — API-ключ.
    #: Порожні — Mailpit і локальні релеї автентифікації не просять.
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    #: `starttls` — 587 (Resend), `ssl` — 465, `none` — Mailpit на 1025.
    smtp_security: Literal["none", "starttls", "ssl"] = "starttls"
    smtp_timeout_seconds: float = 30.0

    # ── Пошта: листи ─────────────────────────────────────────────────
    #: Відправник у форматі `Ім'я <адреса>`. ⚠️ Поки домен у Resend не
    #: підтверджений, він приймає лише `onboarding@resend.dev` і лише на
    #: адресу власника акаунта — це поведінка сервісу, а не наша (див. README).
    email_from: str = "OLX Monitor <onboarding@resend.dev>"
    #: Куди веде посилання з листа (підтвердження адреси, відписка). Це адреса
    #: фронтенду, а не API: людина відкриває лист на телефоні, де сесії немає.
    public_web_url: str = "http://localhost:3000"
    #: Скільки живе код підтвердження адреси. Доба, а не 15 хвилин як у
    #: Telegram: пошту читають не одразу, а прострочений код тут коштує
    #: повторного листа — тобто ще однієї відправки на чужу адресу.
    email_confirm_token_ttl_seconds: int = 24 * 60 * 60
    #: Скільки символів опису лишати в листі. Більше, ніж у Telegram: у листі
    #: немає ліміту підпису до фото, а прокрутити зайвий абзац дешевше, ніж
    #: недочитати оголошення.
    email_description_max_chars: int = 400
    #: Скільки разів повторити відправку після тимчасового збою або 4xx.
    email_send_max_retries: int = 3
    email_retry_backoff_seconds: float = 1.0
    email_retry_backoff_max_seconds: float = 30.0
    #: ⚠️ Темп на адресу — свідомо жорсткіший за Telegram (1.5 с). Десяток
    #: листів за хвилину на одну адресу — це не «швидко», а пряма дорога в
    #: спам: репутація відправника падає від частоти, а не від обсягу.
    email_min_interval_per_address_seconds: float = 5.0
    #: І стеля на прохід теж нижча за телеграмну (10). Решта черги поїде
    #: наступним циклом. Правильне рішення — збирати кілька подій в один лист;
    #: воно потребує змін у моделі доставки, тож поки що це темп (див. README).
    email_max_messages_per_address_per_run: int = 3

    # ── Web Push (VAPID) ─────────────────────────────────────────────
    #: ⚠️ Пара ключів VAPID (RFC 8292) — **одна на застосунок**, і міняти її
    #: після запуску не можна: браузер запам'ятовує публічний ключ у момент
    #: підписки, і з новим push-сервіс віддасть 403 на кожну стару підписку.
    #: Тому ключі приходять з оточення, а не генеруються на старті — інакше
    #: кожен рестарт тихо ламав би канал усім.
    #:
    #: Згенерувати: `make vapid-keys`. Порожні — штатний стан, як порожній
    #: токен бота: канал `webpush` тоді просто недоступний.
    vapid_public_key: str | None = None
    vapid_private_key: SecretStr | None = None
    #: `sub` у JWT: контакт, за яким push-сервіс напише, якщо з відправником
    #: щось не так. Формат — `mailto:` або `https://` (RFC 8292, §2.1).
    vapid_subject: str = "mailto:admin@olx-monitor.local"
    #: Скільки push-сервіс тримає повідомлення, поки пристрій офлайн.
    #: 4 години, а не доба: оголошення протухає швидко, і будити людину
    #: новинкою, яку вже купили, — гірше, ніж не доставити.
    webpush_ttl_seconds: int = 4 * 60 * 60
    webpush_timeout_seconds: float = 15.0
    #: Скільки разів повторити відправку після 5xx або мережевого збою.
    webpush_send_max_retries: int = 3
    webpush_retry_backoff_seconds: float = 1.0
    webpush_retry_backoff_max_seconds: float = 30.0
    #: Скільки чекати, якщо 429 прийшов без зрозумілого `Retry-After`.
    webpush_default_retry_after_seconds: float = 60.0
    #: Стеля очікування за `Retry-After`. Довше — сповіщення лишається
    #: `pending` і піде наступним циклом, а не тримає процес воркера.
    webpush_max_retry_after_seconds: float = 30.0
    #: Пауза між повідомленнями в ОДНУ підписку. М'якша за поштову (5 с): у
    #: push немає ні спам-фільтрів, ні репутації домену.
    webpush_min_interval_per_subscription_seconds: float = 1.0
    #: Стеля повідомлень в одну підписку за прохід — як у Telegram.
    webpush_max_messages_per_subscription_per_run: int = 10

    # ── Вебхуки ──────────────────────────────────────────────────────
    #: ⚠️ Єдиний канал **без** власних креденшелів: адресу й секрет приносить
    #: сам користувач, тож вмикати тут нічого не треба — і саме тому потрібен
    #: вимикач. Вебхук — це вихідний запит на адресу, яку задала людина ззовні,
    #: тобто єдиний спосіб для неї змусити наш воркер кудись піти. На стенді,
    #: якому в зовнішню мережу не можна, це вимикається одним рядком.
    webhook_enabled: bool = True
    #: ⚠️ **Приймати `http://`.** За замовчуванням ні: тіло підписане, але не
    #: зашифроване, і по http його читає будь-хто дорогою — разом із заголовком
    #: оголошення, ціною й посиланням.
    #:
    #: Вмикати варто рівно для локального приймача, який тестують у compose.
    #: На захист від SSRF ця ручка **не впливає ніяк**: loopback, приватні
    #: діапазони й одномітковi імена лишаються забороненими і по http (див.
    #: `app/webhook/url.py`). Це різні питання: схема відповідає за те, чи
    #: прочитає хтось тіло дорогою, а перевірка хоста — за те, чи ходить наш
    #: воркер туди, куди йому не можна.
    webhook_allow_http: bool = False
    webhook_timeout_seconds: float = 10.0
    #: Стеля тіла відповіді. Воно нам не потрібне зовсім — беремо лише перші
    #: байти в `notification_deliveries.error`, — а приймач може віддавати
    #: скільки завгодно, навмисно чи через криву сторінку помилки.
    webhook_max_response_bytes: int = 8 * 1024
    #: Скільки разів повторити після 5xx, 408 або мережевого збою.
    webhook_send_max_retries: int = 3
    webhook_retry_backoff_seconds: float = 1.0
    webhook_retry_backoff_max_seconds: float = 30.0
    #: Скільки чекати, якщо 429 прийшов без зрозумілого `Retry-After`.
    webhook_default_retry_after_seconds: float = 60.0
    #: Стеля очікування за `Retry-After` — як у push.
    webhook_max_retry_after_seconds: float = 30.0
    #: Пауза між запитами на ОДНУ адресу. Найм'якша з чотирьох каналів: на
    #: тому кінці код, а не людина (`app/webhook/sender.py`).
    webhook_min_interval_per_url_seconds: float = 0.5
    #: Стеля запитів на одну адресу за прохід — з тієї ж причини найвища.
    webhook_max_messages_per_url_per_run: int = 20
    #: Як ми представляємось приймачу. Впізнаваний `User-Agent` — це те, за чим
    #: адміністратор чужого сервера зрозуміє, хто до нього ходить, і кого
    #: блокувати, якщо ми поводимось погано.
    webhook_user_agent: str = "olx-monitor-webhook/1.0"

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

    # ── Видалення акаунта (soft delete) ──────────────────────────────
    #: Скільки днів видалений акаунт можна повернути входом
    #: (`POST /auth/restore`). Після цього строку прибирання видаляє його з
    #: бази остаточно, і відповідь стає такою самою, як на неіснуючий акаунт.
    #:
    #: Налаштуванням, а не константою в коді: два тижні — це домовленість про
    #: продукт, а не властивість механізму, і мінятися вона буде без правок
    #: логіки. Тести підмінюють це значення, щоб не чекати два тижні.
    account_restore_window_days: int = 14
    #: Як часто beat запускає прибирання прострочених акаунтів. Раз на добу:
    #: строк міряється днями, тож частіше — це той самий результат за більшу
    #: кількість запитів.
    account_purge_interval_seconds: int = 24 * 60 * 60
    #: Скільки акаунтів прибирання видаляє за прохід. Кожен тягне за собою
    #: каскад (фільтри, канали, сповіщення), тож пачка обмежена — залишок
    #: поїде наступного дня.
    account_purge_batch_size: int = 100
    #: TTL локу проходу — як у трекінгу: дорівнює `task_time_limit` Celery,
    #: щоб убита за часом задача не тримала прибирання зупиненим до завтра.
    account_purge_lock_ttl_seconds: int = 600

    #: Мінімальна довжина пароля. Без екзотики на кшталт «обов'язковий
    #: спецсимвол»: довжина працює краще, а складність люди обходять «Password1!».
    password_min_length: int = 8
    #: Верхня межа — захист від DoS: argon2 на 10 МБ вводу рахується довго.
    password_max_length: int = 128

    # ── Обмеження частоти (app/core/rate_limit.py) ───────────────────
    #: Спроб входу з однієї адреси за вікно. Свідомо вільніше за акаунтний
    #: ліміт: за одним IP сидить цілий офіс через NAT, і блокувати всіх через
    #: одного забудька не можна.
    login_rate_limit_per_ip: int = 20
    #: Спроб входу в один обліковий запис за вікно — рахується надісланий
    #: email, а не знайдений користувач (інакше саме спрацювання ліміту
    #: розповідало б, що така адреса зареєстрована).
    login_rate_limit_per_account: int = 8
    #: Вікно обох лічильників входу. П'ять хвилин: достатньо довго, щоб перебір
    #: став безглуздо повільним, і достатньо коротко, щоб людина, яка справді
    #: забула пароль, не чекала до вечора.
    login_rate_limit_window_seconds: int = 5 * 60

    #: Реєстрацій з однієї адреси за вікно.
    register_rate_limit_per_ip: int = 5
    #: Спроб зареєструвати ту саму адресу за вікно. `POST /auth/register`
    #: відповідає 409 на зайнятий email, тобто теж придатний для перебору
    #: адрес — і argon2 його не стримує (хеш рахується вже після перевірки).
    register_rate_limit_per_account: int = 3
    register_rate_limit_window_seconds: int = 60 * 60

    #: Спроб зміни пароля на одного користувача за вікно. Це та сама поверхня,
    #: що й логін: ендпоінт перевіряє поточний пароль, тобто придатний для
    #: перебору — з тією різницею, що перебирають уже під викраденим токеном.
    #: Тому й число те саме, що в `login_rate_limit_per_account`.
    password_change_rate_limit_per_user: int = 8
    #: Той самий ендпоінт за IP: захист від перебору відразу по багатьох
    #: акаунтах з однієї машини (пачка вкрадених токенів).
    password_change_rate_limit_per_ip: int = 20
    #: Вікно обох лічильників — як у логіні.
    password_change_rate_limit_window_seconds: int = 5 * 60

    #: Спроб відновити видалений акаунт на одну адресу за вікно.
    #: `POST /auth/restore` перевіряє пароль так само, як логін, — це та сама
    #: поверхня перебору, і межа тут та сама. Рахується **надісланий** email:
    #: інакше саме спрацювання ліміту розповідало б, що такий акаунт існує.
    account_restore_rate_limit_per_account: int = 8
    #: Той самий ендпоінт за IP — як у логіні.
    account_restore_rate_limit_per_ip: int = 20
    account_restore_rate_limit_window_seconds: int = 5 * 60

    #: Кодів прив'язки Telegram на користувача за вікно. Кожна видача гасить
    #: попередній код, тож без ліміту це ще й спосіб не дати людині завершити
    #: прив'язку.
    telegram_link_rate_limit_per_user: int = 10
    #: Той самий ендпоінт за IP: один викрадений токен не має перетворюватися
    #: на генератор навантаження.
    telegram_link_rate_limit_per_ip: int = 30
    telegram_link_rate_limit_window_seconds: int = 60 * 60

    #: Створень стеження на користувача за вікно. ⚠️ Ліміт тут не про перебір
    #: і не про наш ресурс: `POST /watches` **ходить у чужий API** (перевірка,
    #: що оголошення існує), тобто без обмеження це готовий спосіб ганяти OLX
    #: нашими руками. Число щедре до людини (стежень усе одно не більше за
    #: `max_active_watches_per_user`, а невдалі спроби з друкарками в
    #: посиланні мають лишати запас) і скупе до скрипта.
    watch_create_rate_limit_per_user: int = 30
    #: Той самий ендпоінт за IP: пачка акаунтів з однієї машини не має обходити
    #: ліміт користувача простим перемиканням між ними.
    watch_create_rate_limit_per_ip: int = 60
    watch_create_rate_limit_window_seconds: int = 60 * 60

    # ── Фільтри ──────────────────────────────────────────────────────
    #: Скільки одночасно активних фільтрів дозволено одному користувачу.
    #: Захист і від зловживання, і від навантаження на OLX.
    max_active_filters_per_user: int = 20
    #: Нижня межа періодичності перевірки. 180 с — домовленість ходити в OLX
    #: консервативно (див. `docs/olx-api/README.md`, §10: інтервал 3–5 хв).
    min_check_interval_seconds: int = 180
    #: Верхня межа — доба; більше означає, що моніторинг уже не моніторинг.
    max_check_interval_seconds: int = 24 * 60 * 60

    # ── Стеження за оголошенням ──────────────────────────────────────
    #: Скільки одночасно **активних** стежень дозволено одному користувачу —
    #: рівно за зразком `max_active_filters_per_user`, включно з тим, що
    #: призупинене (`is_active = false`) в ліміт не входить: воно не коштує
    #: жодного запиту в OLX.
    #:
    #: Число більше, ніж у фільтрів, і це не суперечність. Фільтр — це
    #: пошуковий запит із власною формою й параметрами; п'ятдесят фільтрів
    #: людина не заведе фізично. Стеження заводиться одним вставленим
    #: посиланням, тож природна кількість тут інша — але й ціна проходу теж:
    #: один запит на кожне оголошення проти пачки по 50 у фільтра, тобто
    #: обмежувати цю сутність усе одно обов'язково.
    max_active_watches_per_user: int = 50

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
    def _check_poll_health_thresholds(self) -> Settings:
        """Поріг тривоги не може стояти вище за поріг одужання.

        Інакше гістерезису немає взагалі: вікно було б одночасно й поганим, і
        добрим, і стан перемикався б щотіку — рівно те миготіння, заради якого
        порогів два. Ловимо на старті, а не в задачі о третій ночі.
        """
        if self.poll_health_recovery_success_rate < self.poll_health_min_success_rate:
            raise ValueError(
                "POLL_HEALTH_RECOVERY_SUCCESS_RATE "
                f"({self.poll_health_recovery_success_rate}) не може бути меншим за "
                f"POLL_HEALTH_MIN_SUCCESS_RATE ({self.poll_health_min_success_rate})"
            )
        return self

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
    def smtp_configured(self) -> bool:
        """Чи є куди слати пошту. Дзеркало `telegram_token is not None`."""
        return bool(self.smtp_host and self.smtp_host.strip())

    @property
    def smtp_secret(self) -> str | None:
        """Пароль SMTP у відкритому вигляді (у Resend це API-ключ)."""
        if self.smtp_password is None:
            return None
        secret = self.smtp_password.get_secret_value().strip()
        return secret or None

    @property
    def webpush_configured(self) -> bool:
        """Чи є чим підписувати push. Дзеркало `smtp_configured`."""
        return bool(self.vapid_public_key and self.vapid_public_key.strip()) and bool(
            self.vapid_private_key_value
        )

    @property
    def webhook_configured(self) -> bool:
        """Чи вміє цей процес слати вебхуки.

        ⚠️ Дзеркалить `smtp_configured` за формою, але не за змістом: там
        питання «чи є в нас креденшели», тут — «чи дозволено». Вебхуку
        налаштовувати нічого, адресу й секрет приносить користувач, тож єдине,
        що може його вимкнути, — рішення адміністратора.
        """
        return self.webhook_enabled

    @property
    def vapid_private_key_value(self) -> str | None:
        """Приватний VAPID-ключ у відкритому вигляді."""
        if self.vapid_private_key is None:
            return None
        secret = self.vapid_private_key.get_secret_value().strip()
        return secret or None

    @property
    def web_url(self) -> str:
        """`public_web_url` без хвостового «/» — щоб посилання не двоїлися."""
        return self.public_web_url.rstrip("/")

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

    @property
    def poll_health_state_ttl_seconds(self) -> int:
        """Скільки живе запис сторожа в Redis без оновлення.

        Не окрема ручка, а похідне від періоду перевірки: десять тіків із
        запасом переживають рестарт воркера й короткий простій beat, але не
        дають знятому сторожу лишити по собі вічний вердикт. Година знизу —
        щоб дуже частий період не робив запис одноразовим.
        """
        return max(10 * self.poll_health_check_interval_seconds, 3600)


@lru_cache
def get_settings() -> Settings:
    """Кешований синглтон налаштувань (зручно як FastAPI-залежність)."""
    return Settings()


settings = get_settings()
