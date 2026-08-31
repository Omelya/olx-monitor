"""Межа між нашим кодом і чужим приймачем вебхука.

Один POST із підписаним тілом і таблиця кодів — усе, що знає решта сервісу про
вебхуки. Та сама межа, що `app/webpush/transport.py` проводить навколо
push-сервісів, а `app/olx/client.py` — навколо OLX.

**Тут же — друга половина захисту від SSRF.** Перевірка рядка при створенні
каналу (`app/webhook/url.py`) не діє на момент відправки: DNS-запис міняють
коли завгодно, тож ім'я резолвиться й перевіряється **перед кожним запитом**.

Три обмеження, кожне закриває свій спосіб зробити нам погано:

* **редиректи не виконуються взагалі** (`follow_redirects=False`). Редирект —
  це обхід будь-якої перевірки URL: адреса пройшла всі ворота, а `302` веде на
  `http://169.254.169.254/`. Тому `3xx` — це відмова, а не «сходи ще раз»;
* **стеля розміру відповіді**. Тіло відповіді нам не потрібне зовсім (беремо
  лише короткий шматок у `notification_deliveries.error`), а приймач може
  віддавати гігабайт нулів — навмисно або через криву сторінку помилки. Читаємо
  потоком і зупиняємось на `WEBHOOK_MAX_RESPONSE_BYTES`;
* **таймаут** на всі фази, з окремим коротким `connect`, — як у `app/olx/client.py`.

**Таблиця кодів:**

| Відповідь | Рішення |
| --- | --- |
| 2xx | доставлено |
| **410** | приймача більше немає → канал деактивується |
| 429 | `Retry-After` секунд і в чергу |
| 408, 5xx | повторити з бекофом |
| 3xx | відмова: редиректам ми не віримо (див. вище) |
| решта 4xx (400, 401, 403, 404, 422…) | `failed`, канал живий |

⚠️ `401`/`403` тут — **не** наша поломка, на відміну від того ж коду в push;
чому саме, розписано в `app/webhook/errors.py`. Практичний наслідок: прохід
доставки вони не зупиняють.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Protocol, Self
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.webhook.errors import (
    WebhookGoneError,
    WebhookRateLimitError,
    WebhookRejectedError,
    WebhookTemporaryError,
)
from app.webhook.messages import CONTENT_TYPE
from app.webhook.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from app.webhook.url import Resolver, assert_public_host

logger = logging.getLogger(__name__)

#: Коди, після яких приймача треба забути. Рівно один — див. `errors.py`.
_GONE_CODES: Final[frozenset[int]] = frozenset({410})
#: Коди, за якими має сенс повторити той самий запит.
_TEMPORARY_CODES: Final[frozenset[int]] = frozenset({408})

#: Порт за замовчуванням для резолву, коли в URL його немає.
_DEFAULT_PORTS: Final[dict[str, int]] = {"https": 443, "http": 80}


@dataclass(frozen=True, slots=True)
class _Reply:
    """Те, що нам треба від відповіді, — і нічого більше.

    Саме структура, а не `httpx.Response`: тіло вже прочитане й обрізане, а
    з'єднання закрите. Тягнути далі об'єкт, у якого `.text` кине на закритому
    потоці, — найкоротший шлях до помилки, що з'явиться лише в проді.
    """

    status: int
    detail: str
    retry_after: str | None


class WebhookTarget(Protocol):
    """Куди й чим підписувати — те, що лежить у `config` каналу."""

    @property
    def url(self) -> str: ...

    @property
    def secret(self) -> str: ...


class WebhookTransport(Protocol):
    """Мінімум, який потрібен для відправки вебхука."""

    async def send(self, target: WebhookTarget, body: bytes, *, timestamp: int) -> None: ...


class HttpWebhookTransport:
    """`WebhookTransport` поверх httpx.

    `transport` і `resolve` — параметри заради тестів, тим самим прийомом, що
    в `app/dedup/fetcher.py`: так перевіряються рішення (який виняток на який
    код, кого пускаємо за адресою), а не робота мережі й DNS.
    """

    def __init__(
        self,
        *,
        timeout: float | None = None,
        max_response_bytes: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolve: Resolver | None = None,
    ) -> None:
        self._timeout = settings.webhook_timeout_seconds if timeout is None else timeout
        self._max_response_bytes = (
            settings.webhook_max_response_bytes
            if max_response_bytes is None
            else max_response_bytes
        )
        self._transport = transport
        self._resolve = resolve
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self._client = self._build_client()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send(self, target: WebhookTarget, body: bytes, *, timestamp: int) -> None:
        """Надіслати. Будь-яка невдача — виняток із `app/webhook/errors.py`.

        Перевірка адреси йде **першою** і навмисно поза `try`: її винятки
        (`WebhookUrlError`) — це не «не поїхало», а «туди не можна», і
        перетворювати їх на «тимчасовий збій, повторимо» означало б повторювати
        спробу зайти у внутрішню мережу.
        """
        await self._assert_allowed(target.url)

        headers = {
            "Content-Type": CONTENT_TYPE,
            "User-Agent": settings.webhook_user_agent,
            TIMESTAMP_HEADER: str(timestamp),
            SIGNATURE_HEADER: sign(body, secret=target.secret, timestamp=timestamp),
        }
        try:
            reply = await self._post(target.url, body, headers)
        except httpx.TimeoutException as exc:
            raise WebhookTemporaryError(f"приймач не відповів вчасно: {exc}") from exc
        except httpx.HTTPError as exc:
            raise WebhookTemporaryError(f"приймач недосяжний: {exc}") from exc

        _translate(reply)

    async def _assert_allowed(self, url: str) -> None:
        """Куди насправді веде ця адреса прямо зараз."""
        parts = urlsplit(url)
        host = parts.hostname
        if not host:
            raise WebhookRejectedError(f"в адресі {url} немає хоста")
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower(), 443)
        await assert_public_host(host, port, resolve=self._resolve)

    async def _post(self, url: str, body: bytes, headers: dict[str, str]) -> _Reply:
        """POST відкритим клієнтом або одноразовим — як у web-push.

        Контекстний менеджер потрібен там, де відправок багато (прохід
        доставки); у `POST /channels/{id}/test` запит рівно один.
        """
        if self._client is not None:
            return await self._request(self._client, url, body, headers)
        async with self._build_client() as client:
            return await self._request(client, url, body, headers)

    async def _request(
        self, client: httpx.AsyncClient, url: str, body: bytes, headers: dict[str, str]
    ) -> _Reply:
        """Один запит; тіло відповіді читається потоком і обрізається."""
        async with client.stream("POST", url, content=body, headers=headers) as response:
            return _Reply(
                status=response.status_code,
                detail=await self._read_capped(response),
                retry_after=response.headers.get("Retry-After"),
            )

    async def _read_capped(self, response: httpx.Response) -> str:
        """Прочитати початок відповіді й покинути решту.

        Виходимо з циклу, щойно набрали стелю: `aiter_bytes` тоді просто не
        просить наступний шматок, а `stream()` закриє з'єднання за нас. Тіло
        нам однаково потрібне лише як текст помилки в лог і в колонку `error`.
        """
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size >= self._max_response_bytes:
                logger.debug(
                    "Відповідь вебхука обрізано на %s байтах (стеля %s)",
                    size,
                    self._max_response_bytes,
                )
                break
        raw = b"".join(chunks)[: self._max_response_bytes]
        return raw.decode("utf-8", errors="replace").strip()

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout, connect=5.0),
            # ⚠️ Не міняти на True: редирект обходить усі перевірки адреси.
            follow_redirects=False,
            transport=self._transport,
        )


def build_transport() -> HttpWebhookTransport:
    """Транспорт зі значень оточення.

    На відміну від решти каналів, тут нема чого перевіряти: вебхук не потребує
    ні токена, ні ключів — усе, що йому треба, приносить сам користувач. Тому
    й `WebhookNotConfiguredError` звідси не летить: єдина причина не мати
    транспорту — вимкнений `WEBHOOK_ENABLED`, і дивиться на нього той, хто
    збирає реєстр (`app/tasks/delivery.py`).
    """
    return HttpWebhookTransport()


# ───────────────────────────── переклад помилок ─────────────────────────────


def _translate(reply: _Reply) -> None:
    """Код відповіді приймача → наше рішення, що з ним робити."""
    status = reply.status
    if 200 <= status < 300:
        return

    short = reply.detail[:200] if reply.detail else "(порожня відповідь)"
    if status in _GONE_CODES:
        raise WebhookGoneError(f"приймач відповів 410 — адреси більше немає: {short}")
    if status == 429:
        raise WebhookRateLimitError(
            _retry_after(reply.retry_after), f"приймач просить зачекати (429): {short}"
        )
    if status in _TEMPORARY_CODES or status >= 500:
        raise WebhookTemporaryError(f"приймач відповів {status}: {short}")
    if 300 <= status < 400:
        raise WebhookRejectedError(
            f"приймач відповів редиректом ({status}), а ми за ними не ходимо: "
            "вкажіть кінцеву адресу вебхука явно"
        )
    raise WebhookRejectedError(f"приймач не прийняв запит ({status}): {short}")


def _retry_after(raw: str | None) -> float:
    """`Retry-After` у секундах, інакше — власне значення.

    Формат із датою (RFC 7231, §7.1.3) не підтримуємо навмисно — те саме
    рішення й з тієї ж причини, що в `app/webpush/transport.py`: парсер
    HTTP-дат коштує дорожче, ніж узяти дефолт і повторити наступним циклом.
    """
    try:
        return max(float(raw or ""), 0.0)
    except ValueError:
        return float(settings.webhook_default_retry_after_seconds)
