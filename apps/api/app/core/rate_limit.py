"""Обмеження частоти спроб автентифікації — ковзне вікно в Redis.

Argon2 робить перебір **дорогим**, але не неможливим: він лише піднімає ціну
однієї спроби. Тут стоїть друга межа — на кількість спроб.

**Два виміри, і жоден не зайвий.**

* Тільки за IP — обходиться ботнетом: тисяча адрес по п'ять спроб кожна.
* Тільки за обліковим записом — дозволяє заблокувати вхід чужій людині,
  просто надсилаючи неправильні паролі на її email.

Тому вимірів два, і спрацьовує суворіший: спроба зараховується в обидва
лічильники, а 429 віддається, щойно вичерпався будь-який.

**Ковзне вікно, а не «лічильник з обнуленням щохвилини».** У фіксованому вікні
можна зробити подвійну норму спроб на його межі (кінець одного вікна + початок
наступного). Тут у Redis лежить sorted set із мітками часу спроб: старіші за
вікно викидаються при кожному зверненні, тож вікно рухається разом із часом.
Ціна — кілька байтів на спробу, і ті зникають за TTL.

**Redis недоступний → пропускаємо (fail-open).** Те саме рішення, що й у
denylist токенів (`app/core/token_store.py`): падіння Redis не має
перетворюватися на «вхід не працює ні в кого». Обмеження частоти — це захист
від зловживання, а не механізм автентифікації; поки Redis лежить, залишається
argon2, який робить перебір повільним і без нас.

**Повідомлення 429 нічого не розповідає про обліковий запис.** Воно однакове
незалежно від того, який вимір спрацював і чи існує такий email, — інакше
захист від перебору адрес, зроблений у `AuthService.authenticate` (там
навмисно хешується фіктивний пароль, щоб зрівняти час відповіді), обходився б
однією зайвою спробою.
"""

from __future__ import annotations

import hashlib
import logging
import math
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from fastapi import Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.errors import APIError
from app.core.redis import get_redis

logger = logging.getLogger(__name__)

#: Префікс, щоб ключі не змішувалися з кешем довідників, локами воркера й
#: чергами Celery у тій самій базі Redis.
_KEY_PREFIX: Final = "rl:"

#: Що показуємо, коли IP не визначився. У нормі такого не буває (ASGI-сервер
#: завжди знає peer), але лічильник із порожнім ключем був би спільним на всіх.
_UNKNOWN_IP: Final = "unknown"


@dataclass(frozen=True, slots=True)
class RateLimitRule:
    """Скільки спроб дозволено на одну сутність за проміжок часу."""

    #: Частина ключа в Redis; вона ж — вимір у логах.
    name: str
    limit: int
    window_seconds: int
    #: Чи є ідентифікатор персональними даними. `True` — у ключ іде хеш, щоб у
    #: Redis не накопичувався список адрес користувачів.
    private: bool = False

    def key(self, identifier: str) -> str:
        value = _digest(identifier) if self.private else identifier
        return f"{_KEY_PREFIX}{self.name}:{value}"


#: Один вимір конкретного запиту: правило + кого рахуємо.
Dimension = tuple[RateLimitRule, str]


class RateLimitExceededError(APIError):
    """429 у тому самому конверті помилок, що й решта API, плюс `Retry-After`.

    Текст свідомо однаковий на всі виміри: див. докстрінг модуля.
    """

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "too_many_requests"
    message = "Забагато спроб. Спробуйте пізніше."

    def __init__(self, retry_after: int, message: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = max(int(retry_after), 1)

    def to_response(self) -> JSONResponse:
        response = super().to_response()
        # RFC 9110 §10.2.3: скільки секунд чекати. Без цього клієнт може лише
        # гадати — і зазвичай гадає «спробую одразу ще раз».
        response.headers["Retry-After"] = str(self.retry_after)
        return response


class RateLimiter:
    """Ковзне вікно спроб у Redis.

    `clock` існує заради тестів: зсув вікна інакше довелося б перевіряти
    справжнім очікуванням.
    """

    def __init__(self, redis: Redis, *, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis
        self._clock = clock

    async def guard(self, *dimensions: Dimension) -> None:
        """Зарахувати спробу в кожен вимір; 429, якщо вичерпано будь-який.

        Спроба рахується в **усіх** вимірах, навіть якщо перший уже вичерпаний:
        інакше атакуючий, який упер IP у стелю, безкоштовно продовжував би
        накручувати чужий обліковий запис (і навпаки).
        """
        retry_after = 0
        for rule, identifier in dimensions:
            wait = await self._hit(rule, identifier)
            if wait is not None:
                retry_after = max(retry_after, wait)
        if retry_after > 0:
            raise RateLimitExceededError(retry_after)

    async def reset(self, *dimensions: Dimension) -> None:
        """Забути спроби виміру — після успішної автентифікації.

        Скидається **лише** вимір облікового запису: якби успішний вхід
        обнуляв і лічильник IP, атакуючому з одним власним акаунтом вистачало б
        входити в нього між пачками спроб, і обмеження за IP не існувало б.
        """
        keys = [rule.key(identifier) for rule, identifier in dimensions]
        if not keys:
            return
        try:
            await self._redis.delete(*keys)
        except RedisError:
            # Не біда: записи однаково помруть за TTL, а користувач уже ввійшов.
            logger.warning("Не вдалося скинути лічильник спроб", exc_info=True)

    async def _hit(self, rule: RateLimitRule, identifier: str) -> int | None:
        """`None` — можна далі; число — через скільки секунд пробувати знову."""
        key = rule.key(identifier)
        now = self._clock()
        window_start = now - rule.window_seconds
        # Мітка часу сама по собі ключем бути не може: дві спроби в одну
        # мікросекунду злилися б в один елемент множини.
        member = f"{now:.6f}:{secrets.token_hex(4)}"

        try:
            # `Any` навмисно: транзакційні методи конвеєра в redis-py не анотовані.
            pipeline: Any = self._redis.pipeline()
            pipeline.zremrangebyscore(key, "-inf", window_start)
            pipeline.zadd(key, {member: now})
            pipeline.zcard(key)
            # TTL поновлюється на кожній спробі — інакше ключ жив би вічно.
            pipeline.expire(key, rule.window_seconds)
            results = await pipeline.execute()
            attempts = int(results[2])

            if attempts <= rule.limit:
                return None

            # Відхилену спробу з вікна прибираємо: інакше той, хто довбиться
            # без пауз, продовжував би собі блокування нескінченно, і вікно
            # переставало б зсуватися.
            rejection: Any = self._redis.pipeline()
            rejection.zrem(key, member)
            rejection.zrange(key, 0, 0, withscores=True)
            _, oldest = await rejection.execute()
        except RedisError:
            logger.warning(
                "Redis недоступний — обмеження частоти (%s) пропущено", rule.name, exc_info=True
            )
            return None

        logger.info(
            "Ліміт %s вичерпано: %s спроб за %s с", rule.name, attempts, rule.window_seconds
        )
        return _retry_after(oldest, now=now, window_seconds=rule.window_seconds)


def _retry_after(oldest: Sequence[tuple[str, float]], *, now: float, window_seconds: int) -> int:
    """Через скільки секунд звільниться найстаріший слот вікна (мінімум 1)."""
    if not oldest:
        # Вікно спорожніло між нашими двома зверненнями — хай спробує за секунду.
        return 1
    _, score = oldest[0]
    return max(1, math.ceil(float(score) + window_seconds - now))


def _digest(value: str) -> str:
    """Стабільний короткий хеш ідентифікатора (email → ключ Redis).

    Без солі навмисно: сіль довелося б десь зберігати, а завдання тут не
    «зробити email невідновлюваним» (їх і так небагато), а не тримати в Redis
    готовий до вивантаження список адрес.
    """
    return hashlib.sha256(value.strip().casefold().encode()).hexdigest()[:32]


def client_ip(request: Request) -> str:
    """IP клієнта так, як його бачить ASGI-сервер.

    ⚠️ `X-Forwarded-For` тут навмисно **не** розбирається: заголовок надсилає
    сам клієнт, тож довіряти йому означало б роздати кожному стільки лімітів,
    скільки він захоче вигадати адрес. За проксі підстановку робить uvicorn
    (`--proxy-headers`, див. `docker-compose.yml`) — і лише для довірених
    проксі. Тому єдине джерело правди тут — `request.client`.
    """
    client = request.client
    return client.host if client and client.host else _UNKNOWN_IP


def get_rate_limiter() -> RateLimiter:
    """FastAPI-залежність. У тестах підмінюється на fakeredis — як і denylist."""
    return RateLimiter(get_redis())


# ─────────────────────────────── правила ───────────────────────────────
# Числа живуть у конфігу (`app/core/config.py`), а зібрані правила — тут:
# маршрутам потрібне саме правило, а не три окремі налаштування.

#: Вхід, вимір «звідки». Помітно вільніший за акаунтний: за одним IP може
#: сидіти цілий офіс через NAT, і блокувати їх усіх через одного забудька не
#: можна. Свою роль він відіграє на іншому масштабі — коли з однієї адреси
#: перебирають сотні акаунтів.
LOGIN_PER_IP: Final = RateLimitRule(
    "login:ip",
    settings.login_rate_limit_per_ip,
    settings.login_rate_limit_window_seconds,
)

#: Вхід, вимір «до кого». Рахується **надісланий** email, а не знайдений
#: користувач: інакше сам факт спрацювання ліміту розповідав би, що такий
#: обліковий запис існує.
LOGIN_PER_ACCOUNT: Final = RateLimitRule(
    "login:account",
    settings.login_rate_limit_per_account,
    settings.login_rate_limit_window_seconds,
    private=True,
)

#: Другий крок входу, вимір «до кого». Рахується **обліковий запис із
#: челендж-токена**, а не надісланий email: на цьому кроці особу вже
#: встановлено першим кроком, тож приховувати існування акаунта тут нема від
#: кого — і вимір за id точніший, ніж за рядком, який клієнт більше не шле.
#:
#: 🔴 **Суворіше за логін** (5 проти 8), і це обов'язково. Пароль живе в
#: просторі, який перебрати неможливо; TOTP-код — це шість цифр, тобто мільйон
#: варіантів, і без вужчої межі другий фактор перебирався б швидше за перший.
#: До того ж сюди доходить лише той, хто пароль уже знає: це остання межа
#: перед акаунтом, а не перша.
MFA_VERIFY_PER_ACCOUNT: Final = RateLimitRule(
    "mfa:account",
    settings.mfa_rate_limit_per_account,
    settings.mfa_rate_limit_window_seconds,
)

#: Той самий крок за IP — з тією ж роллю, що в решті парних вимірів: спіймати
#: перебір по багатьох акаунтах з однієї машини.
MFA_VERIFY_PER_IP: Final = RateLimitRule(
    "mfa:ip",
    settings.mfa_rate_limit_per_ip,
    settings.mfa_rate_limit_window_seconds,
)

#: Підтвердження й вимикання 2FA у власних налаштуваннях, вимір користувача.
#: Та сама поверхня перебору, що й другий крок входу (маршрут приймає той
#: самий шестизначний код), тільки під уже виданим access-токеном — тобто
#: рівно те саме міркування, що в `PASSWORD_CHANGE_PER_USER`.
MFA_MANAGE_PER_USER: Final = RateLimitRule(
    "mfa-manage:user",
    settings.mfa_rate_limit_per_account,
    settings.mfa_rate_limit_window_seconds,
)

#: Той самий набір маршрутів за IP.
MFA_MANAGE_PER_IP: Final = RateLimitRule(
    "mfa-manage:ip",
    settings.mfa_rate_limit_per_ip,
    settings.mfa_rate_limit_window_seconds,
)

#: Реєстрація за IP: захист від масового створення акаунтів.
REGISTER_PER_IP: Final = RateLimitRule(
    "register:ip",
    settings.register_rate_limit_per_ip,
    settings.register_rate_limit_window_seconds,
)

#: Реєстрація за email. `POST /auth/register` відповідає 409 на зайняту
#: адресу — тобто його теж можна використати як перевірку «чи є такий email».
#: Дорогою це не робить argon2 (хеш рахується вже після перевірки), тож
#: обмеження тут — єдина межа.
REGISTER_PER_ACCOUNT: Final = RateLimitRule(
    "register:account",
    settings.register_rate_limit_per_account,
    settings.register_rate_limit_window_seconds,
    private=True,
)

#: Зміна пароля, вимір користувача. Ендпоінт перевіряє поточний пароль, тобто
#: це та сама поверхня для перебору, що й `/auth/login`, — тільки атакуючий уже
#: має access-токен. Без ліміту викрадений токен перетворювався б на офлайн-
#: оракул: 15 хвилин життя токена вистачить на дуже багато спроб.
#: Вимір саме за користувачем (id із токена), а не за email: тут особу вже
#: встановлено, приховувати існування акаунта нема від кого.
PASSWORD_CHANGE_PER_USER: Final = RateLimitRule(
    "password-change:user",
    settings.password_change_rate_limit_per_user,
    settings.password_change_rate_limit_window_seconds,
)

#: Той самий ендпоінт за IP: пачка вкрадених токенів з однієї машини не має
#: обходити акаунтний ліміт простим перемиканням між жертвами.
PASSWORD_CHANGE_PER_IP: Final = RateLimitRule(
    "password-change:ip",
    settings.password_change_rate_limit_per_ip,
    settings.password_change_rate_limit_window_seconds,
)

#: Відновлення видаленого акаунта, вимір «до кого». `POST /auth/restore`
#: перевіряє пароль так само, як логін, — тобто це друга така сама поверхня
#: для перебору, і без власного ліміту вона просто обходила б перший.
#: Рахується **надісланий** email, а не знайдений користувач: інакше саме
#: спрацювання ліміту розповідало б, що видалений акаунт із такою адресою є.
ACCOUNT_RESTORE_PER_ACCOUNT: Final = RateLimitRule(
    "restore:account",
    settings.account_restore_rate_limit_per_account,
    settings.account_restore_rate_limit_window_seconds,
    private=True,
)

#: Той самий ендпоінт за IP — з тією ж роллю, що й у логіні: спіймати перебір
#: по багатьох адресах з однієї машини.
ACCOUNT_RESTORE_PER_IP: Final = RateLimitRule(
    "restore:ip",
    settings.account_restore_rate_limit_per_ip,
    settings.account_restore_rate_limit_window_seconds,
)

#: Видача кодів прив'язки Telegram, вимір користувача. Кожен виклик гасить
#: попередній код, тож нескінченна видача — це ще й спосіб не дати людині
#: прив'язати бота.
TELEGRAM_LINK_PER_USER: Final = RateLimitRule(
    "link:user",
    settings.telegram_link_rate_limit_per_user,
    settings.telegram_link_rate_limit_window_seconds,
)

#: Той самий ендпоінт за IP: один викрадений токен не має перетворюватися на
#: генератор навантаження.
TELEGRAM_LINK_PER_IP: Final = RateLimitRule(
    "link:ip",
    settings.telegram_link_rate_limit_per_ip,
    settings.telegram_link_rate_limit_window_seconds,
)

#: Створення стеження, вимір користувача. ⚠️ Причина тут інша, ніж у решти
#: правил цього модуля: ті стережуть перебір пароля або наш власний ресурс, а
#: `POST /watches` **ходить у чужий API** — без перевірки, що оголошення
#: існує, ми не знаємо ні `listing_id`, ні того, чи є за чим стежити. Тобто це
#: ендпоінт, яким можна ганяти OLX нашими руками, і межа тут — про ввічливість
#: до OLX, а не про безпеку.
WATCH_CREATE_PER_USER: Final = RateLimitRule(
    "watch-create:user",
    settings.watch_create_rate_limit_per_user,
    settings.watch_create_rate_limit_window_seconds,
)

#: Той самий ендпоінт за IP: пачка акаунтів з однієї машини не має обходити
#: ліміт користувача простим перемиканням між ними — з тією ж роллю, що й у
#: решти парних вимірів.
WATCH_CREATE_PER_IP: Final = RateLimitRule(
    "watch-create:ip",
    settings.watch_create_rate_limit_per_ip,
    settings.watch_create_rate_limit_window_seconds,
)
