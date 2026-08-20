"""Підробна пошта: транспорт, який нічого не надсилає, але все пам'ятає.

Той самий прийом, що й у `tests/telegram_fakes.py`: увесь ланцюг —
`MailSender`, канал, маршрути API — перевіряється до самої межі з мережею.
Помилки задаються чергою, по одній на спробу, тому ретраї видно як
`FakeMailTransport(err, err)`: «двічі впало, третій раз пройшло».
"""

from __future__ import annotations

from app.mail import OutgoingEmail


class FakeMailTransport:
    """`MailTransport` без SMTP."""

    def __init__(self, *errors: Exception | None, always: Exception | None = None) -> None:
        #: Черга наслідків: i-та спроба отримує i-ту помилку (`None` — успіх).
        self.errors: list[Exception | None] = list(errors)
        #: Помилка, яка повторюється завжди — коли черга вичерпана.
        self.always = always
        self.sent: list[OutgoingEmail] = []
        self.attempts = 0

    async def send(self, message: OutgoingEmail) -> None:
        self.attempts += 1
        error = self.errors.pop(0) if self.errors else self.always
        if error is not None:
            raise error
        self.sent.append(message)

    def reset(self) -> None:
        """Забути надіслане — «мова далі не про ці листи».

        Потрібен там, де пролог тесту сам собою шле лист: реєстрація тепер
        надсилає підтвердження пошти акаунта (`POST /auth/register`), і без
        цього кожна перевірка «надіслали рівно один лист» рахувала б його теж.
        Лічильник спроб лишається — він про транспорт, а не про вміст.
        """
        self.sent.clear()

    @property
    def recipients(self) -> list[str]:
        return [message.to for message in self.sent]

    @property
    def last(self) -> OutgoingEmail:
        assert self.sent, "жодного листа не надіслано"
        return self.sent[-1]
