"""Завантаження картинок оголошень із CDN OLX.

Окремий клієнт, а не `OlxClient`: фото лежать не на API-хості, а на
`ireland.apollo.olxcdn.com`, у них інший розмір відповіді, інший формат помилок
і зовсім інша прийнятна частота. Ввічливість при цьому та сама.

**Розмір просимо маленький.** `link` із API — це шаблон `…;s={width}x{height}`,
і CDN ресайзить під будь-які значення, **зберігаючи пропорції** (перевірено
наживо: `s=200x200` на фото 4:3 віддає 200×150, без полів). Для перцептивного
хеша, який усе одно стискає картинку до 9×8, різниці між 200 і 1000 немає, а
трафік відрізняється на порядок: 8.6 КБ проти 78 КБ на тому самому фото.
Оскільки поля не додаються, однорідних смуг у хеші теж не буде — а вони
злипали б різні картинки в один хеш.

**Чотири рубежі ввічливості.** Таймаут, мінімальна пауза між запитами
(тримається на рівні клієнта, тож паралельні виклики не подвоюють частоту),
стеля одночасних завантажень і жорсткий ліміт на розмір відповіді. Останній —
не мікрооптимізація: без нього одна помилково велика відповідь з'їла б пам'ять
воркера, а `Content-Length` від чужого сервера — це обіцянка, а не факт, тому
тіло читається потоком і обривається на перевищенні.

**Помилки поділені на дві купи.** `PhotoUnavailableError` — картинки немає й не
буде (404/410/битий файл): пробувати вдруге немає сенсу. `PhotoFetchError` —
мережа, 5xx, таймаут: спробуємо наступного проходу. Задача хешування рахує
спроби саме тому, що друга купа не має крутитися вічно.
"""

from __future__ import annotations

import asyncio
import logging
from types import TracebackType
from typing import Final, Self

import httpx

from app.core.config import settings
from app.olx.tls import build_ssl_context

logger = logging.getLogger(__name__)

#: Плейсхолдери, які OLX лишає в `photos[].link` (§8.4).
_WIDTH_PLACEHOLDER: Final = "{width}"
_HEIGHT_PLACEHOLDER: Final = "{height}"


class PhotoFetchError(Exception):
    """Тимчасова невдача: мережа, таймаут, 5xx. Спробуємо ще раз пізніше."""


class PhotoUnavailableError(PhotoFetchError):
    """Остаточна невдача: 404/410/занадто велика відповідь. Другий раз не йдемо."""


def render_photo_url(template: str, *, width: int, height: int) -> str:
    """Шаблон із `listing_photos.url` → готове посилання потрібного розміру.

    Дублює `OfferPhoto.url()` навмисно: там на вході модель відповіді OLX, тут —
    рядок із нашої таблиці, і тягнути одне заради іншого означало б розбирати
    рядок назад у модель.
    """
    return template.replace(_WIDTH_PLACEHOLDER, str(width)).replace(
        _HEIGHT_PLACEHOLDER, str(height)
    )


class PhotoFetcher:
    """Клієнт до CDN OLX: віддає байти картинки й нічого більше.

    Використовувати як контекстний менеджер:

    ```python
    async with PhotoFetcher() as photos:
        data = await photos.fetch(template)
    ```
    """

    def __init__(
        self,
        *,
        timeout: float | None = None,
        min_request_interval: float | None = None,
        max_bytes: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._min_request_interval = (
            settings.photo_min_request_interval_seconds
            if min_request_interval is None
            else min_request_interval
        )
        self._max_bytes = settings.photo_max_bytes if max_bytes is None else max_bytes
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._client = httpx.AsyncClient(
            # Той самий TLS-контекст без ALPN, що й для API: CDN стоїть за тим
            # самим CloudFront, і платити 403-ю за перевірку тут не хочеться.
            verify=build_ssl_context(),
            http2=False,
            timeout=httpx.Timeout(
                settings.photo_timeout_seconds if timeout is None else timeout, connect=5.0
            ),
            follow_redirects=True,
            headers={
                "User-Agent": settings.olx_user_agent,
                "Accept": "image/avif,image/webp,image/jpeg,image/*;q=0.8",
            },
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, template: str, *, size: int | None = None) -> bytes:
        """Завантажити картинку за шаблоном посилання.

        Тіло читається потоком і обривається, щойно перевалить за стелю: чужий
        сервер не зобов'язаний бути чесним ні в `Content-Length`, ні в розмірі.
        """
        side = size if size is not None else settings.photo_hash_size
        url = render_photo_url(template, width=side, height=side)
        await self._throttle()
        try:
            async with self._client.stream("GET", url) as response:
                if response.status_code in (httpx.codes.NOT_FOUND, httpx.codes.GONE):
                    raise PhotoUnavailableError(f"{response.status_code} на {url}")
                if not response.is_success:
                    raise PhotoFetchError(f"{response.status_code} на {url}")
                return await self._read_capped(response, url)
        except httpx.HTTPError as exc:
            raise PhotoFetchError(f"{type(exc).__name__} на {url}: {exc}") from exc

    async def _read_capped(self, response: httpx.Response, url: str) -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_bytes:
                raise PhotoUnavailableError(
                    f"картинка більша за {self._max_bytes} байтів — не читаю: {url}"
                )
            chunks.append(chunk)
        return b"".join(chunks)

    async def _throttle(self) -> None:
        """Витримати мінімальну паузу між запитами цього клієнта.

        Лок утримується й на час сну — так само, як у `OlxClient._throttle`:
        інакше десять корутин одночасно вирішили б, що чекати вже не треба.
        """
        if self._min_request_interval <= 0:
            return
        async with self._lock:
            if self._last_request_at is not None:
                elapsed = asyncio.get_running_loop().time() - self._last_request_at
                remaining = self._min_request_interval - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._last_request_at = asyncio.get_running_loop().time()
