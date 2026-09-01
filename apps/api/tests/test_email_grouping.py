"""Групування листів: три новинки за прохід — один лист, а не три.

Критерій М7 (`docs/roadmap.md`, §2.4) складається з двох половин, і кожна тут
окремим тестом: **один лист замість трьох** і **темп під тими самими
лімітами**. Друга половина важливіша за першу: згрупований лист, який дозволяє
надіслати більше листів за прохід або надіслати їх підряд без пауз, — це не
групування, а обхід захисту репутації домену.

Решта файлу — про те, що групування не з'їло на своєму шляху:

* **рядок доставки лишився на пару «подія × канал»**. Лист на три новинки не
  склеює три рядки в один, і саме тому для цієї задачі не знадобилося
  міграції. Впалий лист робить `failed` кожну з трьох подій окремим рядком;
* **решта каналів шле по одному повідомленню на подію**. Для вебхука це не
  смак, а контракт: його ідемпотентність тримається на `event_id` у тілі, і
  пачка зламала б у приймача єдиний спосіб не обробити подію двічі.

БД справжня, SMTP підставний — як і в `test_delivery.py`: перевіряється не
«чи покликали метод», а що лишилося в базі й що побачив адресат.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import (
    ChannelRegistry,
    ChannelSender,
    EmailChannelSender,
    TelegramChannelSender,
    WebhookChannelSender,
    WebPushChannelSender,
)
from app.core.config import settings
from app.mail import MailRejectedError, MailSender
from app.models import DeliveryStatus, Notification, User
from app.services.delivery import NotificationDispatcher
from app.telegram import TelegramSender
from app.webhook import WebhookSender
from app.webpush import WebPushSender
from tests.delivery_helpers import (
    ADDRESS,
    deliveries_of,
    make_email_channel,
    make_filter,
    make_listing,
    make_notification,
    make_user,
    make_webhook_channel,
)
from tests.mail_fakes import FakeMailTransport
from tests.telegram_fakes import FakeTransport, RecordingSleeper
from tests.webhook_fakes import FakeWebhookTransport
from tests.webpush_fakes import FakeWebPushTransport

#: Заголовки трьох «новинок» одного проходу. Різні навмисно: у згрупованому
#: листі має бути видно кожну, а однакові рядки цього не доведуть.
TITLES = ["iPhone 15 Pro 256GB", "Samsung S24 Ultra", "Pixel 9 Pro XL"]


async def setup_queue(
    session: AsyncSession, email: str, *, titles: list[str] = TITLES
) -> tuple[User, list[Notification]]:
    """Користувач із підтвердженою поштою і чергою новинок за один прохід."""
    user = await make_user(session, email)
    instance = await make_filter(session, user)
    await make_email_channel(session, user)
    notifications = []
    for index, title in enumerate(titles):
        listing = await make_listing(session, 7100 + index, title=title)
        notifications.append(await make_notification(session, user, instance, listing))
    return user, notifications


def email_sender(transport: FakeMailTransport, **kwargs: Any) -> EmailChannelSender:
    """Канал пошти з підставним SMTP. Сон не спить, якщо тест не просив інакше."""
    kwargs.setdefault("sleep", RecordingSleeper())
    kwargs.setdefault("min_interval_per_address", 0)
    return EmailChannelSender(MailSender(transport, **kwargs))


# ───────────────────────── критерій, перша половина ─────────────────────────


async def test_three_new_listings_go_in_one_letter(db_session: AsyncSession) -> None:
    """Дослівний критерій М7: три новинки за прохід дають один лист, а не три.

    Мало довести, що лист один, — треба ще, щоб у ньому були всі три. Лист, у
    який доїхала одна новинка з трьох, формально теж «один лист», а по суті —
    втрата двох сповіщень, і саме її тут і виключає перевірка заголовків. І в
    HTML, і в тексті: факт, який доїхав лише в одну частину, губиться в
    клієнтів, які показують другу.
    """
    await setup_queue(db_session, "digest@example.com")
    transport = FakeMailTransport()

    report = await NotificationDispatcher(
        db_session, ChannelRegistry([email_sender(transport)])
    ).run()

    assert len(transport.sent) == 1, "три новинки поїхали не одним листом"
    letter = transport.last
    assert letter.to == ADDRESS
    for title in TITLES:
        for part_name, part in (("HTML", letter.html), ("текст", letter.text)):
            assert title in part, f"у частині «{part_name}» немає новинки «{title}»"
    # Доставок усе одно три — по одній на подію; надіслано теж три.
    assert report.sent == 3


async def test_the_grouped_letter_says_how_many_events_it_carries(
    db_session: AsyncSession,
) -> None:
    """Тема й шапка називають число: інакше лист читається як «одне з трьох».

    Людина, яка звикла до листа на кожну новинку, без цього вирішить, що решта
    загубилася, — і піде шукати її в спамі замість того, щоб прокрутити лист.
    """
    await setup_queue(db_session, "counted@example.com")
    transport = FakeMailTransport()

    await NotificationDispatcher(db_session, ChannelRegistry([email_sender(transport)])).run()

    letter = transport.last
    assert letter.subject.startswith("3 сповіщення")
    assert "3 сповіщення" in letter.html
    assert "3 сповіщення" in letter.text


# ───────────────────────── критерій, друга половина ─────────────────────────


async def test_grouping_stays_under_the_same_pace_limits(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Друга половина критерію: темп той самий — 5 с на адресу, 3 за прохід.

    Обидві стелі тут справжні, з налаштувань, а зменшено рівно одне число —
    скільки подій вміщається в лист. Сім новинок при двох на лист — це чотири
    листи, але стеля на прохід три, тож поїде три листи (шість новинок), а
    сьома дочекається наступного циклу.

    І пауза лишилася на місці: між листами на одну адресу `MailSender` спить
    рівно стільки, скільки просить `EMAIL_MIN_INTERVAL_PER_ADDRESS_SECONDS`.
    Перший лист іде одразу, тому пауз на три листи — дві. Якби згрупований лист
    обходив темп, тут було б нуль пауз і сім новинок за раз.
    """
    monkeypatch.setattr(settings, "email_max_events_per_message", 2)
    interval = settings.email_min_interval_per_address_seconds
    cap = settings.email_max_messages_per_address_per_run
    assert (interval, cap) == (5.0, 3), "тест звіряє саме ті ліміти, що обіцяє критерій"

    await setup_queue(db_session, "paced@example.com", titles=[f"Новинка {i}" for i in range(7)])
    transport = FakeMailTransport()
    sleeper = RecordingSleeper()

    report = await NotificationDispatcher(
        db_session,
        ChannelRegistry([email_sender(transport, sleep=sleeper, min_interval_per_address=None)]),
    ).run()

    assert len(transport.sent) == cap, "стеля рахує листи — і група її не підняла"
    assert report.sent == 6
    assert report.postponed == 1
    # Перший лист іде одразу, далі — пауза перед кожним наступним. Точної
    # рівності тут не буває: `MailSender` рахує залишок до наступного слоту, і
    # мікросекунди на складання листа з нього вже відняті.
    assert len(sleeper.delays) == 2, "паузу між листами з'їло групування"
    assert all(interval * 0.9 < delay <= interval for delay in sleeper.delays)


async def test_one_letter_costs_one_slot_of_the_run_cap(db_session: AsyncSession) -> None:
    """Стеля витрачається на лист, а не на новинку — інакше в групуванні сенсу немає.

    Чотири новинки при стелі три листи. До групування четверта лишилася б
    `pending` до наступного циклу: кожна подія знімала слот, і слотів було
    рівно три. Тепер усі чотири їдуть одним листом, який коштує один слот, — і
    саме в цьому вся користь від задачі. Друга половина критерію («темп під
    тими самими лімітами») від цього не страждає: листів як було не більше
    трьох, так і лишилося не більше трьох.
    """
    user, _ = await setup_queue(db_session, "slots@example.com")
    instance = await make_filter(db_session, user, name="Ще один фільтр")
    listing = await make_listing(db_session, 7200, title="Четверта новинка")
    await make_notification(db_session, user, instance, listing)
    transport = FakeMailTransport()

    report = await NotificationDispatcher(
        db_session, ChannelRegistry([email_sender(transport)])
    ).run()

    assert len(transport.sent) == 1
    assert report.sent == 4
    assert report.postponed == 0
    assert "Четверта новинка" in transport.last.html


# ──────────────────────────── статуси доставки ────────────────────────────


async def test_every_event_in_the_letter_keeps_its_own_delivery_row(
    db_session: AsyncSession,
) -> None:
    """Один лист на N подій не склеює N рядків доставки в один.

    `notification_deliveries` лишається рядком на пару «подія × канал», і саме
    тому групування не зажадало міграції: історія відповідає на питання «чи
    прийшла ця новинка» по кожній події окремо, як і раніше.
    """
    _, notifications = await setup_queue(db_session, "rows@example.com")
    transport = FakeMailTransport()

    await NotificationDispatcher(db_session, ChannelRegistry([email_sender(transport)])).run()

    for notification in notifications:
        rows = await deliveries_of(db_session, notification)
        assert len(rows) == 1
        assert rows[0].status is DeliveryStatus.SENT
        assert rows[0].sent_at is not None
        assert notification.delivery_status is DeliveryStatus.SENT


async def test_a_failed_letter_fails_every_event_it_carried(db_session: AsyncSession) -> None:
    """Лист упав — усі три події стають `failed`, кожна своїм рядком.

    Часткового успіху тут не буває й не може бути: лист — це один SMTP-діалог,
    і «дві новинки з трьох доїхали» в ньому не існує. Лишити хоч одну подію
    `pending` означало б обіцяти повтор, якого не буде: наступного проходу вона
    поїхала б у листі без решти двох.
    """
    _, notifications = await setup_queue(db_session, "bounced@example.com")
    transport = FakeMailTransport(always=MailRejectedError("550 5.1.1 user unknown"))

    report = await NotificationDispatcher(
        db_session, ChannelRegistry([email_sender(transport)])
    ).run()

    assert report.failed == 3
    assert report.deactivated == 1, "відмова адреси вимикає канал один раз, а не тричі"
    for notification in notifications:
        rows = await deliveries_of(db_session, notification)
        assert [row.status for row in rows] == [DeliveryStatus.FAILED]
        assert "550" in (rows[0].error or "")
        assert notification.delivery_status is DeliveryStatus.FAILED


# ─────────────────────── решта каналів: по одному на подію ───────────────────────


async def test_the_webhook_still_posts_once_per_event(db_session: AsyncSession) -> None:
    """⚠️ Три події — три POST, і в кожному свій `event.id`.

    Групування пошти в цей канал не приходить навмисно: ідемпотентність
    вебхука тримається на `event_id` у тілі, і пачка лишила б приймача без
    єдиного способу не обробити подію двічі. Тому тут перевіряється не лише
    число запитів, а й те, що ідентифікатори в них різні й відповідають подіям.
    """
    user = await make_user(db_session, "hooked@example.com")
    instance = await make_filter(db_session, user)
    await make_webhook_channel(db_session, user)
    notifications = []
    for index, title in enumerate(TITLES):
        listing = await make_listing(db_session, 7300 + index, title=title)
        notifications.append(await make_notification(db_session, user, instance, listing))
    transport = FakeWebhookTransport()
    sender = WebhookSender(
        transport, max_retries=0, min_interval_per_url=0, sleep=RecordingSleeper()
    )

    report = await NotificationDispatcher(
        db_session, ChannelRegistry([WebhookChannelSender(sender)])
    ).run()

    assert report.sent == 3
    assert len(transport.sent) == 3, "вебхук склеїв події в один запит"
    assert [request.json()["event"]["id"] for request in transport.sent] == [
        notification.id for notification in notifications
    ]


def test_only_the_email_channel_declares_grouping() -> None:
    """Протокол розширено так, що решта трьох каналів лишилася при одиниці.

    Твердження навмисно про саме число, а не про поведінку: доставка ріже чергу
    рівно за `max_events_per_message`, тож канал, який колись підніме це число
    «щоб було», почне отримувати пачки — і впасти на цьому має тест, а не
    приймач вебхука в проді.
    """
    others: dict[str, ChannelSender] = {
        "Telegram": TelegramChannelSender(TelegramSender(FakeTransport())),
        "push": WebPushChannelSender(WebPushSender(FakeWebPushTransport())),
        "вебхук": WebhookChannelSender(WebhookSender(FakeWebhookTransport())),
    }
    for name, sender in others.items():
        assert sender.max_events_per_message == 1, f"канал «{name}» почав групувати"

    letters = EmailChannelSender(MailSender(FakeMailTransport()))
    assert letters.max_events_per_message > 1, "пошта — єдиний канал, який групує"
