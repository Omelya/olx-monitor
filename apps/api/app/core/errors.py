"""Єдиний формат помилок для всього API.

Будь-яка невдала відповідь — хоч 401, хоч 422 від валідації Pydantic, хоч
неспійманий виняток — має один і той самий конверт:

```json
{
  "error": {
    "code": "filter_not_found",
    "message": "Фільтр не знайдено",
    "details": [{"field": "params.price_to", "message": "..."}]
  }
}
```

Чому не дефолтний FastAPI-шний `{"detail": ...}`: `detail` буває то рядком
(HTTPException), то масивом об'єктів (RequestValidationError), і фронтенду
доводиться розрізняти їх на місці. Машиночитний `code` дозволяє клієнту
реагувати на конкретну помилку, не парсячи текст повідомлення.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, ClassVar

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

# Імпорт саме модуля помилок, а не пакета `app.olx`: пакет тягне за собою
# клієнт з httpx і розбір довідників, а тут потрібен лише клас винятку.
from app.olx.errors import OlxLinkError
from app.webhook.errors import WebhookUrlError

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    """Уточнення до помилки — зазвичай прив'язка до конкретного поля."""

    field: str | None = Field(
        default=None,
        description="Шлях до поля у тілі запиту, крапками. `null` — помилка не про поле.",
        examples=["params.price_to"],
    )
    message: str = Field(description="Що саме не так", examples=["Значення обов'язкове"])


class ErrorBody(BaseModel):
    """Тіло помилки."""

    code: str = Field(
        description="Машиночитний код. Стабільний — на нього можна робити switch.",
        examples=["filter_not_found"],
    )
    message: str = Field(
        description="Повідомлення для людини (українською)",
        examples=["Фільтр не знайдено"],
    )
    details: list[ErrorDetail] | None = Field(
        default=None,
        description="Подробиці по полях; заповнюється переважно для помилок валідації",
    )


class ErrorResponse(BaseModel):
    """Конверт будь-якої помилки API."""

    error: ErrorBody

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "error": {
                        "code": "filter_not_found",
                        "message": "Фільтр не знайдено",
                        "details": None,
                    }
                }
            ]
        }
    }


# ─────────────────────────── доменні винятки ───────────────────────────


class APIError(Exception):
    """База для очікуваних помилок застосунку.

    Сервіси кидають саме такі винятки й нічого не знають про HTTP-відповіді —
    у код відповіді їх перетворює один обробник нижче.
    """

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "bad_request"
    message: str = "Некоректний запит"
    #: Додаткові заголовки відповіді (напр. WWW-Authenticate для 401).
    #: ClassVar, бо це спільна константа підкласу, а не поле екземпляра.
    headers: ClassVar[dict[str, str] | None] = None

    def __init__(
        self,
        message: str | None = None,
        *,
        details: Sequence[ErrorDetail] | None = None,
    ) -> None:
        self.message = message or self.message
        self.details = list(details) if details else None
        super().__init__(self.message)

    def to_response(self) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorBody(code=self.code, message=self.message, details=self.details)
        )
        return JSONResponse(
            status_code=self.status_code,
            content=body.model_dump(mode="json"),
            headers=self.headers,
        )


class NotFoundError(APIError):
    """Ресурс не існує — або існує, але не належить цьому користувачеві.

    Ці два випадки навмисно не розрізняються: 403 на чужий об'єкт підтверджує
    його існування, а 404 не розповідає нічого.
    """

    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"
    message = "Ресурс не знайдено"


class ConflictError(APIError):
    """Стан ресурсу не дозволяє виконати дію (дублікат, перевищений ліміт)."""

    status_code = status.HTTP_409_CONFLICT
    code = "conflict"
    message = "Конфлікт стану"


class AuthenticationError(APIError):
    """Не автентифіковано: токена немає, він зіпсований, прострочений або відкликаний."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthorized"
    message = "Потрібна автентифікація"
    #: RFC 7235 вимагає цей заголовок разом з 401 — без нього відповідь
    #: формально некоректна, і HTTP-клієнти не розуміють, як автентифікуватися.
    headers: ClassVar[dict[str, str] | None] = {"WWW-Authenticate": "Bearer"}


class AdminRequiredError(APIError):
    """Маршрут лише для адміністраторів, а цей запит його не має.

    Живе тут, серед загальних, а не поруч із сервісом, як `EmailNotVerifiedError`
    чи `WebhookPlanRequiredError`: це помилка **гейта**, а не бізнес-правила, і
    кидають її залежності `app/api/deps.py` (`get_moderator_user`,
    `get_superadmin_user`) ще до входу в будь-який сервіс. Доменні помилки
    самої зміни ролі — інші й лежать окремо (`app/services/roles.py`).

    🔴 **Текст навмисно не називає причини.** Він однаковий і для «ти не
    адміністратор», і для «пошту не підтверджено», і — що важливіше — має
    лишитися однаковим для майбутнього `POST /admin/users/{user_id}/plan`,
    який прийматиме **чужий** `user_id`. Повідомлення на кшталт «потрібні
    права адміністратора» перетворило б будь-який адмінський маршрут на
    оракул: за різницею відповідей стороння людина дізналася б і те, що
    адмінські ролі взагалі існують, і те, які id зайняті. Тому одна фраза на
    всі випадки, без деталей і без згадки ролей.

    🔴 **Той самий текст і для модератора, якому забракло рівня.** Інакше за
    різницею відповідей («потрібні права адміністратора» проти «потрібні права
    суперадміна») будь-хто з'ясував би власний рівень доступу простим
    перебором маршрутів — а на маршруті з чужим `user_id` і чужий. Модератор,
    що впирається в суперадмінський гейт, отримує байт у байт те саме, що
    сторонній (`tests/test_roles.py`).

    **403, а не 404**, попри наскрізне правило проєкту («чужий об'єкт → 404»,
    див. `NotFoundError`): те правило про **об'єкти**, і воно ховає їхнє
    існування. Тут ховати нічого — набір адмінських маршрутів усе одно видно в
    OpenAPI, тож 404 не додав би секретності, зате зробив би налагодження
    неможливим. Не приховує 403 і 401: токен дійсний, переввійти не допоможе.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "admin_required"
    message = "Недостатньо прав для цієї дії"


class AdminMfaRequiredError(APIError):
    """Адміністратор без увімкненої 2FA: права є, другого фактора немає.

    🔴 **Це ЄДИНИЙ виняток із правила «відмова гейта нічого не пояснює»**
    (див. `AdminRequiredError` вище), і він свідомий. Правило існує, щоб
    сторонній не міг перебором маршрутів з'ясувати ні існування адмінських
    ролей, ні власний рівень доступу, ні зайняті `user_id`. Цей код не порушує
    жодної з трьох гарантій рівно тому, що **побачити його може тільки той,
    хто вже є адміністратором**: до перевірки 2FA запит доходить лише після
    того, як зійшлися і пошта, і роль. Сторонній упирається в `admin_required`
    і про існування цього коду не дізнається взагалі.

    Ціна відсутності окремого коду при цьому висока й конкретна. Вимога
    «2FA обов'язкова для адмінів» уводиться на живому сервісі, де наявний
    суперадмін 2FA ще не має, — тобто в мить деплою він втрачає адмінку. Якби
    відмова приходила як `admin_required`, фронтенд показав би йому «доступу
    немає», і єдиним виходом лишався б `scripts/grant_role.py` на сервері.
    З окремим кодом клієнт веде людину туди, де вихід є, — у налаштування 2FA.

    Замкненого кола тут немає: маршрути підключення 2FA (`/me/mfa/*`) стоять
    поверх звичайного `VerifiedUser`, а не за адмінським гейтом, тож
    адміністратор завжди може підключити собі другий фактор — саме тому цей
    код і веде саме туди.

    403, а не 401: токен дійсний і переввійти не допоможе — бракує не
    автентифікації, а налаштованого другого фактора.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "admin_mfa_required"
    message = (
        "Адмінські дії вимагають увімкненої двофакторної автентифікації — "
        "підключіть її в налаштуваннях"
    )


class ValidationError(APIError):
    """Дані синтаксично коректні, але суперечать бізнес-правилам."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "validation_error"
    message = "Дані не пройшли валідацію"


class ServiceUnavailableError(APIError):
    """Зовнішня залежність не відповіла, і показати замість неї нічого.

    Саме 503, а не 500: з нашим кодом усе гаразд, просто чужий сервіс мовчить —
    і повторити запит пізніше має сенс.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "service_unavailable"
    message = "Сервіс тимчасово недоступний"


# ──────────────────────────── обробники ────────────────────────────

#: Код у конверті для стандартних HTTP-статусів, які застосунок не кидає сам
#: (їх генерує Starlette: неіснуючий маршрут, неправильний метод тощо).
_STATUS_CODES: dict[int, str] = {
    status.HTTP_401_UNAUTHORIZED: "unauthorized",
    status.HTTP_403_FORBIDDEN: "forbidden",
    status.HTTP_404_NOT_FOUND: "not_found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "method_not_allowed",
    status.HTTP_409_CONFLICT: "conflict",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "validation_error",
    status.HTTP_429_TOO_MANY_REQUESTS: "too_many_requests",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "internal_error",
    status.HTTP_503_SERVICE_UNAVAILABLE: "service_unavailable",
}


def _field_path(location: Sequence[str | int]) -> str | None:
    """`("body", "params", "price_to")` → `"params.price_to"`.

    Перший елемент — це джерело (`body`/`query`/`path`), і клієнту він нічого
    не додає: шлях і так неоднозначним не буває.
    """
    parts = [str(item) for item in location if item not in ("body", "query", "path", "header")]
    return ".".join(parts) if parts else None


def _json_error(
    status_code: int,
    code: str,
    message: str,
    *,
    details: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details))
    return JSONResponse(
        status_code=status_code, content=body.model_dump(mode="json"), headers=headers
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Підключити обробники так, щоб жодна помилка не вийшла в іншому форматі."""

    @app.exception_handler(APIError)
    async def _handle_api_error(_request: Request, exc: APIError) -> JSONResponse:
        return exc.to_response()

    @app.exception_handler(OlxLinkError)
    async def _handle_olx_link_error(_request: Request, exc: OlxLinkError) -> JSONResponse:
        """Нерозібране посилання на оголошення → 422 **зі своїм кодом на причину**.

        Обробник, а не `APIError`-підклас, бо `OlxLinkError` живе в
        `app/olx/errors.py` — поруч із самим розбором, який про HTTP не знає
        нічого (`parse_offer_id` — чиста функція без мережі й БД). Переклад у
        відповідь — робота цього шару, і вона тут одна на всі п'ять причин.

        ⚠️ Коди навмисно **не злипаються** в спільне «невірне посилання»:
        `olx_link_not_an_offer` («скопійована сторінка пошуку») і
        `olx_link_foreign_country` («це польський OLX») лікуються по-різному, і
        одне повідомлення на обидва випадки не сказало б людині, що робити.
        """
        return _json_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message)

    @app.exception_handler(WebhookUrlError)
    async def _handle_webhook_url_error(_request: Request, exc: WebhookUrlError) -> JSONResponse:
        """Непридатна адреса вебхука → 422 **зі своїм кодом на причину**.

        Обробник, а не `APIError`-підклас, — тим самим прийомом і з тієї ж
        причини, що `OlxLinkError` вище: `app/webhook/url.py` про HTTP не знає
        нічого (`validate_url` — чиста функція), а перевірка хоста перед
        відправкою взагалі виконується у воркері, де жодного запиту немає.

        ⚠️ Коди не злипаються в спільне «недійсна адреса»: `webhook_url_scheme`
        («допишіть https://») і `webhook_url_private_host` («ця адреса веде в
        нашу внутрішню мережу») лікуються зовсім по-різному, і одне
        повідомлення на обидва випадки не сказало б людині, що робити.
        """
        return _json_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            ErrorDetail(field=_field_path(error["loc"]), message=error["msg"])
            for error in exc.errors()
        ]
        return _json_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "validation_error",
            "Дані не пройшли валідацію",
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "http_error")
        message = exc.detail if isinstance(exc.detail, str) else "Помилка запиту"
        headers = dict(exc.headers) if exc.headers else None
        return _json_error(exc.status_code, code, message, headers=headers)

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        # Назовні — рівно нічого: ні типу винятку, ні тексту. Подробиці в лог.
        logger.exception("Необроблений виняток: %s", exc)
        return _json_error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "internal_error",
            "Внутрішня помилка сервера",
        )


#: Опис і приклад для кожного статусу. Приклад свій на кожен код — інакше
#: Swagger показав би той самий `filter_not_found` і під 401, і під 409, і
#: розробник фронтенду вивчав би формат по неправильному зразку.
_RESPONSE_SPECS: dict[int, tuple[str, dict[str, Any]]] = {
    status.HTTP_400_BAD_REQUEST: (
        "Некоректний запит",
        {"code": "bad_request", "message": "Некоректний запит", "details": None},
    ),
    status.HTTP_401_UNAUTHORIZED: (
        "Токен відсутній, прострочений або відкликаний",
        {"code": "unauthorized", "message": "Токен недійсний або прострочений", "details": None},
    ),
    # Обидва 403 в API — про стан **власного** акаунта: непідтверджена пошта
    # (`email_not_verified`) і видалений акаунт на вході (`account_deleted`).
    # У прикладі перший, другий названий в описі: «forbidden» нічого не сказав
    # би про те, що з цим робити. Про те, чому тут 403, а не 404 (наскрізне
    # правило проєкту), — у `EmailNotVerifiedError`; про те, чому 403, а не
    # 401, і чому це не оракул існування акаунтів, — у `AccountRestorableError`.
    status.HTTP_403_FORBIDDEN: (
        "Дія недоступна в поточному стані акаунта: пошту не підтверджено "
        "(`email_not_verified`) або акаунт видалено й ще не прибрано "
        "(`account_deleted` на `POST /auth/login`)",
        {
            "code": "email_not_verified",
            "message": "Підтвердіть пошту акаунта — без цього створювати нове не можна",
            "details": None,
        },
    ),
    status.HTTP_404_NOT_FOUND: (
        "Ресурс не знайдено",
        {"code": "filter_not_found", "message": "Фільтр не знайдено", "details": None},
    ),
    # Кодів на цей статус багато: ліміти (`active_filter_limit_reached`,
    # `watch_limit_reached`), дублі (`watch_already_exists`) і стан чужого
    # ресурсу, через який дія неможлива (`watch_listing_gone`,
    # `watch_listing_not_found`, `watch_deleted`, `watch_no_notifications`).
    status.HTTP_409_CONFLICT: (
        "Конфлікт стану ресурсу. Ліміти — `active_filter_limit_reached`, "
        "`watch_limit_reached`; дубль стеження — `watch_already_exists` (id наявного "
        "лежить у `details`); стан оголошення — `watch_listing_gone` (OLX віддав 410) "
        "і `watch_listing_not_found` (404, id не резолвиться); стан стеження — "
        "`watch_deleted`, `watch_no_notifications`",
        {
            "code": "active_filter_limit_reached",
            "message": "Досягнуто ліміт активних фільтрів (10).",
            "details": None,
        },
    ),
    # Той самий випадок, що й у 429/503: один статус — кілька кодів. Крім
    # загального `validation_error` (помилки полів) сюди приходять п'ять
    # кодів розбору посилання з `POST /watches`, і вони навмисно роздільні:
    # «скопійована сторінка пошуку» і «це польський OLX» лікуються по-різному.
    status.HTTP_422_UNPROCESSABLE_CONTENT: (
        "Дані не пройшли валідацію (`validation_error`). На `POST /watches` — ще й "
        "розбір посилання: `olx_link_empty`, `olx_link_not_olx`, "
        "`olx_link_foreign_country`, `olx_link_not_an_offer`, `olx_link_bad_code`",
        {
            "code": "validation_error",
            "message": "Дані не пройшли валідацію",
            "details": [
                {"field": "params", "message": "price_from не може бути більшим за price_to"}
            ],
        },
    ),
    # Той самий випадок, що й 503 нижче: два коди на один статус. Приклад у
    # схемі один — загальний ліміт частоти; другий названий в описі.
    status.HTTP_429_TOO_MANY_REQUESTS: (
        "Вичерпано ліміт частоти (`too_many_requests`) — відповідь містить `Retry-After`, "
        "через скільки секунд має сенс повторити; повідомлення навмисно однакове для всіх "
        "вимірів ліміту, інакше воно розповідало б, чи існує обліковий запис. Або лист "
        "підтвердження пошти щойно надсилали (`email_confirmation_throttled`)",
        {
            "code": "too_many_requests",
            "message": "Забагато спроб. Спробуйте пізніше.",
            "details": None,
        },
    ),
    status.HTTP_502_BAD_GATEWAY: (
        "Зовнішній сервіс не виконав запит",
        {
            "code": "telegram_send_failed",
            "message": "Не вдалося надіслати повідомлення в Telegram",
            "details": None,
        },
    ),
    # Один статус — кілька різних кодів: `service_unavailable` (зовнішня
    # залежність мовчить), `telegram_not_configured` і `email_not_configured`
    # (функції немає в цій конфігурації). Приклад у схемі один, тому решта
    # кодів названа в описі.
    status.HTTP_503_SERVICE_UNAVAILABLE: (
        "Зовнішня залежність недоступна (`service_unavailable`; на `POST /watches` — "
        "`watch_olx_unavailable`: без відповіді OLX стеження створити нічим) або функція "
        "не налаштована на сервері (`telegram_not_configured`, `email_not_configured`)",
        {
            "code": "service_unavailable",
            "message": "Довідник OLX зараз недоступний. Спробуйте пізніше або введіть "
            "ідентифікатор вручну.",
            "details": None,
        },
    ),
}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Опис помилок для OpenAPI: `responses=error_responses(401, 404)`.

    Без цього FastAPI малює у схемі свій `HTTPValidationError`, і згенерований
    клієнт очікує формат, якого API насправді не віддає.
    """
    responses: dict[int | str, dict[str, Any]] = {}
    for code in status_codes:
        description, example = _RESPONSE_SPECS.get(
            code, ("Помилка", {"code": "http_error", "message": "Помилка запиту", "details": None})
        )
        responses[code] = {
            "model": ErrorResponse,
            "description": description,
            "content": {"application/json": {"example": {"error": example}}},
        }
    return responses
