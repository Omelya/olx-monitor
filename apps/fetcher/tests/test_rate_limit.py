"""§2.6 п. 5: тест, який падає, коли сервіс ходить назовні частіше за поріг.

🔴 Це не формальність, а умова існування rate limit: без цього тесту він живе
лише як намір, і перша ж правка, що обійде чергу, пройде мовчки. Тому тест
влаштований так, щоб ловити саме це, а не «чи викликали ми потрібну функцію»:

* сервер **справжній** (`tests/stand.py`, `http.server` на локальному порту) —
  він бачить рівно те, що бачив би чужий сайт;
* транспорт **справжній** (`HttpxTransport`) — тобто перевіряється увесь шлях
  `POST /fetch` → черга → мережа, а не його мок;
* міряються **реальні паузи** між зверненнями, а не виклики лічильника.

Мутаційна перевірка зроблена вручну й дала те, що мала. Мутант: у
`FetchService._fetch_outside` замінити `await self._limiter.wait(host)` на
`await self._limiter.reserve(host)` — тобто слот у черзі й далі резервується
(лічильники сходяться, ніщо не «забуто»), але викликач до нього не спить.
Це найтихіший спосіб зламати ввічливість, і на ньому падають ТРИ з шести
тестів: паузи між зовнішніми запитами стають 0.005 с при порозі 0.3 с.
Тобто тест тримає межу, а не супроводжує її.
"""

from __future__ import annotations

import asyncio

import pytest
from fakeredis.aioredis import FakeRedis

from fetcher.cache import ResponseCache
from fetcher.ratelimit import KEY_PREFIX, DomainRateLimiter, QueueTimeoutError
from fetcher.service import FetchService
from fetcher.transport import HttpxTransport
from tests.stand import Stand

#: Поріг, проти якого йде перевірка. Достатньо великий, щоб порушення було
#: видно на тлі шуму планувальника, і достатньо малий, щоб прогін лишався
#: секундним.
MIN_INTERVAL = 0.3

#: Наскільки дозволено промахнутися вниз. Планувальник asyncio й локальна
#: мережа дають розкид у одиниці мілісекунд; 10% від порога з запасом їх
#: покривають і водночас НЕ покривають реального порушення (там пауза падає до
#: нуля, а не на 10%).
TOLERANCE = MIN_INTERVAL * 0.1


def build_service(redis: FakeRedis, transport: HttpxTransport) -> FetchService:
    """Сервіс із справжнім транспортом і порогом `MIN_INTERVAL`."""
    return FetchService(
        cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
        limiter=DomainRateLimiter(redis, min_interval_seconds=MIN_INTERVAL, max_wait_seconds=30.0),
        transport=transport,
        max_retries=2,
        backoff_seconds=0.05,
        backoff_max_seconds=0.2,
    )


async def test_external_requests_respect_min_interval(redis: FakeRedis) -> None:
    """🔴 Головний тест задачі: чотири різні URL одного домену — з паузами.

    URL різні навмисно: однакові віддалися б із кеша, і тест перевіряв би кеш,
    а не чергу.
    """
    with Stand() as stand:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            for number in range(4):
                await service.fetch(stand.url(f"/lot/{number}"))

        assert stand.journal.count == 4, "мали піти рівно чотири зовнішні запити"

        gaps = stand.journal.gaps()
        assert len(gaps) == 3
        for index, gap in enumerate(gaps):
            assert gap >= MIN_INTERVAL - TOLERANCE, (
                f"пауза {index + 1} між зовнішніми запитами — {gap:.3f} с "
                f"при порозі {MIN_INTERVAL} с. Rate limit на домен порушено."
            )


async def test_concurrent_consumers_share_one_queue(redis: FakeRedis) -> None:
    """Одночасні споживачі стають в ОДНУ чергу, а не кожен у свою.

    Це та властивість, заради якої черга живе в Redis, а не в `asyncio.Lock`
    екземпляра: сервіс один на всіх, і два запити, що прийшли в одну мілісекунду,
    не мають права піти назовні разом.
    """
    with Stand() as stand:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            await asyncio.gather(*(service.fetch(stand.url(f"/lot/{n}")) for n in range(4)))

        assert stand.journal.count == 4
        for gap in stand.journal.gaps():
            assert gap >= MIN_INTERVAL - TOLERANCE, (
                f"паралельні споживачі пішли назовні з паузою {gap:.3f} с "
                f"при порозі {MIN_INTERVAL} с — черга не спільна"
            )


async def test_different_domains_do_not_wait_for_each_other(redis: FakeRedis) -> None:
    """Черга ключується доменом: повільний домен не тримає решту.

    Зворотний бік того самого правила. Якби ключем був сервіс (а не домен),
    один повільний сайт зупиняв би читання всіх інших.
    """
    with Stand() as first, Stand() as second:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            # Обидва домени — 127.0.0.1, але на різних портах; `host_of` порт
            # відкидає навмисно, тому тут потрібні РІЗНІ імена хостів.
            # `localhost` і `127.0.0.1` резолвляться в ту саму адресу, але як
            # ключі черги це два різні домени — рівно те, що треба перевірити.
            urls = [
                f"http://127.0.0.1:{first.port}/a",
                f"http://localhost:{second.port}/b",
            ]
            elapsed = asyncio.get_running_loop().time()
            await asyncio.gather(*(service.fetch(url) for url in urls))
            elapsed = asyncio.get_running_loop().time() - elapsed

        assert first.journal.count == 1
        assert second.journal.count == 1
        assert elapsed < MIN_INTERVAL, (
            f"два різні домени зайняли {elapsed:.3f} с — схоже, стоять в одній черзі"
        )


async def test_retry_also_goes_through_the_queue(redis: FakeRedis) -> None:
    """Повтор — такий самий зовнішній запит, і черги він не оминає.

    Найпростіший спосіб мовчки зламати ввічливість — вивести ретраї з-під
    обмеження: тоді 503 від сайту перетворюється на три запити поспіль саме в
    той момент, коли сайту найгірше.
    """
    with Stand(status=503, fail_first=2) as stand:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            outcome = await service.fetch(stand.url("/flaky"))

        assert outcome.status == 200
        assert outcome.attempts == 3, "два 503 і успіх з третьої спроби"
        assert stand.journal.count == 3
        for gap in stand.journal.gaps():
            assert gap >= MIN_INTERVAL - TOLERANCE, (
                f"ретрай пішов через {gap:.3f} с при порозі {MIN_INTERVAL} с — "
                "повтори обходять чергу"
            )


async def test_queue_longer_than_allowed_raises_instead_of_going_out(
    redis: FakeRedis,
) -> None:
    """Переповнена черга дає відмову, а не тихий похід назовні.

    Це протилежний бік ліміту й теж частина ввічливості: коли чекати довше, ніж
    дозволено, правильна відповідь — «спробуй пізніше» (маршрут віддає `429` з
    `Retry-After`), а не «ну гаразд, сходжу без черги».
    """
    limiter = DomainRateLimiter(redis, min_interval_seconds=10.0, max_wait_seconds=1.0)

    # Перший забирає слот «зараз» — чекати нічого, черга порожня.
    first = await limiter.reserve("example.com")
    assert first.wait_seconds == 0.0

    # Другому слот випадає аж через 10 с — це більше за дозволену секунду
    # очікування, тож він отримує відмову, а не тихий похід назовні.
    with pytest.raises(QueueTimeoutError) as excinfo:
        await limiter.reserve("example.com")
    assert excinfo.value.host == "example.com"
    assert excinfo.value.wait_seconds == pytest.approx(10.0, abs=0.5)


async def test_zero_interval_disables_the_queue(redis: FakeRedis) -> None:
    """Нульовий інтервал вимикає чергу — щоб тести й локальні стенди не спали.

    Перевіряється явно, бо це єдиний спосіб «ходити швидко», і він має бути
    рівно один і видимий, а не з'явитись колись як побічний ефект.
    """
    limiter = DomainRateLimiter(redis, min_interval_seconds=0.0, max_wait_seconds=1.0)
    for _ in range(5):
        reservation = await limiter.reserve("example.com")
        assert reservation.wait_seconds == 0.0


async def test_deep_queue_does_not_lose_its_slot_to_key_expiry(redis: FakeRedis) -> None:
    """🔴 Ключ черги мусить жити ДОВШЕ за найдальший виданий слот.

    Регресія на справжній баг. Строк життя ключа спершу рахувався від інтервалу
    (`PX = interval * 2 + 1000`), а не від зарезервованого часу. Щойно в черзі
    назбирувалося більше двох запитів, ключ протухав **раніше**, ніж настане вже
    виданий слот: наступний викликач не бачив ключа, брав слот «зараз» і йшов
    назовні, поки попередній ще чекав свого. Тобто під навантаженням — рівно
    тим, заради якого черга й існує, — обмеження частоти тихо зникало.

    Перевірка дивиться на TTL ключа після кожного резервування: він завжди має
    покривати відстань до найдальшого виданого слота.
    """
    interval = 2.0
    limiter = DomainRateLimiter(redis, min_interval_seconds=interval, max_wait_seconds=120.0)
    key = f"{KEY_PREFIX}example.com"

    for number in range(1, 7):
        reservation = await limiter.reserve("example.com")
        ttl_ms = await redis.pttl(key)
        assert ttl_ms > reservation.wait_seconds * 1000, (
            f"резервування {number}: слот через {reservation.wait_seconds:.1f} с, "
            f"а ключ живе лише {ttl_ms / 1000:.1f} с — черга протухне раніше, "
            "ніж настане вже виданий слот, і наступний запит обійде обмеження"
        )


async def test_penalty_is_a_floor_not_a_stack(redis: FakeRedis) -> None:
    """Покарання за 429 — це «не раніше ніж через N с», а не «плюс N с до черги».

    Різниця видно лише на непорожній черзі, і вона велика. Якби покарання
    стакалося поверх наявної позначки, один 429 при десяти запитах у черзі
    відсунув би домен на десятки хвилин — набагато довше, ніж просив сайт.
    Локальний запобіжник (`_reserve_locally`) завжди рахував це як підлогу, і
    саме розходження двох реалізацій одного правила й було багом.
    """
    limiter = DomainRateLimiter(redis, min_interval_seconds=1.0, max_wait_seconds=300.0)

    # Набиваємо чергу: п'ять резервувань — хвіст на +5 с.
    for _ in range(5):
        await limiter.reserve("example.com")

    await limiter.penalize("example.com", 30.0)

    # Слот після покарання — рівно ~30 с від зараз, а не 30 с поверх хвоста.
    reservation = await limiter.reserve("example.com")
    assert reservation.wait_seconds == pytest.approx(30.0, abs=1.0), (
        f"слот через {reservation.wait_seconds:.1f} с — покарання стакається "
        "поверх черги замість того, щоб бути підлогою"
    )


async def test_penalty_never_shortens_an_existing_longer_wait(redis: FakeRedis) -> None:
    """Підлога не вкорочує: дрібне покарання не скасовує довшу наявну чергу."""
    limiter = DomainRateLimiter(redis, min_interval_seconds=20.0, max_wait_seconds=300.0)
    await limiter.reserve("example.com")  # хвіст на +20 с

    await limiter.penalize("example.com", 1.0)  # покарання коротше за чергу

    reservation = await limiter.reserve("example.com")
    assert reservation.wait_seconds >= 19.0, (
        f"слот через {reservation.wait_seconds:.1f} с — дрібне покарання вкоротило чергу"
    )
