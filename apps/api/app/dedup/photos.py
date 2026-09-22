"""Прохід хешування: фото без `phash` → картинка з CDN → число в базі.

Окремий прохід, а не хвіст опитування, і це принципово. Опитування фільтра має
вкластися в секунди — воно тримає лок на фільтр і слот запиту до OLX, а
користувач чекає сповіщення. Завантажити двадцять картинок означало б додати до
кожного проходу десяток секунд заради ознаки, яка все одно знадобиться
**наступного разу**. Тому хешування відстає від опитування — і це нормальний
режим роботи, а не тимчасова вада: рішення про дублікат приймається за тим, що
відомо зараз (`app/dedup/detector.py`).

**Бюджет на прохід.** Одна задача бере `PHOTO_HASH_BATCH_SIZE` фото й на цьому
зупиняється. Стеля потрібна не заради пам'яті, а заради частоти: 200 фото при
паузі 0.25 с — це хвилина роботи, після якої воркер вільний для опитувань.

**Битий файл — не привід валити прохід.** Кожне фото обробляється окремо;
невдача пишеться в `phash_error` і збільшує `phash_attempts`. Остаточні
відмови (404, 410, битий JPEG) одразу вичерпують лічильник — повторювати
відповідь «такої картинки немає» немає сенсу. Тимчасові (таймаут, 5xx) лишають
фото в черзі до `PHOTO_HASH_MAX_ATTEMPTS` спроб.

**Хешування рахується в тому ж циклі.** Декодування картинки 200×150 і
зменшення до 9×8 — це одиниці мілісекунд; на пачці з 200 фото це пів секунди
проти хвилини очікування мережі. Виносити таке в потоки означало б платити за
перемикання контексту більше, ніж економити.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.dedup.fetcher import PhotoFetcher, PhotoFetchError, PhotoUnavailableError
from app.dedup.hashing import ImageHashError, dhash, to_signed
from app.models import ListingPhoto

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class HashingReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery."""

    #: Скільки фото взяли в роботу.
    taken: int = 0
    #: Скільки хешів записано.
    hashed: int = 0
    #: Скільки не вдалося, але спробуємо ще.
    failed: int = 0
    #: Скільки визнано остаточно недоступними (більше не пробуємо).
    gave_up: int = 0
    #: Оголошення, у яких з'явився хоч один новий хеш, — їх варто перевірити
    #: на дублікати ще раз: ознака, якої бракувало, щойно з'явилася.
    listing_ids: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {**asdict(self), "listing_ids": len(self.listing_ids)}


@dataclass(frozen=True, slots=True)
class _Result:
    photo_id: int
    listing_id: int
    phash: int | None
    error: str | None
    #: Повторювати немає сенсу — одразу вичерпуємо лічильник спроб.
    permanent: bool = False


class PhotoHasher:
    """Один прохід хешування фотографій."""

    def __init__(self, session: AsyncSession, fetcher: PhotoFetcher) -> None:
        self._session = session
        self._fetcher = fetcher
        self._semaphore = asyncio.Semaphore(max(1, settings.photo_hash_concurrency))

    async def run(self, *, limit: int | None = None) -> HashingReport:
        batch = limit if limit is not None else settings.photo_hash_batch_size
        rows = list(await self._session.execute(pending_photos(limit=batch)))
        if not rows:
            return HashingReport()

        results = await asyncio.gather(
            *(self._hash_one(row.id, row.listing_id, row.url) for row in rows)
        )
        report = await self._store(results)
        logger.info(
            "Хешування фото: взято=%s, пораховано=%s, невдало=%s, здалися=%s",
            report.taken,
            report.hashed,
            report.failed,
            report.gave_up,
        )
        return report

    async def _hash_one(self, photo_id: int, listing_id: int, url: str) -> _Result:
        """Одне фото: завантажити, порахувати хеш, повернути результат.

        Винятків назовні не кидає навмисно — прохід має пережити будь-яке
        окреме фото.
        """
        async with self._semaphore:
            try:
                data = await self._fetcher.fetch(url)
            except PhotoUnavailableError as exc:
                return _Result(photo_id, listing_id, None, str(exc), permanent=True)
            except PhotoFetchError as exc:
                return _Result(photo_id, listing_id, None, str(exc))
        try:
            value = dhash(data)
        except ImageHashError as exc:
            # Байти приїхали, але це не картинка. Другий раз буде те саме.
            return _Result(photo_id, listing_id, None, str(exc), permanent=True)
        return _Result(photo_id, listing_id, to_signed(value), None)

    async def _store(self, results: list[_Result]) -> HashingReport:
        """Записати результати пачки: хеші окремо, невдачі окремо."""
        report = HashingReport(taken=len(results))
        hashed = [item for item in results if item.phash is not None]
        failed = [item for item in results if item.phash is None]

        if hashed:
            await self._session.execute(
                update(ListingPhoto),
                [
                    {"id": item.photo_id, "phash": item.phash, "phash_error": None}
                    for item in hashed
                ],
            )
            report.hashed = len(hashed)
            report.listing_ids = sorted({item.listing_id for item in hashed})

        if failed:
            await self._remember_failures(failed)
            report.gave_up = sum(item.permanent for item in failed)
            report.failed = len(failed) - report.gave_up
            for item in failed:
                logger.debug("Фото %s не похешоване: %s", item.photo_id, item.error)

        await self._session.commit()
        return report

    async def _remember_failures(self, failed: list[_Result]) -> None:
        """Записати причину невдачі й посунути лічильник спроб.

        Остаточні відмови й тимчасові розділені навмисно: перші вичерпують
        лічильник одразу, другі додають одиницю. Приріст доводиться робити
        окремим запитом — executemany не вміє посилатися на поточне значення
        колонки, а executemany з різними причинами помилки в один запит не
        складається з приростом.
        """
        permanent = [item for item in failed if item.permanent]
        retryable = [item for item in failed if not item.permanent]
        if permanent:
            await self._session.execute(
                update(ListingPhoto),
                [
                    {
                        "id": item.photo_id,
                        "phash_attempts": settings.photo_hash_max_attempts,
                        "phash_error": _clip_error(item.error),
                    }
                    for item in permanent
                ],
            )
        if retryable:
            await self._session.execute(
                update(ListingPhoto),
                [
                    {"id": item.photo_id, "phash_error": _clip_error(item.error)}
                    for item in retryable
                ],
            )
            await self._session.execute(
                update(ListingPhoto)
                .where(ListingPhoto.id.in_([item.photo_id for item in retryable]))
                .values(phash_attempts=ListingPhoto.phash_attempts + 1)
            )


def _clip_error(error: str | None) -> str:
    """Причина невдачі під довжину, у якій її ще можна прочитати очима."""
    return (error or "невідома помилка")[:500]


def pending_photos(*, limit: int) -> Select[tuple[int, int, str]]:
    """Фото, яким ще потрібен хеш: найсвіжіші згори.

    Свіжі згори тому, що дедуплікація потрібна для щойно знайдених оголошень —
    хеш до фотографії трирічної давнини нікому не змінить сповіщення сьогодні.
    Умову покриває частковий індекс `ix_listing_photos_unhashed`.

    ⚠️ **Джерела черга не розрізняє — і після приходу AUTO.RIA це лишилось
    правильним.** Хеш сам по собі міжджерельний: `dhash` рахується з байтів
    картинки, а не з того, хто її віддав, і порівнювати хеші фото з різних
    сайтів дедуплікація все одно не буде (`app/dedup/detector.py`). Побоювання,
    що записане тут раніше, — нібито `PhotoFetcher` знає рівно шаблон OLX і
    рядки AUTO.RIA «завантажувати буде нічим», — перевіркою коду не
    підтвердилось (задача #979): `render_photo_url` це чиста заміна підрядків,
    URL без плейсхолдерів іде на CDN незміненим, а обмеження за хостом немає ні
    в клієнті, ні в TLS-контексті. Рядки `cdn*.riastatic.com` качаються звідси
    тим самим кодом, що й OLX.

    🔴 **Що справді відрізняється — розмір відповіді.** `;s={width}x{height}`
    в OLX просить у CDN маленьку копію (~8.6 КБ), а посилання AUTO.RIA несе
    **оригінал**: плейсхолдерів у ньому немає, тож `photo_hash_size` на нього
    не діє. Для самого хеша це байдуже (`dhash` усе одно стискає до 9×8), але
    фото, більше за `photo_max_bytes`, ловить `PhotoUnavailableError` — тобто
    **остаточну** відмову з першої спроби, без ретраїв. Якщо такі відмови
    почнуть з'являтися в `phash_error`, розвилка та сама, що й була: звузити
    чергу джерелом, навчити фетчер шаблону за джерелом — або просто підняти
    стелю для не-OLX рядків.
    """
    return (
        select(ListingPhoto.id, ListingPhoto.listing_id, ListingPhoto.url)
        .where(
            ListingPhoto.phash.is_(None),
            ListingPhoto.phash_attempts < settings.photo_hash_max_attempts,
        )
        .order_by(ListingPhoto.id.desc())
        .limit(limit)
    )
