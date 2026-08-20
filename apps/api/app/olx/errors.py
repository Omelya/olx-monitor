"""Винятки клієнта до OLX.

Ієрархія побудована навколо одного питання: **що робити далі**.

* `OlxBlockedError` (403) — нас ріже WAF. Це не «щось пішло не так», а окремий
  сигнал: HTTP/2-фінгерпринт, IP або частота (`docs/olx-api/README.md`, §2.1).
  Повторювати запит немає сенсу — треба, щоб людина побачила це в логах.
* `OlxRateLimitError` (429) — надто часто; клієнт уже спробував повторити.
* `OlxServerError` (5xx) / `OlxTransportError` (мережа, таймаут) — тимчасове,
  ретраї вичерпані, наступний цикл опитування має шанс.
* `OlxBadRequestError` (400) — помилка в параметрах запиту; єдиний відомий
  випадок, коли OLX справді валідує ввід (неіснуюча категорія, `offset` > 1000).
* `OfferGoneError` (410) / `OfferNotFoundError` (404) — не «помилки», а два
  **різні стани оголошення**: 410 означає «було і зникло», 404 — «id ніколи не
  резолвився». Хвиля 3 будує на цій різниці трекінг стану, тому вони й окремі.
* `OlxLinkError` і підкласи — окрема гілка: це помилки **вводу людини**, а не
  спілкування з OLX. Мережі за ними немає взагалі (`links.py`), і HTTP-шар
  перетворює їх на 422 з машиночитним `code`.

⚠️ Тіло 410-відповіді — `[]`, а не об'єкт з помилкою (§7). Тому текст помилки
дістає `error_detail()` нижче, а не наївний `response.json()["error"]["detail"]`,
який на списку впав би з `TypeError`.
"""

from __future__ import annotations

from typing import Any

import httpx

#: Скільки символів тіла лишати в повідомленні винятку. Відповідь може бути
#: у кілька сотень КБ — у лог такого не треба, а перших рядків вистачає, щоб
#: зрозуміти, чи це JSON з помилкою, чи HTML-заглушка CloudFront.
_BODY_EXCERPT_LIMIT = 300


def error_detail(payload: Any) -> str | None:
    """Витягти `error.detail` з тіла, яке може бути будь-чим.

    OLX віддає помилки то як `{"error": {"detail": "..."}}`, то як `[]` (410),
    то як HTML CloudFront (403). Тут — єдине місце, яке це розгрібає.
    """
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    detail = error.get("detail") or error.get("title")
    return str(detail) if detail is not None else None


class OlxError(Exception):
    """База всіх помилок клієнта до OLX."""


class OlxLinkError(OlxError):
    """Рядок не вдалося розібрати в id оголошення OLX.

    Підкласи розрізняють **причини**, і це не педантизм: людина, яка вставила
    посилання зі сторінки пошуку, і людина, яка вставила польський OLX,
    зробили різні помилки, і виправляти їх треба по-різному. Одне спільне
    «невірне посилання» на всі випадки — саме та тиха відмова, з якою в цьому
    репозиторії борються скрізь (README, розділ про `filter_enum_*`).

    `code` іде в машиночитний `code` конверта помилок (`app/core/errors.py`),
    `message` — текст для людини; HTTP-шар перетворює це на 422.
    """

    #: Машиночитний код у конверті помилки. Стабільний — на нього можна
    #: робити switch на фронтенді.
    code = "olx_link_invalid"
    message = "Не вдалося розпізнати посилання на оголошення OLX"

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.message
        super().__init__(self.message)


class OlxLinkEmptyError(OlxLinkError):
    """Порожній рядок (або самі пробіли) — вставляти забули."""

    code = "olx_link_empty"
    message = "Посилання порожнє"


class OlxLinkForeignHostError(OlxLinkError):
    """Не-OLX хост узагалі: youtube.com, ria.com, будь-що інше."""

    code = "olx_link_not_olx"
    message = "Це посилання не на OLX"


class OlxLinkForeignCountryError(OlxLinkError):
    """OLX іншої країни: `olx.pl`, `olx.ro`, `olx.kz`…

    Чому це окрема помилка, а не «просто чужий хост»: код в URL розібрався б
    і тут, бо схема кодування в усіх OLX однакова. Мовчки декодувати польське
    посилання й піти з тим id в український API означає створити стеження за
    **випадковим чужим оголошенням** — id-простори в країн різні й ніяк не
    пов'язані. Тому відмовляємо голосно.
    """

    code = "olx_link_foreign_country"
    message = "Це посилання на OLX іншої країни; ми стежимо лише за olx.ua"


class OlxLinkNotAnOfferError(OlxLinkError):
    """Посилання на olx.ua, але без сегмента `ID…` — не оголошення.

    Найчастіша помилка людини: скопійована адреса сторінки видачі, категорії
    чи профілю продавця замість адреси самого оголошення.
    """

    code = "olx_link_not_an_offer"
    message = (
        "Це посилання на сторінку пошуку або категорії, а не на оголошення. "
        "Відкрийте оголошення й скопіюйте адресу з нього."
    )


class OlxLinkBadCodeError(OlxLinkError):
    """Сегмент `ID…` є, але код у ньому не декодується у валідний id.

    Символ поза алфавітом, або результат <= 0, або більший за `bigint`
    (`olx_id` у БД — саме `bigint`).
    """

    code = "olx_link_bad_code"
    message = "Код оголошення в посиланні некоректний"


class OlxParseError(OlxError):
    """Відповідь не схожа на те, що ми вміємо розбирати.

    API неофіційне й може змінитися без попередження, тому такий виняток —
    це привід для алерту, а не для мовчазного `except: pass`.
    """


class OlxTransportError(OlxError):
    """Мережа не дала відповіді: таймаут, обрив, DNS. Ретраї вже вичерпані."""


class OlxHTTPError(OlxError):
    """Відповідь прийшла, але з незадовільним статусом."""

    def __init__(self, response: httpx.Response, message: str | None = None) -> None:
        self.status_code = response.status_code
        try:
            self.url: str | None = str(response.request.url)
        except RuntimeError:
            # Відповідь, зібрана вручну (тест), запиту в собі не має.
            self.url = None
        self.detail = error_detail(_safe_json(response))
        self.body_excerpt = response.text[:_BODY_EXCERPT_LIMIT]
        super().__init__(
            message or f"OLX відповів {self.status_code} на {self.url}: {self.detail or ''}".strip()
        )


class OlxBlockedError(OlxHTTPError):
    """403 — запит зарізав WAF CloudFront.

    Найімовірніша причина за розвідкою — HTTP/2-фінгерпринт (§2.1), далі за
    ймовірністю — частота запитів або бан IP. Ретраїв тут немає навмисно:
    повтор тим самим клієнтом дасть той самий 403 і лише погіршить репутацію IP.
    """

    def __init__(self, response: httpx.Response) -> None:
        super().__init__(
            response,
            "OLX заблокував запит (403 від CloudFront WAF). Найчастіші причини: "
            "увімкнений HTTP/2, надто часті запити або бан IP. "
            "Див. docs/olx-api/README.md, §2.1.",
        )


class OlxRateLimitError(OlxHTTPError):
    """429 — забагато запитів; ретраї з бекофом не допомогли."""


class OlxServerError(OlxHTTPError):
    """5xx на боці OLX; ретраї з бекофом не допомогли."""


class OlxBadRequestError(OlxHTTPError):
    """400 — OLX відхилив параметри запиту.

    Спрацьовує рідко: невідомі параметри API ігнорує мовчки (§3.2). Реально
    бачені випадки — неіснуючий `category_id` і `offset` поза 0..1000.
    """


class OfferGoneError(OlxHTTPError):
    """410 — оголошення **було і зникло**: видалене або протерміноване."""

    def __init__(self, response: httpx.Response, offer_id: int | None = None) -> None:
        self.offer_id = offer_id
        super().__init__(response, f"Оголошення {offer_id} більше не існує (410 Gone)")


class OfferNotFoundError(OlxHTTPError):
    """404 — такого id OLX не знає.

    На відміну від 410 це **не** доказ, що оголошення колись існувало: той
    самий 404 віддається і на `id=1`, і на id поза діапазоном.
    """

    def __init__(self, response: httpx.Response, offer_id: int | None = None) -> None:
        self.offer_id = offer_id
        super().__init__(response, f"Оголошення {offer_id} не знайдено (404)")


def _safe_json(response: httpx.Response) -> Any:
    """`response.json()` без падіння: 403 від CloudFront — це HTML, не JSON."""
    try:
        return response.json()
    except ValueError:
        return None
