"""Скоринг підозрілих акаунтів: чотири сигнали, кластери й пояснення до кожного.

Читає `auth_events` (див. `app/models/auth_event.py`) і віддає адміністраторові
перелік акаунтів, які **варто подивитися**, разом із машиночитним поясненням,
чому кожен туди потрапив.

🔴 **ГОЛОВНЕ РІШЕННЯ ВЛАСНИКА, ЯКЕ НЕ ПЕРЕГЛЯДАТИ: детект без автоматичних
санкцій.** Цей модуль нічого не блокує, не сповільнює, не знижує полиць і не
надсилає нікуди сповіщень. Він лише рахує й пояснює; єдина дія над акаунтом —
ручне блокування адміністратором (`POST /admin/users/{id}/block`, хвиля 3), яке
вимагає причини й лишає слід у журналі.

Причина не в обережності, а в тому, **що це за числа**. Кожен із чотирьох
сигналів нижче має чесне побутове пояснення (їх перелічено в докстрінгу
кожного), тобто хибне спрацювання тут — не рідкісний збій, а **очікуваний
режим роботи**. Автобан на такому вході означав би, що сервіс регулярно й
безшумно відрізає нормальних людей, а дізнається про це з їхніх скарг — якщо
вони взагалі напишуть. Людина, яка дивиться на список із поясненнями, ловить
такий випадок за секунду; порогове число — ніколи.

Звідси й наслідок для всього модуля: **пояснення (`SignalHit.detail`) не
менш обов'язкове за сам скор.** Скор без підстав — це число, з яким не можна
не погодитися, а саме незгода адміністратора й є тим механізмом, що замінює
тут автоматику.

**Що цей скоринг НЕ ловить** (чесний перелік, а не застереження для галочки):

* **Мультиакаунтинг з різних мереж.** Людина з мобільним інтернетом, VPN або
  просто з двома провайдерами не ділить із собою ні адресу, ні підмережу.
  Сигнал «спільний IP» її не бачить узагалі, і виправити це в межах наявних
  даних неможливо: у `auth_events` немає нічого, що пов'язало б такі сесії.
* **Транзитивні зв'язки.** Кластер тут будується з **прямих** зв'язків (див.
  `build_clusters`), тож ланцюжок «A і B ділять IP-1, B і C ділять IP-2» дає
  два кластери, а не один. Це свідомий вибір на користь передбачуваної
  вартості запиту.
* **Акаунти, які ще жодного разу не входили.** Немає події — немає сигналу.
  Реєстрація подію лишає, тож зовсім невидимим акаунт не буде, але все, що
  сталося до заведення `auth_events`, для скорингу не існує.
* **Повільний фрод.** Усі пороги міряють щільність у вікні (доба за
  замовчуванням). Той, хто заводить один акаунт на тиждень, не дає сплеску
  ніде й не потрапить у перелік. Це прямий наслідок вибору «сплеск», і
  розширювати вікно тут не допоможе — воно лише розмиє справжні сплески.

**Вартість.** Кількість SQL-запитів у `score_suspicious()` **стала**: вона не
залежить ні від розміру сторінки, ні від кількості подій у вікні. Сигнали
рахуються згорнутими агрегатами в БД (`GROUP BY`), а не читанням рядків у
Python; стеля `antifraud_max_scanned_ips` обмежує обсяг того, що з БД
повертається. Розбір — у докстрінгах `_ip_account_rows()` і `score_suspicious()`.
"""

from __future__ import annotations

import ipaddress
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import AuthEvent, AuthEventType, User

logger = logging.getLogger(__name__)

#: Розмір сторінки за замовчуванням і стеля — ті самі числа й та сама причина,
#: що в `app/services/user_admin.py`: сервіс кличуть не лише з HTTP, і
#: `limit=100000` з CLI має впертися в стелю, а не зібрати кластери на всю базу.
DEFAULT_PAGE_SIZE: Final = 20
MAX_PAGE_SIZE: Final = 100

#: Префікси, якими згортаються адреси в підмережу.
#:
#: /24 для IPv4 — класична межа «одна мережа одного абонента чи офісу»: саме
#: такий блок провайдери видають цілком, тож сусідні адреси в ньому найчастіше
#: й справді один вузол із динамічною адресою.
#:
#: /64 для IPv6 — не аналогія, а те, як влаштований IPv6: /64 це **один
#: сегмент одного клієнта** за RFC 4291, і адреси всередині нього роздає
#: пристрій сам собі (SLAAC). Дві різні адреси з однієї /64 — це буквально та
#: сама машина в різні моменти, тож згортати треба саме сюди; порівнювати повні
#: IPv6-адреси на рівність — це не бачити нічого взагалі.
_IPV4_PREFIX: Final = 24
_IPV6_PREFIX: Final = 64

#: 🔴 Домени, де **крапка в локальній частині нічого не значить**.
#:
#: Це особливість Gmail, а НЕ властивість пошти взагалі. Стандарт (RFC 5321)
#: прямо каже, що локальну частину тлумачить лише приймаючий сервер, і на
#: власному домені `i.van@` та `ivan@` — це дві різні скриньки двох різних
#: людей. Нормалізувати крапки скрізь означало б злити в один «кластер»
#: однофамільців на корпоративній пошті й показати адміністраторові вигаданий
#: мультиакаунтинг — рівно ту помилку, від якої найважче відкараскатися,
#: бо виглядає вона переконливо.
#:
#: Перелік навмисно короткий і містить лише те, що документовано самим
#: поштовиком. Додавати сюди домен «бо так, здається, теж працює» не можна:
#: ціна помилки — звинувачення живої людини.
_DOT_INSENSITIVE_DOMAINS: Final = frozenset(
    {
        "gmail.com",
        # Той самий Gmail під історичною назвою — Google тлумачить обидва
        # домени як одну скриньку.
        "googlemail.com",
    }
)

#: Плейсхолдер, який `client_ip()` віддає, коли джерела запиту не видно
#: (`app/core/rate_limit.py`). У БД він лежить як звичайний рядок — див. розбір
#: у докстрінгу колонки `AuthEvent.ip`.
_UNKNOWN_IP: Final = "unknown"

#: Події, які скоринг рахує як «відмову» в сигналі Г (сплеск зловживання).
#:
#: `RATE_LIMITED` — це і є «спроби ддосити» у чистому вигляді: запит відбито до
#: перевірки пароля, тобто ніде більше сліду від нього немає (пишеться в
#: `app/api/routes/auth.py`, обгортка `_guard`). `LOGIN_FAILED` іде поруч, бо
#: перебір пароля до спрацювання ліміту виглядає саме так, і без нього сигнал
#: бачив би лише тих, хто вже вперся в стелю.
_ABUSE_EVENT_TYPES: Final = (AuthEventType.RATE_LIMITED, AuthEventType.LOGIN_FAILED)

# ─────────────────────────── коди сигналів ────────────────────────────────
# Стабільні машиночитні коди: за ними фронт (хвиля 5) обирає формулювання й
# іконку, і саме тому вони — не текст пояснення. Текст можна переписати, код
# міняти не можна, не зламавши споживача.

SIGNAL_SHARED_IP: Final = "shared_ip"
SIGNAL_EMAIL_ALIAS: Final = "email_alias"
SIGNAL_REGISTRATION_BURST: Final = "registration_burst"
SIGNAL_ABUSE_BURST: Final = "abuse_burst"


@dataclass(frozen=True, slots=True)
class SignalHit:
    """Одне спрацювання: код, вага, цифри й людське пояснення.

    🔴 **`detail` тут не прикраса, а сенс усієї структури.** Адміністратор
    мусить могти **не погодитися** зі скором, а для цього йому потрібні
    підстави — «5 акаунтів із цієї /24 за 24 год», а не «скор 40». Голе число
    не спростовується: з ним можна лише погодитися або проігнорувати його,
    і обидва варіанти погані.

    `code` — для машини (фронт обирає формулювання), `detail` — для людини,
    `evidence` — цифри, з яких зроблено висновок, щоб їх можна було перевірити
    самостійно.
    """

    code: str
    weight: int
    detail: str
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SuspiciousAccount:
    """Один рядок переліку: акаунт, його скор, підстави й кластер.

    `cluster` — акаунти, з якими цей пов'язаний прямим спільним ключем
    (адреса/підмережа або нормалізована пошта). Обрізаний до
    `antifraud_max_cluster_size`, тоді як `cluster_size` — **повне** число:
    підмережа провайдера може містити тисячі акаунтів, і адміністраторові
    потрібні приклади плюс масштаб, а не мегабайт однакових рядків.
    """

    user: User
    score: int
    signals: tuple[SignalHit, ...]
    cluster: tuple[int, ...]
    cluster_size: int
    last_ip: str | None
    last_seen_at: datetime | None


@dataclass(frozen=True, slots=True)
class SuspiciousPage:
    """Сторінка переліку. Конверт із `total` — наскрізна конвенція проєкту."""

    items: list[SuspiciousAccount]
    total: int
    limit: int
    offset: int
    window_hours: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


# ──────────────────────── розбір адрес і пошт ─────────────────────────────


def subnet_key(raw_ip: str | None) -> str | None:
    """Ключ підмережі для адреси або `None`, якщо адреса не адреса.

    ⚠️ **Розбір робить `ipaddress` зі стандартної бібліотеки, а не власний
    код.** Спокуса «взяти три октети до останньої крапки» тут особливо
    сильна й особливо хибна: вона мовчки дає нісенітницю на IPv6, на
    IPv4-mapped формі (`::ffff:203.0.113.7`) і на плейсхолдері `"unknown"`, —
    тобто помиляється саме там, де помилку найважче помітити, бо результат
    виглядає як звичайний рядок.

    🔴 **Невалідний рядок дає `None`, а не виняток.** У колонці `ip` лежить
    те, що віддав `client_ip()`, а серед його значень є `"unknown"` (запит без
    `request.client`: ASGI-виклик, unix-сокет, частина проксі-конфігурацій).
    Такий рядок не мусить ні давати сигналу (це не адреса, і «всі, кого не
    видно» — не одна мережа), ні валити маршрут: адмінська сторінка не має
    права падати через форму запису телеметрії.
    """
    if not raw_ip or raw_ip == _UNKNOWN_IP:
        return None
    try:
        address = ipaddress.ip_address(raw_ip)
    except ValueError:
        # Не адреса — не сигнал. Тихо: рядок міг прийти з будь-якого проксі,
        # і засмічувати лог попередженням на кожну подію не варто.
        return None
    prefix = _IPV4_PREFIX if address.version == 4 else _IPV6_PREFIX
    network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
    return str(network)


def normalized_email(raw_email: str | None) -> str | None:
    """Пошта, згорнута до «однієї скриньки», або `None`, якщо це не пошта.

    Знімає дві речі, і **обидві не універсальні**:

    * **`+alias`** (`ivan+shop@…` → `ivan@…`). Підтримують Gmail, Outlook,
      Yahoo, ProtonMail, Fastmail і майже будь-який сучасний сервер, але
      **не всі**: на власному домені з нестандартною конфігурацією `+` — це
      звичайний символ локальної частини, і `ivan+1@` може бути окремою
      скринькою окремої людини. Знімається все ж скрізь, бо частка таких
      конфігурацій мізерна, а сигнал без цього втрачає головний свій випадок.

    * **`dot-trick`** (`i.van@gmail.com` → `ivan@gmail.com`) — 🔴 **лише для
      доменів із `_DOT_INSENSITIVE_DOMAINS`.** Це особливість Gmail, а не
      правило пошти: на корпоративному домені `i.van@` та `ivan@` — дві різні
      скриньки двох різних людей, і згортання крапок склеїло б однофамільців
      в один «кластер мультиакаунтингу». Хибне спрацювання тут коштує
      звинувачення живої людини, тому список доменів короткий і містить лише
      документоване самим поштовиком.

    Домен зводиться до нижнього регістру завжди (він регістронезалежний за
    RFC 1035), локальна частина — теж, бо саме так її нормалізує реєстрація
    (`app/schemas/auth.py`), і розходитися з тим, що лежить у `users.email`,
    цей розбір не має права.
    """
    if not raw_email:
        return None
    candidate = raw_email.strip().lower()
    local, separator, domain = candidate.rpartition("@")
    if not separator or not local or not domain:
        return None

    local = local.partition("+")[0]
    if domain in _DOT_INSENSITIVE_DOMAINS:
        local = local.replace(".", "")
    if not local:
        # `+shop@gmail.com` або `.@gmail.com` — після зняття лишилося порожньо.
        # Такої скриньки не буває, тож і ключа з неї не робимо.
        return None
    return f"{local}@{domain}"


def _window_start(*, window_hours: int, now: datetime | None = None) -> datetime:
    """Ліва межа вікна. Одна на всі запити проходу — інакше сигнали міряли б
    різні вікна й пояснення розійшлося б із цифрами."""
    return (now or datetime.now(UTC)) - timedelta(hours=window_hours)


# ───────────────────────── агрегати в базі ────────────────────────────────
# Усе нижче — згортки `GROUP BY` в Postgres. Прочитати вікно подій у Python і
# порахувати те саме там було б коротшим кодом і катастрофою за вартістю:
# `auth_events` росте з кожним логіном, тобто це найбільша таблиця сервісу, і
# «взяти події за добу» на живих даних означає десятки тисяч рядків у пам'яті
# застосунку на кожен відкритий адмінський екран.


@dataclass(frozen=True, slots=True)
class _IpRow:
    """Один рядок згортки по адресі: скільки чого сталося й хто це був."""

    ip: str
    user_id: int | None
    registrations: int
    abuse: int
    events: int
    last_seen_at: datetime


#: Форма рядка згортки по адресах — виведена в аліас, бо в сигнатурі вона
#: довша за саму назву функції й ховає її.
_IpRowsQuery = Select[tuple[str, int | None, int, int, int, datetime]]


def _ip_rows_query(*, since: datetime, limit: int) -> _IpRowsQuery:
    """`GROUP BY ip, user_id` з лічильниками по кожному типу події.

    Одна згортка замість трьох окремих запитів (акаунти / реєстрації /
    відмови): усі три сигнали дивляться на **те саме вікно тієї самої
    таблиці**, і розділені запити тричі прочитали б той самий діапазон
    індексу заради трьох частин однієї відповіді.

    ⚠️ **`LIMIT` тут — стеля пам'яті, а не пагінація.** Він обмежує не
    кількість подій (їх згортає БД), а кількість **пар «адреса + акаунт»**,
    що повертаються в застосунок. Без нього вартість проходу залежала б від
    того, скільки різних адрес побачив сервіс за добу, тобто зростала б разом
    із трафіком без жодної межі. Ціна стелі чесна: при виході за неї частина
    адрес не потрапляє в розгляд, і саме про це попереджає лог у
    `_ip_account_rows()`.

    Порядок — за спаданням кількості подій: якщо стеля таки спрацювала,
    відрізаною має виявитися найтихіша частина хвоста, а не випадкова.
    """
    registrations = func.count().filter(AuthEvent.event_type == AuthEventType.REGISTER)
    abuse = func.count().filter(AuthEvent.event_type.in_(_ABUSE_EVENT_TYPES))
    return (
        select(
            AuthEvent.ip,
            AuthEvent.user_id,
            registrations.label("registrations"),
            abuse.label("abuse"),
            func.count().label("events"),
            func.max(AuthEvent.created_at).label("last_seen_at"),
        )
        .where(AuthEvent.created_at >= since, AuthEvent.ip != _UNKNOWN_IP)
        .group_by(AuthEvent.ip, AuthEvent.user_id)
        .order_by(func.count().desc(), AuthEvent.ip)
        .limit(limit)
    )


async def _ip_account_rows(session: AsyncSession, *, since: datetime, limit: int) -> list[_IpRow]:
    """Виконати згортку по адресах і попередити, якщо вперлися в стелю."""
    rows = [
        _IpRow(
            ip=str(ip),
            user_id=None if user_id is None else int(user_id),
            registrations=int(registrations),
            abuse=int(abuse),
            events=int(events),
            last_seen_at=last_seen_at,
        )
        for ip, user_id, registrations, abuse, events, last_seen_at in (
            await session.execute(_ip_rows_query(since=since, limit=limit))
        ).all()
    ]
    if len(rows) >= limit:
        # Не помилка й не привід відмовити: перелік лишається правильним для
        # того, що в нього потрапило. Але адміністратор має знати, що бачить
        # не всю картину, — інакше «нікого немає» читатиметься як «усе чисто».
        logger.warning(
            "Антифрод: досягнуто стелі ANTIFRAUD_MAX_SCANNED_IPS=%s — частина адрес "
            "не потрапила в розгляд. Якщо це не разовий сплеск, стелю варто підняти.",
            limit,
        )
    return rows


async def _email_alias_groups(session: AsyncSession, *, since: datetime) -> dict[str, set[int]]:
    """Акаунти, згруповані за **нормалізованою** поштою.

    Джерело — `users`, а не `auth_events`, і це принципово. У журналі лежить
    адреса **так, як її ввели**, тобто те саме дзеркало може дати десяток
    написань однієї скриньки; питання ж тут — «скільки в сервісі **акаунтів**
    з однією скринькою», а акаунт є рівно один раз у `users`.

    Нормалізація рахується в Python, а не в SQL, з двох причин. Перша: правило
    «крапки знімаються лише на Gmail» — це перелік доменів, і тримати його в
    `CASE`-виразі означало б розмазати рішення про долю людей по SQL-рядку.
    Друга: вибірка тут — це `users`, тобто десятки тисяч рядків у найгіршому
    разі, а не мільйони подій; вона обмежена кількістю акаунтів сервісу й не
    росте з трафіком.

    ⚠️ Беруться лише акаунти, які **щось робили у вікні** — інакше сигнал
    щоразу показував би той самий давній список і не мав би стосунку до
    «зараз щось відбувається».
    """
    active = select(AuthEvent.user_id).where(
        AuthEvent.created_at >= since, AuthEvent.user_id.is_not(None)
    )
    rows = (await session.execute(select(User.id, User.email).where(User.id.in_(active)))).all()

    groups: dict[str, set[int]] = defaultdict(set)
    for user_id, email in rows:
        key = normalized_email(email)
        if key is not None:
            groups[key].add(int(user_id))
    return groups


# ──────────────────────────── кластери ────────────────────────────────────


def build_clusters(
    *,
    subnet_accounts: dict[str, set[int]],
    email_groups: dict[str, set[int]],
    min_shared_ip: int,
    min_email_alias: int,
) -> dict[int, set[int]]:
    """Хто з ким пов'язаний **прямим** спільним ключем.

    Ключ — підмережа або нормалізована пошта; кластер акаунта це об'єднання
    всіх груп, у які він входить, плюс він сам.

    🔴 **Транзитивного замикання тут НЕМАЄ, і це свідомий вибір, а не
    спрощення від ліні.** Ланцюжок «A і B ділять /24 №1, B і C ділять /24 №2»
    дає тут два кластери (A+B і B+C), а не один із трьох акаунтів.

    Причина в тому, у що обходиться друге. Замикання графа означає обхід
    зв'язного компонента, а компоненти на спільних підмережах **зливаються**:
    досить однієї адреси великого провайдера, яку ділять сотні чесних людей,
    щоб половина бази опинилася в одному «кластері». Результат гірший за
    відсутність кластерів узагалі — він виглядає як знахідка, а є артефактом
    NAT, і адміністратор витрачає час на розбір мережі провайдера. Прямі
    зв'язки такого не роблять: кластер тут завжди має **названу причину**
    («ці акаунти ділять `203.0.113.0/24`»), і її можна перевірити.

    **Чого це не ловить:** саме ланцюжків. Той, хто щоразу заходить із нової
    підмережі, перекриваючи попередню лише одним акаунтом, розпадеться на
    пари. Ловиться це другим сигналом (спільна пошта) або очима
    адміністратора, який бачить дві пари з тим самим учасником.
    """
    clusters: dict[int, set[int]] = defaultdict(set)
    for group, minimum in (
        (subnet_accounts, min_shared_ip),
        (email_groups, min_email_alias),
    ):
        for members in group.values():
            if len(members) < minimum:
                continue
            for member in members:
                clusters[member].update(members)
    return clusters


# ──────────────────────────── скоринг ─────────────────────────────────────


def _plural_accounts(count: int) -> str:
    """«5 акаунтів» / «2 акаунти» / «1 акаунт» — щоб пояснення читалося як текст.

    Пояснення бачить людина, і «5 акаунт» у ньому підриває довіру до всього
    рядка сильніше, ніж здається: якщо інструмент не вміє порахувати слово,
    чому йому вірити в тому, що він порахував людей.
    """
    tail = count % 10
    if count % 100 in range(11, 15) or tail == 0 or tail >= 5:
        return f"{count} акаунтів"
    return f"{count} акаунт" if tail == 1 else f"{count} акаунти"


async def score_suspicious(
    session: AsyncSession,
    *,
    window_hours: int | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
    now: datetime | None = None,
) -> SuspiciousPage:
    """Порахувати скор для всіх акаунтів у вікні й віддати сторінку найвищих.

    🔴 **Стала кількість SQL-запитів — п'ять, і жоден із них не залежить ні
    від розміру сторінки, ні від кількості подій.** Три згортки (адреси,
    пошти, активні акаунти) плюс вибірка користувачів сторінки. Це головна
    вимога до модуля: `auth_events` — найбільша таблиця сервісу, і запит із
    підзапитом на рядок тут коштував би дорожче за все, що адмінка робить
    разом узяте. Закріплено тестом із `count_queries()`.

    **Порядок — за спаданням скора, далі за `id`.** Другий ключ не прикраса:
    скор — це сума кількох ваг, тобто збіги в ньому не рідкість, а масові, і
    без сталого другого ключа сусідні сторінки перетиналися б і губили рядки
    (та сама причина, що в `user_admin.list_users()`).

    **Порожня таблиця подій дає порожню сторінку, а не помилку.** Жодна вага
    ні на що не ділиться — скор це сума, а не частка, — тож нульового
    знаменника тут немає в принципі, і це навмисно: середні по вікну
    виглядали б розумніше, але падали б рівно на порожньому вікні, тобто на
    новому сервісі й на першому ж запуску.

    `now` пробрасується наскрізь заради тестів на межу вікна — інакше
    «за добу» залежало б від годинника машини.
    """
    hours = settings.antifraud_window_hours if window_hours is None else window_hours
    hours = min(max(hours, 1), settings.antifraud_max_window_hours)
    capped = min(max(limit, 1), MAX_PAGE_SIZE)
    safe_offset = max(offset, 0)
    since = _window_start(window_hours=hours, now=now)

    rows = await _ip_account_rows(session, since=since, limit=settings.antifraud_max_scanned_ips)
    email_groups = await _email_alias_groups(session, since=since)

    # ── згортка адрес у підмережі ─────────────────────────────────────────
    # Ключем сигналу є підмережа, а не адреса: саме сусідні адреси одного
    # провайдера й видають одну людину з динамічним IP (розбір — у докстрінгу
    # `app/models/auth_event.py`). Адреси, які не розбираються (`unknown`,
    # сміття від проксі), відсіює `subnet_key()` — вони не дають сигналу.
    subnet_accounts: dict[str, set[int]] = defaultdict(set)
    subnet_registrations: dict[str, int] = defaultdict(int)
    ip_abuse: dict[str, int] = defaultdict(int)
    user_abuse: dict[int, int] = defaultdict(int)
    last_seen: dict[int, tuple[datetime, str]] = {}

    for row in rows:
        key = subnet_key(row.ip)
        if key is not None:
            subnet_registrations[key] += row.registrations
            if row.user_id is not None:
                subnet_accounts[key].add(row.user_id)
        # Відмови рахуються **за сирою адресою**, а не за підмережею: «ддосять
        # з цієї адреси» — це твердження про адресу, і згортання в /24 злило б
        # у купу шум усього провайдера.
        ip_abuse[row.ip] += row.abuse
        if row.user_id is not None:
            user_abuse[row.user_id] += row.abuse
            previous = last_seen.get(row.user_id)
            if previous is None or row.last_seen_at > previous[0]:
                last_seen[row.user_id] = (row.last_seen_at, row.ip)

    clusters = build_clusters(
        subnet_accounts=subnet_accounts,
        email_groups=email_groups,
        min_shared_ip=settings.antifraud_shared_ip_min_accounts,
        min_email_alias=settings.antifraud_email_alias_min_accounts,
    )

    scored = _collect_signals(
        rows=rows,
        subnet_accounts=subnet_accounts,
        subnet_registrations=subnet_registrations,
        ip_abuse=ip_abuse,
        user_abuse=user_abuse,
        email_groups=email_groups,
        window_hours=hours,
    )
    if not scored:
        return SuspiciousPage(
            items=[], total=0, limit=capped, offset=safe_offset, window_hours=hours
        )

    ordered = sorted(
        scored.items(),
        key=lambda item: (-sum(hit.weight for hit in item[1]), item[0]),
    )
    page = ordered[safe_offset : safe_offset + capped]

    users = {
        user.id: user
        for user in (
            await session.scalars(select(User).where(User.id.in_([uid for uid, _ in page])))
        ).all()
    }

    items = []
    for user_id, signals in page:
        user = users.get(user_id)
        if user is None:
            # Акаунт видалили між згорткою подій і вибіркою користувачів
            # (`auth_events.user_id` це `ON DELETE SET NULL`, тобто подія
            # переживає акаунт). Пропускаємо тихо: показати рядок без акаунта
            # адміністратору нічим не допоможе.
            continue
        cluster = sorted(clusters.get(user_id, {user_id}))
        seen = last_seen.get(user_id)
        items.append(
            SuspiciousAccount(
                user=user,
                score=sum(hit.weight for hit in signals),
                signals=signals,
                cluster=tuple(cluster[: settings.antifraud_max_cluster_size]),
                cluster_size=len(cluster),
                last_ip=None if seen is None else seen[1],
                last_seen_at=None if seen is None else seen[0],
            )
        )

    return SuspiciousPage(
        items=items,
        total=len(ordered),
        limit=capped,
        offset=safe_offset,
        window_hours=hours,
    )


def _collect_signals(
    *,
    rows: list[_IpRow],
    subnet_accounts: dict[str, set[int]],
    subnet_registrations: dict[str, int],
    ip_abuse: dict[str, int],
    user_abuse: dict[int, int],
    email_groups: dict[str, set[int]],
    window_hours: int,
) -> dict[int, tuple[SignalHit, ...]]:
    """Зіставити пороги й зібрати спрацювання з поясненнями по кожному акаунту.

    Чистий Python над уже порахованими агрегатами: жодного запиту тут немає й
    бути не має — саме тому вартість проходу й не залежить від сторінки.

    Кожен сигнал додається **разом із цифрами, з яких він зроблений**. Це не
    зручність, а вимога: адміністратор мусить могти перевірити висновок і не
    погодитися з ним (див. докстрінг модуля).
    """
    hits: dict[int, list[SignalHit]] = defaultdict(list)

    # ── А. Спільний IP / підмережа ────────────────────────────────────────
    for subnet, members in subnet_accounts.items():
        if len(members) < settings.antifraud_shared_ip_min_accounts:
            continue
        for user_id in members:
            hits[user_id].append(
                SignalHit(
                    code=SIGNAL_SHARED_IP,
                    weight=settings.antifraud_weight_shared_ip,
                    detail=(
                        f"{_plural_accounts(len(members))} із підмережі {subnet} "
                        f"за {window_hours} год. ⚠️ Найслабший сигнал: одну адресу "
                        "поділяють NAT провайдера, корпоративна мережа, гуртожиток, "
                        "кав'ярня та звичайна сім'я — сам по собі він НЕ є підставою "
                        "для дій."
                    ),
                    evidence={
                        "subnet": subnet,
                        "accounts": len(members),
                        "threshold": settings.antifraud_shared_ip_min_accounts,
                        "window_hours": window_hours,
                    },
                )
            )

    # ── Б. Нормалізована пошта ────────────────────────────────────────────
    for key, members in email_groups.items():
        if len(members) < settings.antifraud_email_alias_min_accounts:
            continue
        for user_id in members:
            hits[user_id].append(
                SignalHit(
                    code=SIGNAL_EMAIL_ALIAS,
                    weight=settings.antifraud_weight_email_alias,
                    detail=(
                        f"{_plural_accounts(len(members))} зводяться до однієї "
                        f"скриньки {key} (знято +alias; крапки — лише на Gmail). "
                        "Найсильніший сигнал переліку: спільна скринька це факт, а "
                        "не збіг."
                    ),
                    evidence={
                        "normalized_email": key,
                        "accounts": len(members),
                        "threshold": settings.antifraud_email_alias_min_accounts,
                    },
                )
            )

    # ── В. Сплеск реєстрацій ──────────────────────────────────────────────
    for subnet, count in subnet_registrations.items():
        if count < settings.antifraud_registration_burst:
            continue
        for user_id in subnet_accounts.get(subnet, ()):
            hits[user_id].append(
                SignalHit(
                    code=SIGNAL_REGISTRATION_BURST,
                    weight=settings.antifraud_weight_registration_burst,
                    detail=(
                        f"{count} реєстрацій із підмережі {subnet} за {window_hours} год. "
                        "Реєстрація — рідкісна подія, тож її щільність пояснюється "
                        "збігом гірше за щільність входів. ⚠️ Але спільний офіс або "
                        "гуртожиток у день запуску дає те саме."
                    ),
                    evidence={
                        "subnet": subnet,
                        "registrations": count,
                        "threshold": settings.antifraud_registration_burst,
                        "window_hours": window_hours,
                    },
                )
            )

    # ── Г. Сплеск відмов (429 + невдалі входи) ────────────────────────────
    # Рахується двічі — по акаунту й по адресі, — бо це два різні твердження:
    # «в цей акаунт ломляться» і «з цієї адреси ломляться в різні акаунти».
    # Друге видно лише за адресою, і саме воно є перебором пошт.
    for user_id, count in user_abuse.items():
        if count < settings.antifraud_abuse_burst:
            continue
        hits[user_id].append(
            SignalHit(
                code=SIGNAL_ABUSE_BURST,
                weight=settings.antifraud_weight_abuse_burst,
                detail=(
                    f"{count} відмов (429 і невдалі входи) по цьому акаунту за "
                    f"{window_hours} год. Це і є «спроби ддосити». ⚠️ Так само "
                    "виглядає зламаний клієнт зі старим паролем — і, що важливо, "
                    "так само виглядає ЖЕРТВА чужого перебору: сплеск може бути "
                    "спрямований НА цей акаунт, а не походити від нього."
                ),
                evidence={
                    "failures": count,
                    "threshold": settings.antifraud_abuse_burst,
                    "window_hours": window_hours,
                    "scope": "user",
                },
            )
        )

    noisy_ips = {ip for ip, count in ip_abuse.items() if count >= settings.antifraud_abuse_burst}
    for row in rows:
        if row.user_id is None or row.ip not in noisy_ips or row.abuse == 0:
            continue
        if any(hit.code == SIGNAL_ABUSE_BURST for hit in hits[row.user_id]):
            # 🔴 Сигнал додається акаунту **не більше одного разу**, і перевірка
            # тут саме на код, а не на `scope`. Двічі спрацювати він може легко:
            # по акаунту й по адресі за те саме явище, або двічі по адресі, якщо
            # акаунт заходив із двох гучних адрес. У всіх цих випадках явище
            # одне — «звідси ломляться», — а ваги додалося б дві чи три.
            #
            # Роздутий скор тут гірший за пропущений: він піднімає рядок над
            # тими, у кого спрацювало кілька РІЗНИХ сигналів, тобто ставить
            # найменш надійне свідчення попереду найнадійніших і руйнує сам
            # сенс сортування.
            continue
        hits[row.user_id].append(
            SignalHit(
                code=SIGNAL_ABUSE_BURST,
                weight=settings.antifraud_weight_abuse_burst,
                detail=(
                    f"{ip_abuse[row.ip]} відмов (429 і невдалі входи) з адреси "
                    f"{row.ip} за {window_hours} год, і цей акаунт заходив звідти ж. "
                    "⚠️ Адресу можуть ділити сторонні (NAT), тож сплеск не "
                    "обов'язково походить саме від цього акаунта."
                ),
                evidence={
                    "ip": row.ip,
                    "failures": ip_abuse[row.ip],
                    "threshold": settings.antifraud_abuse_burst,
                    "window_hours": window_hours,
                    "scope": "ip",
                },
            )
        )

    return {user_id: tuple(signals) for user_id, signals in hits.items() if signals}
