"""Складання листів.

**Що показуємо** — не тут: факти про оголошення збирає спільний
`app/notifications/content.py`, той самий, з якого складається повідомлення в
Telegram. Тут — розмітка, і рішень у ній рівно чотири.

**Обидві частини обов'язкові.** Лист без `text/plain` фільтри вважають ознакою
масової розсилки, і він падає в спам ще до того, як людина його побачить. Тому
кожен білдер повертає і текст, і HTML, а тест перевіряє, що жодна з частин не
порожня.

**Стилі — інлайнові, верстка — таблицями.** Gmail вирізає `<style>` у частині
режимів, Outlook рендерить движком Word. Це не бажання «зробити красиво
по-старому», а єдина розмітка, яку однаково показують і поштовий клієнт, і
вебмейл.

**Посилання «відписатися» — у кожному листі.** Це і вимога законодавства
(GDPR/CAN-SPAM), і вимога доставлюваності: без видимої відписки люди тиснуть
«спам», а це найдорожчий сигнал із можливих. Той самий URL іде заголовком
`List-Unsubscribe`, щоб Gmail показав свою кнопку поруч із відправником.

**Екранування.** Заголовки OLX містять `<`, `>` і `&` — у HTML-частині вони
без екранування перетворюють лист на биту розмітку, а `href` з лапками
дозволив би вставити чужий атрибут.

**Один лист на кілька подій — і той самий лист на одну.** `build_digest_email`
приймає пачку, і пачка з однієї події складається рівно в те, що складалося
до групування: та сама тема, та сама розмітка, той самий текст. Це не
економія коду, а умова — інакше «звичайний» лист тихо змінився б від задачі
про пошту, і перевіряти довелося б два формати замість одного. Тому обидва
випадки збирають блок оголошення однією функцією (`_listing_block`,
`_listing_lines`), а різняться лише шапкою, темою і роздільником.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from app.core.config import settings
from app.mail.transport import OutgoingEmail
from app.models import NotificationSourceKind, NotificationType
from app.notifications import (
    ARROW,
    ListingView,
    Price,
    PriceShift,
    cheap_price_notice,
    event_title,
    format_amount,
    format_percent,
    removal_notice,
)

# ⚠️ Тільки для типів. Справжній імпорт `app.services.*` звідси замикає коло:
# `app.services.__init__` тягне `app.services.channels`, а той імпортує з
# `app.mail` — тобто з пакета, який на той момент ініціалізований лише
# наполовину. Ламається на процесі, який починає з пошти, а не з API. Та й
# напрямок залежності тут зворотний: складання листа не має знати сервісів.
# Той самий капкан і те саме рішення, що в `app/telegram/messages.py`.
if TYPE_CHECKING:
    from app.services.cheap_price import CheapPrice
    from app.services.price_drop import PriceDrop

#: Ширина «паперу» листа. 600 px — межа, за якою Outlook починає різати макет.
_WIDTH: Final = 600

#: Розмір фото з CDN OLX для листа. Менший за телеграмний (1000): картинка в
#: листі показується шириною 600 px, а зайві сотні кілобайт у пошті помітніші.
PHOTO_SIZE: Final = 600

_TEXT_COLOR: Final = "#1a1a1a"
_MUTED_COLOR: Final = "#6b7280"
_ACCENT_COLOR: Final = "#0f62fe"
_BORDER_COLOR: Final = "#e5e7eb"
_BACKGROUND: Final = "#f4f4f5"

_FONT: Final = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

_UNSUBSCRIBE_LABEL: Final = "Від'єднати пошту від сповіщень"

#: Чому подій у листі кілька. Не ввічливість: людина, яка звикла до окремого
#: листа на кожну новинку, без цього рядка вирішить, що решта загубилася.
_DIGEST_NOTE: Final = "Зібрали в один лист, щоб не надсилати кілька поспіль."

#: Межа між оголошеннями в згрупованому листі. `<hr>`, а не рамка блока:
#: Outlook малює його движком Word, і горизонтальна лінія — одна з небагатьох
#: речей, які там виглядають однаково з рештою клієнтів.
_RULE: Final = f'<hr style="border:0;border-top:1px solid {_BORDER_COLOR};margin:24px 0;">'

#: Те саме в текстовій частині: без видимої межі два оголошення читаються як
#: одне з дивними полями.
_TEXT_RULE: Final = ["", "————————", ""]

#: Скільки символів заголовка лишається в темі згрупованого листа. Менше за
#: поодинокі 70: попереду вже стоїть «3 сповіщення», а видно однаково ~60.
_DIGEST_TITLE_LIMIT: Final = 45


@dataclass(frozen=True, slots=True)
class LetterEvent:
    """Одна подія так, як її бачить лист.

    Рівно те з `NotificationPayload`, що впливає на розмітку, і вже у вигляді
    `ListingView`: складання листа не знає ні про моделі бази, ні про межі
    опису — їх вибрав канал (`app/channels/email.py`).

    `price_drop` — падіння у фільтра, `price_shift` — зміна у стеження (там
    напрямок буває будь-який). Це **різні події**, тому й поля різні
    (`app/channels/base.py`), а спільне в них одне: обидва несуть ціни **з
    події**, а не поточні — подія могла постояти в черзі. `cheap_price` —
    третє таке поле й третя подія: «дешевше за типову для сегмента».
    """

    view: ListingView
    event_type: NotificationType = NotificationType.NEW_LISTING
    price_drop: PriceDrop | None = None
    price_shift: PriceShift | None = None
    cheap_price: CheapPrice | None = None


def build_listing_email(
    address: str,
    view: ListingView,
    *,
    unsubscribe_url: str,
    event_type: NotificationType = NotificationType.NEW_LISTING,
    price_drop: PriceDrop | None = None,
    price_shift: PriceShift | None = None,
    cheap_price: CheapPrice | None = None,
) -> OutgoingEmail:
    """Лист про одне оголошення — знайдене або те, з яким щось сталося.

    Пачка з однієї події, і саме тому функція лишилася: більшість викликів
    (тестовий лист, тести формату) знають рівно одну подію, і змушувати їх
    складати список означало б платити за групування там, де його немає.
    """
    return build_digest_email(
        address,
        [LetterEvent(view, event_type, price_drop, price_shift, cheap_price)],
        unsubscribe_url=unsubscribe_url,
    )


def build_digest_email(
    address: str, events: Sequence[LetterEvent], *, unsubscribe_url: str
) -> OutgoingEmail:
    """Лист про пачку подій — від однієї до скількох дала доставка.

    ⚠️ **Пачка з однієї події складається в той самий лист, що й до
    групування** — до символу: та сама тема, та сама розмітка, той самий
    текст. Інакше задача про групування тихо змінила б вигляд звичайного
    листа, і перевіряти довелося б два формати замість одного.

    Що додає пачка з двох і більше: шапку з числом подій і рядком, чому вони
    разом, роздільник між оголошеннями і тему з тим самим числом. Самі блоки
    оголошень збираються тією ж парою функцій, що й поодинокий лист.

    ⚠️ **HTML і текст мають збігатися за змістом.** Обидві частини складаються
    з одного набору фактів (`_facts`, `_head`, `_notice_of`), а не пишуться
    двічі: інакше вони розійшлися б рівно тоді, коли лист відкриють у клієнті,
    який показує текстову частину.
    """
    if not events:
        raise ValueError("Лист без жодної події зібрати не можна")
    if len(events) == 1:
        return _single_letter(address, events[0], unsubscribe_url=unsubscribe_url)
    return _digest_letter(address, events, unsubscribe_url=unsubscribe_url)


def _single_letter(address: str, event: LetterEvent, *, unsubscribe_url: str) -> OutgoingEmail:
    """Лист про одну подію — рівно той, який складався до групування."""
    head = _head(event)
    return OutgoingEmail(
        to=address,
        subject=_subject(event.view, head, event.price_drop),
        html=_document(
            head or "Нове оголошення", _listing_block(event), unsubscribe_url=unsubscribe_url
        ),
        text=_plain(_listing_lines(event), unsubscribe_url=unsubscribe_url),
        headers=unsubscribe_headers(unsubscribe_url),
    )


def _digest_letter(
    address: str, events: Sequence[LetterEvent], *, unsubscribe_url: str
) -> OutgoingEmail:
    """Кілька подій одним листом: шапка, оголошення через межу, той самий підвал."""
    heading = f"{len(events)} {_events_word(len(events))}"
    body = _digest_heading(heading) + _RULE.join(_listing_block(item) for item in events)

    lines = [heading, _DIGEST_NOTE]
    for item in events:
        lines.extend([*_TEXT_RULE, *_listing_lines(item)])

    return OutgoingEmail(
        to=address,
        subject=_digest_subject(events),
        html=_document(heading, body, unsubscribe_url=unsubscribe_url),
        text=_plain(lines, unsubscribe_url=unsubscribe_url),
        headers=unsubscribe_headers(unsubscribe_url),
    )


def build_confirmation_email(address: str, *, confirm_url: str, ttl_hours: int) -> OutgoingEmail:
    """Лист із посиланням підтвердження адреси.

    Єдиний лист, який ми шлемо на **непідтверджену** адресу, — і саме тому в
    ньому немає нічого, крім підтвердження: ні оголошень, ні реклами. Якщо
    людина його не замовляла, вона нічого не втрачає, просто не натиснувши.

    Посилання «відписатися» тут не потрібне й було б безглуздим: підписки ще
    немає, а не підтвердити — це і є відмова.
    """
    body = "".join(
        [
            f'<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;'
            f'color:{_TEXT_COLOR};">Підтвердьте адресу</h1>',
            f'<p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:{_TEXT_COLOR};">'
            f"Хтось (сподіваємось, ви) додав <b>{_escape(address)}</b> як адресу для сповіщень "
            f"«{_escape(settings.brand_name)}». Поки адреса не підтверджена, ми на неї нічого "
            "не надсилаємо.</p>",
            _button(confirm_url, "Підтвердити адресу"),
            f'<p style="margin:16px 0 0;font-size:13px;line-height:1.6;color:{_MUTED_COLOR};">'
            f"Посилання діє {_hours(ttl_hours)} і спрацьовує один раз. "
            "Якщо ви цього не робили — просто видаліть лист, підписки не буде.</p>",
            f'<p style="margin:12px 0 0;font-size:12px;line-height:1.6;color:{_MUTED_COLOR};'
            'word-break:break-all;">Кнопка не працює? Скопіюйте посилання: '
            f"{_escape(confirm_url)}</p>",
        ]
    )
    text = "\n".join(
        [
            "Підтвердьте адресу",
            "",
            f"Хтось (сподіваємось, ви) додав {address} як адресу для сповіщень "
            f"«{settings.brand_name}».",
            "Поки адреса не підтверджена, ми на неї нічого не надсилаємо.",
            "",
            f"Підтвердити: {confirm_url}",
            "",
            f"Посилання діє {_hours(ttl_hours)} і спрацьовує один раз.",
            "Якщо ви цього не робили — просто видаліть лист, підписки не буде.",
            "",
            settings.brand_name,
        ]
    )
    return OutgoingEmail(
        to=address,
        subject=f"Підтвердьте адресу для сповіщень «{settings.brand_name}»",
        html=_document("Підтвердження адреси", body, unsubscribe_url=None),
        text=text,
    )


def build_account_verification_email(
    address: str, *, verify_url: str, ttl_hours: int
) -> OutgoingEmail:
    """Лист «підтвердьте пошту акаунта» — той, що йде одразу після реєстрації.

    Другий і останній лист, який ми шлемо на **непідтверджену** адресу (перший —
    `build_confirmation_email`), і за тим самим правилом: у ньому немає нічого,
    крім підтвердження. Не натиснути — це і є відмова, і людина, яка акаунта не
    заводила, нічого не втрачає.

    Від листа підтвердження адреси **сповіщень** він відрізняється не лише
    текстом: там ідеться про те, куди слати, а тут — про сам обліковий запис,
    і саме тому в тексті сказано, що без підтвердження не вийде нічого
    створити. Мовчазна кнопка, яка потім віддає 403, коштувала б людині
    півгодини здогадок.

    Посилання «відписатися» тут теж немає й бути не може: підписки ще немає, а
    від власного акаунта не відписуються.
    """
    body = "".join(
        [
            f'<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;'
            f'color:{_TEXT_COLOR};">Підтвердьте пошту акаунта</h1>',
            f'<p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:{_TEXT_COLOR};">'
            f"Хтось (сподіваємось, ви) зареєстрував <b>{_escape(address)}</b> "
            f"в сервісі «{_escape(settings.brand_name)}». "
            "Підтвердіть адресу — і зможете створювати фільтри й підключати сповіщення.</p>",
            _button(verify_url, "Підтвердити пошту"),
            f'<p style="margin:16px 0 0;font-size:13px;line-height:1.6;color:{_MUTED_COLOR};">'
            f"Посилання діє {_hours(ttl_hours)} і спрацьовує один раз. "
            "Якщо ви цього не робили — просто видаліть лист.</p>",
            f'<p style="margin:12px 0 0;font-size:12px;line-height:1.6;color:{_MUTED_COLOR};'
            'word-break:break-all;">Кнопка не працює? Скопіюйте посилання: '
            f"{_escape(verify_url)}</p>",
        ]
    )
    text = "\n".join(
        [
            "Підтвердьте пошту акаунта",
            "",
            f"Хтось (сподіваємось, ви) зареєстрував {address} в сервісі «{settings.brand_name}».",
            "Підтвердіть адресу — і зможете створювати фільтри й підключати сповіщення.",
            "",
            f"Підтвердити: {verify_url}",
            "",
            f"Посилання діє {_hours(ttl_hours)} і спрацьовує один раз.",
            "Якщо ви цього не робили — просто видаліть лист.",
            "",
            settings.brand_name,
        ]
    )
    return OutgoingEmail(
        to=address,
        subject=f"Підтвердьте пошту акаунта «{settings.brand_name}»",
        html=_document("Підтвердження пошти акаунта", body, unsubscribe_url=None),
        text=text,
    )


def build_test_email(address: str, *, unsubscribe_url: str) -> OutgoingEmail:
    """Те, що надсилає `POST /channels/{id}/test`."""
    body = "".join(
        [
            f'<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;'
            f"color:{_TEXT_COLOR};\">✅ Перевірка зв'язку</h1>",
            f'<p style="margin:0;font-size:15px;line-height:1.6;color:{_TEXT_COLOR};">'
            f"Це тестовий лист від сервісу «{_escape(settings.brand_name)}». Бачите його — "
            "отже, сповіщення про нові оголошення приходитимуть сюди.</p>",
        ]
    )
    text = _plain(
        [
            "Перевірка зв'язку",
            "",
            f"Це тестовий лист від сервісу «{settings.brand_name}». Бачите його — отже, "
            "сповіщення про нові оголошення приходитимуть сюди.",
        ],
        unsubscribe_url=unsubscribe_url,
    )
    return OutgoingEmail(
        to=address,
        subject=f"{settings.brand_name}: перевірка зв'язку",
        html=_document("Перевірка зв'язку", body, unsubscribe_url=unsubscribe_url),
        text=text,
        headers=unsubscribe_headers(unsubscribe_url),
    )


def unsubscribe_headers(url: str) -> dict[str, str]:
    """Заголовок `List-Unsubscribe` (RFC 2369).

    Без `List-Unsubscribe-Post` навмисно: одноклікова відписка (RFC 8058)
    зобов'язує приймати POST від самого поштового провайдера на цей URL, а в
    нас за посиланням відкривається сторінка з кнопкою — щоб сканер посилань у
    корпоративній пошті не відписав людину замість неї.
    """
    return {"List-Unsubscribe": f"<{url}>"}


# ──────────────────────────────── розмітка ────────────────────────────────


def _listing_block(event: LetterEvent) -> str:
    """Одне оголошення в тілі листа.

    Той самий блок і в поодинокому листі, і в кожному оголошенні згрупованого —
    саме тому групування не має де змінити вигляд звичайного листа.
    """
    view = event.view
    return "".join(
        [
            _photo(view),
            f'<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;'
            f'color:{_TEXT_COLOR};">{_escape(view.title)}</h1>',
            _event_title(_head(event)),
            _facts_table(_facts(event)),
            _notice(_notice_of(event)),
            _description(view.description),
            _button(view.url, "Відкрити на OLX"),
        ]
    )


def _listing_lines(event: LetterEvent) -> list[str]:
    """Те саме оголошення текстом — з того самого набору фактів, що й HTML."""
    view = event.view
    head = _head(event)
    notice = _notice_of(event)
    lines = [
        view.title,
        *([""] if head is None else ["", head]),
        "",
        *[f"{label}: {value}" for label, value in _facts(event)],
    ]
    if notice:
        lines.extend(["", notice])
    if view.description:
        lines.extend(["", view.description])
    lines.extend(["", f"Відкрити на OLX: {view.url}"])
    return lines


def _facts(event: LetterEvent) -> list[tuple[str, str]]:
    """Таблиця фактів про оголошення. Порожніх рядків у ній не буває.

    Подія міняє в ній рівно один рядок — ціновий; решта не змінюється, той
    самий принцип, що в Telegram (`app/telegram/messages.py`).
    """
    view = event.view
    rows = [
        _price_row(view, event.price_drop, event.price_shift),
        ("Місце", view.location),
        ("Продавець", view.seller),
        ("Опубліковано", view.published),
        _source_row(view),
    ]
    return [(label, value) for label, value in rows if value]


def _head(event: LetterEvent) -> str | None:
    """Підзаголовок «що сталося». Для новинки його немає — і не треба."""
    return event_title(event.event_type, event.price_shift)


def _notice_of(event: LetterEvent) -> str | None:
    """Рядок, який людина не вгадає сама: відстрочка або порівняння з ринком.

    Обидва — те, чого в самій картці оголошення немає. Твердження «дешевше за
    типову» складається спільним `cheap_price_notice()`, а не тут: три канали
    мусять сказати про це однаково, зі зрізом і обома межами кошика.
    """
    if event.event_type is NotificationType.LISTING_REMOVED:
        return removal_notice()
    if event.cheap_price is not None:
        cheap = event.cheap_price
        return cheap_price_notice(
            cheap.price,
            median_low=cheap.median_low,
            median_high=cheap.median_high,
            currency=cheap.currency,
            scope=cheap.scope.value,
            percent=cheap.percent,
        )
    return None


def _digest_heading(heading: str) -> str:
    """Шапка згрупованого листа: скільки подій і чому вони разом."""
    return (
        f'<p style="margin:0 0 4px;font-size:16px;font-weight:600;'
        f'color:{_TEXT_COLOR};">{_escape(heading)}</p>'
        f'<p style="margin:0 0 20px;font-size:13px;line-height:1.6;'
        f'color:{_MUTED_COLOR};">{_escape(_DIGEST_NOTE)}</p>'
    )


def _digest_subject(events: Sequence[LetterEvent]) -> str:
    """Тема згрупованого листа: скільки подій і перша з них.

    Число — першим: у списку листів рядок обрізається приблизно на 60
    символах, і «3 сповіщення» має потрапити в ту частину, яку видно без
    відкривання. Заголовок першого оголошення поруч — щоб лист не виглядав
    службовим повідомленням ні про що; решта чекає всередині.
    """
    title = events[0].view.title
    short = (
        title
        if len(title) <= _DIGEST_TITLE_LIMIT
        else f"{title[: _DIGEST_TITLE_LIMIT - 1].rstrip()}…"
    )
    return f"{len(events)} {_events_word(len(events))}: {short}"


def _events_word(count: int) -> str:
    """«3 сповіщення» / «5 сповіщень» — без бібліотек відмінювання.

    Гілок дві, а не три: у цього слова форма для одного і для двох-чотирьох
    збігається. Той самий прийом, що в `_hours()`.
    """
    if count % 10 in (1, 2, 3, 4) and count % 100 not in (11, 12, 13, 14):
        return "сповіщення"
    return "сповіщень"


def _source_row(view: ListingView) -> tuple[str, str]:
    """Рядок таблиці фактів про джерело — у двох джерел він різний.

    «Фільтр: «Смартфони»» для стеження був би неправдою: фільтра там немає, а
    підставляти в його шаблон заголовок оголошення означало б повторити те
    саме, що вже стоїть у заголовку листа. Тому в стеження свій підпис, а
    решта таблиці не змінюється — рівно як у Telegram
    (`app/telegram/messages.py`).
    """
    if view.source_kind is NotificationSourceKind.WATCH:
        return ("Джерело", "Стеження за оголошенням")
    return ("Фільтр", f"«{view.source_name}»")


def _price_row(
    view: ListingView, drop: PriceDrop | None, shift: PriceShift | None
) -> tuple[str, str]:
    """Ціна в таблиці фактів: одна для новинки, «було → стало» для зміни.

    Джерел зміни два, бо подій дві: `drop` — «ціна впала» у фільтра (напрямок
    там один і гарантований), `shift` — «ціна змінилася» у стеження, де
    напрямок буває будь-який. Рядок таблиці при цьому один навмисно: людина
    читає той самий факт, а різницю по суті несе слово «дешевше»/«дорожче».
    Той самий поділ, що в `_price_lines()` (`app/telegram/messages.py`), — три
    канали мають розходитись лише в розмітці.

    Ціни беруться **з події**, а не з оголошення: подія могла постояти в
    черзі, і показати не те число, яке ми обіцяли, гірше, ніж запізнитися.
    """
    if shift is not None:
        return ("Ціна", _shift_line(shift))
    if drop is None:
        return ("Ціна", view.price)
    money = format_amount(drop.amount, drop.currency)
    return ("Ціна", f"{_drop_pair(drop)} (дешевше на {money}, {format_percent(drop.percent)}%)")


def _drop_pair(drop: PriceDrop) -> str:
    """Дві ціни падіння — той самий рядок, що йде і в тему листа.

    Валюта в `PriceDrop` одна на обидві ціни, і це не спрощення: 500 USD
    замість 500 UAH — не знижка, а зміна валюти, і такої події тут не буває
    (`PriceDrop.between()`).
    """
    was = format_amount(drop.was, drop.currency)
    now = format_amount(drop.now, drop.currency)
    return f"{was} {ARROW} {now}"


def _shift_line(shift: PriceShift) -> str:
    """«Було → стало» зі стеження — з різницею, коли її є з чого рахувати.

    Дужки з різницею з'являються лише для порівнянних цін: при зміні валюти
    або коли ціни з одного боку не було, будь-яке число там було б вигаданим
    (те саме правило, що в `PriceDrop.between()`).
    """
    line = f"{_amount(shift.was)} {ARROW} {_amount(shift.now)}"

    amount = shift.amount
    percent = shift.percent
    if amount is None or percent is None or amount == 0:
        return line

    money = format_amount(amount, shift.now.currency)
    word = "дорожче" if shift.is_rise else "дешевше"
    return f"{line} ({word} на {money}, {format_percent(percent)}%)"


def _amount(price: Price) -> str:
    """Одна сторона «було → стало». Ціни не було — так і кажемо."""
    if price.amount is None:
        return "ціни не було"
    return format_amount(price.amount, price.currency)


def _event_title(title: str | None) -> str:
    """Підзаголовок «що сталося». Для новинки його немає — і не треба."""
    if title is None:
        return ""
    return (
        f'<p style="margin:0 0 16px;font-size:16px;font-weight:600;'
        f'color:{_TEXT_COLOR};">{_escape(title)}</p>'
    )


def _notice(notice: str | None) -> str:
    """Рядок про відстрочку перевірки — те, чого людина не вгадає сама.

    Помітно виділений: без нього «оголошення знято» читається як «сервіс за ним
    більше не стежить», і саме через це пишуть у підтримку.
    """
    if not notice:
        return ""
    return (
        f'<p style="margin:0 0 16px;padding:10px 12px;background:{_BACKGROUND};'
        f'border-radius:8px;font-size:14px;line-height:1.6;color:{_MUTED_COLOR};">'
        f"{_escape(notice)}</p>"
    )


def _subject(
    view: ListingView, event_title: str | None = None, drop: PriceDrop | None = None
) -> str:
    """Тема — що сталося, заголовок і ціна: у списку листів видно саме її.

    Для подій стеження підпис іде **першим**: у списку листів рядок
    обрізається приблизно на 60 символах, і «Оголошення знято» має потрапити в
    ту частину, яку видно без відкривання. Для новинки теми не змінює нічого —
    вона лишається такою ж, як була.

    У падіння ціни власного підпису немає (`event_title` віддає для нього
    `None` навмисно — див. `app/notifications/events.py`), тож його роботу
    робить сама ціна: у темі стоїть пара «було → стало», а не одне число.
    Інакше лист про знижку в списку листів не відрізнявся б від листа про
    новинку жодним символом — тоді як у Telegram про неї каже позначка 📉, а в
    push стрілка в тілі. Різниця між каналами має лишатися в розмітці, а не в
    тому, що канал сказав. Числа тут теж із події, а не з оголошення: воно
    могло подешевшати ще раз, поки подія стояла в черзі.

    Назви фільтра в темі немає навмисно: службове «Фільтр: …» витіснило б те,
    заради чого лист відкривають.
    """
    title = view.title if len(view.title) <= 70 else f"{view.title[:69].rstrip()}…"
    if event_title is not None:
        return f"{event_title}: {title}"
    if drop is not None:
        return f"{title} — {_drop_pair(drop)}"
    return f"{title} — {view.price}"


def _document(title: str, body: str, *, unsubscribe_url: str | None) -> str:
    """Обгортка листа: шапка, вміст, підвал з відпискою."""
    brand = _escape(settings.brand_name)
    footer = (
        f'<p style="margin:0 0 8px;">'
        f'<a href="{_escape_attr(unsubscribe_url)}" style="color:{_MUTED_COLOR};">'
        f"{_UNSUBSCRIBE_LABEL}</a></p>"
        if unsubscribe_url
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_escape(title)}</title>
</head>
<body style="margin:0;padding:0;background:{_BACKGROUND};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:{_BACKGROUND};padding:24px 12px;">
<tr><td align="center">
<table role="presentation" width="{_WIDTH}" cellpadding="0" cellspacing="0" border="0"
       style="max-width:{_WIDTH}px;width:100%;background:#ffffff;border-radius:12px;
              border:1px solid {_BORDER_COLOR};font-family:{_FONT};">
<tr><td style="padding:20px 24px 0;font-size:13px;color:{_MUTED_COLOR};">{brand}</td></tr>
<tr><td style="padding:16px 24px 24px;">{body}</td></tr>
<tr><td style="padding:16px 24px 20px;border-top:1px solid {_BORDER_COLOR};
               font-size:12px;line-height:1.6;color:{_MUTED_COLOR};">
{footer}<p style="margin:0;">Ви отримали цей лист, бо підтвердили цю адресу
для сповіщень «{brand}».</p>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def _plain(lines: list[str], *, unsubscribe_url: str) -> str:
    """Текстова частина з тим самим підвалом, що й HTML."""
    return "\n".join(
        [
            *lines,
            "",
            "—",
            f"{_UNSUBSCRIBE_LABEL}: {unsubscribe_url}",
            f"Ви отримали цей лист, бо підтвердили цю адресу для сповіщень "
            f"«{settings.brand_name}».",
        ]
    )


def _photo(view: ListingView) -> str:
    """Фото оголошення. Немає — немає й порожньої рамки."""
    if not view.photo_url:
        return ""
    return (
        f'<img src="{_escape_attr(view.photo_url)}" width="{_WIDTH - 48}" alt=""'
        f' style="display:block;width:100%;max-width:{_WIDTH - 48}px;height:auto;'
        f'border-radius:8px;margin:0 0 16px;">'
    )


def _facts_table(facts: list[tuple[str, str]]) -> str:
    """Ціна, місце, продавець — таблицею, бо `<dl>` Outlook не розуміє."""
    rows = "".join(
        f'<tr><td style="padding:4px 12px 4px 0;font-size:14px;color:{_MUTED_COLOR};'
        f'white-space:nowrap;vertical-align:top;">{_escape(label)}</td>'
        f'<td style="padding:4px 0;font-size:14px;color:{_TEXT_COLOR};">{_escape(value)}</td></tr>'
        for label, value in facts
    )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"'
        f' style="margin:0 0 16px;">{rows}</table>'
    )


def _description(description: str | None) -> str:
    if not description:
        return ""
    return (
        f'<p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:{_TEXT_COLOR};">'
        f"{_escape(description)}</p>"
    )


def _button(url: str, label: str) -> str:
    """Кнопка-посилання. Саме `<a>`, а не `<button>`: у пошті немає форм."""
    return (
        f'<a href="{_escape_attr(url)}" style="display:inline-block;padding:12px 20px;'
        f"background:{_ACCENT_COLOR};color:#ffffff;text-decoration:none;border-radius:8px;"
        f'font-size:15px;font-weight:600;">{_escape(label)}</a>'
    )


def _hours(hours: int) -> str:
    """«24 години» / «1 годину» / «3 години» — без бібліотек відмінювання."""
    if hours % 10 == 1 and hours % 100 != 11:
        return f"{hours} годину"
    if hours % 10 in (2, 3, 4) and hours % 100 not in (12, 13, 14):
        return f"{hours} години"
    return f"{hours} годин"


def _escape(value: str) -> str:
    return html.escape(value, quote=False)


def _escape_attr(value: str) -> str:
    return html.escape(value, quote=True)
