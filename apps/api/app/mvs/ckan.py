"""Клієнт CKAN `data.gov.ua`: знайти ресурс потрібного року й скачати ZIP на диск.

🔴 **Чому через CKAN `package_show`, а не по зашитому URL.** У наборі прямо
зараз живуть **три різні ресурси з однаковим іменем `reestrTZ2022` і однаковим
іменем файла `reestrtz2022.zip`** — 12,9 МБ, 21,1 МБ і 90,4 МБ, і робочий лише
останній (§2.5.6 п. 1). Зашитий URL — це лотерея, у якій два з трьох білетів
дають обрізаний файл, і обрізаний він **не помітно**: перші двісті тисяч рядків
розберуться як треба.

Що ще виміряно наживо й що з цього випливає для коду:

* **`format` у ресурсах несумісний сам із собою** — `csv, zip`, `csv zip`,
  `CSV ZIP`, `ZIP`, `.zip` у різних ресурсах одного набору. Фільтрувати за ним
  не можна;
* **порядок ресурсів у відповіді не хронологічний** — 2026 лежить перед 2025.
  «Останній ресурс = найновіший рік» не працює;
* **рік є лише в `name`** (`reestrTZ2021`…`reestrTZ2026`), і в `url` — але в
  `url` 2021 року він пишеться зовсім інакше
  (`tz_opendata_z01012021_po01012022.zip`). Отже ключ пошуку — `name`;
* два ідентифікатори набору (`0ffd8b75-…` і `06779371-…`) — це **один пакет**
  (`id` і `name`), не дзеркало: `package_show` по обох віддає байт у байт
  однакову відповідь. Тому тут один URL, а не «спробувати дзеркало».

**Роки до 2021 не беремо взагалі.** У ресурсі 2020 колонки `VIN` немає в
заголовку — 19 колонок замість 20 (§2.5.6 п. 3), а без VIN рядок нам ні для
чого: зчеплення з оголошеннями йде **тільки** за ним. Це рішення власника
продукту, не технічне обмеження, тому воно стоїть окремою межею `MIN_YEAR`, а
не ховається у фільтрі.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self

import httpx

from app.core.config import settings
from app.mvs.errors import (
    MvsAmbiguousResourceError,
    MvsCatalogError,
    MvsHTTPError,
    MvsResourceNotFoundError,
    MvsTransportError,
)

logger = logging.getLogger(__name__)

#: Шлях `package_show` у CKAN-API. Ідентифікатор набору — у налаштуваннях.
PACKAGE_SHOW_PATH: Final = "/api/3/action/package_show"

#: 🔴 Найраніший рік, який має сенс качати: у 2020 і раніше колонки `VIN` у
#: заголовку немає взагалі (§2.5.6 п. 3), а VIN — єдиний ключ зчеплення.
MIN_YEAR: Final = 2021

#: Як у ресурсах записаний рік: `reestrTZ2021`…`reestrTZ2026`. Регістр у наборі
#: стабільний, але звіряємо однаково приведеними — назви тут уже один раз
#: приїхали в трьох варіантах написання `format`, і з `name` може статися те саме.
RESOURCE_NAME_TEMPLATE: Final = "reestrTZ{year}"

#: Розмір куска при потоковому завантаженні. 1 МБ — компроміс: менше означає
#: більше системних викликів на 50–115 МБ файл, більше не дає нічого.
DOWNLOAD_CHUNK_BYTES: Final = 1024 * 1024


@dataclass(frozen=True, slots=True)
class RegistryResource:
    """Ресурс набору за один рік — те, що потрібно, щоб його скачати й датувати.

    `modified_at` тут головніше, ніж здається: панель мусить уміти сказати, **на
    яку дату** дані, і не обіцяти «актуально на сьогодні». §2.5.6, межа 6:
    ресурс 2026 мав `last_modified` 01.09.2026 на момент виміру 12.09.2026,
    тобто лаг **щонайменше 11 днів** від реальної реєстраційної дії.
    """

    resource_id: str
    year: int
    url: str
    #: `last_modified` ресурсу з CKAN, у UTC. `None` — поле відсутнє або
    #: нерозбірне; тоді свіжість доведеться брати з часу імпорту.
    modified_at: datetime | None
    #: Заявлений розмір у байтах; `None`, якщо CKAN його не дав.
    size: int | None


def _parse_modified(value: Any) -> datetime | None:
    """`last_modified` CKAN → aware `datetime` у UTC.

    CKAN віддає наївний ISO без пояса (`2026-09-01T11:02:10.508375`) — трактуємо
    як UTC, бо саме так CKAN його й пише. Нерозбірне значення не є причиною
    валити імпорт: свіжість тоді просто невідома, і про це чесно скаже `None`.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        logger.warning("Набір МВС: не розібрати last_modified ресурсу: %r", value)
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def select_resource(payload: dict[str, Any], year: int) -> RegistryResource:
    """Вибрати з відповіді `package_show` ресурс за рік — однозначно.

    🔴 **Правило вибору при кількох збігах: найбільший `size`.** Це не
    евристика «мабуть новіший», а прямий висновок виміру: три ресурси
    `reestrTZ2022` — 12,9 / 21,1 / 90,4 МБ, і робочий (повний рік) саме
    найбільший, решта — обрізані вивантаження, які хтось залив і не прибрав
    (§2.5.6 п. 1). Повний рік фізично не може бути меншим за свій обрізок.

    ⚠️ Свідомо **не** «найновіший `last_modified`»: у трійці 2022 дати лежать
    так, що найсвіжіший — це 90,4 МБ, і правило дало б ту саму відповідь, але
    воно тримається на випадковості. Розмір — на властивості даних.

    Якщо CKAN не дав розміру жодному з кандидатів, вибрати неможливо, і тоді
    краще `MvsAmbiguousResourceError`, ніж монетка: перший-ліпший з трьох дає
    66 % шансу тихо залити обрізаний рік.
    """
    if year < MIN_YEAR:
        raise MvsCatalogError(
            f"Рік {year} не імпортується: до {MIN_YEAR} у наборі немає колонки VIN "
            "(§2.5.6 п. 3), а VIN — єдиний ключ зчеплення"
        )

    result = payload.get("result")
    if not isinstance(result, dict):
        raise MvsCatalogError("Відповідь package_show без об'єкта `result`")
    resources = result.get("resources")
    if not isinstance(resources, list):
        raise MvsCatalogError("Відповідь package_show без списку `resources`")

    wanted = RESOURCE_NAME_TEMPLATE.format(year=year).casefold()
    candidates: list[RegistryResource] = []
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or name.strip().casefold() != wanted:
            continue
        url = entry.get("url")
        resource_id = entry.get("id")
        if not isinstance(url, str) or not isinstance(resource_id, str):
            continue
        size = entry.get("size")
        candidates.append(
            RegistryResource(
                resource_id=resource_id,
                year=year,
                url=url,
                modified_at=_parse_modified(entry.get("last_modified")),
                size=size if isinstance(size, int) else None,
            )
        )

    if not candidates:
        raise MvsResourceNotFoundError(year)
    if len(candidates) == 1:
        return candidates[0]

    sized = [resource for resource in candidates if resource.size is not None]
    if not sized:
        raise MvsAmbiguousResourceError(
            f"На {year} рік у наборі {len(candidates)} ресурсів і ні в одного немає "
            "`size` — вибрати повний неможливо, потрібен явний resource_id"
        )
    chosen = max(sized, key=lambda resource: resource.size or 0)
    logger.warning(
        "Набір МВС: на %s рік знайдено %s ресурсів, узято найбільший — %s (%s Б)",
        year,
        len(candidates),
        chosen.resource_id,
        chosen.size,
    )
    return chosen


class CkanClient:
    """Мінімальний клієнт CKAN: `package_show` і потокове завантаження ресурсу.

    Форма навмисно та сама, що в `AutoRiaClient` і `OlxClient`: усі знаки
    дефолтяться в `None` і падають у `settings`, а `transport` існує рівно для
    того, щоб тести підставили `httpx.MockTransport` і **жоден тест не пішов у
    чужий продакшн**.

    Ретраїв тут немає, і це рішення, а не недогляд. Місячний імпорт не
    інтерактивний: якщо `data.gov.ua` не віддав файл зараз, наступна спроба
    буде за розкладом, а не через дві секунди. Ретрай на 115-мегабайтному
    завантаженні коштує ще 115 МБ трафіку й ховає проблему замість того, щоб
    показати її в логах.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        package_id: str | None = None,
        timeout: float | None = None,
        user_agent: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._package_id = package_id or settings.mvs_package_id
        self._client = httpx.AsyncClient(
            base_url=base_url or settings.mvs_base_url,
            timeout=httpx.Timeout(
                settings.mvs_timeout_seconds if timeout is None else timeout,
                connect=10.0,
            ),
            follow_redirects=True,
            headers={"User-Agent": user_agent or settings.mvs_user_agent},
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def package_show(self) -> dict[str, Any]:
        """Відповідь `package_show` для набору МВС — як є, розібрана з JSON."""
        try:
            response = await self._client.get(PACKAGE_SHOW_PATH, params={"id": self._package_id})
        except httpx.HTTPError as exc:  # таймаут, DNS, обрив
            raise MvsTransportError(f"CKAN недосяжний: {exc}") from exc
        if response.status_code != httpx.codes.OK:
            raise MvsHTTPError(response.status_code, f"CKAN віддав {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise MvsCatalogError(f"CKAN віддав не JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise MvsCatalogError("CKAN віддав JSON, але не об'єкт")
        if payload.get("success") is not True:
            raise MvsCatalogError("CKAN віддав success != true")
        return payload

    async def find_resource(self, year: int) -> RegistryResource:
        """Знайти ресурс за рік: `package_show` плюс правило вибору."""
        return select_resource(await self.package_show(), year)

    @asynccontextmanager
    async def download(self, resource: RegistryResource) -> AsyncIterator[Path]:
        """Скачати ZIP ресурсу **у тимчасовий файл** і віддати шлях до нього.

        🔴 **У файл, а не в пам'ять.** ZIP — 49–114 МБ на рік (§2.5.6 п. 3), і
        `response.content` тримав би його весь у RSS воркера **на додачу** до
        того, що далі робить `zipfile`. Тут же в пам'яті живе один кусок на
        мегабайт, а `zipfile` потім читає файл із диска зі своїм власним
        буфером — тобто пікова пам'ять не залежить від розміру року.

        Контекстний менеджер, щоб тимчасовий файл прибирався **завжди**, у тому
        числі коли парсер упав посеред читання на незнайомому заголовку. Інакше
        кожен невдалий місячний прохід лишав би сотню мегабайт у `/tmp`, і
        побачили б це лише коли диск скінчиться.
        """
        directory = Path(tempfile.mkdtemp(prefix="mvs-registry-"))
        archive = directory / f"reestrtz{resource.year}.zip"
        try:
            downloaded = 0
            try:
                async with self._client.stream("GET", resource.url) as response:
                    if response.status_code != httpx.codes.OK:
                        raise MvsHTTPError(
                            response.status_code,
                            f"Завантаження ресурсу {resource.resource_id} "
                            f"віддало {response.status_code}",
                        )
                    with archive.open("wb") as sink:
                        async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_BYTES):
                            sink.write(chunk)
                            downloaded += len(chunk)
            except httpx.HTTPError as exc:
                raise MvsTransportError(
                    f"Обрив завантаження ресурсу {resource.resource_id}: {exc}"
                ) from exc
            logger.info(
                "Набір МВС: ресурс %s за %s рік завантажено, %s Б (заявлено %s)",
                resource.resource_id,
                resource.year,
                downloaded,
                resource.size,
            )
            yield archive
        finally:
            shutil.rmtree(directory, ignore_errors=True)
