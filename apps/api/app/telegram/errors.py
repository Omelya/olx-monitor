"""Помилки доставки в Telegram.

Ієрархія побудована навколо одного питання — **що робити далі**, бо саме це
відрізняє наслідки:

* `TelegramBlockedError` — користувач заблокував бота (403) або чат зник.
  Це **не** тимчасова помилка: ретраї тут не допоможуть ніколи, тому канал
  деактивується, а не довбиться далі.
* `TelegramRateLimitError` — 429 з `retry_after`. Telegram сам каже, скільки
  чекати; вигадувати власний бекоф поверх цього — найкращий спосіб отримати
  довшу паузу.
* `TelegramTemporaryError` — мережа або 5xx. Ретраїмо з бекофом; коли спроби
  скінчилися, сповіщення стає `failed` з текстом помилки.
* `TelegramPermanentError` — 400 і подібне: запит неправильний, повтор дасть
  те саме. Найчастіший реальний випадок — Telegram не зміг завантажити
  картинку за URL, і тоді відправник просто шле те саме текстом.
* `TelegramAuthError` — токен бота недійсний. Це поломка конфігурації, а не
  проблема користувача, тож канал не чіпаємо: деактивувати чужі канали через
  власну помилку розгортання було б найгіршим із можливих наслідків.
* `TelegramNotConfiguredError` — токена немає взагалі. Штатний стан
  локального стека без бота.
"""

from __future__ import annotations


class TelegramError(Exception):
    """База всіх помилок роботи з Telegram."""


class TelegramNotConfiguredError(TelegramError):
    """`TELEGRAM_BOT_TOKEN` не заданий — надсилати нічим."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "TELEGRAM_BOT_TOKEN не заданий: надсилання в Telegram вимкнене. "
            "Отримай токен у @BotFather і додай його в .env."
        )


class TelegramAuthError(TelegramError):
    """Telegram не прийняв токен бота (401)."""


class TelegramBlockedError(TelegramError):
    """Бота заблоковано або чат недосяжний назавжди (403 / chat not found)."""


class TelegramRateLimitError(TelegramError):
    """429 — забагато повідомлень; `retry_after` каже, скільки чекати."""

    def __init__(self, retry_after: float, message: str | None = None) -> None:
        self.retry_after = max(float(retry_after), 0.0)
        super().__init__(message or f"Telegram просить зачекати {self.retry_after:.0f} с")


class TelegramTemporaryError(TelegramError):
    """Мережевий збій або 5xx — має сенс повторити."""


class TelegramPermanentError(TelegramError):
    """Запит відхилено (400 і подібне) — повторювати нічого."""
