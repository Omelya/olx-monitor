"""Список відкликаних токенів (denylist) у Redis.

JWT самодостатній: сервер його не зберігає, тому «вийти» = просто забути токен
на клієнті. Для реального logout потрібне місце, де записано «цей токен більше
не дійсний». Тут це Redis, а не таблиця в БД, з двох причин:

* запис живе рівно стільки, скільки лишилося токену, і зникає сам (TTL) —
  таблиця вимагала б прибиральника;
* перевірка робиться на **кожен** запит, і це має бути найдешевша операція.

Ключ — `jti` токена. Розмір списку обмежений зверху: одна пара ключів на
кожен logout, кожен помирає разом із токеном.

Якщо Redis недоступний, `is_revoked` повертає `False` (fail-open). Це свідомий
компроміс: інакше падіння Redis миттєво розлогінює **всіх**, а вікно
зловживання обмежене строком життя access-токена (15 хв).
"""

from __future__ import annotations

import logging
from datetime import timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.redis import get_redis

logger = logging.getLogger(__name__)

#: Префікс, щоб ключі не змішувалися з кешем і чергами Celery у тій самій БД.
_KEY_PREFIX = "auth:revoked:"


class TokenDenylist:
    """Відкликані `jti` з автоматичним прибиранням за TTL."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def _key(jti: str) -> str:
        return f"{_KEY_PREFIX}{jti}"

    async def revoke(self, jti: str, ttl: timedelta) -> None:
        """Позначити токен відкликаним до кінця його ж строку життя."""
        seconds = max(int(ttl.total_seconds()), 1)
        try:
            await self._redis.setex(self._key(jti), seconds, "1")
        except RedisError:
            # Логаут, який мовчки не спрацював, — гірше за помилку: користувач
            # упевнений, що вийшов. Тому тут, на відміну від перевірки, кидаємо.
            logger.exception("Не вдалося відкликати токен jti=%s", jti)
            raise

    async def is_revoked(self, jti: str) -> bool:
        """Чи токен уже відкликаний. При недоступному Redis — `False`."""
        try:
            return bool(await self._redis.exists(self._key(jti)))
        except RedisError:
            logger.warning("Redis недоступний — перевірку відкликання пропущено", exc_info=True)
            return False


def get_token_denylist() -> TokenDenylist:
    """FastAPI-залежність. У тестах підмінюється на fakeredis."""
    return TokenDenylist(get_redis())
