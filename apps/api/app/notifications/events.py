"""Що сталося зі стеженням — факти події, незалежні від каналу.

Три канали розповідають про ті самі чотири події, і без спільного місця вони
розійшлися б: Telegram казав би «подорожчало», лист — «ціна змінилася», а push
мовчав би про двотижневу відстрочку. Тому тут — факти, а розмітка лишається
поканальною, рівно як у `content.py`.

**Чому не `PriceDrop`.** Той модуль про **фільтри**: у нього пороги проти
спаму, відлік від уже сповіщеної ціни й тверде правило «підвищення не
сповіщає ніколи» (`app/services/price_drop.py`). Стеження — протилежний
випадок: людина обрала конкретне оголошення й хоче знати про зміну в **будь-який**
бік. Розширити `PriceDrop` до «зміни» означало б зламати саме те правило, на
яке він спирається, тож типів два, а формат ключа — один (`ARROW`), і саме
його читають обидва.

**Ціни — з події, а не з оголошення.** Подія могла постояти в черзі, і поки
вона там стояла, оголошення могло змінитися ще раз. Обіцяти в повідомленні
одне число, а показувати інше — гірше, ніж запізнитися на хвилину. Тому
`PriceShift` збирається з `notifications.event_key` і більше нікуди не
дивиться. Це той самий принцип, що в `_price_lines()`
(`app/telegram/messages.py`) і в `PriceDrop`.

**Нечитабельний ключ — не привід не доставити.** `parse()` віддає `None`, канал
шле повідомлення в загальному вигляді, а рядок у лозі показує, що зламалося.
Так само зроблено в `delivery._price_drop()`: одна зіпсована подія не має
коштувати людині сповіщення.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

from app.models import REMOVED_GRACE_PERIOD, NotificationType
from app.notifications.content import format_amount, format_percent

#: Роздільник цін у ключі події. Стрілка, а не дефіс: у самій ціні її не буває.
#:
#: ⚠️ **Копія константи з `app/services/price_drop.py`, і копія навмисна.**
#: Імпортувати її звідти не можна: `app.services.__init__` тягне
#: `app.services.channels`, той — `app.telegram`, а той — цей пакет, тобто
#: `app.notifications` замикав би коло на самому собі (докладно про цей самий
#: капкан — у докстрінгу `app/telegram/messages.py`). Напрямок залежності тут
#: зворотний: спільний вміст сповіщення не має знати сервісів.
#:
#: Щоб копія не розійшлася з оригіналом мовчки, її звіряє окремий тест
#: (`tests/test_watch_event_facts.py`).
ARROW: Final = "→"

#: Ціни немає (вакансії, «віддам даром») — у ключі події саме це, а не порожньо.
#: Той самий символ, що пише `app/services/watches.py`.
NO_PRICE: Final = "—"

#: Скільки знаків після коми — стільки ж, скільки в `numeric(14,2)`.
_SCALE: Final = Decimal("0.01")
_PERCENT_SCALE: Final = Decimal("0.1")

#: Форматів у ключа два, і розрізняти їх треба **до** розбору сторін, а не
#: жадібною регуляркою на обидва одразу. Спільна валюта стоїть у самому кінці
#: (`29500.00→27800.00 UAH`), і одна регулярка на всі випадки віддавала б її
#: правій стороні як «власну» — тобто читала б звичайне падіння ціни як зміну
#: валюти. Тому спершу окремий взірець на формат зі спільною валютою.
_AMOUNT: Final = r"\d+(?:\.\d+)?"
_CURRENCY: Final = r"[A-Z]{1,3}"

#: `29500.00→27800.00 UAH` і `—→27800.00 UAH`: валюта одна на обидві ціни.
_SHARED_KEY_RE: Final = re.compile(
    rf"^(?P<was>{_AMOUNT}|{NO_PRICE}){ARROW}(?P<now>{_AMOUNT}|{NO_PRICE})"
    rf"(?: (?P<currency>{_CURRENCY}))?$"
)

#: `500.00 USD→500.00 UAH`: валюта змінилася, тож вона стоїть при кожній ціні.
_SIDE: Final = rf"(?:{_AMOUNT} {_CURRENCY}|{NO_PRICE})"
_SPLIT_KEY_RE: Final = re.compile(rf"^(?P<was>{_SIDE}){ARROW}(?P<now>{_SIDE})$")


@dataclass(frozen=True, slots=True)
class Price:
    """Одна сторона зміни: сума й валюта. `amount is None` — ціни не було."""

    amount: Decimal | None
    currency: str | None


def prices_comparable(left: Price, right: Price) -> bool:
    """Чи є що порівнювати: обидві ціни на місці й валюта та сама.

    Єдине формулювання цього правила на весь сервіс. Його вже ділять три канали
    через `PriceShift.comparable` (пошта, Telegram, push показують різницю рівно
    тоді, коли вона є), а `PriceDrop.between()` відмовляється рахувати падіння
    за тією ж умовою. Цільова ціна стеження — четвертий читач: «нижче 20 000 ₴»
    не має сенсу для оголошення в доларах, і вирішувати це власним `if`-ом
    означало б завести другий діалект того самого правила.

    Функція, а не метод, саме тому: сторони порівняння не завжди «було» і
    «стало». У порога це «ціна зараз» і «те, чого людина чекає», — не зміна в
    часі, але та сама умова порівнянності.
    """
    return left.amount is not None and right.amount is not None and left.currency == right.currency


@dataclass(frozen=True, slots=True)
class PriceShift:
    """Зміна ціни в будь-який бік — те, чого `PriceDrop` навмисно не вміє.

    Напрямок — окреме питання, і канал має ставити його явно (`is_drop` /
    `is_rise`), а не порівнювати числа сам: тоді «подорожчало» й «подешевшало»
    неможливо переплутати ні в одному з трьох каналів.

    ⚠️ **Зміна валюти — не зміна ціни.** 500 USD проти 500 UAH порівнювати
    немає чого (те саме правило, що в `PriceDrop.between()`), тому `amount` і
    `percent` там `None`: канал покаже «було → стало» без різниці, бо будь-яка
    різниця тут була б вигадкою.
    """

    was: Price
    now: Price

    @property
    def currency_changed(self) -> bool:
        """Чи продавець перевиставив ціну в іншій валюті."""
        return self.was.currency != self.now.currency

    @property
    def comparable(self) -> bool:
        """Чи є що віднімати: обидві ціни на місці й валюта та сама."""
        return prices_comparable(self.was, self.now)

    @property
    def amount(self) -> Decimal | None:
        """На скільки змінилася — завжди додатне число; напрямок окремо."""
        if not self.comparable:
            return None
        assert self.was.amount is not None and self.now.amount is not None
        return abs(self.now.amount - self.was.amount)

    @property
    def percent(self) -> Decimal | None:
        """На скільки змінилася у відсотках — округлено, це число для людини."""
        if not self.comparable or not self.was.amount:
            return None
        amount = self.amount
        assert amount is not None and self.was.amount is not None
        return (amount * 100 / self.was.amount).quantize(_PERCENT_SCALE)

    @property
    def is_drop(self) -> bool:
        """Подешевшало. Незрівнянні ціни — ні те, ні те."""
        if not self.comparable:
            return False
        assert self.was.amount is not None and self.now.amount is not None
        return self.now.amount < self.was.amount

    @property
    def is_rise(self) -> bool:
        """Подорожчало — теж подія: людина стежить саме за цим оголошенням."""
        if not self.comparable:
            return False
        assert self.was.amount is not None and self.now.amount is not None
        return self.now.amount > self.was.amount

    @classmethod
    def parse(cls, event_key: str) -> PriceShift | None:
        """Відновити зміну з ключа події. `None` — ключ не наш або зіпсований.

        М'яко, а не винятком: у таблиці можуть лежати рядки, створені старішим
        кодом або руками, і одне нечитабельне сповіщення не має валити ні
        доставку, ні сторінку історії. Той самий підхід, що в `PriceDrop.parse()`.

        Формати два, обидва пише `app/services/watches.py`:

        * `29500.00→27800.00 UAH` — валюта одна на обидві ціни;
        * `500.00 USD→500.00 UAH` — валюта змінилася, тож вона при кожній.

        Спільний формат перевіряється **першим**: інакше валюта з хвоста
        дісталася б правій ціні як власна, і звичайне падіння читалося б як
        зміна валюти — тобто повідомлення втратило б і різницю, і напрямок.
        """
        text = event_key.strip()
        try:
            shared = _SHARED_KEY_RE.match(text)
            if shared is not None:
                currency = shared["currency"]
                return cls(was=_side(shared["was"], currency), now=_side(shared["now"], currency))
            split = _SPLIT_KEY_RE.match(text)
            if split is not None:
                return cls(was=_side(split["was"], None), now=_side(split["now"], None))
        except InvalidOperation:  # pragma: no cover — регулярка вже звірила формат
            return None
        return None


def _side(raw: str, shared: str | None) -> Price:
    """Одна сторона ключа → ціна. Валюта — власна, а якщо своєї немає, спільна."""
    if raw == NO_PRICE:
        return Price(amount=None, currency=shared)
    parts = raw.split(" ", 1)
    amount = Decimal(parts[0]).quantize(_SCALE)
    return Price(amount=amount, currency=parts[1] if len(parts) > 1 else shared)


def is_watch_event(type_: NotificationType) -> bool:
    """Чи це подія стеження — на відміну від двох подій фільтра.

    Питання ставиться переліком, а не «усе, що не `new_listing`»: саме такий
    здогад у задачі 556 змусив історію малювати «Знайдено нове» на всьому
    підряд, включно з подіями, яких тоді ще не існувало.
    """
    return type_ in _WATCH_EVENTS


_WATCH_EVENTS: Final = frozenset(
    {
        NotificationType.PRICE_CHANGE,
        NotificationType.CONTENT_CHANGE,
        NotificationType.LISTING_REMOVED,
        NotificationType.LISTING_RESTORED,
    }
)


def format_grace_period() -> str:
    """«14 днів» — рівно стільки, скільки триватиме перевірка знятого.

    ⚠️ Число береться з `REMOVED_GRACE_PERIOD`, а не пишеться в текст руками.
    Це обіцянка, яку сервіс дає людині в трьох каналах одночасно, і
    розсинхронізуватися з кодом, що її виконує, вона не має права: змінити
    відстрочку й забути про три рядки тексту — надто легко.

    ⚠️ **Днями, коли їх ціле число.** Поки відстрочка тривала добу, «24 години»
    читалися нормально; двотижневі «336 годин» людина мусила б ділити в голові.
    Годинами лишається все, що на цілі дні не лягає, — щоб підрізана до 36 годин
    відстрочка не перетворилася на брехливі «1 день».
    """
    total = REMOVED_GRACE_PERIOD.total_seconds()
    days, remainder = divmod(int(total // 3600), 24)
    if days and not remainder:
        return f"{days} {_declension(days, 'день', 'дні', 'днів')}"
    hours = int(total // 3600)
    return f"{hours} {_declension(hours, 'годину', 'години', 'годин')}"


def _declension(count: int, one: str, few: str, many: str) -> str:
    """Українське відмінювання за числом — те саме правило, що в `apps/web`."""
    if count % 10 == 1 and count % 100 != 11:
        return one
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return few
    return many


#: Що сказати про кожну подію стеження — одним рядком, без розмітки.
#:
#: ⚠️ Позначки тут навмисно **різні для кожної події**: перше, що людина бачить
#: у сповіщенні, — це саме вона, і «знято» під значком 🆕 читалося б як
#: «знайшли нове». Решта макета при цьому не змінюється — див. докстрінг
#: `app/telegram/messages.py`.
_TITLES: Final[dict[NotificationType, tuple[str, str]]] = {
    NotificationType.CONTENT_CHANGE: ("📝", "Опис змінено"),
    NotificationType.LISTING_REMOVED: ("🔴", "Оголошення знято"),
    NotificationType.LISTING_RESTORED: ("✅", "Оголошення повернулося"),
    # Подія фільтра, а не стеження, — тому в `_WATCH_EVENTS` її немає. Підпис
    # їй потрібен на відміну від `new_listing` і `price_drop`: без нього
    # «дешевше за типову» неможливо відрізнити від звичайної новинки, а вся
    # цінність події саме в цьому твердженні.
    NotificationType.CHEAP_PRICE: ("💰", "Дешевше за типову ціну"),
}


def event_mark(type_: NotificationType, shift: PriceShift | None = None) -> str:
    """Перша позначка повідомлення — єдине, що видно ще до тексту.

    Для зміни ціни вона залежить від напрямку: 📉 і 📈 розрізняються з одного
    погляду, тоді як однакова позначка змусила б читати числа, щоб зрозуміти,
    подешевшало чи подорожчало.
    """
    if type_ is NotificationType.PRICE_CHANGE:
        return "📈" if shift is not None and shift.is_rise else "📉"
    marked = _TITLES.get(type_)
    return marked[0] if marked else "🆕"


def event_title(type_: NotificationType, shift: PriceShift | None = None) -> str | None:
    """Про що ця подія — рядком для людини. `None` — подія без власного підпису.

    `None` для `new_listing` і `price_drop` навмисно: у них підпис — це сам
    заголовок оголошення, і додавати над ним «Знайдено нове» означало б
    підписати очевидне. Макет цих двох ця задача не міняє взагалі.
    """
    if type_ is NotificationType.PRICE_CHANGE:
        if shift is None:
            return "Ціна змінилася"
        # Порядок перевірок — від найконкретнішого. «Ціна впала» на ключі
        # `—→500.00 UAH` було б неправдою: там ціни не було взагалі, і
        # порівнювати нема з чим — рівно як при зміні валюти.
        if shift.was.amount is None:
            return "З'явилася ціна"
        if shift.now.amount is None:
            return "Ціну прибрано"
        if shift.currency_changed:
            return "Ціну перевиставлено в іншій валюті"
        return "Ціна зросла" if shift.is_rise else "Ціна впала"
    titled = _TITLES.get(type_)
    return titled[1] if titled else None


#: Як назвати зріз, у якому рахували медіану. 🔴 Показувати обов'язково:
#: «дешевше за типову в цьому місті» й «дешевше за типову по Україні» —
#: твердження різної ваги, і надрукувати їх однаково означало б ввести людину в
#: оману (§7.32). Місто й область не називаються поіменно навмисно: зріз
#: береться з гео **оголошення**, і воно поруч у тій самій картці.
_SCOPE_NAMES: Final[dict[str, str]] = {
    "city": "в цьому місті",
    "region": "в цій області",
    "country": "по Україні",
}


def cheap_price_notice(
    price: Decimal,
    *,
    median_low: Decimal,
    median_high: Decimal | None,
    currency: str | None,
    scope: str,
    percent: Decimal,
) -> str:
    """«Дешевше за типову ціну <зріз> на 24,1%: типова 23 700–31 600 грн».

    Єдине формулювання цього твердження на всі канали — рівно з тієї ж причини,
    що й решта цього модуля: без спільного місця Telegram сказав би «нижче
    ринку», лист — «вигідна пропозиція», а push промовчав би про зріз.

    🔴 **Обидві межі кошика друкуються, і зводити їх в одне число не можна.**
    Ані `(low + high) / 2`, ані «≈ 27 000»: кошик і є та точність, з якою
    медіана відома (`app/services/price_aggregates.py`,
    `median_from_buckets`). Одне число на його місці було б обіцянкою
    точності, якої в даних немає.

    🔴 **`median_high is None` — це «і вище», а не «даних немає».** Останній
    кошик шкали не має стелі, тому там друкується «від 56 200 грн», а не
    діапазон із вигаданою правою межею й не «невідомо».

    ⚠️ Валюта — оголошення, і в тексті вона одна на всі три числа: розподіл
    рахувався лише за рядками цієї валюти, без перерахунку за курсом.
    """
    where = _SCOPE_NAMES.get(scope, "")
    head = f"Дешевше за типову ціну {where}".rstrip()
    if median_high is None:
        # Останній кошик шкали: стелі немає, і вигадувати її не можна.
        typical = f"від {format_amount(median_low, currency)}"
    else:
        # Валюта одна на обидві межі, тож при нижній вона зайва: розподіл
        # рахувався лише в валюті оголошення, змішаних діапазонів не буває.
        typical = f"{format_amount(median_low, None)}–{format_amount(median_high, currency)}"
    return f"{head} на {format_percent(percent)}%: типова {typical}"


def removal_notice() -> str:
    """Те, чого людина не знає про зняте оголошення, — і через що пише в підтримку.

    Без цього рядка «Оголошення знято» читається як «сервіс за ним більше не
    стежить», і далі людина або йде скаржитися, або вирішує, що все зламалося.
    Насправді перевірка триває — і сказати про це має кожен канал.
    """
    return f"Перевірятимемо ще {format_grace_period()} — раптом оголошення повернеться."
