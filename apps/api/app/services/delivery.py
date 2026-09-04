"""Розведення подій по каналах: `pending` → `sent` або `failed`.

Опитування фільтрів створює **події** в `notifications` (`app/services/
polling.py`), трекінг додає до них «ціна впала» (`app/services/price_drop.py`),
і на цьому обидва зупиняються. Тут кожна подія перетворюється на рядки
доставки — по одному на кожен активний канал користувача — і кожен з них
або їде, або фіксує причину, чому не поїхав. Тип події цикл доставки не
розбирає: він однаково розводить будь-яку, а що саме написати — знає модуль
каналу.

Рішення, які варто пояснити.

**Подія розводиться по всіх каналах, а не по «головному».** Користувач із
Telegram і поштою отримує обидва повідомлення, і падіння одного каналу не
заважає другому: рядки доставки незалежні, а канал, який щойно впав,
відкладається лише сам. Що вміє конкретний канал — знає його модуль
(`app/channels/`), і додати новий означає написати модуль і покласти його в
реєстр, а не вписати ще один `if` сюди.

**Одна доставка — одна транзакція.** Рядок береться `SELECT ... FOR UPDATE
SKIP LOCKED` з умовою `status = 'pending'`, і статус фіксується одразу після
відправки, а не в кінці пачки. Наслідки: паралельний воркер пропускає зайняті
рядки, а падіння процесу посеред проходу коштує щонайбільше одного повторного
повідомлення — того, яке вже пішло, але статус якого не встиг зафіксуватися.
Зворотний варіант (позначати `sent` до відправки) втрачав би сповіщення
мовчки, а це гірше.

**Темп на адресата.** Пауза між повідомленнями в один чат — усередині модуля
каналу, а тут стеля на прохід: `ChannelSender.max_messages_per_run`. Коли
фільтр за раз знаходить тридцять новинок, користувач отримує їх порціями, а не
обстрілом; решта лишається `pending` до наступного циклу.

**Пачка — для каналу, який уміє її скласти.** Канал оголошує
`max_events_per_message`, і в трьох із чотирьох там одиниця: вебхук тримає
ідемпотентність на `event_id` у тілі, Telegram і push показують подію карткою
(`app/channels/base.py`). Пошта — виняток, і саме через неї цикл трохи
складніший, ніж «взяв рядок — надіслав»: скільки подій назбиралося одній
адресі, видно лише коли черга проходу скінчилася, тож доставки такого каналу
чекають кінця проходу й їдуть пачками (`_flush`). Три речі при цьому
лишаються недоторканими:

* **рядок доставки — на пару «подія × канал», як і був.** Лист на три новинки
  не склеює три рядки в один: кожна подія має свій статус, і впалий лист
  робить `failed` кожну з них окремо. Міграції для групування не знадобилося
  жодної;
* **стеля рахує повідомлення, а не події** — тож згрупований лист не обходить
  темп: три листи лишаються трьома листами;
* **решта каналів не змінилася жодним рядком**: пачка з однієї події — це
  дослівно те, що робилося раніше.

**Відмова адресата — не тимчасова помилка.** `ChannelRejectedError` (для
Telegram це 403) означає, що доставляти нікуди й далі: канал деактивується, і
до кінця проходу в нього не стукаємо. Ретраїти таке вічно — найпростіший спосіб
отримати обмеження на весь сервіс.

**Немає жодного активного каналу — це `failed`, а не вічний `pending`.**
Інакше черга росла б у користувача, який нічого не підключив, а в день
підключення вибухнула б сотнею старих оголошень. Тепер це властивість
користувача (жодного каналу), а не одного каналу, і в базі вона видима: подія
отримує рядок доставки без каналу з причиною `no_channel`.

**Підсумок події — похідне від її доставок.** `notifications.delivery_status`
згортається так: `pending`, поки хоч одна доставка в черзі; інакше `sent`,
якщо хоч одна доїхала; інакше `failed`. Порядок саме такий, бо це ще й черга:
подія з однією надісланою і однією відкладеною доставкою має повернутися сюди
наступним циклом, а не зникнути з неї як «доставлена».
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.channels import (
    ChannelRegistry,
    ChannelRejectedError,
    ChannelSender,
    ChannelSendError,
    ChannelThrottledError,
    ChannelUnavailableError,
    NotificationPayload,
)
from app.core.config import settings
from app.models import (
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    Listing,
    ListingWatch,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    NotificationSourceKind,
    User,
)
from app.notifications import PriceShift, event_detail
from app.services.channels import ChannelService
from app.services.cheap_price import CheapPrice
from app.services.price_drop import PriceDrop

logger = logging.getLogger(__name__)

#: Текст у `error`, коли надсилати нікуди. Машиночитна причина лежить поруч,
#: у `notification_deliveries.failure`, — цей рядок лише для людини.
NO_CHANNEL_ERROR: Final = "Немає активного каналу доставки: жоден канал не підключений"


@dataclass(slots=True)
class DeliveryReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery.

    Рахуються **доставки**, а не події: в однієї події їх стільки, скільки в
    користувача каналів, і «надіслано 2» на одну новинку — це не помилка.
    """

    sent: int = 0
    failed: int = 0
    #: Каналів вимкнено через відмову адресата.
    deactivated: int = 0
    #: Свідомо лишили в черзі: стеля на адресата або довга пауза від каналу.
    #: Тут же події, які взагалі не розводилися, бо канал користувача щойно
    #: відклали, — доставки в них ще немає, а рахувати їх десь треба.
    postponed: int = 0
    #: Рядок уже забрав хтось інший або він уже не `pending`.
    skipped: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


class NotificationDispatcher:
    """Один прохід по черзі подій: розвести по каналах і надіслати."""

    def __init__(self, session: AsyncSession, registry: ChannelRegistry) -> None:
        self._session = session
        self._registry = registry
        self._channels = ChannelService(session)
        #: Канали, в які цього проходу більше не стукаємо: відмовили або
        #: просять чекати.
        self._paused: set[int] = set()
        #: Кому цього проходу вимкнули або притримали канал — щоб решту його
        #: черги не спалити як «немає каналу».
        self._paused_users: set[int] = set()
        #: Скільки повідомлень уже пішло кожному адресату. Ключ — саме адресат
        #: (`тип`, `destination`), а не рядок каналу: ліміти зовнішніх API
        #: рахуються на чат чи адресу.
        self._per_destination: Counter[tuple[str, str]] = Counter()
        #: Доставки, відкладені до кінця проходу, — по каналах, які вміють
        #: скласти кілька подій в одне повідомлення. Ключ саме канал, а не
        #: адресат: пачка їде одним повідомленням, а повідомлення надсилається
        #: в конкретний канал.
        self._collected: dict[tuple[ChannelType, int], list[int]] = {}

    async def run(self, *, limit: int | None = None) -> DeliveryReport:
        batch = limit if limit is not None else settings.notification_delivery_batch_size
        notification_ids = await self._pending_ids(batch)
        if not notification_ids:
            return DeliveryReport()

        report = DeliveryReport()
        for notification_id in notification_ids:
            await self._dispatch_one(notification_id, report)
        await self._flush(report)

        logger.info(
            "Доставка: надіслано=%s, невдало=%s, відкладено=%s, каналів вимкнено=%s",
            report.sent,
            report.failed,
            report.postponed,
            report.deactivated,
        )
        return report

    # ─────────────────────────────── черга ───────────────────────────────

    async def _pending_ids(self, limit: int) -> list[int]:
        """Черга: найдавніші згори, лише живих користувачів.

        Деактивований користувач сповіщень не отримує (`docs/schema.md`), але
        його події лишаються `pending` — акаунт можуть увімкнути назад.

        Те саме й для **видаленого**, і тут це не дрібниця: без цієї умови
        людина, яка щойно видалила акаунт, продовжувала б отримувати листи з
        черги, що встигла набратися до видалення. Події теж лишаються
        `pending` — акаунт можуть відновити протягом двох тижнів
        (`app/services/accounts.py`), і тоді черга поїде далі сама. Не встигли
        відновити — події зникнуть разом з акаунтом при прибиранні.
        """
        statement = (
            select(Notification.id)
            .join(User, User.id == Notification.user_id)
            .where(
                Notification.delivery_status == DeliveryStatus.PENDING,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(Notification.created_at, Notification.id)
            .limit(limit)
        )
        return list(await self._session.scalars(statement))

    async def _claim_event(self, notification_id: int) -> Notification | None:
        """Забрати подію під лок. `None` — її вже хтось обробляє або обробив."""
        statement = (
            select(Notification)
            .where(
                Notification.id == notification_id,
                Notification.delivery_status == DeliveryStatus.PENDING,
            )
            .with_for_update(skip_locked=True, of=Notification)
        )
        notification: Notification | None = await self._session.scalar(statement)
        return notification

    # ────────────────────────────── одна подія ──────────────────────────────

    async def _dispatch_one(self, notification_id: int, report: DeliveryReport) -> None:
        """Розвести подію по каналах і спробувати доставити кожну."""
        notification = await self._claim_event(notification_id)
        if notification is None:
            await self._session.rollback()
            report.skipped += 1
            return

        channels = await self._channels.active_channels(
            notification.user_id, types=self._registry.types
        )
        if not channels:
            if notification.user_id in self._paused_users:
                # Канал у нього був — ми самі його щойно вимкнули або
                # притримали. Спалити решту черги як «немає каналу» означало б
                # втратити її назавжди.
                await self._session.rollback()
                report.postponed += 1
                return
            await self._no_channel(notification)
            logger.info(
                "Подія %s: у користувача %s немає активного каналу доставки",
                notification_id,
                notification.user_id,
            )
            report.failed += 1
            return

        delivery_ids = await self._ensure_deliveries(notification, channels)
        # Лок на подію відпускаємо: далі кожна доставка живе у власній
        # транзакції, і тримати подію зайнятою на весь час відправки означало б
        # блокувати паралельний воркер на секунди мережевого очікування.
        await self._session.commit()

        for delivery_id in delivery_ids:
            await self._deliver_one(delivery_id, report)

        await self._resummarize(notification_id)

    async def _ensure_deliveries(
        self, notification: Notification, channels: list[NotificationChannel]
    ) -> list[int]:
        """Створити рядки доставки — по одному на канал. Повертає їх id.

        `ON CONFLICT DO NOTHING` на `(notification_id, channel_id)`: повторний
        прохід (наприклад, після відкладеної доставки) не створює других
        рядків, а бере ті самі.
        """
        statement = (
            pg_insert(NotificationDelivery)
            .values(
                [
                    {
                        "notification_id": notification.id,
                        "channel_id": channel.id,
                        "channel_type": channel.type,
                    }
                    for channel in channels
                ]
            )
            .on_conflict_do_nothing(
                index_elements=[
                    NotificationDelivery.notification_id,
                    NotificationDelivery.channel_id,
                ],
                index_where=NotificationDelivery.channel_id.isnot(None),
            )
        )
        await self._session.execute(statement)
        return list(
            await self._session.scalars(
                select(NotificationDelivery.id)
                .where(
                    NotificationDelivery.notification_id == notification.id,
                    NotificationDelivery.status == DeliveryStatus.PENDING,
                )
                .order_by(NotificationDelivery.id)
            )
        )

    async def _no_channel(self, notification: Notification) -> None:
        """Зафіксувати «надсилати нікуди» рядком доставки, а не порожнечею.

        Так історія відповідає на питання «чому не прийшло» рядком у базі, і
        причина в ньому машиночитна (`failure = no_channel`), а не вгадується
        з тексту помилки.
        """
        self._session.add(
            NotificationDelivery(
                notification_id=notification.id,
                channel_id=None,
                channel_type=None,
                status=DeliveryStatus.FAILED,
                error=NO_CHANNEL_ERROR,
                failure=DeliveryFailure.NO_CHANNEL,
            )
        )
        notification.delivery_status = DeliveryStatus.FAILED
        notification.error = NO_CHANNEL_ERROR
        await self._session.commit()

    # ───────────────────────────── одна доставка ─────────────────────────────

    async def _claim_delivery(self, delivery_id: int) -> NotificationDelivery | None:
        """Забрати доставку під лок — той самий прийом, що й з подією.

        Разом із рядком підвантажується все, що знадобиться для відправки:
        канал, сама подія, оголошення з фото і **джерело — обидва**. Стеження
        тягнеться так само, як фільтр, і не «про запас»: у async SQLAlchemy
        звернення до незавантаженого зв'язку — це не «повільніше», а виняток
        (той самий закон, що описаний у `build_listing_view`), тож пропущений
        `selectinload` упав би не на фільтрах, а рівно на подіях стеження.
        Саме тут, а не раніше:
        відкат сусідньої доставки (відкладеної чи невдалої) знеціннює об'єкти
        сесії, і зібраний до нього payload розсипався б лінивим завантаженням
        посеред async-коду.

        `selectinload`, а не `joinedload`: `FOR UPDATE` не поєднується з
        зовнішнім з'єднанням, а окремі запити на зв'язки — поєднується.
        """
        statement = (
            select(NotificationDelivery)
            .where(
                NotificationDelivery.id == delivery_id,
                NotificationDelivery.status == DeliveryStatus.PENDING,
            )
            .with_for_update(skip_locked=True, of=NotificationDelivery)
            .options(
                selectinload(NotificationDelivery.channel),
                selectinload(NotificationDelivery.notification)
                .selectinload(Notification.listing)
                .selectinload(Listing.photos),
                selectinload(NotificationDelivery.notification).selectinload(Notification.filter),
                selectinload(NotificationDelivery.notification)
                .selectinload(Notification.watch)
                .selectinload(ListingWatch.listing),
            )
        )
        delivery: NotificationDelivery | None = await self._session.scalar(statement)
        return delivery

    async def _deliver_one(self, delivery_id: int, report: DeliveryReport) -> None:
        delivery = await self._claim_delivery(delivery_id)
        if delivery is None:
            await self._session.rollback()
            report.skipped += 1
            return

        target = await self._target([delivery], report)
        if target is None:
            return
        sender, channel, destination = target

        if sender.max_events_per_message > 1:
            # Канал уміє скласти кілька подій в одне повідомлення. Скільки їх
            # назбирається саме цій адресі, видно лише коли черга проходу
            # скінчиться, — тож доставка чекає там (`_flush`), а не їде
            # поодинці зараз. Лок відпускаємо: тримати рядок зайнятим до кінця
            # проходу означало б блокувати паралельний воркер надовго.
            self._collected.setdefault((sender.type, channel.id), []).append(delivery.id)
            await self._session.rollback()
            return

        await self._send([delivery], sender, channel, destination, report)

    async def _target(
        self, deliveries: list[NotificationDelivery], report: DeliveryReport
    ) -> tuple[ChannelSender, NotificationChannel, str] | None:
        """Чим і куди шлемо — або `None`, і тоді рішення вже зафіксоване.

        Усе, що доводиться звірити до відправки: чи не притримали канал цього
        проходу, чи він ще живий, чи є в цьому процесі його модуль і чи відома
        адреса. Наслідок «не шлемо» фіксується тут же — рядком у базі або
        рахунком у звіті, — тому виклик або отримує ціль, або більше нічого не
        винен.

        Пачка однорідна за побудовою (один канал, отже й одна адреса), тож
        перевірки в неї спільні, а наслідок один на всі її рядки.
        """
        if deliveries[0].channel_id in self._paused:
            await self._session.rollback()
            report.postponed += len(deliveries)
            return None

        channel = deliveries[0].channel
        sender = self._registry.get(channel.type) if channel is not None else None
        if channel is None or not channel.is_active or sender is None:
            # Канал від'єднали або вимкнули між розведенням і відправкою (чи
            # модуля до нього в цьому процесі немає). Це не збій каналу —
            # доставляти просто нікуди, і лишати рядок `pending` не можна:
            # подія висіла б у черзі вічно.
            await self._fail(deliveries, NO_CHANNEL_ERROR, failure=DeliveryFailure.NO_CHANNEL)
            report.failed += len(deliveries)
            return None

        destination = sender.destination(channel)
        if destination is None:
            await self._fail(
                deliveries,
                "Канал не налаштований до кінця: адреса доставки невідома",
                failure=DeliveryFailure.NO_CHANNEL,
            )
            report.failed += len(deliveries)
            return None

        return sender, channel, destination

    async def _send(
        self,
        deliveries: Sequence[NotificationDelivery],
        sender: ChannelSender,
        channel: NotificationChannel,
        destination: str,
        report: DeliveryReport,
    ) -> None:
        """Стеля на прохід і сама відправка. Чотири наслідки — і жодного
        знання про транспорт.

        ⚠️ **Стеля рахує повідомлення, а не події.** Саме це не дає групуванню
        стати способом обійти темп: три листи лишаються трьома листами, скільки
        б новинок у них не поїхало, а решта черги дочекається наступного циклу.

        Наслідок один на всю пачку — часткового успіху в протоколі немає
        (`app/channels/base.py`), — але рядок у базі кожна подія отримує свій:
        лист упав, і всі N стають `failed` окремими рядками.
        """
        key = (str(sender.type), destination)
        if self._per_destination[key] >= sender.max_messages_per_run:
            # Стеля на прохід: решта поїде наступним циклом, а не пачкою підряд.
            self._pause(channel)
            await self._session.rollback()
            report.postponed += len(deliveries)
            return

        # id заздалегідь: відкат нижче знецінить об'єкти, а лог має що написати.
        delivery_ids = [delivery.id for delivery in deliveries]
        batch = [_payload(delivery.notification) for delivery in deliveries]
        try:
            await sender.send(channel, batch)
        except ChannelRejectedError as exc:
            await self._fail(deliveries, str(exc), failure=DeliveryFailure.SEND_FAILED)
            await self._channels.deactivate(channel, reason=f"адресат відмовився ({exc})")
            self._pause(channel)
            report.failed += len(deliveries)
            report.deactivated += 1
            return
        except ChannelThrottledError as exc:
            # Пауза каналу довша за нашу стелю — лишаємо в черзі як є.
            self._pause(channel)
            await self._session.rollback()
            logger.warning("Доставки %s відкладено: %s", delivery_ids, exc)
            report.postponed += len(deliveries)
            return
        except ChannelUnavailableError as exc:
            # Наша поломка конфігурації, а не проблема користувача: чужі канали
            # не чіпаємо й черги не палимо — просто зупиняємо прохід.
            await self._session.rollback()
            logger.error("Доставку зупинено: %s", exc)
            raise
        except ChannelSendError as exc:
            await self._fail(deliveries, str(exc), failure=DeliveryFailure.SEND_FAILED)
            logger.warning("Доставки %s не виконано: %s", delivery_ids, exc)
            report.failed += len(deliveries)
            return

        self._per_destination[key] += 1
        await self._mark_sent(deliveries)
        report.sent += len(deliveries)

    def _pause(self, channel: NotificationChannel) -> None:
        """Більше не стукати в цей канал до кінця проходу."""
        self._paused.add(channel.id)
        self._paused_users.add(channel.user_id)

    async def _mark_sent(self, deliveries: Sequence[NotificationDelivery]) -> None:
        """Одна мітка часу на пачку: поїхали вони одним повідомленням."""
        sent_at = datetime.now(UTC)
        for delivery in deliveries:
            delivery.status = DeliveryStatus.SENT
            delivery.sent_at = sent_at
            delivery.error = None
            delivery.failure = None
        await self._session.commit()

    async def _fail(
        self, deliveries: Sequence[NotificationDelivery], error: str, *, failure: DeliveryFailure
    ) -> None:
        """Зафіксувати невдачу. Рядки лишаються — це і є історія доставки.

        Наслідок один на всю пачку, але **рядок у кожної події свій**: лист на
        три новинки, який не пішов, робить `failed` усі три — кожну своїм
        рядком зі своєю причиною. Саме тому групування не зажадало ні міграції,
        ні зміни `notification_deliveries`.
        """
        for delivery in deliveries:
            delivery.status = DeliveryStatus.FAILED
            delivery.error = error[:2000]
            delivery.failure = failure
        await self._session.commit()

    # ──────────────────────────── пачка на адресата ────────────────────────────

    async def _flush(self, report: DeliveryReport) -> None:
        """Віддати каналам, які вміють групувати, зібране за прохід.

        Раніше кінця проходу пачки не існує: скільки новинок назбиралося одній
        адресі, відомо тільки коли черга скінчилася. Тому доставки таких
        каналів чекали тут — і саме тут «три новинки за прохід» стають одним
        листом, а не трьома.
        """
        collected = self._collected
        self._collected = {}
        for (channel_type, _channel_id), delivery_ids in collected.items():
            sender = self._registry.get(channel_type)
            if sender is None:  # pragma: no cover — реєстр за прохід не міняється
                continue
            await self._deliver_collected(sender, delivery_ids, report)

    async def _deliver_collected(
        self, sender: ChannelSender, delivery_ids: list[int], report: DeliveryReport
    ) -> None:
        """Зібране одному каналу — пачками по `max_events_per_message`.

        Порядок черги зберігається: рядки лежать так, як їх віддала черга
        подій, тож у листі новинки стоять від найдавнішої до найсвіжішої, як і
        приходили б окремими листами.

        Підсумок події перераховується в кінці, а не після кожної пачки: подія
        могла віддати рядки в різні пачки, і зводити її раніше означало б
        зводити наполовину.
        """
        size = max(sender.max_events_per_message, 1)
        touched: set[int] = set()
        for start in range(0, len(delivery_ids), size):
            deliveries = await self._claim_batch(delivery_ids[start : start + size], report)
            if not deliveries:
                continue
            touched.update(delivery.notification_id for delivery in deliveries)
            target = await self._target(deliveries, report)
            if target is None:
                continue
            _, channel, destination = target
            await self._send(deliveries, sender, channel, destination, report)

        for notification_id in sorted(touched):
            await self._resummarize(notification_id)

    async def _claim_batch(
        self, delivery_ids: list[int], report: DeliveryReport
    ) -> list[NotificationDelivery]:
        """Забрати під лок усю пачку — тим самим прийомом, що й одну доставку.

        Відкату між рядками немає навмисно: локи потрібні одночасно, бо
        повідомлення одне на всіх. Рядок, який уже забрав паралельний воркер,
        просто не потрапляє в пачку — `SKIP LOCKED` тут і рятує від очікування.
        """
        deliveries = []
        for delivery_id in delivery_ids:
            delivery = await self._claim_delivery(delivery_id)
            if delivery is None:
                report.skipped += 1
                continue
            deliveries.append(delivery)
        if not deliveries:
            await self._session.rollback()
        return deliveries

    # ───────────────────────────── підсумок події ─────────────────────────────

    async def _resummarize(self, notification_id: int) -> None:
        """Перерахувати підсумок події з її доставок.

        Окремою транзакцією й окремим запитом, бо між відправками ми свідомо
        відпускали лок: до цього моменту доставки могли змінитися ще й у
        паралельного воркера, і покладатися на те, що ми бачили на початку,
        не можна.
        """
        notification = await self._session.get(Notification, notification_id)
        if notification is None:  # pragma: no cover — подію видалили посеред проходу
            await self._session.rollback()
            return
        deliveries = list(
            await self._session.scalars(
                select(NotificationDelivery)
                .where(NotificationDelivery.notification_id == notification_id)
                .order_by(NotificationDelivery.id)
            )
        )
        notification.delivery_status = _summary_status(deliveries)
        notification.sent_at = min(
            (item.sent_at for item in deliveries if item.sent_at is not None), default=None
        )
        notification.error = next(
            (item.error for item in reversed(deliveries) if item.error is not None), None
        )
        await self._session.commit()


def _summary_status(deliveries: list[NotificationDelivery]) -> DeliveryStatus:
    """Підсумок події: `pending` → `sent` → `failed`, саме в такому порядку.

    `pending` сильніший за `sent` навмисно: це не лише те, що бачить
    користувач, а ще й черга. Подія з однією надісланою і однією відкладеною
    доставкою має повернутися в чергу наступним циклом.
    """
    statuses = {item.status for item in deliveries}
    if DeliveryStatus.PENDING in statuses:
        return DeliveryStatus.PENDING
    if DeliveryStatus.SENT in statuses:
        return DeliveryStatus.SENT
    return DeliveryStatus.FAILED


def _payload(notification: Notification) -> NotificationPayload:
    """Подія у вигляді, який зрозуміє будь-який канал.

    Джерело береться з того, що в події заповнене: `filter_id` або `watch_id`,
    і рівно одне з них непорожнє (`CHECK (num_nonnulls(...) = 1)`). Назва
    стеження — це заголовок оголошення: власного імені в стеження немає й не
    планується (`app/models/listing_watch.py`), тож вигадувати заглушку нема
    з чого. Обрізає її до `SOURCE_NAME_LIMIT` уже `build_listing_view`.

    Подія-сирота (обидва джерела `NULL`) сюди не доїде: така не пройшла б у
    базу. Але якби вона там опинилася — через ручний `INSERT` чи міграцію, —
    падати посеред проходу доставки на весь батч було б найгіршим наслідком,
    тому вид джерела в цьому разі лишається `filter` із порожньою назвою:
    повідомлення піде без рядка про джерело, а не не піде взагалі.
    """
    kind, name = _source(notification)
    return NotificationPayload(
        type=notification.type,
        listing=notification.listing,
        event_id=notification.id,
        source_name=name,
        source_kind=kind,
        photo_url=_first_photo(notification.listing),
        price_drop=_price_drop(notification),
        price_shift=_price_shift(notification),
        cheap_price=_cheap_price(notification),
    )


def _source(notification: Notification) -> tuple[NotificationSourceKind, str]:
    """Хто породив подію — вид і назва, придатна для показу людині."""
    if notification.watch is not None:
        return NotificationSourceKind.WATCH, notification.watch.listing.title
    if notification.filter is not None:
        return NotificationSourceKind.FILTER, notification.filter.name
    logger.warning(  # pragma: no cover — заборонено CHECK у схемі
        "Подія %s без джерела: ні filter_id, ні watch_id", notification.id
    )
    return NotificationSourceKind.FILTER, ""


def _price_drop(notification: Notification) -> PriceDrop | None:
    """Падіння ціни з ключа події — і жодного зайвого запиту в базу.

    Подія «ціна впала» несе обидві ціни в `event_key` саме для цього: канал
    складає «було → стало», не питаючи ні зліпків, ні сусідніх сповіщень.
    Нечитабельний ключ — не привід не доставити: повідомлення піде як звичайне,
    а рядок у лозі покаже, що саме зламалося.
    """
    if event_detail(notification.type) != "price_drop":
        return None
    drop = PriceDrop.parse(notification.event_key)
    if drop is None:
        logger.warning(
            "Подія %s: ключ падіння ціни %r не читається — шлю як звичайне сповіщення",
            notification.id,
            notification.event_key,
        )
    return drop


def _price_shift(notification: Notification) -> PriceShift | None:
    """Зміна ціни з ключа події `price_change` — і жодного зайвого запиту в базу.

    Дослівно те саме рішення, що в `_price_drop()` вище, і навмисно те саме:
    подія стеження несе обидві ціни в `event_key`, канал складає «було →
    стало», не питаючи ні зліпків, ні сусідніх сповіщень.

    Нечитабельний ключ — **не привід не доставити**: повідомлення піде в
    загальному вигляді (з поточною ціною й без напрямку), а рядок у лозі
    покаже, що саме зламалося. Мовчазна втрата сповіщення коштувала б людині
    більше, ніж повідомлення без цінового блоку.
    """
    if event_detail(notification.type) != "price_shift":
        return None
    shift = PriceShift.parse(notification.event_key)
    if shift is None:
        logger.warning(
            "Подія %s: ключ зміни ціни %r не читається — шлю як звичайне сповіщення",
            notification.id,
            notification.event_key,
        )
    return shift


def _cheap_price(notification: Notification) -> CheapPrice | None:
    """Твердження «дешевше за типову» з ключа події — і жодного запиту в базу.

    Дослівно те саме рішення, що в `_price_drop()` і `_price_shift()` вище, і
    навмисно те саме: подія несе в `event_key` усе, на чому стоїть твердження —
    ціну, обидві межі кошика, валюту й зріз, — тож канал складає текст, не
    питаючи ні агрегатів, ні бенчмарку вдруге. Це ще й єдиний спосіб лишитися
    чесним: межі кошика пливуть із часом, і повідомлення має показувати те, що
    ми вирішили надіслати, а не те, що стало правдою, поки воно стояло в черзі.

    Нечитабельний ключ — **не привід не доставити**: повідомлення піде в
    загальному вигляді (без блоку порівняння), а рядок у лозі покаже, що саме
    зламалося. Мовчазна втрата сповіщення коштувала б людині більше.

    ⚠️ Свій тип ця функція більше не називає сама: яка подія який блок несе —
    вирішує `event_detail()` (`app/notifications/events.py`), і саме там стоїть
    гейт повноти. Три власні `if`-и на три функції не мали жодного місця, де
    було б видно нерозібраний тип.
    """
    if event_detail(notification.type) != "cheap_price":
        return None
    cheap = CheapPrice.parse(notification.event_key)
    if cheap is None:
        logger.warning(
            "Подія %s: ключ низької ціни %r не читається — шлю як звичайне сповіщення",
            notification.id,
            notification.event_key,
        )
    return cheap


def _first_photo(listing: Listing) -> str | None:
    """Перше фото оголошення — зв'язок уже впорядкований за `position`."""
    return listing.photos[0].url if listing.photos else None
