"""Межа між нашим кодом і SMTP.

Усе, що вміє пошта, зводиться тут до однієї операції — «надішли лист» — і до
чотирьох наслідків з `app/mail/errors.py`. Далі по коду (відправник, канал,
маршрути API) про `smtplib` не знає ніхто. Це та сама межа, що
`app/telegram/transport.py` проводить навколо aiogram, і потрібна вона
рівно за тим самим: тести без мережі, одне місце перекладу кодів SMTP у
рішення й змінюваність бібліотеки.

**Чому SMTP, а не HTTP-SDK Resend.** Провайдер — Resend, але в нього є
SMTP-шлюз, тож вибір провайдера від транспорту не залежить. Виграш SMTP у
тому, що його можна перевірити наживо локально: у dev-стеку піднятий Mailpit,
і лист видно очима — з рендерингом HTML, заголовками й обома частинами.
Різниця між dev і продом — це чотири змінні оточення, а не гілка в коді.

**Чому `smtplib` у потоці, а не async-бібліотека.** `smtplib` — стандартна
бібліотека, і `asyncio.to_thread` перетворює її на неблокуючу без нової
залежності. Відправок тут одиниці за прохід (темп на адресу — секунди), тож
вартість потоку в цьому масштабі непомітна, а `aiosmtplib` довелося б тягнути
в образ заради того самого протоколу.

**З'єднання на лист.** Тримати сесію SMTP між відправками вигідно лише при
пачках; у нас між листами в одну адресу мінімум кілька секунд паузи, і
перевикористане з'єднання встигає протухнути на боці релея. Дешевше
підключитися заново, ніж ловити `SMTPServerDisconnected` посеред черги.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Protocol

from app.core.config import settings
from app.mail.errors import (
    MailAuthError,
    MailConfigError,
    MailNotConfiguredError,
    MailRejectedError,
    MailTemporaryError,
)

logger = logging.getLogger(__name__)

#: Коди відповіді, за якими SMTP каже «не той логін/пароль» (RFC 4954, §6).
#: 530 — «спершу автентифікуйся», 534/535/538 — автентифікація не пройшла.
_AUTH_CODES: frozenset[int] = frozenset({530, 534, 535, 538})


@dataclass(frozen=True, slots=True)
class OutgoingEmail:
    """Готовий лист: обидві частини, адресат і заголовки.

    Текстова частина **обов'язкова**, а не «якщо буде час»: лист без
    `text/plain` фільтри вважають ознакою розсилки й кладуть у спам.
    """

    to: str
    subject: str
    text: str
    html: str
    #: Додаткові заголовки — `List-Unsubscribe` і подібні.
    headers: dict[str, str] = field(default_factory=dict)


class MailTransport(Protocol):
    """Мінімум, який потрібен для відправки листа."""

    async def send(self, message: OutgoingEmail) -> None: ...


class SmtpTransport:
    """`MailTransport` поверх `smtplib`."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str | None = None,
        password: str | None = None,
        security: str = "starttls",
        timeout: float = 30.0,
        sender: str,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._security = security
        self._timeout = timeout
        self._sender = sender

    async def send(self, message: OutgoingEmail) -> None:
        """Надіслати лист. Будь-яка невдача — виняток із `app/mail/errors.py`."""
        payload = build_mime(message, sender=self._sender)
        await asyncio.to_thread(self._send_blocking, payload)

    # ────────────────────────── синхронна частина ──────────────────────────

    def _send_blocking(self, payload: EmailMessage) -> None:
        try:
            with self._connect() as smtp:
                if self._username and self._password:
                    smtp.login(self._username, self._password)
                smtp.send_message(payload)
        except smtplib.SMTPException as exc:
            raise _translate(exc) from exc
        except (TimeoutError, OSError) as exc:
            # Сюди потрапляє все мережеве: DNS не резолвиться, релей не
            # відповідає, з'єднання обірвалося на середині.
            raise MailTemporaryError(f"SMTP {self._host}:{self._port} недосяжний: {exc}") from exc

    def _connect(self) -> smtplib.SMTP:
        """З'єднання потрібного рівня захисту.

        `ssl` — це 465 (implicit TLS), `starttls` — 587 (Resend), `none` — 1025
        локального Mailpit. Перевірка сертифіката ввімкнена скрізь, де TLS
        узагалі є: вимкнути її означало б дозволити тихий MITM на паролі SMTP.
        """
        if self._security == "ssl":
            return smtplib.SMTP_SSL(
                self._host, self._port, timeout=self._timeout, context=ssl.create_default_context()
            )
        smtp = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
        if self._security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
        return smtp


def build_mime(message: OutgoingEmail, *, sender: str) -> EmailMessage:
    """`OutgoingEmail` → MIME `multipart/alternative`.

    Порядок частин у `multipart/alternative` значущий: остання — та, яку
    покаже клієнт, якщо вміє. Тому текст іде першим, HTML другим, і саме так
    їх ставить `set_content` + `add_alternative`.

    **Чому `cte="base64"` явно, а не автовибір.** Без `cte` stdlib обирає
    кодування сама, і для кирилиці обирає неправильно. Її евристика
    (`email.contentmanager._encode_text`) нюхає **перші десять рядків** частини
    й порівнює на них quoted-printable із base64. У текстової частини перші
    рядки — вже кирилиця, і вибір падає на base64 правильно. А в HTML перші
    десять рядків — це `<!DOCTYPE html>`, `<head>`, `<meta>`: чистий ASCII, на
    якому quoted-printable виглядає дешевшим. Далі під згином іде документ,
    де кирилиці більшість, — але евристика туди вже не дивиться.

    Ціна помилки рахується на байт UTF-8, а не на символ. У quoted-printable
    кожен не-ASCII байт стає трьома символами (`=D0`), тобто кирилична
    частина роздувається **×3**; у base64 будь-які байти дають ×4/3. На
    найповнішому згрупованому листі це різниця між 92 КБ і 68 КБ — тобто
    між «майже впритул до стелі Gmail» і «комфортний запас». Тому кодування
    тут задається явно, а тест
    `test_the_fullest_possible_letter_fits_under_the_gmail_clip` тримає це
    число під наглядом.
    """
    payload = EmailMessage()
    payload["From"] = _normalize_sender(sender)
    payload["To"] = message.to
    payload["Subject"] = message.subject
    # `Message-ID` формує сам відправник: без нього частина релеїв дописує
    # свій, а частина фільтрів вважає лист підозрілим.
    payload["Message-ID"] = make_msgid(domain=_sender_domain(sender))
    for name, value in message.headers.items():
        payload[name] = value
    payload.set_content(message.text, cte="base64")
    payload.add_alternative(message.html, subtype="html", cte="base64")
    return payload


def build_transport() -> SmtpTransport:
    """SMTP-транспорт зі значень оточення.

    Без `SMTP_HOST` кидає `MailNotConfiguredError` — саме тут, а не на першій
    відправці: краще дізнатися про відсутню конфігурацію до того, як почали
    обхід черги доставки.
    """
    if not settings.smtp_configured:
        raise MailNotConfiguredError
    host = (settings.smtp_host or "").strip()
    return SmtpTransport(
        host=host,
        port=settings.smtp_port,
        username=(settings.smtp_username or "").strip() or None,
        password=settings.smtp_secret,
        security=settings.smtp_security,
        timeout=settings.smtp_timeout_seconds,
        sender=settings.email_from,
    )


# ───────────────────────────── переклад помилок ─────────────────────────────


def _translate(exc: smtplib.SMTPException) -> Exception:
    """Виняток `smtplib` → наше рішення, що з ним робити.

    Порядок перевірок важливий: `SMTPAuthenticationError` — підклас
    `SMTPResponseException`, тож іде першим, інакше недійсний API-ключ Resend
    (535) виглядав би як відмова адресата і вимикав користувачам канали.
    """
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return MailAuthError(
            f"SMTP не прийняв логін/пароль: {exc}. Перевір SMTP_USERNAME і SMTP_PASSWORD "
            "(у Resend це «resend» і API-ключ)."
        )
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return MailConfigError(f"SMTP-сервер не підтримує потрібного режиму: {exc}")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return _from_recipients(exc)
    if isinstance(exc, smtplib.SMTPResponseException):
        return _from_code(exc.smtp_code, str(exc))
    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
        return MailTemporaryError(str(exc))
    return MailTemporaryError(str(exc))


def _from_recipients(exc: smtplib.SMTPRecipientsRefused) -> Exception:
    """Відмова по конкретній адресі — найчастіший hard bounce.

    Беремо найгірший код серед адресатів: у нас адресат один, але формат
    словника загальний, і мовчки брати перший-ліпший означало б залежати від
    порядку.
    """
    codes = [code for code, _ in exc.recipients.values()]
    worst = max(codes, default=550)
    return _from_code(worst, f"Адресу відхилено: {exc.recipients}")


def _from_code(code: int | None, message: str) -> Exception:
    """4xx — повторити, 5xx — назавжди, решта — вважаємо тимчасовим."""
    if code in _AUTH_CODES:
        return MailAuthError(f"SMTP відхилив автентифікацію ({code}): {message}")
    if code is not None and 400 <= code < 500:
        return MailTemporaryError(f"SMTP просить повторити ({code}): {message}")
    if code is not None and 500 <= code < 600:
        return MailRejectedError(f"SMTP відмовив остаточно ({code}): {message}")
    return MailTemporaryError(message)


# ───────────────────────────── адреса відправника ─────────────────────────────


def _normalize_sender(sender: str) -> str:
    """`EMAIL_FROM` → коректний заголовок `From`.

    Приймаємо і «OLX Monitor <bot@example.com>», і голе «bot@example.com».
    Не-ASCII в імені кодується, адреса лишається як є: інакше кирилиця в
    `EMAIL_FROM` перетворилася б на нечитабельний заголовок.
    """
    name, address = parseaddr(sender)
    if not address:  # pragma: no cover — порожній EMAIL_FROM ловить конфіг
        return sender
    return formataddr((name, address))


def _sender_domain(sender: str) -> str | None:
    """Домен відправника — для `Message-ID`."""
    _, address = parseaddr(sender)
    _, _, domain = address.partition("@")
    return domain or None
