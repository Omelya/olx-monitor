"""Переклад помилок aiogram у рішення «що робити далі».

Це найкоротший файл із найдорожчою ціною помилки: якщо 403 приїде сюди як
«тимчасовий збій», сервіс вічно довбитиметься в чат, з якого його вигнали, а
якщо навпаки — один мережевий збій назавжди вимкне живий канал.

Мережі тут немає: замість `Bot` підставлений об'єкт, який кидає справжні
винятки aiogram.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import SendMessage

from app.telegram import (
    AiogramTransport,
    TelegramAuthError,
    TelegramBlockedError,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramTemporaryError,
)

METHOD = SendMessage(chat_id=1, text="x")


class FakeBot:
    """Bot, який або мовчки «надсилає», або кидає задану помилку aiogram."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> None:
        self._call(kwargs)

    async def send_photo(self, **kwargs: Any) -> None:
        self._call(kwargs)

    def _call(self, kwargs: dict[str, Any]) -> None:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error


def transport(error: Exception | None = None) -> tuple[AiogramTransport, FakeBot]:
    bot = FakeBot(error)
    return AiogramTransport(cast(Bot, bot)), bot


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (TelegramForbiddenError(METHOD, "bot was blocked by the user"), TelegramBlockedError),
        (TelegramNotFound(METHOD, "chat not found"), TelegramBlockedError),
        (TelegramUnauthorizedError(METHOD, "Unauthorized"), TelegramAuthError),
        (TelegramNetworkError(METHOD, "connection reset"), TelegramTemporaryError),
        (TelegramServerError(METHOD, "Bad Gateway"), TelegramTemporaryError),
        (TelegramBadRequest(METHOD, "can't parse entities"), TelegramPermanentError),
        (TelegramAPIError(METHOD, "щось геть незнайоме"), TelegramPermanentError),
    ],
)
async def test_aiogram_errors_are_translated(
    raised: TelegramAPIError, expected: type[Exception]
) -> None:
    sender, _ = transport(raised)

    with pytest.raises(expected):
        await sender.send_message(chat_id=1, text="привіт")


async def test_rate_limit_keeps_the_requested_pause() -> None:
    """`retry_after` має дожити до відправника — інакше поважати нічого."""
    sender, _ = transport(TelegramRetryAfter(METHOD, "Too Many Requests", 12))

    with pytest.raises(TelegramRateLimitError) as error:
        await sender.send_message(chat_id=1, text="привіт")

    assert error.value.retry_after == 12


async def test_successful_send_passes_arguments_through() -> None:
    sender, bot = transport()

    await sender.send_photo(chat_id=42, photo="https://cdn/photo.jpg", caption="підпис")

    assert bot.calls == [{"chat_id": 42, "photo": "https://cdn/photo.jpg", "caption": "підпис"}]
