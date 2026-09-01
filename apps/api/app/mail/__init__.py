"""Пошта: складання листів і відправка через SMTP.

Пакет-бібліотека: ані Celery, ані HTTP-шару тут немає. Ним користуються
доставка сповіщень (`app/channels/email.py`), маршрути каналів
(`app/api/routes/channels.py`) і підтвердження адреси
(`app/services/email_link.py`).

```python
sender = MailSender(build_transport())
await sender.send(build_test_email("user@example.com", unsubscribe_url=url))
```

Межа з `smtplib` проходить по `transport.py`: далі по коду про нього не знає
ніхто, а коди відповіді SMTP уже перетворені на рішення «повторити / вимкнути
канал / зупинити прохід» (`errors.py`).

Транспорт — SMTP навмисно, хоч провайдер і Resend: у нього є SMTP-шлюз, тож
вибір провайдера від цього не залежить, зате той самий код перевіряється
наживо локально через Mailpit. Різниця між dev і продом — чотири змінні
оточення (`SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`/
`SMTP_PASSWORD`), а не гілка в коді.
"""

from app.mail.errors import (
    MailAuthError,
    MailConfigError,
    MailError,
    MailNotConfiguredError,
    MailRejectedError,
    MailTemporaryError,
)
from app.mail.links import (
    CONFIRM_PATH,
    UNSUBSCRIBE_PATH,
    VERIFY_PATH,
    confirm_url,
    unsubscribe_url,
    verify_url,
)
from app.mail.messages import (
    PHOTO_SIZE,
    LetterEvent,
    build_account_verification_email,
    build_confirmation_email,
    build_digest_email,
    build_listing_email,
    build_test_email,
    unsubscribe_headers,
)
from app.mail.sender import MailSender
from app.mail.transport import (
    MailTransport,
    OutgoingEmail,
    SmtpTransport,
    build_mime,
    build_transport,
)

__all__ = [
    "CONFIRM_PATH",
    "PHOTO_SIZE",
    "UNSUBSCRIBE_PATH",
    "VERIFY_PATH",
    "LetterEvent",
    "MailAuthError",
    "MailConfigError",
    "MailError",
    "MailNotConfiguredError",
    "MailRejectedError",
    "MailSender",
    "MailTemporaryError",
    "MailTransport",
    "OutgoingEmail",
    "SmtpTransport",
    "build_account_verification_email",
    "build_confirmation_email",
    "build_digest_email",
    "build_listing_email",
    "build_mime",
    "build_test_email",
    "build_transport",
    "confirm_url",
    "unsubscribe_headers",
    "unsubscribe_url",
    "verify_url",
]
