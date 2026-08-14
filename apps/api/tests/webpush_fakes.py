"""Підробний push: транспорт, який нічого не надсилає, але все пам'ятає.

Той самий прийом, що й у `tests/telegram_fakes.py` і `tests/mail_fakes.py`:
увесь ланцюг — `WebPushSender`, канал, маршрути API — перевіряється до самої
межі з мережею. Помилки задаються чергою, по одній на спробу, тому ретраї видно
як `FakeWebPushTransport(err, err)`: «двічі впало, третій раз пройшло».

Тут же — справжня підписка з ключами, які дійсно можна зашифрувати: узяті з
прикладу в RFC 8291, §5. Вигадувати «схожі на base64» рядки не можна — вони не
пройдуть розбір пойнта P-256, і тест перевіряв би не те, що треба.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.services.channels import WebPushSubscription
from app.webpush import PushSubscription

#: Ключі підписки з RFC 8291, §5 — валідна пара, яку можна зашифрувати.
UA_PUBLIC_KEY: Final = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
UA_AUTH_SECRET: Final = "BTBZMqHH6r4Tts7J_aSIgg"
#: Приватна половина тієї ж пари — нею тест розшифровує те, що ми надіслали.
UA_PRIVATE_KEY: Final = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"

ENDPOINT: Final = "https://fcm.googleapis.com/fcm/send/dQw4w9WgXcQ"


def subscription(endpoint: str = ENDPOINT) -> WebPushSubscription:
    """Підписка з валідними ключами — рівно те, що віддає браузер."""
    return WebPushSubscription(endpoint=endpoint, p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)


def subscription_json(endpoint: str = ENDPOINT) -> dict[str, object]:
    """Те саме у вигляді тіла `POST /channels/webpush`."""
    return {"endpoint": endpoint, "keys": {"p256dh": UA_PUBLIC_KEY, "auth": UA_AUTH_SECRET}}


@dataclass(frozen=True, slots=True)
class SentPush:
    """Одна відправка, як її побачив push-сервіс."""

    endpoint: str
    payload: bytes


class FakeWebPushTransport:
    """`WebPushTransport` без мережі."""

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        #: Черга наслідків: i-та спроба отримує i-ту помилку (`None` — успіх).
        self.errors: list[Exception | None] = list(errors)
        #: Помилка, яка повторюється завжди — коли черга вичерпана.
        self.always = always
        self.sent: list[SentPush] = []
        self.attempts = 0

    async def send(self, subscription: PushSubscription, payload: bytes) -> None:
        self.attempts += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        self.sent.append(SentPush(endpoint=subscription.endpoint, payload=payload))

    @property
    def endpoints(self) -> list[str]:
        return [push.endpoint for push in self.sent]

    @property
    def last(self) -> SentPush:
        assert self.sent, "жодного push не надіслано"
        return self.sent[-1]
