"""Помилки вебхука.

Ієрархія побудована навколо одного питання — **що робити далі**, дослівно як в
`app/telegram/errors.py`, `app/mail/errors.py` і `app/webpush/errors.py`. Але
гілок тут дві, і розділені вони навмисно.

**`WebhookUrlError` — адресою користуватися не можна, і мережі за цією гілкою
немає.** Це рішення ухвалене до першого байта: або за самим рядком, або за
іменем, у яке він резолвиться. Кожен підклас несе власний `code` — рівно як
`OlxLinkError` в `app/olx/errors.py` і з тієї ж причини: одне «недійсне
посилання» на всі випадки не сказало б людині, що саме виправляти. `http://`
замість `https://`, `localhost` і `postgres` у мережі compose — три різні
помилки з трьома різними лікуваннями.

**Решта — наслідки вже зробленого запиту:**

* `WebhookTemporaryError` — 5xx, 408, таймаут, обрив. Ретраїмо з бекофом; коли
  спроби скінчилися, доставка стає `failed`, канал лишається живим.
* `WebhookRateLimitError` — 429 з `Retry-After`. Чекаємо рівно стільки,
  скільки просять, якщо це в межах нашої стелі.
* `WebhookRejectedError` — приймач не взяв саме це повідомлення (4xx, зайва
  відповідь, редирект). Канал живий, доставка `failed`.
* `WebhookGoneError` — **тільки 410**. Приймач сказав «мене більше немає» —
  канал деактивується.

⚠️ **401/403 тут означають не те, що в push.** У `app/webpush/errors.py` вони
означають, що наш VAPID-підпис не влаштував сервіс, тобто зламана **наша**
конфігурація, і прохід зупиняється цілком. Тут за 401/403 стоїть чужий сервер,
який не впізнав **наш** підпис у своїй перевірці, — це поломка на боці
отримувача і його ж налаштувань, а не наша. Тому вони йдуть у
`WebhookRejectedError` (одна невдала доставка), а не в зупинку проходу: інакше
будь-хто, вписавши URL, що віддає 403, вимикав би доставку **всім** іншим
користувачам сервісу.

⚠️ **404 не деактивує канал** — на відміну від push, де 404 і 410 рівноцінні.
Це та сама доктрина, що у `WatchStatus` (`app/models/enums.py`): 410 означає
«воно точно було і зникло», а 404 — «за цим шляхом зараз нічого немає», і з
другого не випливає, що адреса мертва назавжди. Найчастіший 404 у вебхуків —
описка в шляху або приймач, який ще не розгорнули; вимикати за це канал
означало б карати людину за друкарську помилку.
"""

from __future__ import annotations


class WebhookError(Exception):
    """База всіх помилок вебхука."""


class WebhookNotConfiguredError(WebhookError):
    """Вихідні вебхуки вимкнені в оточенні (`WEBHOOK_ENABLED=false`)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Канал `webhook` вимкнений: WEBHOOK_ENABLED=false. Увімкни його в .env, "
            "якщо цей стенд має ходити на зовнішні адреси."
        )


# ─────────────────────────── адреса, а не запит ───────────────────────────


class WebhookUrlError(WebhookError):
    """URL використовувати не можна. Підклас пояснює, чому саме.

    Контракт підкласу дослівно повторює `OlxLinkError` (`app/olx/errors.py`):
    `code` — стабільний машиночитний код, за яким фронт робить switch,
    `message` — український текст для людини, а `__init__` дозволяє уточнити
    текст на місці (підставити хост, діапазон, схему).
    """

    code: str = "webhook_url_invalid"
    message: str = "Адреса вебхука некоректна"

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.message
        super().__init__(self.message)


class WebhookUrlEmptyError(WebhookUrlError):
    """Порожній рядок замість адреси."""

    code = "webhook_url_empty"
    message = "Вкажіть адресу, на яку надсилати вебхук"


class WebhookUrlMalformedError(WebhookUrlError):
    """Рядок не розбирається як абсолютний URL (немає хоста, кривий порт)."""

    code = "webhook_url_malformed"
    message = "Це не схоже на повну адресу — потрібен вигляд https://example.com/hook"


class WebhookUrlSchemeError(WebhookUrlError):
    """Схема не та: приймаємо `https`, а в dev — ще й `http`."""

    code = "webhook_url_scheme"
    message = "Адреса вебхука має починатися з https://"


class WebhookUrlPrivateHostError(WebhookUrlError):
    """Адреса веде всередину — loopback, приватна мережа, метадані хмари.

    Головний виняток усього модуля: саме він відрізняє вебхук від відкритого
    проксі в нашу внутрішню мережу (`app/webhook/url.py`).
    """

    code = "webhook_url_private_host"
    message = "Адреса вебхука має вести на публічний хост, а не у внутрішню мережу"


class WebhookUrlUnresolvableError(WebhookUrlError):
    """Ім'я не резолвиться — надсилати нікуди.

    Це відмова, а не тимчасова помилка: канал, адреса якого не існує в DNS,
    краще не завести взагалі, ніж завести таким, що падає на кожній доставці.
    """

    code = "webhook_url_unresolvable"
    message = "Не вдалося знайти цей хост у DNS"


# ────────────────────────── наслідки запиту ──────────────────────────


class WebhookGoneError(WebhookError):
    """410: приймача більше немає. Канал треба вимкнути."""


class WebhookRejectedError(WebhookError):
    """Приймач не взяв саме це повідомлення (4xx, редирект). Канал живий."""


class WebhookRateLimitError(WebhookError):
    """429: просять зачекати. `retry_after` — скільки саме, у секундах."""

    def __init__(self, retry_after: float, message: str | None = None) -> None:
        self.retry_after = max(float(retry_after), 0.0)
        super().__init__(message or f"Приймач просить зачекати {self.retry_after:.0f} с")


class WebhookTemporaryError(WebhookError):
    """5xx, 408 або мережевий збій — має сенс повторити."""
