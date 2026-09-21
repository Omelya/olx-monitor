"""Складання повідомлень для Telegram.

**Що показуємо** — не тут. Факти про оголошення (ціна з позначкою «договірна»,
місто й район, продавець, київський час) збирає спільний
`app/notifications/content.py`, і той самий набір бачить лист. Тут лишається
рівно те, чим Telegram відрізняється від пошти, — розмітка й ліміти.

**Екранування.** Заголовки OLX містять `<`, `>`, `&` («Xiaomi Redmi <Note 12>
& чохол»), і без екранування Telegram відповідає `can't parse entities` — тобто
сповіщення просто не доходить. Розмітка обрана HTML саме тому: небезпечних
символів рівно три, тоді як у Markdown екранувати доводиться `_ * [ ] ( ) ~ >
# + - = | { } . !` — і кожен пропущений ламає повідомлення.

**Довжина.** Підпис до фото в Telegram — 1024 символи, звичайне повідомлення —
4096. Опис оголошення легко довший за обидва, тому він обрізається, а якщо
підпис усе одно не влазить — фото відпадає й повідомлення йде текстом. Краще
без картинки, ніж помилка 400.

**Опис — це HTML.** У `listings.description` він уже очищений `strip_html()`
під час запису (`app/services/listings.py`), тож тут лишається лише обрізати
його до кількох рядків: сповіщення — це анонс, а не копія оголошення.

**Два типи події — один формат.** «Знайшли нове» і «ціна впала» різняться
першою позначкою (🆕 проти 📉) і ціновим блоком: замість однієї ціни —
закреслене «було», нове «стало» і різниця в грошах та відсотках. Решта рядків
однакова навмисно: людина щодня читає той самий макет, і зміна в ньому має
означати зміну по суті, а не інший шаблон.

**Джерело — той самий випадок різниці по суті.** Рядок про фільтр («🔎 Фільтр:
«Смартфони»») для стеження був би неправдою, тому в стеження свій рядок і своя
позначка («👁 Стеження»), а решта макета не змінюється жодним символом. Що саме
породило подію, повідомлення не вгадує за текстом назви: це приходить
машиночитно в `ListingView.source_kind`.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from app.core.config import settings
from app.models import Listing, NotificationSourceKind, NotificationType
from app.notifications import (
    ARROW,
    ListingView,
    Price,
    PriceShift,
    build_listing_view,
    cheap_price_notice,
    event_mark,
    event_title,
    format_amount,
    format_percent,
    removal_notice,
    shorten,
)

# ⚠️ Тільки для типів. Справжній імпорт `app.services.*` звідси замикає коло:
# `app.telegram` тягне цей модуль зі свого `__init__`, той — `app.services`,
# а `app.services.channels` імпортує `TelegramSender` із `app.telegram`, який
# на той момент ініціалізований лише наполовину. Ламається на процесі, який
# починає саме з `app.telegram` — тобто на боті (`python -m app.bot`), а не на
# API. Та й напрямок залежності тут зворотний: транспорт не має знати сервіси.
if TYPE_CHECKING:
    from app.services.cheap_price import CheapPrice
    from app.services.price_drop import PriceDrop

#: Ліміти Telegram (Bot API, `sendPhoto.caption` і `sendMessage.text`).
CAPTION_LIMIT: Final = 1024
MESSAGE_LIMIT: Final = 4096


@dataclass(frozen=True, slots=True)
class TelegramMessage:
    """Готове повідомлення: текст і, якщо є, картинка до нього."""

    text: str
    photo_url: str | None = None


def build_listing_message(
    listing: Listing,
    *,
    source_name: str,
    source_kind: NotificationSourceKind,
    photo_url: str | None = None,
    price_drop: PriceDrop | None = None,
    event_type: NotificationType = NotificationType.NEW_LISTING,
    price_shift: PriceShift | None = None,
    cheap_price: CheapPrice | None = None,
) -> TelegramMessage:
    """Сповіщення про одне оголошення.

    Подія вирішує рівно три речі: першу позначку, підпис під заголовком і
    ціновий блок. Решта рядків — місце, продавець, час, посилання — та сама
    для всіх типів події, і це навмисно: людина щодня читає той самий макет,
    і зміна в ньому має означати зміну по суті.

    `price_drop` — падіння у фільтра, `price_shift` — зміна у стеження (там
    напрямок буває будь-який). Обидва несуть ціни **з події**, а не поточні:
    подія могла постояти в черзі. `cheap_price` — третє твердження, «дешевше за
    типову для сегмента», і воно теж із події: межі кошика пливуть із часом.
    """
    view = build_listing_view(
        listing,
        source_name=source_name,
        source_kind=source_kind,
        photo_url=photo_url,
        description_limit=settings.telegram_description_max_chars,
    )
    photo = view.photo_url
    event = _Event(type=event_type, drop=price_drop, shift=price_shift, cheap=cheap_price)

    text = _render(view, with_description=True, event=event)
    if photo is not None and len(text) > CAPTION_LIMIT:
        text = _render(view, with_description=False, event=event)
    if photo is not None and len(text) > CAPTION_LIMIT:
        # Не влазить навіть без опису — картинка дорожча за повідомлення.
        photo = None
    if len(text) > MESSAGE_LIMIT:  # pragma: no cover — заголовок у 4 КБ
        text = _minimal(view, event=event)
    return TelegramMessage(text=text, photo_url=photo)


def build_test_message() -> TelegramMessage:
    """Те, що надсилає `POST /channels/{id}/test`."""
    return TelegramMessage(
        text=(
            "✅ <b>Перевірка зв'язку</b>\n\n"
            f"Це тестове повідомлення від сервісу «{settings.brand_name}». "
            "Бачите його — отже, сповіщення про нові оголошення приходитимуть сюди."
        )
    )


# ──────────────────────────────── збірка ────────────────────────────────


def _render(view: ListingView, *, with_description: bool, event: _Event) -> str:
    """Тіло повідомлення. Порядок рядків — від найважливішого до довідкового."""
    lines = [f"{event.mark} <b>{_escape(view.title)}</b>", ""]
    if event.title is not None:
        # Підпис події стоїть під заголовком, а не замість нього: людина шукає
        # очима саме оголошення, а «що з ним сталося» читає другим рухом.
        lines.append(f"<b>{_escape(event.title)}</b>")
    lines.extend(_price_lines(view, event.drop, event.shift))

    if view.location:
        lines.append(f"📍 {_escape(view.location)}")

    if view.seller:
        lines.append(f"{'🏢' if view.seller_is_business else '👤'} {_escape(view.seller)}")

    if view.published:
        lines.append(f"🕒 {_escape(view.published)}")

    lines.append(_source_line(view))

    notice = event.notice
    if notice is not None:
        lines.extend(["", f"<i>{_escape(notice)}</i>"])

    if with_description and view.description:
        lines.extend(["", _escape(view.description)])

    lines.extend(["", f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'])
    return "\n".join(lines)


def _minimal(view: ListingView, *, event: _Event) -> str:
    """Аварійний варіант: заголовок, ціна й посилання — і нічого більше.

    Ціна лишається навіть тут: у повідомленні про зміну вона і є весь сенс, а
    без неї «ціна впала» перетворюється на загадку. З тієї ж причини лишається
    підпис події: без нього «оголошення знято» не відрізнити від новинки.
    """
    price = "\n".join(_price_lines(view, event.drop, event.shift))
    title = f"<b>{_escape(event.title)}</b>\n\n" if event.title is not None else ""
    return (
        f"{event.mark} <b>{_escape(shorten(view.title, 60))}</b>\n\n"
        f"{title}"
        f"{price}\n\n"
        f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'
    )


def _source_line(view: ListingView) -> str:
    """Звідки прийшло сповіщення — рядок, який у двох джерел різний.

    Для стеження рядок «🔎 Фільтр: «Смартфони»» був би просто неправдою:
    жодного фільтра там немає, є оголошення, яке людина обрала сама, і
    підставляти в шаблон фільтра його заголовок означало б показати те саме
    двічі — вгорі як заголовок, унизу як «фільтр».

    Це той самий принцип, що й у двох типів події (див. докстрінг модуля):
    різниця в макеті означає різницю по суті, а не інший шаблон під ті самі
    дані. Тому позначка й слово свої, а місце в повідомленні — те саме.
    """
    if view.source_kind is NotificationSourceKind.WATCH:
        return "👁 Стеження за оголошенням"
    return f"🔎 Фільтр: «{_escape(view.source_name)}»"


@dataclass(frozen=True, slots=True)
class _Event:
    """Подія в тому вигляді, в якому її малює це повідомлення.

    Три поля разом відповідають на єдине питання «що саме сталося», і тримати
    їх укупі дешевше, ніж протягувати три аргументи крізь `_render`,
    `_minimal` і `_price_lines`.
    """

    type: NotificationType
    drop: PriceDrop | None = None
    shift: PriceShift | None = None
    cheap: CheapPrice | None = None

    @property
    def mark(self) -> str:
        """Перша позначка повідомлення — єдине, що видно ще до тексту."""
        if self.drop is not None:
            return "📉"
        return event_mark(self.type, self.shift)

    @property
    def title(self) -> str | None:
        """Підпис під заголовком. `None` — подія його не потребує."""
        if self.drop is not None:
            # Макет «ціна впала» ця задача не міняє: там про подію каже
            # позначка й ціновий блок, і другий підпис був би повтором.
            return None
        return event_title(self.type, self.shift)

    @property
    def notice(self) -> str | None:
        """Рядок, який людина не вгадає сама: відстрочка або порівняння з ринком.

        Обидва — саме те, чого в самій картці оголошення немає й вивести
        звідти неможливо. Твердження «дешевше за типову» складається спільним
        `cheap_price_notice()`, а не тут: три канали мусять сказати про це
        однаково, включно зі зрізом і обома межами кошика.
        """
        if self.type is NotificationType.LISTING_REMOVED:
            return removal_notice()
        if self.cheap is not None:
            return cheap_price_notice(
                self.cheap.price,
                median_low=self.cheap.median_low,
                median_high=self.cheap.median_high,
                currency=self.cheap.currency,
                scope=self.cheap.scope.value,
                percent=self.cheap.percent,
            )
        return None


def _price_lines(
    view: ListingView, drop: PriceDrop | None, shift: PriceShift | None = None
) -> list[str]:
    """Ціновий блок: одна ціна для новинки, «було → стало» для зміни.

    Для падіння показуються ціни **з події**, а не поточна ціна оголошення:
    подія могла постояти в черзі, а обіцяти в повідомленні одне число і
    показувати інше — гірше, ніж запізнитися на хвилину. Те саме правило й для
    `shift`: обидві ціни приходять із `notifications.event_key`.

    Джерел зміни два, бо подій дві: `drop` — «ціна впала» у фільтра (там
    напрямок один і гарантований), `shift` — «ціна змінилася» у стеження, де
    напрямок буває будь-який. Блок один навмисно: людина читає ті самі два
    рядки, а різницю по суті несе стрілка й слово.

    Сама стрілка — спільна `ARROW`, а не літерал: той самий символ розділяє
    ціни в ключі події й у двох інших каналах, і три копії одного символу
    розійшлися б тихо (`app/notifications/events.py`).
    """
    if shift is not None:
        return _shift_lines(view, shift)
    if drop is None:
        return [f"💰 {_escape(view.price)}"]
    was = _escape(format_amount(drop.was, drop.currency))
    now = _escape(format_amount(drop.now, drop.currency))
    amount = _escape(format_amount(drop.amount, drop.currency))
    return [
        f"💰 <s>{was}</s> {ARROW} <b>{now}</b>",
        f"🔻 Дешевше на {amount} ({format_percent(drop.percent)}%)",
    ]


def _shift_lines(view: ListingView, shift: PriceShift) -> list[str]:
    """«Було → стало» зі стеження — з різницею, коли її є з чого рахувати.

    Другий рядок з'являється лише для порівнянних цін: при зміні валюти або
    коли ціни з одного боку не було, будь-яка «різниця» була б вигаданим
    числом (те саме правило, що в `PriceDrop.between()`).
    """
    was = _escape(_side(shift.was, view))
    now = _escape(_side(shift.now, view))
    lines = [f"💰 <s>{was}</s> {ARROW} <b>{now}</b>"]

    amount = shift.amount
    percent = shift.percent
    if amount is None or percent is None or amount == 0:
        return lines

    money = _escape(format_amount(amount, shift.now.currency))
    if shift.is_rise:
        lines.append(f"🔺 Дорожче на {money} ({format_percent(percent)}%)")
    else:
        lines.append(f"🔻 Дешевше на {money} ({format_percent(percent)}%)")
    return lines


def _side(price: Price, view: ListingView) -> str:
    """Одна сторона «було → стало». Ціни не було — так і кажемо.

    `view.price` тут не годиться: це ціна **зараз**, а сторони беруться з
    події (див. `_price_lines`). Порожній рядок замість «Ціни не було»
    перетворив би блок на «💰 <s></s> → 500 грн» — тобто на загадку.
    """
    if price.amount is None:
        return "Ціни не було"
    return format_amount(price.amount, price.currency)


def _escape(value: str) -> str:
    """Текст → безпечний HTML. Лапки не чіпаємо: у тексті вони мають лишитися."""
    return html.escape(value, quote=False)


def _escape_attr(value: str) -> str:
    """Значення атрибута `href` — тут лапки екранувати обов'язково."""
    return html.escape(value, quote=True)
