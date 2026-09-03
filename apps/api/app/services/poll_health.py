"""Сторож частки успішних походів: вікно, два пороги, серії вікон, стан у Redis.

Третя частина місії М0 (`docs/roadmap.md`, розділ 3.2): «падіння частки 200-х
видно раніше, ніж перша скарга користувача». Звіт цього не дає — його запускає
людина, і бачить вона рівно те, що було на момент запуску.

**Чому не `logger.error` і на цьому все.** Розділ 0, факт 4 роадмапу вимагає
саме протилежного: частка успішних має бути метрикою, а не рядком у логах.
Рядок у логах не переживає ротацію, його не видно тому, хто в логи не ходить, і
з нього не можна спитати «а зараз як?». Тому висновок сторожа — це **запис**, і
лог — лише його гучний бік.

**Чому Redis, а не таблиця.** Стан має пережити рестарт воркера — тобто не
жити в пам'яті прифоркового процесу Celery. Далі вибір між новою таблицею й
Redis, і Redis виграє двічі: нової міграції не потрібно (у цій хвилі мала бути
рівно одна, і вона не тут), а `redis` у compose підняте з `--appendonly yes` і
власним томом, тож запис переживає й рестарт самого Redis. Один ключ, JSON,
TTL у десять періодів перевірки — щоб знятий сторож не лишив по собі вічний
вердикт, який ніхто не оновлює.

**Три речі, які сторож зобов'язаний не робити.**

1. *Не кричати на малій вибірці.* Три проходи, з яких один провалився, — це не
   падіння, це три проходи. Вікно з вибіркою меншою за `POLL_HEALTH_MIN_SAMPLES`
   не вирішує нічого й **не рухає лічильники серій**: воно не доказ і не
   спростування, а мовчання.
2. *Не миготіти.* Порогів два (`MIN` і `RECOVERY`), і між ними — мертва зона, у
   якій вікно скидає обидві серії й лишає стан як є. Плюс сам перехід вимагає
   `POLL_HEALTH_CONSECUTIVE_WINDOWS` однакових вікон поспіль — в обидва боки.
3. *Не брехати, коли сама перевірка стала.* У записі є `checked_at`, і читач
   (`GET /health`, звіт) сам бачить, що вердикт протух.

**Частка тут — та сама, що й у звіті**: `ok` до **всіх** слідів у вікні, разом
із проходами, яких не було (лок, брак слота, бекоф). Другого означення
success-rate у проєкті не заводиться навмисно — інакше сторож і звіт одного дня
почали б показувати різні числа про одне й те саме.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.telemetry import poll_stats, share

# ⚠️ Тільки для типів — справжній імпорт `app.telegram` звідси замикає коло
# (див. `_open_admin_transport` нижче й шапку `app/telegram/messages.py`).
if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

    from app.telegram import TelegramTransport

logger = logging.getLogger(__name__)

#: Єдиний ключ стану. Префікс `olx:` — той самий, що й у `app/core/locks.py`.
POLL_HEALTH_KEY: Final = "olx:health:polling"

#: У скільки разів `checked_at` має відстати від періоду перевірки, щоб вердикт
#: вважався протухлим. Три — щоб один пропущений тік beat (рестарт, деплой) не
#: перетворював здоровий стан на «невідомо».
_STALE_AFTER_CHECKS: Final = 3


class PollHealthState(StrEnum):
    """Що сторож думає про походи в OLX просто зараз."""

    #: Ще не набралося доказів у жоден бік: свіжий стенд, мала вибірка.
    UNKNOWN = "unknown"
    OK = "ok"
    #: Частка успішних провалилася під поріг і тримається там.
    DEGRADED = "degraded"


class WindowVerdict(StrEnum):
    """Чим виявилося одне вікно. Стан міняють лише серії однакових вікон."""

    #: Вибірка менша за `POLL_HEALTH_MIN_SAMPLES` — вікно не рахується взагалі.
    TOO_SMALL = "too_small"
    #: Частка нижча за `POLL_HEALTH_MIN_SUCCESS_RATE`.
    BAD = "bad"
    #: Частка не нижча за `POLL_HEALTH_RECOVERY_SUCCESS_RATE`.
    GOOD = "good"
    #: Між порогами: не досить погано, щоб кричати, і не досить добре, щоб змовкнути.
    NEUTRAL = "neutral"


@dataclass(frozen=True, slots=True)
class PollHealth:
    """Вердикт сторожа — рівно те, що лежить у Redis і що читають назовні."""

    state: PollHealthState
    #: Чим виявилося останнє перевірене вікно.
    verdict: WindowVerdict
    #: Коли сторож дивився востаннє. По ньому читач бачить, що вердикт протух.
    checked_at: datetime
    #: Коли `state` став таким, який він є. Відповідає на «і давно воно так?».
    changed_at: datetime
    window_minutes: int
    total: int
    ok: int
    #: `None` — у вікні не було жодного сліду; це не нульова успішність.
    success_rate: float | None
    #: Скільки поганих вікон поспіль набралося. Скидається добрим вікном.
    consecutive_bad: int
    #: Скільки добрих вікон поспіль. Скидається поганим вікном.
    consecutive_good: int

    def is_stale(self, now: datetime) -> bool:
        """Чи перевірка давно не оновлювалася — тобто чи сторож іще живий."""
        limit = timedelta(seconds=_STALE_AFTER_CHECKS * settings.poll_health_check_interval_seconds)
        return now - self.checked_at > limit

    def as_dict(self) -> dict[str, Any]:
        """Плоский JSON: те, що лягає в Redis, і те, що бачить `--json` звіту."""
        return {
            "state": str(self.state),
            "verdict": str(self.verdict),
            "checked_at": self.checked_at.isoformat(),
            "changed_at": self.changed_at.isoformat(),
            "window_minutes": self.window_minutes,
            "total": self.total,
            "ok": self.ok,
            "success_rate": self.success_rate,
            "consecutive_bad": self.consecutive_bad,
            "consecutive_good": self.consecutive_good,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PollHealth:
        """Зворотний бік `as_dict`. Кидає на будь-якому непізнаному записі."""
        return cls(
            state=PollHealthState(payload["state"]),
            verdict=WindowVerdict(payload["verdict"]),
            checked_at=datetime.fromisoformat(payload["checked_at"]),
            changed_at=datetime.fromisoformat(payload["changed_at"]),
            window_minutes=int(payload["window_minutes"]),
            total=int(payload["total"]),
            ok=int(payload["ok"]),
            success_rate=None
            if payload["success_rate"] is None
            else float(payload["success_rate"]),
            consecutive_bad=int(payload["consecutive_bad"]),
            consecutive_good=int(payload["consecutive_good"]),
        )


def classify(*, ok: int, total: int) -> tuple[WindowVerdict, float | None]:
    """Чим є одне вікно саме по собі — ще без пам'яті про попередні.

    Порядок перевірок тут не косметичний: вибірка важливіша за частку. Вікно з
    трьох проходів не «погане» й не «добре» — воно взагалі не вікно, і саме
    тому `TOO_SMALL` повертається раніше, ніж рахується будь-який поріг.
    """
    rate = share(ok, total)
    if total < settings.poll_health_min_samples or rate is None:
        return WindowVerdict.TOO_SMALL, rate
    if rate < settings.poll_health_min_success_rate:
        return WindowVerdict.BAD, rate
    if rate >= settings.poll_health_recovery_success_rate:
        return WindowVerdict.GOOD, rate
    return WindowVerdict.NEUTRAL, rate


def decide(previous: PollHealth | None, *, ok: int, total: int, now: datetime) -> PollHealth:
    """Новий вердикт з попереднього й свіжого вікна. Чиста функція — без Redis і БД.

    Уся пам'ять сторожа — це дві серії. Погане вікно подовжує одну й обнуляє
    другу, добре — навпаки, вікно в мертвій зоні обнуляє обидві (воно не
    підтверджує нічого), а замала вибірка не чіпає жодної: тиша не є доказом ні
    падіння, ні одужання, і вікно, у яке нічого не сталося, не має ні
    вмикати тривогу, ні знімати вже ввімкнену.

    Стан перемикається, лише коли серія дотягла до
    `POLL_HEALTH_CONSECUTIVE_WINDOWS`. `changed_at` рухається рівно на
    перемиканні — по ньому видно, скільки триває поточний стан.
    """
    verdict, rate = classify(ok=ok, total=total)
    state = previous.state if previous else PollHealthState.UNKNOWN
    bad = previous.consecutive_bad if previous else 0
    good = previous.consecutive_good if previous else 0

    match verdict:
        case WindowVerdict.BAD:
            bad, good = bad + 1, 0
        case WindowVerdict.GOOD:
            bad, good = 0, good + 1
        case WindowVerdict.NEUTRAL:
            bad, good = 0, 0
        case WindowVerdict.TOO_SMALL:
            pass

    needed = settings.poll_health_consecutive_windows
    if bad >= needed:
        state = PollHealthState.DEGRADED
    elif good >= needed:
        state = PollHealthState.OK

    return PollHealth(
        state=state,
        verdict=verdict,
        checked_at=now,
        changed_at=now if previous is None or state != previous.state else previous.changed_at,
        window_minutes=settings.poll_health_window_minutes,
        total=total,
        ok=ok,
        success_rate=rate,
        consecutive_bad=bad,
        consecutive_good=good,
    )


class PollHealthStore:
    """Вердикт сторожа в Redis: один ключ, JSON, TTL у десять періодів перевірки."""

    def __init__(self, redis: Redis, *, key: str = POLL_HEALTH_KEY) -> None:
        self._redis = redis
        self._key = key

    async def read(self) -> PollHealth | None:
        """Останній вердикт або `None`, якщо його ще (чи вже) немає.

        ⚠️ Зіпсований запис — теж `None`, а не виняток: формат може змінитися
        разом із кодом, і старий JSON у Redis не має права ні завалити задачу
        сторожа, ні перетворити `GET /health` на 500. Наступна перевірка
        перезапише ключ цілком.
        """
        raw = await self._redis.get(self._key)
        if raw is None:
            return None
        try:
            return PollHealth.from_dict(json.loads(raw))
        except (ValueError, KeyError, TypeError) as error:
            logger.warning("Непізнаний запис сторожа в %s — ігнорую: %s", self._key, error)
            return None

    async def write(self, health: PollHealth) -> None:
        await self._redis.set(
            self._key,
            json.dumps(health.as_dict(), ensure_ascii=False),
            ex=settings.poll_health_state_ttl_seconds,
        )


async def evaluate_poll_health(
    session: AsyncSession, store: PollHealthStore, *, now: datetime | None = None
) -> PollHealth:
    """Порахувати частку успішних за свіже вікно, оновити стан і сказати про це вголос.

    Одна перевірка — один запит у `poll_runs` (той самий `poll_stats`, що й у
    звіті), один `GET` і один `SET` у Redis. Дешево настільки, щоб крутитися
    поруч із рештою розкладу beat і не потребувати нічого нового в compose.
    """
    now = now or datetime.now(UTC)
    since = now - timedelta(minutes=settings.poll_health_window_minutes)
    stats = await poll_stats(session, since=since)

    previous = await store.read()
    health = decide(previous, ok=stats.ok, total=stats.total, now=now)
    await store.write(health)
    _announce(previous, health)
    await _wake_the_admin(previous, health)
    return health


def _announce(previous: PollHealth | None, health: PollHealth) -> None:
    """Гучний бік вердикту. Кричить на переході, нагадує — тихіше.

    ERROR лише на самому переході в `degraded`: інакше за добу простою в логах
    було б 288 однакових помилок, а те, що всі вони про одну подію, знав би
    тільки той, хто їх читає підряд.
    """
    rate = "—" if health.success_rate is None else f"{health.success_rate * 100:.1f}%"
    window = health.window_minutes
    became = previous is None or previous.state != health.state

    if health.state is PollHealthState.DEGRADED and became:
        logger.error(
            "Частка успішних походів у OLX впала до %s за останні %s хв "
            "(%s з %s), поріг %.0f%%. Перевір WAF і бекоф: "
            "docker compose exec api python scripts/telemetry_report.py --days 1",
            rate,
            window,
            health.ok,
            health.total,
            settings.poll_health_min_success_rate * 100,
        )
    elif health.state is PollHealthState.DEGRADED:
        logger.warning(
            "Частка успішних походів усе ще низька: %s за %s хв (%s з %s), так із %s",
            rate,
            window,
            health.ok,
            health.total,
            health.changed_at.isoformat(timespec="seconds"),
        )
    elif became and previous is not None and previous.state is PollHealthState.DEGRADED:
        logger.info(
            "Частка успішних походів відновилася: %s за %s хв (%s з %s)",
            rate,
            window,
            health.ok,
            health.total,
        )


#: Як відкрити транспорт Telegram і чим відправити. Окремі імена модуля — щоб
#: тест підставляв свій транспорт одним `monkeypatch.setattr`, не піднімаючи
#: aiogram і не маючи токена.
#:
#: ⚠️ Імпорт відкладений навмисно, а не з ліні: `app.telegram` у своєму
#: `__init__` тягне `app.telegram.messages`, той — `app.notifications`, а далі
#: коло замикається на `app.services` (докладно — в шапці
#: `app/telegram/messages.py`). Імпорт на рівні цього модуля ламав би процес,
#: який починає саме з `app.telegram`, — тобто бота.
def _open_admin_transport() -> AbstractAsyncContextManager[TelegramTransport]:
    from app.telegram import open_transport

    return open_transport()


async def _send_admin_message(transport: TelegramTransport, chat_id: int, text: str) -> None:
    from app.telegram import TelegramMessage, TelegramSender

    await TelegramSender(transport).send(chat_id, TelegramMessage(text))


async def _wake_the_admin(previous: PollHealth | None, health: PollHealth) -> None:
    """Розбудити адміна в Telegram — рівно на переході, в обидва боки.

    Лог бачить той, хто в логи ходить; о третій ночі туди не ходить ніхто, і
    третя умова критерію 3.2 («видно раніше, ніж перша скарга») трималася рівно
    на тому, що хтось опитує `GET /health`. Ця ланка знімає це припущення.

    **Тільки на переході** — тією самою логікою `became`, що й у `_announce`:
    за добу простою в чаті було б 288 однакових повідомлень, і адмін вимкнув би
    сповіщення від бота раніше, ніж полагодив причину. Повернення в `ok` теж
    вартує рядка: без нього після тривоги неможливо дізнатися, чи ще горить,
    інакше як пішовши дивитися самому.

    ⚠️ Виняток звідси не виходить. Вердикт уже записаний у Redis, і `/health`
    зі звітом покажуть його незалежно від того, чи доступний Telegram. Сторож,
    який падає через недоступність каналу сповіщення, — гірший за сторожа без
    каналу.
    """
    chat_id = settings.telegram_admin_chat_id
    if chat_id is None:
        return

    text = _admin_notice(previous, health)
    if text is None:
        return

    try:
        # Транспорт відкривається на одне повідомлення й одразу закривається:
        # сторож прокидається раз на кілька хвилин, тримати сесію між тіками
        # ні до чого, а перехід трапляється й того рідше.
        async with _open_admin_transport() as transport:
            await _send_admin_message(transport, chat_id, text)
    # Ловимо все навмисно: канал сповіщення не має права ламати сторож.
    except Exception:
        logger.exception("Не вдалося сповістити адміна (%s) про стан сторожа", chat_id)
    else:
        logger.info("Адмін (%s) сповіщений про перехід у стан %s", chat_id, health.state)


def _admin_notice(previous: PollHealth | None, health: PollHealth) -> str | None:
    """Текст службової довідки або `None`, якщо цей вердикт не варто нікому слати.

    Розмітка HTML — та сама, що й у продуктових повідомленнях
    (`app/telegram/transport.py`), і з тієї ж причини. Числа тут свої, тож
    екранувати нема чого, але `<b>` без `parse_mode=HTML` показався б як текст.
    """
    became = previous is None or previous.state != health.state
    if not became:
        return None

    rate = "—" if health.success_rate is None else f"{health.success_rate * 100:.1f}%"

    if health.state is PollHealthState.DEGRADED:
        return (
            "🔴 <b>Сторож: походи в OLX деградували</b>\n"
            f"Частка успішних: <b>{rate}</b> ({health.ok} з {health.total}) "
            f"за останні {health.window_minutes} хв\n"
            f"Поріг тривоги: {settings.poll_health_min_success_rate * 100:.0f}%\n"
            "Перевір WAF і бекоф:\n"
            "<code>docker compose exec api python scripts/telemetry_report.py --days 1</code>"
        )

    # Перехід у `ok` вартий рядка лише як «відпустило» — тобто після тривоги.
    # Перший в житті стенду вердикт `ok` не новина: нікому ще не боліло.
    if (
        health.state is PollHealthState.OK
        and previous is not None
        and (previous.state is PollHealthState.DEGRADED)
    ):
        return (
            "🟢 <b>Сторож: походи в OLX відновилися</b>\n"
            f"Частка успішних: <b>{rate}</b> ({health.ok} з {health.total}) "
            f"за останні {health.window_minutes} хв"
        )

    return None
