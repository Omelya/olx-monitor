"""Підробний канал доставки — і водночас перевірка самої межі.

Цей модуль існує не лише заради тестів. Він показує, скільки насправді коштує
новий канал: клас на два методи, який нічого не знає ні про чергу, ні про
статуси, ні про те, що з його помилками робитимуть далі. Якщо колись додати
пошту стане дорожче за цей файл — межа зламалася.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from app.channels import NotificationPayload
from app.models import ChannelType, NotificationChannel, NotificationType
from app.notifications import PriceShift


@dataclass(frozen=True, slots=True)
class SentPayload:
    """Одна відправка, як її побачив канал.

    `event_type` і `price_shift` тут не для краси: саме за ними видно, що
    доставка передала каналу подію такою, якою вона лежить у базі, а не
    звела все до «знайшли нове».
    """

    destination: str
    title: str
    event_type: NotificationType | None = None
    price_shift: PriceShift | None = None


class FakeChannelSender:
    """`ChannelSender` без жодного транспорту.

    Помилки задаються чергою — по одній на спробу, як у `FakeTransport`.
    """

    def __init__(
        self,
        channel_type: ChannelType = ChannelType.EMAIL,
        *errors: Exception | None,
        always: Exception | None = None,
        max_messages_per_run: int = 100,
        max_events_per_message: int = 1,
    ) -> None:
        self._type: Final = channel_type
        self.errors: list[Exception | None] = list(errors)
        self.always = always
        self.sent: list[SentPayload] = []
        #: Те саме, але не розгорнуте: скільки подій приїхало одним викликом.
        #: Саме за цим списком видно групування — `sent` його не показує.
        self.batches: list[list[SentPayload]] = []
        self.attempts = 0
        self._max_messages_per_run = max_messages_per_run
        self._max_events_per_message = max_events_per_message

    @property
    def type(self) -> ChannelType:
        return self._type

    @property
    def max_messages_per_run(self) -> int:
        return self._max_messages_per_run

    @property
    def max_events_per_message(self) -> int:
        """За умовчанням 1 — як у трьох каналів із чотирьох."""
        return self._max_events_per_message

    def destination(self, channel: NotificationChannel) -> str | None:
        """Адреса з `config` — тим самим ключем, що й справжня пошта.

        ⚠️ **`email`, а не власний вигаданий ключ.** Раніше тут читалося
        `config["address"]` — ключ, якого `ChannelService` у конфіг не кладе
        ніколи (`docs/schema.md`: `{"email_address_id", "email",
        "unsubscribe_token"}`). Наслідок був не «трохи неточно»: спільний
        `tests/delivery_helpers.py::make_email_channel` збирає канал так, як
        його лишає підтвердження адреси, і фейк на ньому мовчки віддавав
        `None`, тобто «канал не налаштований». Тестам доводилося тримати власні
        копії конструктора з ключем `address` — і перевіряли вони доставку на
        даних, яких у проді не буває.
        """
        value = channel.config.get("email") if channel.config else None
        return str(value) if value else None

    async def send(
        self, channel: NotificationChannel, batch: Sequence[NotificationPayload]
    ) -> None:
        self.attempts += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        destination = self.destination(channel)
        assert destination is not None
        assert batch, "доставка не має надсилати порожню пачку"
        assert len(batch) <= self._max_events_per_message, (
            "доставка передала більше подій, ніж канал оголосив"
        )
        group = [
            SentPayload(
                destination=destination,
                title=payload.listing.title,
                event_type=payload.type,
                price_shift=payload.price_shift,
            )
            for payload in batch
        ]
        self.batches.append(group)
        self.sent.extend(group)
