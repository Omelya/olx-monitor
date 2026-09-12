"""CKAN `package_show` і качання ресурсу у файл.

Дві операції, і рівно тому цей клієнт такий маленький: **знайти URL** і
**завантажити**. Порталу `data.gov.ua` ми не опитуємо ні часто, ні паралельно,
тож ні власного темпу запитів, ні ретраїв із бекофом тут немає — на відміну від
`app/olx/client.py` і `app/autoria/client.py`, які ходять у чужий продакшн
десятки разів на хвилину. Один похід на добу за файлом — це не навантаження.

🔴 URL ресурсу не зашивається — його питають у CKAN
───────────────────────────────────────────────────
§2.5.6 п. 1 виміряла, чому: у наборі МВС **три різні ресурси мали однакову
назву `reestrTZ2022` і однакове ім'я файла `reestrtz2022.zip`**, різнились
лише `resource_id` і розміром (12,9 / 21,1 / 90,4 МБ — робочий останній).
Вибір «за ім'ям файла» там дає робочий результат випадково.

⚠️ Той самий капкан підтвердився наживо й для реєстру розшуку, і він гірший:
на порталі **два різні набори** з однаковою назвою «Інформація про транспортні
засоби, що перебувають у розшуку…» і однаковим ім'ям файла `CarsWanted.json` —
один від **Нацполіції** (`2cd12755-…`, оновлений сьогодні), другий від **МВС**
(`9b0e87e0-…`, останнє оновлення ресурсу — квітень). Пошук за назвою віддає
обидва, і той, що першим, — не той, який потрібен. Тому набір задається
**ідентифікатором** (`settings.carswanted_dataset_id`), а не пошуком, а ресурс
у ньому шукається за `id`, якщо він заданий, і лише в останню чергу — за ім'ям
файла. Нахилити вибір на стухлий набір — це показувати вердикт за квітневими
даними, не знаючи про це.

Чому завантаження — у файл, а не в пам'ять
──────────────────────────────────────────
`CarsWanted.json` — 35 МБ, і сам по собі він у пам'яті вміщується. Але
`json.loads` тримає одночасно **і** текст, і розібране дерево з 79 365
словників, і це вже сотні мегабайтів на воркері, який поруч робить свою
роботу. Качання шматками у `NamedTemporaryFile` коштує один прохід по диску й
знімає питання зовсім; заразом воно дає імпортеру головну гарантію —
**обірваний посеред качання файл ніколи не доходить до бази**, бо парсинг
починається тільки після того, як тіло дочитане до кінця (§2.5.5, вимога 5).
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx

from app.core.config import settings
from app.datagovua.errors import DataGovUaError, ResourceNotFoundError

logger = logging.getLogger(__name__)

#: Розмір шматка качання. 1 МіБ — компроміс без драми: дрібніший шматок додає
#: системних викликів на 35-мегабайтному файлі, більший нічого не пришвидшує.
_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class CkanResource:
    """Ресурс набору — рівно ті поля, якими користується імпортер."""

    id: str
    name: str
    url: str
    #: `last_modified` ресурсу, як його віддав портал (ISO-рядок або `None`).
    #: Не парситься в `datetime` навмисно: ми його лише логуємо й кладемо у
    #: звіт, а форму дати портал не гарантує.
    last_modified: str | None


class DataGovUaClient:
    """Похід у CKAN за URL ресурсу й качання цього ресурсу у файл."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        download_timeout: float | None = None,
        user_agent: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._download_timeout = (
            settings.datagovua_download_timeout_seconds
            if download_timeout is None
            else download_timeout
        )
        self._client = httpx.AsyncClient(
            base_url=base_url or settings.datagovua_base_url,
            timeout=httpx.Timeout(
                settings.datagovua_timeout_seconds if timeout is None else timeout,
                connect=5.0,
            ),
            follow_redirects=True,
            headers={
                # ⚠️ Власний UA, не підміна під браузер (§12.1). Портал
                # відкритих даних віддає 200 і без жодного UA, але приходити
                # до державного джерела анонімним натовпом — не наш стиль.
                "User-Agent": user_agent or settings.datagovua_user_agent,
                "Accept": "application/json",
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

    async def package_show(self, dataset_id: str) -> Mapping[str, Any]:
        """Метадані набору за його `id` або `name` (CKAN приймає обидва)."""
        try:
            response = await self._client.get(
                "/api/3/action/package_show", params={"id": dataset_id}
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise DataGovUaError(f"CKAN package_show({dataset_id}) не відповів: {exc}") from exc
        except ValueError as exc:
            raise DataGovUaError(f"CKAN package_show({dataset_id}) віддав не JSON: {exc}") from exc

        # CKAN відповідає 200 навіть на логічну помилку, а факт невдачі кладе
        # у `success`. Перевіряти треба саме його, а не лише код відповіді.
        if not payload.get("success"):
            raise DataGovUaError(
                f"CKAN package_show({dataset_id}) повернув success=false: {payload.get('error')}"
            )

        result = payload.get("result")
        if not isinstance(result, dict):
            raise DataGovUaError(f"CKAN package_show({dataset_id}): у відповіді немає result")

        return result

    async def find_resource(
        self,
        dataset_id: str,
        *,
        resource_id: str | None = None,
        file_name: str | None = None,
    ) -> CkanResource:
        """Знайти ресурс у наборі — спершу за `id`, і лише потім за ім'ям файла.

        🔴 Порядок саме такий і він важливий. `resource_id` — єдиний спосіб
        сказати «цей файл, а не однойменний сусід»; ім'я файла — запасний шлях
        на випадок, коли ресурс перестворили з новим `id` (портал так робить).
        Якщо задані обидва й за `id` нічого немає, ми **не** мовчки падаємо на
        ім'я: спершу пишемо в лог, що зчеплення за `id` розірвалося, — інакше
        підміна ресурсу лишиться непоміченою назавжди.
        """
        package = await self.package_show(dataset_id)
        resources = package.get("resources")
        if not isinstance(resources, list) or not resources:
            raise ResourceNotFoundError(f"у наборі {dataset_id} немає жодного ресурсу")

        by_id = [r for r in resources if isinstance(r, dict) and r.get("id") == resource_id]
        if resource_id and not by_id:
            logger.warning(
                "ресурс %s не знайдено в наборі %s; є: %s",
                resource_id,
                dataset_id,
                [r.get("id") for r in resources if isinstance(r, dict)],
            )

        matched = by_id
        if not matched and file_name:
            wanted = file_name.casefold()
            matched = [
                r
                for r in resources
                if isinstance(r, dict)
                and (
                    str(r.get("name") or "").casefold() == wanted
                    or str(r.get("url") or "").rsplit("/", 1)[-1].casefold() == wanted
                )
            ]

        if not matched:
            raise ResourceNotFoundError(
                f"у наборі {dataset_id} немає ресурсу "
                f"(id={resource_id!r}, файл={file_name!r}); "
                f"є: {[r.get('name') for r in resources if isinstance(r, dict)]}"
            )

        # ⚠️ Кілька збігів за ім'ям — це рівно той випадок із §2.5.6 п. 1.
        # Беремо перший, але голосно: мовчазний вибір із трьох однойменних
        # файлів різного розміру вже одного разу вивів би на 12,9 МБ замість
        # 90,4 МБ, і ніхто б не дізнався.
        if len(matched) > 1:
            logger.warning(
                "у наборі %s кілька ресурсів з іменем %r: %s — беремо перший",
                dataset_id,
                file_name,
                [r.get("id") for r in matched],
            )

        chosen = matched[0]
        url = chosen.get("url")
        if not isinstance(url, str) or not url:
            raise ResourceNotFoundError(f"ресурс {chosen.get('id')} набору {dataset_id} без URL")

        return CkanResource(
            id=str(chosen.get("id") or ""),
            name=str(chosen.get("name") or ""),
            url=url,
            last_modified=(
                str(chosen["last_modified"]) if chosen.get("last_modified") is not None else None
            ),
        )

    @asynccontextmanager
    async def download(self, url: str, *, suffix: str = ".json") -> AsyncIterator[Path]:
        """Завантажити ресурс у тимчасовий файл; файл живе до виходу з блоку.

        🔴 Контекстний менеджер, а не «поверни шлях»: 35 МБ, забуті в `/tmp`
        після кожної невдачі, за місяць з'їдають диск воркера. Видалення
        стоїть у `finally`, тобто відбувається й тоді, коли тіло блоку
        впало, — а впасти воно може на розборі JSON чи на записі в базу.

        Жодного `yield` посеред качання: шлях віддається лише після того, як
        тіло дочитане повністю. Обірване з'єднання тут — це виняток, а не
        коротший файл, який імпортер прийме за правду й заллє в базу замість
        79 тисяч записів триста (§2.5.5, вимога 5).
        """
        # `mkstemp` віддає вже відкритий дескриптор — ним і пишемо. Закрити
        # його, щоб одразу відкрити той самий файл наново, означало б зайвий
        # блокуючий `open()` у корутині рівно заради того, щоб отримати те, що
        # вже є на руках.
        handle, raw_path = tempfile.mkstemp(prefix="datagovua-", suffix=suffix)
        path = Path(raw_path)
        try:
            downloaded = 0
            try:
                async with self._client.stream(
                    "GET", url, timeout=httpx.Timeout(self._download_timeout, connect=5.0)
                ) as response:
                    response.raise_for_status()
                    # ⚠️ Запис на диск — блокуючий, тому в потік. Шматків тут
                    # 35 штук по мегабайту, і кожен затримував би цикл подій
                    # рівно на час запису; воркер у цей час обслуговує решту
                    # задач. Та сама причина, що й у `app/mail/transport.py`.
                    async for chunk in response.aiter_bytes(_CHUNK_BYTES):
                        await asyncio.to_thread(os.write, handle, chunk)
                        downloaded += len(chunk)
            except httpx.HTTPError as exc:
                raise DataGovUaError(f"не вдалося завантажити {url}: {exc}") from exc
            finally:
                # Закривається в будь-якому разі — і на успіху, і на обриві.
                # Інакше дескриптор тік би з кожної невдалої спроби.
                os.close(handle)

            logger.info("завантажено %s (%d байт)", url, downloaded)
            yield path
        finally:
            await asyncio.to_thread(path.unlink, True)
