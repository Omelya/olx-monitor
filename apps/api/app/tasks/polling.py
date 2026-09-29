"""Celery-задачі опитування фільтрів.

Дві задачі власне опитування, і поділ між ними принциповий.

`schedule_due_filters` — планувальник. Раз на десяток секунд бере фільтри, яким
пора, і ставить **по задачі на кожен**. Одна велика задача, яка обходить усі
фільтри послідовно, виглядала б простіше, але один повільний фільтр (ретраї,
таймаут) затримав би всіх інших, а падіння на середині залишило б половину
неопитаною.

`poll_filter` — власне прохід по одному фільтру. Уся бізнес-логіка живе в
`app/services/polling.py`; тут — координація, якої в сервісі бути не повинно:

* **лок на `filter_id`** з TTL: якщо попереднє опитування ще йде, нове тихо
  виходить, а не дублює запити в OLX;
* **глобальна межа одночасних запитів** до OLX (`OlxRequestSlot`) — на весь
  воркер, а не на процес. Слота немає — задача не чекає, а повертається в
  чергу з відкладеним стартом: тримати процес воркера очікуванням не можна;
* **бекоф** після серії невдач — щоб зламаний фільтр не ходив в OLX із тією ж
  частотою, що й здоровий.

Ввічливість до OLX тримається на трьох незалежних речах: пауза між запитами
всередині `OlxClient`, рознесення задач у часі при постановці в чергу і
глобальна межа одночасних запитів.

Третя задача, `purge_old_poll_runs`, до опитування стосунку не має — вона
прибирає його сліди (`poll_runs`) за строком зберігання. Живе тут, а не
окремим модулем, бо це та сама таблиця, яку пишуть дві задачі вище.

🔴 **Проходи, яких не було, теж лишають рядок у `poll_runs`.** Лок зайнятий,
вільного слота немає, фільтр на бекофі — три причини не піти в OLX, і всі три
записуються саме звідси: сервіс про них не знає, бо не запускався. Без них
частка невдач брехала б у кращий бік — у знаменнику лишилися б тільки ті
проходи, які до OLX дійшли.

──────────────────────────── друге джерело ────────────────────────────

Тут же живе **єдиний у проєкті вибір джерела** — `_run_second_source`, за
прапорцем другого джерела (роадмап §2.5.2, крок 8; критерій М10 «друге
джерело можна вимкнути одним прапорцем, не зачепивши перше»). Вимкнений за
замовчуванням, і не з обережності: до першого робочого проходу мають бути
зняті два блокери від людини — зворотне посилання на AUTO.RIA і правова
оцінка оферти (`app/core/config.py`, `autoria_enabled`).

⚠️ **Прапорець читається з БД на кожному проході, а не з оточення при старті**
(`_autoria_enabled`). `AUTORIA_ENABLED` лишився **дефолтом** — значенням, яке
діє, доки рядка в `runtime_settings` немає; щойно адміністратор торкнувся
перемикача в адмінці, вирішує рядок у таблиці. Саме тому вимкнути друге
джерело тепер можна без редеплою, а середовище, де перемикачем ніхто не
користувався, поводиться точно так, як раніше.

⚠️ **Прапорця мало — потрібна ще й підхожа категорія** (`_autoria_suits_filter`,
задача #978). Стрічка, у яку ходить `AutoRiaClient`, одна й зашита намертво —
вживані легкові авто, — тож фільтр про нерухомість приносив би з неї картки
авто, знайдені за словом «квартира». Обидві перевірки стоять тут, у викликачі,
**до створення клієнта**: «не наш фільтр» має означати рівно те саме, що
«вимкнене джерело».

Форма вибору — **не** «замість», а «після»: OLX ходить завжди й першим, його
підсумок і є підсумком задачі. Друге джерело — окремий, повністю ізольований
прохід, який не може ні змінити цей підсумок, ні впасти назовні.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from sqlalchemy import select

from app.autoria import AutoRiaClient
from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import (
    POLL_RUN_BACKOFF_PREFIX,
    FilterBackoff,
    OlxRequestSlot,
    RedisLock,
    filter_lock,
)
from app.core.loop import run_async
from app.core.redis import redis_client
from app.models import RUNTIME_AUTORIA_ENABLED, Filter, ListingSource, PollRun, PollRunStatus
from app.olx import OlxClient, is_passenger_car_category
from app.services import runtime_settings
from app.services.poll_runs import elapsed_ms, purge_poll_runs, record_poll_runs
from app.services.polling import FilterPoller, PollResult, PollStatus, select_due_filter_ids

logger = logging.getLogger(__name__)

#: Скільки разів задача спробує дочекатися вільного слота, перш ніж здатися й
#: лишити фільтр наступному циклу планувальника.
_BUSY_MAX_RETRIES = 3


@shared_task(name="app.tasks.polling.schedule_due_filters", ignore_result=True)
def schedule_due_filters() -> dict[str, int]:
    """Поставити в чергу опитування всіх фільтрів, яким пора."""
    filter_ids = run_async(_due_filter_ids())
    for index, filter_id in enumerate(filter_ids):
        poll_filter.apply_async(args=(filter_id,), countdown=_spread(index))
    if filter_ids:
        logger.info("Заплановано опитування %s фільтрів: %s", len(filter_ids), filter_ids)
    return {"scheduled": len(filter_ids)}


@shared_task(bind=True, name="app.tasks.polling.poll_filter")
def poll_filter(self: Any, filter_id: int) -> dict[str, Any]:
    """Один прохід по фільтру: OLX → `listings` → `filter_matches` → `notifications`."""
    result = run_async(_poll(filter_id))
    if result is not None:
        return result.as_dict()
    # Усі слоти зайняті. Це не помилка, а нормальна робота обмежувача: пробуємо
    # трохи пізніше, замість ставити в чергу ще один запит до OLX.
    try:
        raise self.retry(countdown=_busy_delay(), max_retries=_BUSY_MAX_RETRIES)
    except MaxRetriesExceededError:
        logger.warning("Фільтр %s: усі слоти запитів до OLX зайняті — пропускаю цикл", filter_id)
    return {"filter_id": filter_id, "status": "busy"}


@shared_task(name="app.tasks.polling.purge_old_poll_runs", ignore_result=True)
def purge_old_poll_runs() -> dict[str, int]:
    """Прибрати сліди опитування, старші за `POLL_RUN_RETENTION_DAYS`."""
    return {"purged": run_async(_purge_poll_runs())}


async def _due_filter_ids() -> list[int]:
    """Кому пора — за вирахуванням тих, хто зараз на бекофі після невдач."""
    async with session_factory() as session:
        filter_ids = await select_due_filter_ids(
            session, limit=settings.filter_scheduler_batch_size
        )
    if not filter_ids:
        return []
    paused = await _backoff().paused(filter_ids)
    if paused:
        logger.info("Пропускаю фільтри на бекофі після невдач: %s", sorted(paused))
        await _record_backoff_skips(sorted(paused))
    return [filter_id for filter_id in filter_ids if filter_id not in paused]


async def _purge_poll_runs() -> int:
    async with session_factory() as session:
        return await purge_poll_runs(session)


async def _poll(filter_id: int) -> PollResult | None:
    """Опитування під локом і слотом. `None` — вільного слота немає."""
    started_at = datetime.now(UTC)
    lock = filter_lock(redis_client, filter_id, ttl_seconds=settings.filter_lock_ttl_seconds)
    if not await lock.acquire():
        logger.info("Фільтр %s уже опитується — виходжу", filter_id)
        await _record_missed_poll(filter_id, PollRunStatus.LOCKED, started_at=started_at)
        return PollResult(filter_id=filter_id, status=PollStatus.LOCKED)

    try:
        slot = OlxRequestSlot(
            redis_client,
            slots=settings.olx_max_concurrent_requests,
            ttl_seconds=settings.olx_request_slot_ttl_seconds,
        )
        if not await slot.acquire():
            await _record_missed_poll(filter_id, PollRunStatus.BUSY, started_at=started_at)
            return None
        try:
            result = await _run_poll(filter_id)
        except Exception:
            # Несподіваний збій має впасти гучно — з трейсбеком у логах. Але
            # `last_checked_at` при цьому лишається старим, тобто фільтр одразу
            # знову «пора»; бекоф не дає йому крутитися кожні десять секунд.
            await _backoff().register_failure(
                filter_id, base_delay_seconds=settings.min_check_interval_seconds
            )
            raise
        finally:
            await slot.release()
    finally:
        # Лок знімається раніше, ніж пишеться бекоф: бекоф — це стан фільтра,
        # а не критична секція.
        await lock.release()

    backoff = _backoff()
    if result.status is PollStatus.FAILED:
        await backoff.register_failure(
            filter_id,
            base_delay_seconds=result.interval_seconds or settings.min_check_interval_seconds,
        )
    else:
        await backoff.reset(filter_id)
    return result


async def _run_poll(filter_id: int) -> PollResult:
    # Клієнт створюється на задачу, а не на процес: він тримає пул з'єднань і
    # власну паузу ввічливості, а спільний стан між задачами тут не потрібен —
    # частоту й так обмежує слот.
    async with OlxClient() as olx, session_factory() as session:
        result = await FilterPoller(session, olx).poll(filter_id)
    if await _autoria_enabled() and await _autoria_suits_filter(filter_id):
        await _run_second_source(filter_id)
    return result


async def _autoria_enabled() -> bool:
    """Чи ходити в AUTO.RIA — стан прапорця **на цей момент**, а не на старт процесу.

    🔴 **Читання окремою сесією, і це не марнотратство.** Сесію OLX-проходу вже
    закрито рядком вище (він міг закінчитися відкотом), а `_run_second_source`
    свідомо відкриває власну — див. його докстрінг. Питати прапорець всередині
    другого джерела не можна: перевірка мусить лишитися тут, у викликачі, **до
    створення `AutoRiaClient`**, бо саме це й означає «вимкнене джерело» —
    жодного клієнта, жодного запиту (критерій М10, тест `ExplodingAutoRia`).

    Запит до БД тут не турбує: прохід полінгу — це десятки HTTP-запитів до
    OLX, поряд із якими один `SELECT` за первинним ключем не видно. До того ж
    його майже завжди й не буде: `app/services/runtime_settings.py` тримає
    30-секундний кеш у пам'яті процесу, а планувальник ходить частіше.

    ⚠️ **Збій БД не має вмикати чуже джерело.** Прочитати прапорець ми тут не
    зобов'язані нічим: якщо сесія не відкрилася, чесна відповідь — дефолт з
    оточення, тобто рівно та поведінка, що була до появи таблиці. Виняток,
    випущений звідси, дійшов би до `_poll` і поставив би на бекоф **весь
    фільтр**, тобто зламана таблиця прапорців зупинила б перше джерело — те
    саме, що забороняє критерій М10 щодо самого другого джерела.
    """
    try:
        async with session_factory() as session:
            return await runtime_settings.get_bool(
                session, RUNTIME_AUTORIA_ENABLED, default=settings.autoria_enabled
            )
    except Exception:
        logger.exception(
            "Не вдалося прочитати прапорець другого джерела — беру значення з оточення (%s)",
            settings.autoria_enabled,
        )
        return settings.autoria_enabled


async def _autoria_suits_filter(filter_id: int) -> bool:
    """Чи цьому фільтру взагалі є що шукати в AUTO.RIA — питання про **категорію**.

    🔴 **Прапорець вмикає джерело, а не підписує йому всі фільтри.** Стрічка, у
    яку ходить `AutoRiaClient`, одна й зашита намертво — `/uk/car/used/`, тобто
    **вживані легкові авто** (`app/autoria/client.py`, `FEED_PATH`), — а от
    параметрів фільтра вона майже не приймає: у запит їде лише текст
    (`_query()`). Тому фільтр «квартира в центрі» без воріт приносив би з
    AUTO.RIA картки авто, знайдені за словом «квартира», — і людина отримувала б
    сповіщення про чужий товар з увімкненням прапорця. Саме це й лікує задача
    #978.

    Межа проводиться за тим, **що реально віддає стрічка**, а не за словом
    «авто» в назві категорії: це «Легкові автомобілі» (108) і марки під ними.
    Сестри з тієї самої «Авто» (1532) — вантажівки, автобуси, водний транспорт —
    лишаються поза воротами, бо для них в AUTO.RIA інші стрічки, а ця віддала б
    їм легковики; розгорнуто — в `app/olx/taxonomy.py`.

    ⚠️ **Перевірка стоїть тут, у викликачі, а не всередині другого джерела** —
    рівно з тієї ж причини, що й перевірка прапорця (див. `_autoria_enabled`):
    «не наш фільтр» мусить означати те саме, що «вимкнене джерело», тобто
    **жодного створення `AutoRiaClient` і жодного запиту**, а не клієнта, який
    сходив і викинув результат.

    ⚠️ **Безпечний дефолт тут протилежний до `_autoria_enabled`, і це навмисно.**
    Там нечитабельний стан лишає поведінку попередньою; тут нечитабельний стан
    (немає фільтра, `params` не розбираються, таксономія недоступна) — це «ні».
    Ціна помилки несиметрична: пропущений похід у друге джерело — це затримка в
    сповіщеннях, а вгадане «так» — це шквал сповіщень про чужий товар.

    📌 **Категорію не вгадуємо з тексту запиту.** `category_id` у `FilterParams`
    не обов'язковий (`app/schemas/filter.py`), і фільтр без нього — **не**
    авто-фільтр: «passat» у назві ще не означає, що людина шукає авто.
    """
    try:
        async with session_factory() as session:
            params = await session.scalar(select(Filter.params).where(Filter.id == filter_id))
    except Exception:
        logger.exception(
            "Фільтр %s: не вдалося прочитати категорію — друге джерело (AUTO.RIA) пропускаю",
            filter_id,
        )
        return False
    category_id = params.get("category_id") if isinstance(params, dict) else None
    if not isinstance(category_id, int):
        category_id = None
    if is_passenger_car_category(category_id):
        return True
    # `debug`, а не `info`: прохід по неавтомобільних фільтрах — це нормальна
    # робота, яка трапляється десятки разів на хвилину, і рядок на кожен такий
    # фільтр перетворив би лог воркера на шум.
    logger.debug(
        "Фільтр %s: категорія %s — не легкові авто, друге джерело (AUTO.RIA) пропускаю",
        filter_id,
        category_id,
    )
    return False


async def _run_second_source(filter_id: int) -> None:
    """Той самий фільтр другим джерелом — AUTO.RIA (роадмап §2.5.2, крок 8).

    🔴 **Головне про цю функцію — те, чого вона не може зробити.** Друге
    джерело існує як страховка від зупинки першого (§12.2), тож воно не має
    права стати другою точкою відмови. Звідси чотири властивості, і кожна з них
    закрита тестом (`tests/test_second_source.py`):

    * **її взагалі немає, поки прапорець вимкнений.** Перевірка стоїть у
      викликачі, до створення клієнта: при `AUTORIA_ENABLED=false` прохід іде
      рівно в OLX і байт-у-байт так, як до появи прапорця — `AutoRiaClient` не
      створюється, жодного запиту, жодного рядка;
    * **вона нічого не повертає й ніщо з неї не долітає нагору.** Підсумок
      проходу — це підсумок OLX; від нього залежать бекоф і `last_checked_at`,
      і чуже джерело не має права на них впливати;
    * **її немає для фільтрів, яким нема чого шукати в AUTO.RIA.** Друга
      перевірка, і теж у викликачі, до створення клієнта: стрічка AUTO.RIA — це
      вживані легкові авто, тож фільтр про нерухомість, вантажівки чи
      автозапчастини туди не йде взагалі (`_autoria_suits_filter`, задача
      #978);
    * **`except Exception` — свідомо найширший.** 403, таймаут, зміна розмітки,
      падіння парсера — усе це має лишитися рядком у логах. Виняток, випущений
      звідси, дійшов би до `_poll`, а той поставив би на бекоф **весь фільтр**,
      тобто зламане друге джерело зупинило б перше. Саме це критерій М10
      і забороняє.

    ⚠️ **Окрема сесія й окремий `async with`, а не продовження попередніх.**
    Сесію OLX-проходу вже закрито (він міг закінчитися відкотом), а клієнт OLX
    відпущено — тримати їх заради другого джерела означало б розтягнути чужу
    транзакцію на час чужих запитів.

    📌 **Рядка в `poll_runs` цей прохід не лишає** (`record_runs=False`) — у
    таблиці немає колонки джерела, і рядок звідси псував би вимір першого
    джерела. Розгорнуто — у конструкторі `FilterPoller`.

    📌 **`карток у стрічці` в підсумковому рядку — єдиний спосіб відрізнити
    «зламалось» від «не збіглось»** (задача #1057). Решта чисел рядка — уже
    **після** відсіву на нашому боці (`app/autoria/matching.py`), тож при
    порожньому результаті всі вони нулі однаково — і коли стрічка віддала
    403, і коли вона віддала шістдесят карток чужих марок. Оскільки в
    телеметрії другого джерела немає взагалі (див. вище), цей рядок у логах
    воркера — єдине місце, де така різниця взагалі видима.
    """
    try:
        async with AutoRiaClient() as autoria, session_factory() as session:
            result = await FilterPoller(
                session, autoria, ListingSource.AUTO_RIA, record_runs=False
            ).poll(filter_id)
            cards_seen = autoria.cards_seen
    except Exception:
        logger.exception(
            "Фільтр %s: друге джерело (AUTO.RIA) впало — прохід у OLX не чіпаю", filter_id
        )
        return
    logger.info(
        "Фільтр %s, друге джерело (AUTO.RIA): статус=%s, карток у стрічці=%s, оголошень=%s, "
        "нових у базі=%s, нових для фільтра=%s, сповіщень=%s",
        filter_id,
        result.status.value,
        cards_seen,
        result.offers,
        result.listings_created,
        result.matches,
        result.notifications,
    )


async def _record_missed_poll(
    filter_id: int, status: PollRunStatus, *, started_at: datetime
) -> None:
    """Слід проходу, який не відбувся через координацію: лок або брак слота.

    Свій рядок похід пише сам, у сервісі (`app/services/polling.py`); сюди
    долітають лише ті випадки, до сервісу яких справа не дійшла.
    """
    finished_at = datetime.now(UTC)
    async with session_factory() as session:
        await record_poll_runs(
            session,
            PollRun(
                filter_id=filter_id,
                status=status,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=elapsed_ms(started_at, finished_at),
            ),
        )


async def _record_backoff_skips(filter_ids: Sequence[int]) -> None:
    """Сліди проходів, які не відбулися через бекоф після невдач.

    ⚠️ **Не на кожен тік планувальника.** Він ходить кожні десять секунд і
    бачить той самий пригальмований фільтр щоразу, а рядок у `poll_runs` має
    означати «прохід, який не відбувся», а не «тік планувальника»: без відсічки
    година бекофу давала б 360 рядків замість десятка, і частка невдач у звіті
    рахувала б тіки, а не походи.

    Відсічка — ключ у Redis завдовжки в мінімально дозволену періодичність
    фільтра (`MIN_CHECK_INTERVAL_SECONDS`): частіше за неї прохід не відбувся б
    у будь-якому разі. Це не лок — знімати його не треба, він має дожити до
    кінця свого вікна; недоступний Redis означає лише дірку у вимірах.
    """
    now = datetime.now(UTC)
    runs = [
        PollRun(
            filter_id=filter_id,
            status=PollRunStatus.SKIPPED,
            backoff=True,
            started_at=now,
            finished_at=now,
        )
        for filter_id in filter_ids
        if await _backoff_marker(filter_id).acquire()
    ]
    if not runs:
        return
    async with session_factory() as session:
        await record_poll_runs(session, *runs)


def _backoff_marker(filter_id: int) -> RedisLock:
    """Ключ «про цей бекоф уже записано» на одне вікно вимірів."""
    return RedisLock(
        redis_client,
        f"{POLL_RUN_BACKOFF_PREFIX}{filter_id}",
        ttl_seconds=settings.min_check_interval_seconds,
    )


def _backoff() -> FilterBackoff:
    return FilterBackoff(redis_client, max_delay_seconds=settings.filter_backoff_max_seconds)


def _spread(index: int) -> float:
    """Затримка старту i-ї задачі, щоб пачка не пішла в OLX однією секундою."""
    return min(index * settings.filter_poll_spread_seconds, settings.filter_poll_max_spread_seconds)


def _busy_delay() -> float:
    """Через скільки пробувати, коли всі слоти зайняті."""
    return max(settings.filter_poll_spread_seconds, 1.0)
