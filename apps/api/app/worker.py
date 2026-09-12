"""Інстанс Celery — entrypoint для worker і beat.

Запускається як:
    celery -A app.worker.celery_app worker --loglevel=info
    celery -A app.worker.celery_app beat   --loglevel=info

Обидва процеси живуть у цьому ж пакеті `apps/api` — окремого застосунку
для черг немає навмисно.
"""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.signals import setup_logging, worker_process_shutdown

from app.core.config import settings
from app.core.db import dispose_engine
from app.core.logging import configure_logging
from app.core.loop import close_loop, run_async
from app.core.redis import close_redis

celery_app = Celery(
    "olx_monitor",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "app.tasks.polling",
        "app.tasks.delivery",
        "app.tasks.tracking",
        "app.tasks.watches",
        "app.tasks.dedup",
        "app.tasks.accounts",
        "app.tasks.telemetry",
        "app.tasks.lifecycle",
        "app.tasks.price_aggregates",
        "app.tasks.admin_audit",
        "app.tasks.auth_events",
        "app.tasks.vehicle_registry",
        "app.tasks.stolen_vehicles",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    result_expires=3600,
    # Redis може підніматися трохи повільніше за воркер — не падаємо на старті.
    broker_connection_retry_on_startup=True,
    # Страховка від зависання: опитування фільтра — це в найгіршому випадку
    # кілька сторінок із ретраями, тобто хвилини, а не десять хвилин. Задача,
    # яка перевищила межу, вбивається разом із процесом (його замінить новий),
    # а лок і слот у Redis звільняються за власним TTL.
    task_time_limit=600,
    beat_schedule={
        # Планувальник опитування. Часто й дешево: сам він лише вибирає з БД
        # фільтри, яким пора, і ставить по задачі на кожен.
        "schedule-due-filters": {
            "task": "app.tasks.polling.schedule_due_filters",
            "schedule": float(settings.filter_scheduler_interval_seconds),
            # Черга могла накопичити пропущені тіки, поки beat лежав; виконувати
            # їх усі підряд немає сенсу — потрібен лише найсвіжіший.
            "options": {"expires": settings.filter_scheduler_interval_seconds},
        },
        # Доставка того, що знайшло опитування. Окрема задача, а не хвіст
        # `poll_filter`: похід в OLX і похід у Telegram не мають падати разом.
        "deliver-pending-notifications": {
            "task": "app.tasks.delivery.deliver_pending_notifications",
            "schedule": float(settings.notification_delivery_interval_seconds),
            "options": {"expires": settings.notification_delivery_interval_seconds},
        },
        # Трекінг стану вже відомих оголошень: що зникло, що подешевшало.
        # Тут один запит на КОЖНЕ оголошення, тому прохід обмежений бюджетом
        # (`LISTING_TRACKER_BATCH_SIZE`), а не «перевірити все, що набралося».
        "track-known-listings": {
            "task": "app.tasks.tracking.track_known_listings",
            "schedule": float(settings.listing_tracker_interval_seconds),
            "options": {"expires": settings.listing_tracker_interval_seconds},
        },
        # Перевірка стежень за окремими оголошеннями. Окремо від трекінгу, а
        # не гілкою в ньому: трекінг НІКОЛИ не перевіряє зняте (`status !=
        # removed`), а вся двотижнева відстрочка — саме про перевірку знятого.
        # Тік частий, бо період перевірки обирає людина: прохід бере лише тих,
        # кому пора, а частий тік лише зменшує затримку між «пора» і «перевірено».
        "check-listing-watches": {
            "task": "app.tasks.watches.check_listing_watches",
            "schedule": float(settings.watch_check_interval_seconds),
            "options": {"expires": settings.watch_check_interval_seconds},
        },
        # Перцептивні хеші фотографій для дедуплікації. Свідомо окремо від
        # опитування: завантажити картинки — це десятки секунд, і платити ними
        # під локом на фільтр не можна (`app/tasks/dedup.py`).
        "hash-pending-photos": {
            "task": "app.tasks.dedup.hash_pending_photos",
            "schedule": float(settings.photo_hash_interval_seconds),
            "options": {"expires": settings.photo_hash_interval_seconds},
        },
        # Строк зберігання слідів опитування (`poll_runs`). Рядок на прохід на
        # фільтр — це сотні рядків на фільтр на добу, і корисна в них лише
        # свіжа історія: звіт дивиться на останні дні, а не на минулий рік.
        # Раз на добу, бо строк міряється днями (`app/services/poll_runs.py`).
        "purge-old-poll-runs": {
            "task": "app.tasks.polling.purge_old_poll_runs",
            "schedule": float(settings.poll_run_purge_interval_seconds),
            "options": {"expires": settings.poll_run_purge_interval_seconds},
        },
        # Сторож частки успішних походів в OLX. Єдина задача розкладу, яка
        # нічого не робить із даними — вона дивиться. Потрібна тому, що звіт
        # запускає людина, і падіння частки 200-х інакше бачить рівно той, хто
        # запустив скрипт, і рівно тоді, коли запустив (роадмап 3.2).
        # Вердикт лягає в Redis (`app/services/poll_health.py`), звідти його
        # видно в `GET /health` і в звіті — не фатально й не в логах.
        "check-poll-success-rate": {
            "task": "app.tasks.telemetry.check_poll_success_rate",
            "schedule": float(settings.poll_health_check_interval_seconds),
            "options": {"expires": settings.poll_health_check_interval_seconds},
        },
        # Життєвий цикл оголошень: зняте два тижні тому їде в архів (з
        # вичищенням персональних даних — це і є відповідь на §12.1), архівне
        # старше за три місяці видаляється назавжди разом з історією.
        # ⚠️ Прохід обмежений бюджетом (`LISTING_LIFECYCLE_BATCH_SIZE`): перший
        # запуск на живій базі бачить усе накопичене за весь час, і без бюджету
        # взяв би це однією транзакцією (`app/services/lifecycle.py`).
        "run-listing-lifecycle": {
            "task": "app.tasks.lifecycle.run_listing_lifecycle",
            "schedule": float(settings.listing_lifecycle_interval_seconds),
            "options": {"expires": settings.listing_lifecycle_interval_seconds},
        },
        # Цінові агрегати «категорія + гео + дата» (місія М8). Джерело —
        # ЖИВІ оголошення, тому прохід ходить раз на годину, а не раз на добу:
        # оголошення живе в базі скінченно, і зріз має бути знятий, поки воно
        # ще є. Прохід ідемпотентний (`ON CONFLICT DO UPDATE`), тож зайвий тік
        # лише переписує ті самі числа (`app/services/price_aggregates.py`).
        "build-price-aggregates": {
            "task": "app.tasks.price_aggregates.build_price_aggregates",
            "schedule": float(settings.price_aggregate_interval_seconds),
            "options": {"expires": settings.price_aggregate_interval_seconds},
        },
        # Прибирання акаунтів, у яких вийшов строк відновлення (14 днів).
        # Раз на добу тут не «щоб не навантажувати», а тому, що частіше просто
        # немає що робити: строк міряється днями.
        "purge-deleted-accounts": {
            "task": "app.tasks.accounts.purge_deleted_accounts",
            "schedule": float(settings.account_purge_interval_seconds),
            "options": {"expires": settings.account_purge_interval_seconds},
        },
        # Строк зберігання журналу адміністративних дій (`admin_audit_log`).
        # Раз на добу — як і сліди опитування вище, — але строк на порядок
        # довший (рік проти тридцяти днів): журнал — це підзвітність, а не
        # вимір, і питання до нього приходять із затримкою
        # (`app/services/admin_audit.py`).
        "purge-old-admin-audit-log": {
            "task": "app.tasks.admin_audit.purge_old_admin_audit_log",
            "schedule": float(settings.admin_audit_purge_interval_seconds),
            "options": {"expires": settings.admin_audit_purge_interval_seconds},
        },
        # Імпорт реєстру МВС «Відомості про ТЗ та їх власників» (місія М99).
        # 🔴 Ритм тут не дорівнює ритму набору. Набір оновлюється раз на
        # місяць, але задача бере **один рік за тік** — інакше перше наповнення
        # (шість років, 580 МБ, 11,87 млн рядків) не вклалося б у жодну межу
        # часу. При місячному тіку воно розтяглося б на пів року, тому тік
        # добовий: наповнення займає тиждень, а після нього закриті роки
        # відсікаються **до** завантаження, і на добу лишається лише поточний
        # рік (~50 МБ). Хто цінує трафік вище за свіжість — піднімає
        # `MVS_IMPORT_INTERVAL_SECONDS` до місяця, задача від цього не міняється.
        # ⚠️ Задача має власні межі часу замість спільних 600 с — див.
        # `app/tasks/vehicle_registry.py`.
        "import-vehicle-registry": {
            "task": "app.tasks.vehicle_registry.import_vehicle_registry",
            "schedule": float(settings.mvs_import_interval_seconds),
            # Пропущені тіки виконувати підряд немає сенсу: кожен із них узяв би
            # той самий рік, що й найсвіжіший, і відрізнявся б лише тим, що
            # качав би його вдруге.
            "options": {"expires": settings.mvs_import_interval_seconds},
        },
        # Імпорт реєстру розшуку Нацполіції (`CarsWanted.json`, місія М99).
        # Ритм — раз на добу, хоч портал і позначає набір як «оновлюється
        # частіше за раз на добу»: файл цілий (35 МБ) і перебудовується зі
        # знімка повністю, тож частіший тік качав би ті самі мегабайти заради
        # годин свіжості на сигналі, де мірою є доба.
        # На відміну від сусіда вище, ця задача НЕ має власних меж часу:
        # живий прохід — 7,3 с на 79 365 записів, тобто спільні 600 с покривають
        # його з вісімдесятикратним запасом (`app/tasks/stolen_vehicles.py`).
        "import-stolen-vehicles": {
            "task": "app.tasks.stolen_vehicles.import_stolen_vehicles",
            "schedule": float(settings.carswanted_import_interval_seconds),
            # Накопичені пропущені тіки виконувати підряд немає сенсу: кожен із
            # них скачав би той самий цілий знімок, що й найсвіжіший.
            "options": {"expires": settings.carswanted_import_interval_seconds},
        },
        # Строк зберігання журналу подій автентифікації (`auth_events`).
        # Той самий добовий ритм, що й у сусідів, але строк утричі коротший за
        # журнал адмінських дій (90 днів проти року): там дії адміністрації,
        # тут — сирі IP користувачів, тобто персональні дані, і коротший строк
        # є платою за рішення зберігати їх не хешем
        # (`app/services/auth_events.py`).
        "purge-old-auth-events": {
            "task": "app.tasks.auth_events.purge_old_auth_events",
            "schedule": float(settings.auth_event_purge_interval_seconds),
            "options": {"expires": settings.auth_event_purge_interval_seconds},
        },
    },
)


@setup_logging.connect
def _configure_celery_logging(**_kwargs: Any) -> None:
    """Єдиний формат логів для API, worker і beat."""
    configure_logging()


@worker_process_shutdown.connect
def _close_async_resources(**_kwargs: Any) -> None:
    """Закрити пули БД і Redis разом із циклом, у якому вони створені.

    Задачі виконуються в довгоживучому event loop процесу (`app/core/loop.py`),
    тож і закривати з'єднання треба в ньому ж — інакше asyncpg лишить по собі
    попередження про незакриті транспорти.
    """
    try:
        run_async(dispose_engine())
        run_async(close_redis())
    finally:
        close_loop()
