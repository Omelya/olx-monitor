"""Підробний Telegram: транспорт, який нічого не надсилає, але все пам'ятає.

Справжнього токена в тестах немає й бути не може, тому весь ланцюг перевіряємо
до межі з мережею: `TelegramSender` і доставка працюють проти цього класу
рівно так само, як проти `AiogramTransport`.

Помилки задаються чергою — по одній на спробу відправки. Так перевіряються
саме ретраї: «двічі впало, третій раз пройшло» — це `FakeTransport(err, err)`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SentMessage:
    """Одна відправка, як її побачив Telegram."""

    chat_id: int
    text: str
    photo: str | None = None


class FakeTransport:
    """`TelegramTransport` без мережі."""

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        #: Черга наслідків: i-та спроба отримує i-ту помилку (`None` — успіх).
        self.errors: list[Exception | None] = list(errors)
        #: Помилка, яка повторюється завжди — коли черга вичерпана.
        self.always = always
        self.sent: list[SentMessage] = []
        self.attempts = 0

    async def send_message(self, *, chat_id: int, text: str) -> None:
        self._next(chat_id, text, None)

    async def send_photo(self, *, chat_id: int, photo: str, caption: str) -> None:
        self._next(chat_id, caption, photo)

    def _next(self, chat_id: int, text: str, photo: str | None) -> None:
        self.attempts += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        self.sent.append(SentMessage(chat_id=chat_id, text=text, photo=photo))

    @property
    def chats(self) -> list[int]:
        return [message.chat_id for message in self.sent]


class RecordingSleeper:
    """Сон, який нічого не чекає, але записує, скільки його просили чекати."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)

    @property
    def total(self) -> float:
        return sum(self.delays)
