"""Факти події стеження: розбір ключа й підписи, спільні для трьох каналів.

Тут доводиться те, від чого залежать усі три канали одразу: що з `event_key`
відновлюються саме ті ціни, які поїхали в подію, і що напрямок зміни
визначається явно, а не «на око» з двох чисел.

Формати ключів визначає `app/services/watches.py` — і саме звідти вони тут
беруться дослівно, а не переписуються руками.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from app.models import REMOVED_GRACE_PERIOD, NotificationType
from app.notifications import (
    ARROW,
    PriceShift,
    event_mark,
    event_title,
    format_grace_period,
    is_watch_event,
    removal_notice,
)
from app.notifications import events as events_module
from app.services import watches
from app.services.price_drop import ARROW as PRICE_DROP_ARROW

# ──────────────────────────── формат ключа ────────────────────────────


def test_arrow_matches_the_one_events_are_written_with() -> None:
    """Копія константи в `app/notifications/events.py` не має розійтися з оригіналом.

    Імпортувати `ARROW` із `app.services.price_drop` той модуль не може —
    замкнулося б коло імпортів, — тому константа продубльована, а звіряє їх
    цей тест.
    """
    assert ARROW == PRICE_DROP_ARROW


def test_reads_the_key_written_by_the_watch_pass() -> None:
    """Ключ пише `price_event_key()`, читає `PriceShift` — і мають зійтися."""
    key = watches.price_event_key(
        Decimal("29500"), Decimal("27800"), was_currency="UAH", currency="UAH"
    )

    shift = PriceShift.parse(key)

    assert shift is not None
    assert (shift.was.amount, shift.now.amount) == (Decimal("29500.00"), Decimal("27800.00"))
    # Валюта одна на обидві ціни — і саме її бачать обидві сторони.
    assert (shift.was.currency, shift.now.currency) == ("UAH", "UAH")
    assert not shift.currency_changed


def test_a_shared_currency_is_not_mistaken_for_a_currency_change() -> None:
    """⚠️ Валюта в хвості ключа належить обом цінам, а не правій.

    Жадібна регулярка віддавала б `UAH` правій стороні як «власну», і звичайне
    падіння ціни читалося б як зміна валюти — тобто повідомлення втратило б і
    різницю, і напрямок.
    """
    shift = PriceShift.parse("29500.00→27800.00 UAH")

    assert shift is not None
    assert not shift.currency_changed
    assert shift.amount == Decimal("1700.00")


def test_currency_change_keeps_both_currencies_and_refuses_to_subtract() -> None:
    """500 USD проти 500 UAH — порівнювати нічого, і вигадувати різницю не можна."""
    key = watches.price_event_key(
        Decimal("500"), Decimal("500"), was_currency="USD", currency="UAH"
    )

    shift = PriceShift.parse(key)

    assert shift is not None
    assert shift.currency_changed
    assert (shift.was.currency, shift.now.currency) == ("USD", "UAH")
    assert shift.amount is None
    assert shift.percent is None
    assert not shift.is_drop and not shift.is_rise


def test_missing_price_is_readable_on_either_side() -> None:
    """«Віддам даром» → ціна і навпаки: обидва боки читаються, а не падають."""
    appeared = PriceShift.parse(
        watches.price_event_key(None, Decimal("500"), was_currency=None, currency="UAH")
    )
    assert appeared is not None
    assert appeared.was.amount is None
    assert appeared.now.amount == Decimal("500.00")
    assert appeared.amount is None

    removed = PriceShift.parse(
        watches.price_event_key(Decimal("500"), None, was_currency="UAH", currency=None)
    )
    assert removed is not None
    assert removed.now.amount is None


def test_unreadable_key_is_none_and_not_an_exception() -> None:
    """Зіпсований ключ не має валити ні доставку, ні сторінку історії."""
    assert PriceShift.parse("зовсім не ключ") is None
    assert PriceShift.parse("") is None
    assert PriceShift.parse("29500.00") is None


# ──────────────────────────── напрямок ────────────────────────────


def test_direction_is_explicit_in_both_ways() -> None:
    """Подорожчання — теж подія, і воно не має вдавати падіння."""
    down = PriceShift.parse("29500.00→27800.00 UAH")
    up = PriceShift.parse("27800.00→29500.00 UAH")

    assert down is not None and up is not None
    assert down.is_drop and not down.is_rise
    assert up.is_rise and not up.is_drop
    # Різниця в грошах однакова, а напрямок — ні: саме тому він окремим полем.
    assert down.amount == up.amount == Decimal("1700.00")


def test_percent_is_counted_from_the_old_price() -> None:
    """5,8% від 29 500 — те саме число, що в Telegram і в листі."""
    shift = PriceShift.parse("29500.00→27800.00 UAH")

    assert shift is not None
    assert shift.percent == Decimal("5.8")


# ──────────────────────────── підписи подій ────────────────────────────


def test_each_watch_event_has_its_own_mark_and_title() -> None:
    """Чотири події — чотири різні перші позначки, а не одна на всіх."""
    marks = {
        event_mark(type_)
        for type_ in (
            NotificationType.CONTENT_CHANGE,
            NotificationType.LISTING_REMOVED,
            NotificationType.LISTING_RESTORED,
        )
    }

    assert len(marks) == 3
    # І жодна з них не «знайшли нове»: саме через це історія раніше брехала.
    assert "🆕" not in marks


def test_price_change_mark_shows_the_direction() -> None:
    """📉 і 📈 видно ще до тексту — читати числа, щоб зрозуміти, не треба."""
    assert event_mark(NotificationType.PRICE_CHANGE, PriceShift.parse("100.00→90.00 UAH")) == "📉"
    assert event_mark(NotificationType.PRICE_CHANGE, PriceShift.parse("90.00→100.00 UAH")) == "📈"


def test_titles_say_what_actually_happened() -> None:
    assert event_title(NotificationType.LISTING_REMOVED) == "Оголошення знято"
    assert event_title(NotificationType.LISTING_RESTORED) == "Оголошення повернулося"
    assert event_title(NotificationType.CONTENT_CHANGE) == "Опис змінено"
    assert (
        event_title(NotificationType.PRICE_CHANGE, PriceShift.parse("90.00→100.00 UAH"))
        == "Ціна зросла"
    )


def test_incomparable_prices_get_an_honest_title() -> None:
    """«Ціна впала» на ключі без ціни з одного боку було б просто неправдою."""
    assert (
        event_title(NotificationType.PRICE_CHANGE, PriceShift.parse("—→500.00 UAH"))
        == "З'явилася ціна"
    )
    assert (
        event_title(NotificationType.PRICE_CHANGE, PriceShift.parse("500.00 USD→500.00 UAH"))
        == "Ціну перевиставлено в іншій валюті"
    )


def test_unreadable_key_still_gets_a_neutral_title() -> None:
    """Ключ не прочитався — подія лишається подією, а не новинкою."""
    assert event_title(NotificationType.PRICE_CHANGE, None) == "Ціна змінилася"


def test_filter_events_keep_no_title_of_their_own() -> None:
    """Макет «знайшли нове» і «ціна впала» ця задача не міняє взагалі."""
    assert event_title(NotificationType.NEW_LISTING) is None
    assert event_title(NotificationType.PRICE_DROP) is None
    assert event_mark(NotificationType.NEW_LISTING) == "🆕"


# ──────────────────────────── відстрочка ────────────────────────────


def test_grace_period_text_follows_the_constant() -> None:
    """Обіцянка в трьох каналах не має розійтися з кодом, який її виконує.

    ⚠️ Цілі доби називаються днями, а не годинами: двотижневі «336 годин»
    людина мусила б ділити в голові. Все, що на цілі дні не лягає, лишається
    годинами — інакше підрізана до 36 годин відстрочка стала б «1 день».
    """
    hours = int(REMOVED_GRACE_PERIOD.total_seconds() // 3600)
    days, remainder = divmod(hours, 24)

    assert format_grace_period() == (f"{days} днів" if not remainder else f"{hours} годин")
    assert str(days if not remainder else hours) in removal_notice()


def test_grace_period_text_declines_the_number() -> None:
    """Відмінювання — на відомих точках, бо «14 день» видно лише людині."""
    with_hours = {
        1: "1 годину",
        3: "3 години",
        36: "36 годин",
    }
    for hours, expected in with_hours.items():
        with patch.object(events_module, "REMOVED_GRACE_PERIOD", timedelta(hours=hours)):
            assert format_grace_period() == expected

    with_days = {
        1: "1 день",
        2: "2 дні",
        14: "14 днів",
        21: "21 день",
    }
    for days, expected in with_days.items():
        with patch.object(events_module, "REMOVED_GRACE_PERIOD", timedelta(days=days)):
            assert format_grace_period() == expected


def test_removal_notice_promises_further_checks() -> None:
    """Саме цього людина не знає — і через це пише в підтримку."""
    notice = removal_notice()

    assert "Перевірятимемо" in notice
    assert "повернеться" in notice


# ──────────────────────────── перелік подій ────────────────────────────


def test_watch_events_are_listed_and_filter_events_are_not() -> None:
    """Питання ставиться переліком, а не «усе, що не new_listing»."""
    assert is_watch_event(NotificationType.PRICE_CHANGE)
    assert is_watch_event(NotificationType.CONTENT_CHANGE)
    assert is_watch_event(NotificationType.LISTING_REMOVED)
    assert is_watch_event(NotificationType.LISTING_RESTORED)
    assert not is_watch_event(NotificationType.NEW_LISTING)
    assert not is_watch_event(NotificationType.PRICE_DROP)
