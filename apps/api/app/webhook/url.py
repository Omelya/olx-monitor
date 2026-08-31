"""Чи можна взагалі йти на цю адресу.

Вебхук — єдине місце сервісу, де **користувач диктує, куди піде наш воркер**.
Без перевірки це класичний SSRF: у полі «адреса вебхука» пишуть
`http://localhost:5432`, `http://postgres:5432`, `http://redis:6379` або
`http://169.254.169.254/latest/meta-data/` — і воркер, який сидить усередині
мережі compose і має доступ до всього, чого не має зовнішній світ, слухняно
туди йде. Наслідок гірший за «зайвий запит»: відповідь (або сам факт таймауту
проти відмови) осідає в `notification_deliveries.error`, тобто перетворюється
на **сканер внутрішньої мережі з читабельним звітом** у `GET /notifications`.

Тому перевірок дві, і робляться вони в різні моменти.

**1. `validate_url()` — за рядком, під час створення каналу.** Мережі тут
немає взагалі: це чиста функція, як `parse_offer_id` в `app/olx/links.py`, і
жанр помилок той самий — свій `code` на кожну причину, щоб фронт міг сказати
людині, що виправляти, а не показати спільне «недійсна адреса».

**2. `assert_public_host()` — за DNS, безпосередньо перед запитом.** Одної
перевірки рядка мало: `evil.example.com` проходить її бездоганно, а в DNS
вказує на `127.0.0.1`. Резолв робиться на кожній відправці, а не один раз при
створенні, бо запис у чужому DNS змінюють коли завгодно.

⚠️ **Чого ці дві перевірки не закривають — і це чесно треба сказати.** Між
резолвом і власне з'єднанням httpx резолвить ім'я **вдруге**, самостійно, і
теоретично може отримати іншу відповідь (DNS rebinding: короткий TTL, перша
відповідь публічна, друга — `127.0.0.1`). Закрити щілину до нуля можна лише
з'єднанням безпосередньо з перевіреною IP-адресою і `Host`/SNI вручну, тобто
власним транспортом httpx. Це свідомо не зроблено: разом із забороною
редиректів і вузьким вікном у секунди залишковий ризик малий, а ціна —
рукописний транспорт із TLS-перевіркою, який ламається на кожному оновленні
httpx. Обмеження описане в README і в звіті, а не сховане.

**Одномітковий хост заборонений окремим правилом, і воно тут найважливіше.**
`postgres`, `redis`, `api`, `mailpit` — це не абстрактна загроза, а дослівно
імена сервісів у нашому ж `docker-compose.yml`, і в мережі compose вони
резолвляться. Вимога «хоча б одна крапка» вимикає весь цей простір імен одним
рядком, ще до DNS.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from typing import Final
from urllib.parse import urlsplit, urlunsplit

from app.webhook.errors import (
    WebhookUrlEmptyError,
    WebhookUrlMalformedError,
    WebhookUrlPrivateHostError,
    WebhookUrlSchemeError,
    WebhookUrlUnresolvableError,
)

#: Резолвер імені в набір IP-адрес. Параметр, а не прямий виклик, — щоб тести
#: перевіряли рішення, а не роботу DNS (той самий прийом, що `sleep` у
#: `app/webpush/sender.py` і `transport` у `app/dedup/fetcher.py`).
Resolver = Callable[[str, int], Awaitable[Sequence[str]]]

#: Схема за замовчуванням — тільки вона. `http` вмикається окремою ручкою й
#: лише для локального стенда (`WEBHOOK_ALLOW_HTTP`, `app/core/config.py`).
HTTPS: Final = "https"
HTTP: Final = "http"

#: Суфікси, які за визначенням ведуть усередину. `.internal` — конвенція
#: хмарних провайдерів (метадані GCP живуть на `metadata.google.internal`),
#: `.local` — mDNS, `.localhost` зарезервований RFC 6761 під loopback.
_PRIVATE_SUFFIXES: Final[tuple[str, ...]] = (".internal", ".local", ".localhost", ".home.arpa")

#: Імена без жодної крапки. У мережі compose це імена сервісів (`postgres`,
#: `redis`), у корпоративній — короткі внутрішні імена. Публічного вебхука з
#: таким іменем не буває: у нього завжди є домен.
_SINGLE_LABEL_REASON: Final = (
    "хост без домену ({host}) резолвиться лише у внутрішній мережі — потрібне повне доменне ім'я"
)


def validate_url(raw: str, *, allow_http: bool = False) -> str:
    """Перевірити адресу за самим рядком і повернути її нормалізований вигляд.

    Мережі тут немає — це вся перевірка, яку можна зробити, не питаючи DNS.
    Кидає підклас `WebhookUrlError` (`app/webhook/errors.py`), у кожного свій
    `code`.

    `allow_http` вмикає `http://` — див. `WEBHOOK_ALLOW_HTTP`. На заборону
    внутрішніх адрес він **не впливає**: приватний діапазон лишається
    забороненим і по http, бо це різні проблеми. Схема відповідає за те, чи
    хтось прочитає підписане тіло дорогою; приватний хост — за те, чи ходить
    наш воркер туди, куди йому не можна. Друге не пом'якшується ніколи.
    """
    value = raw.strip()
    if not value:
        raise WebhookUrlEmptyError

    try:
        parts = urlsplit(value)
    except ValueError as exc:  # кривий літерал IPv6 або порт не число
        raise WebhookUrlMalformedError(f"Адресу не вдалося розібрати: {exc}") from exc

    scheme = parts.scheme.lower()
    allowed = (HTTPS, HTTP) if allow_http else (HTTPS,)
    if scheme not in allowed:
        raise WebhookUrlSchemeError(
            f"Схема `{scheme or 'відсутня'}` не приймається — потрібен https://"
            if not allow_http
            else f"Схема `{scheme or 'відсутня'}` не приймається — потрібен https:// або http://"
        )

    try:
        host = parts.hostname
        port = parts.port
    except ValueError as exc:  # порт поза 0..65535
        raise WebhookUrlMalformedError(f"Некоректний порт: {exc}") from exc
    if not host:
        raise WebhookUrlMalformedError

    _assert_public_name(host)
    _ = port  # порт сам по собі нічого не забороняє: рішення ухвалює хост
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


async def assert_public_host(host: str, port: int, *, resolve: Resolver | None = None) -> None:
    """Перевірити, куди насправді резолвиться ім'я. Викликається перед запитом.

    Відмовляємо, якщо **хоч одна** з отриманих адрес внутрішня. Саме «хоч
    одна», а не «всі»: ім'я з двома A-записами, публічним і `127.0.0.1`, —
    це не наполовину безпечно, а рівно той обхід, від якого ми захищаємось.
    """
    _assert_public_name(host)
    resolver = resolve if resolve is not None else _resolve
    try:
        addresses = await resolver(host, port)
    except OSError as exc:
        raise WebhookUrlUnresolvableError(f"Хост {host} не резолвиться: {exc}") from exc

    if not addresses:
        raise WebhookUrlUnresolvableError(f"Хост {host} не має жодної адреси")

    for address in addresses:
        reason = forbidden_reason(address)
        if reason is not None:
            raise WebhookUrlPrivateHostError(f"Адреса {host} веде на {address}: {reason}")


def forbidden_reason(address: str) -> str | None:
    """Чому на цю IP-адресу ходити не можна. `None` — можна.

    Перелік починається з іменованих випадків заради зрозумілого тексту в
    `notification_deliveries.error`, а закінчується загальним `is_global`:
    він ловить і те, чого ми не перелічили (`0.0.0.0/8`, `192.0.2.0/24`,
    `100.64.0.0/10` тощо), і майбутні діапазони зі свіжого Python.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        # Резолвер повернув не адресу. Не наш випадок і не наша здогадка.
        return f"{address} не є IP-адресою"

    # IPv4 усередині IPv6 (`::ffff:127.0.0.1`) — той самий loopback, лише
    # записаний інакше. Перевіряємо саме вкладену адресу, інакше правила нижче
    # дивилися б на обгортку й нічого не знайшли.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        inner = forbidden_reason(str(ip.ipv4_mapped))
        return None if inner is None else f"IPv4-mapped {ip.ipv4_mapped}: {inner}"

    if ip.is_loopback:
        return "це loopback"
    if ip.is_link_local:
        # Сюди ж потрапляє 169.254.169.254 — метадані AWS/GCP/Azure, тобто
        # ключі доступу до всієї інфраструктури одним GET без автентифікації.
        return "це link-local (сюди ж належать метадані хмари)"
    if ip.is_private:
        return "це приватна мережа"
    if ip.is_multicast:
        return "це multicast"
    if ip.is_reserved or ip.is_unspecified:
        return "адреса зарезервована"
    if not ip.is_global:
        return "адреса не маршрутизується в інтернеті"
    return None


def _assert_public_name(host: str) -> None:
    """Заборонити імена, які ведуть усередину за самим написанням."""
    name = host.strip().rstrip(".").lower()
    if not name:
        raise WebhookUrlMalformedError

    # Літерал IP у самому URL перевіряємо одразу — DNS для нього не потрібен.
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        reason = forbidden_reason(name)
        if reason is not None:
            raise WebhookUrlPrivateHostError(f"Адреса {name} заборонена: {reason}")
        return

    if name == "localhost" or name.endswith(_PRIVATE_SUFFIXES):
        raise WebhookUrlPrivateHostError(f"Ім'я {name} веде у внутрішню мережу")
    if "." not in name:
        raise WebhookUrlPrivateHostError(_SINGLE_LABEL_REASON.format(host=name))


async def _resolve(host: str, port: int) -> Sequence[str]:
    """DNS через цикл подій — щоб резолв не блокував воркер.

    `socket.getaddrinfo` синхронний; `loop.getaddrinfo` виконує його в пулі
    потоків. Для доставки, де в одному проході десятки адресатів, різниця між
    «чекаємо разом» і «чекаємо по черзі» — це весь прохід.
    """
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]
