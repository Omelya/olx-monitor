"""Межа між доставкою і конкретним каналом.

Щоб додати канал, треба написати модуль, який відповідає `ChannelSender`, і
зареєструвати його в `ChannelRegistry`. Цикл доставки при цьому не змінюється
жодним рядком: він знає лише протокол, чотири наслідки з `errors.py` і те, що
темп відправки кожен канал тримає сам.

Три методи протоколу — це рівно те, чого доставка не може вирішити за канал:

* `type` — за яким `notification_channels.type` шукати цей модуль;
* `destination()` — куди фізично шле цей канал (chat_id, адреса, endpoint).
  Він же відповідає на питання «канал узагалі налаштований?»: `None` означає
  «прив'язку не завершили», і доставка не має вгадувати це за формою `config`.
  Значення слугує ще й ключем темпу: ліміти зовнішніх API — на адресата, а не
  на рядок у нашій таблиці;
* `max_messages_per_run` — скільки повідомлень одному адресату за прохід.
  Коли фільтр за раз знаходить тридцять новинок, різниця між «прийшло» і
  «прийшло з блокуванням» — це саме така стеля, і в кожного каналу вона своя.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from app.models import (
    ChannelType,
    Listing,
    NotificationChannel,
    NotificationSourceKind,
    NotificationType,
)
from app.notifications import PriceShift
from app.services.price_drop import PriceDrop


@dataclass(frozen=True, slots=True)
class NotificationPayload:
    """Що саме сталося — у вигляді, придатному для будь-якого каналу.

    Оголошення передається об'єктом моделі, бо кожен канал форматує його
    по-своєму (Telegram — HTML із фото, пошта — лист), а `photo_url` — окремо:
    у async SQLAlchemy звернення до незавантаженого зв'язку це не «повільніше»,
    а виняток. Хто робив запит, той і вирішив, що підвантажив.

    **Джерело — пара «назва + вид», а не сама назва.** Подію породжує або
    фільтр, або стеження за окремим оголошенням, і канал пише про них різне:
    «🔎 Фільтр «Смартфони»» проти «👁 Стеження». Виводити це з тексту назви
    (порожня — значить стеження?) означало б вгадувати, тому вид приходить
    машиночитно — рівно як `seller_is_business` у `ListingView`.
    """

    type: NotificationType
    listing: Listing
    #: Ім'я фільтра або заголовок оголошення, за яким стежать: у стеження
    #: власного імені немає й не планується (`app/models/listing_watch.py`).
    source_name: str
    source_kind: NotificationSourceKind
    photo_url: str | None = None
    #: `notifications.id` — ключ ідемпотентності для тих каналів, де адресат
    #: може отримати те саме двічі. Трьом каналам для людей він не потрібен:
    #: повтор там видно оком, а Telegram і push ще й склеюють повідомлення за
    #: `tag`. Потрібен вебхуку: за таймаутом ми повторюємо запит, який міг уже
    #: дійти, і відсіяти дубль здатен лише отримувач — за цим числом
    #: (`app/webhook/messages.py`).
    #:
    #: `None` буває лише в навантаженні, зібраному руками (тести): цикл
    #: доставки заповнює його завжди.
    event_id: int | None = None
    #: Про яке падіння йдеться — лише для `price_drop`. Обидві ціни приходять
    #: із самої події (`notifications.event_key`), а не з поточного стану
    #: оголошення: воно могло подешевшати ще раз, поки подія стояла в черзі, а
    #: повідомлення має відповідати тому, що ми вирішили надіслати.
    price_drop: PriceDrop | None = None
    #: Про яку зміну ціни йдеться — лише для `price_change` (подія стеження).
    #: Окреме поле від `price_drop`, бо це різні події: там падіння у фільтра з
    #: порогами проти спаму, тут зміна в **будь-який** бік у стеження. Ціни так
    #: само приходять із самої події, а не з оголошення.
    price_shift: PriceShift | None = None


class ChannelSender(Protocol):
    """Модуль одного каналу доставки."""

    @property
    def type(self) -> ChannelType: ...

    @property
    def max_messages_per_run(self) -> int: ...

    def destination(self, channel: NotificationChannel) -> str | None:
        """Куди шле цей канал. `None` — канал не налаштований до кінця."""
        ...

    async def send(self, channel: NotificationChannel, payload: NotificationPayload) -> None:
        """Надіслати. Будь-яка невдача — виняток із `app/channels/errors.py`."""
        ...


class ChannelRegistry:
    """Які канали цей процес уміє доставляти.

    Реєстр збирається в композиційному корені (`app/tasks/delivery.py`), а не
    імпортується модулями каналів: так у тестах підставляється фальшивий
    канал, а вимкнути справжній — це прибрати його з одного списку.
    """

    def __init__(self, senders: Iterable[ChannelSender]) -> None:
        self._senders = {sender.type: sender for sender in senders}

    @property
    def types(self) -> list[ChannelType]:
        """Типи каналів, які має сенс розглядати при розведенні події.

        Канал, модуля до якого в цьому процесі немає, — не «активний канал»:
        інакше подія вічно висіла б у черзі, чекаючи на транспорт, якого не
        існує.
        """
        return list(self._senders)

    def get(self, channel_type: ChannelType) -> ChannelSender | None:
        return self._senders.get(channel_type)
