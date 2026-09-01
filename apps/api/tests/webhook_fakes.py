"""Підставний приймач вебхука — і засіб зазирнути в те, що ми надіслали.

Той самий прийом, що в `tests/webpush_fakes.py` і `tests/mail_fakes.py`:
рукописний клас замість mock-бібліотеки, який **пам'ятає** відправлене, а
помилки віддає чергою — по одній на спробу, тож ретрай читається просто як
`FakeWebhookTransport(err, err)`.

Запам'ятовуємо не факт виклику, а байти тіла й заголовки: більшість тверджень
про вебхук — це твердження про те, що саме поїхало (підпис від того тіла,
`event.id` на місці, ціна рядком), а не про те, що метод покликали.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.webhook import CONTENT_TYPE, WebhookTarget, sign

#: Типова адреса приймача в тестах. Публічний домен із RFC 2606 — саме тому,
#: що він публічний: канал на ньому проходить перевірку `app/webhook/url.py`,
#: і тест перевіряє доставку, а не відмову.
URL = "https://hooks.example.com/olx"
SECRET = "test-secret-do-not-use-anywhere"


@dataclass(frozen=True, slots=True)
class SentWebhook:
    """Один запит так, як його побачив приймач."""

    url: str
    body: bytes
    timestamp: int

    def json(self) -> Any:
        """Тіло, розібране назад. Зручність — щоб тест не писав `json.loads`."""
        import json

        return json.loads(self.body.decode("utf-8"))

    @property
    def signature(self) -> str:
        """Підпис, який мав би стояти в заголовку для цього тіла.

        Рахується тут, а не береться з транспорту, навмисно: так тест звіряє
        **наш** підпис із незалежно порахованим, а не з ним самим.
        """
        return sign(self.body, secret=SECRET, timestamp=self.timestamp)


@dataclass(slots=True)
class FakeWebhookTransport:
    """`WebhookTransport`, який нікуди не ходить."""

    errors: list[Exception | None] = field(default_factory=list)
    always: Exception | None = None
    sent: list[SentWebhook] = field(default_factory=list)
    attempts: int = 0

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        self.errors = list(errors)
        self.always = always
        self.sent = []
        self.attempts = 0

    async def send(self, target: WebhookTarget, body: bytes, *, timestamp: int) -> None:
        self.attempts += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        self.sent.append(SentWebhook(url=target.url, body=body, timestamp=timestamp))

    @property
    def content_type(self) -> str:
        """Те, чим ми обіцяємо підписувати тіло, — для читабельності тестів."""
        return CONTENT_TYPE
