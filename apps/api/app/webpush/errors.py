"""Помилки web-push.

Ієрархія побудована навколо одного питання — **що робити далі**, дослівно як в
`app/telegram/errors.py` і `app/mail/errors.py`:

* `WebPushGoneError` — **404 або 410 від push-сервісу**. Підписка мертва:
  людина видалила сайт з дозволених, почистила дані браузера, перевстановила
  систему, або сам браузер провів чистку. Ретраїти безглуздо ніколи — канал
  деактивується. Це не збій, а нормальний життєвий цикл підписки: вони
  протухають самі по собі, і сервіс, який цього не враховує, накопичує мертві
  адреси й дзвонить у порожнечу.
* `WebPushTemporaryError` — 5xx, таймаут, обрив. Ретраїмо з бекофом; коли
  спроби скінчилися, доставка стає `failed`, а канал лишається живим.
* `WebPushRateLimitError` — 429 з `Retry-After`. Чекаємо рівно стільки,
  скільки просять, якщо це в межах нашої стелі.
* `WebPushRejectedError` — push-сервіс не прийняв саме це повідомлення
  (400 на кривий запит, 413 на завеликий payload). Канал живий, доставка
  `failed`: повторювати те саме — те саме й отримати.
* `WebPushAuthError` — 401/403: наш VAPID-підпис не влаштував сервіс
  (не той ключ, протухлий `exp`, чужий `aud`). Це **гучна помилка
  конфігурації**, а не проблема каналу користувача, тож прохід зупиняється, а
  чужі підписки не чіпаються.
* `WebPushNotConfiguredError` — VAPID-ключів немає в оточенні. Штатний стан
  локального стека без push, як порожній `TELEGRAM_BOT_TOKEN`.

Різниця між 410 і рештою тут коштує дорого в обидва боки: не деактивувати
мертву підписку означає вічно стукати в неіснуючу адресу (а push-сервіси
рахують такі запити й обмежують відправника), а деактивувати канал через
власний прострочений JWT означає мовчки повимикати сповіщення всім.
"""

from __future__ import annotations


class WebPushError(Exception):
    """База всіх помилок web-push."""


class WebPushNotConfiguredError(WebPushError):
    """VAPID-ключі не задані — надсилати нічим."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY не задані: web-push вимкнений. "
            "Згенеруй пару: make vapid-keys — і поклади її в .env."
        )


class WebPushConfigError(WebPushError):
    """Ключі є, але вони не те, чим прикидаються (не P-256, не base64url)."""


class WebPushAuthError(WebPushError):
    """Push-сервіс не прийняв VAPID-підпис (401/403)."""


class WebPushGoneError(WebPushError):
    """404/410: підписки більше не існує. Канал треба вимкнути."""


class WebPushRejectedError(WebPushError):
    """Сервіс не прийняв саме це повідомлення (400, 413). Канал живий."""


class WebPushRateLimitError(WebPushError):
    """429: просять зачекати. `retry_after` — скільки саме, у секундах."""

    def __init__(self, retry_after: float, message: str | None = None) -> None:
        self.retry_after = max(float(retry_after), 0.0)
        super().__init__(message or f"Push-сервіс просить зачекати {self.retry_after:.0f} с")


class WebPushTemporaryError(WebPushError):
    """5xx або мережевий збій — має сенс повторити."""


class WebPushPayloadTooLargeError(WebPushRejectedError):
    """Зашифроване тіло не влізло в 4 КБ — це наша помилка складання."""
