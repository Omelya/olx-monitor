"""Entrypoint Telegram-бота — четвертий процес того самого пакета.

```
python -m app.bot
```

**Long polling, а не вебхук.** Вебхук потребує публічного HTTPS-домену й
сертифіката, а polling працює з коробки — і з ноутбука, і з VPS без домену.
Ціна — одне довге з'єднання до Telegram; для одного бота це нічого не варте.
Коли домен з'явиться, вебхук зміниться тут і більше ніде: усе, що бот робить
із повідомленнями, живе в `app/telegram/handlers.py`.

**Без токена процес не падає в циклі, а чесно виходить.** Код виходу 0 і
`restart: on-failure` у compose означають, що контейнер зупиниться й лишиться
зупиненим: відсутній токен — це стан конфігурації, а не збій, і рестартувати
його щосекунди безглуздо. Решта стека при цьому працює: API піднімається,
опитування йде, сповіщення накопичуються `pending`.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher

from app.core.config import settings
from app.core.db import dispose_engine
from app.core.logging import configure_logging
from app.telegram.handlers import router
from app.telegram.transport import build_bot

logger = logging.getLogger(__name__)

#: Нас цікавлять лише повідомлення: жодних inline-запитів, реакцій і правок
#: бот не обробляє, а зайві типи оновлень — це зайвий трафік від Telegram.
ALLOWED_UPDATES = ["message"]


def main() -> None:
    """Запустити бота або зрозуміло пояснити, чому це неможливо."""
    configure_logging()
    if settings.telegram_token is None:
        logger.error(
            "TELEGRAM_BOT_TOKEN не заданий — бот не запускається. "
            "Отримай токен у @BotFather, додай TELEGRAM_BOT_TOKEN у .env і "
            "перезапусти сервіс: docker compose up -d bot"
        )
        raise SystemExit(0)
    asyncio.run(_run())


async def _run() -> None:
    bot = build_bot()
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    try:
        await _announce(bot)
        # Оновлення, що накопичилися, поки бот лежав, потрібні: серед них —
        # `/start` з кодами прив'язки, які люди щойно натиснули.
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
    finally:
        await bot.session.close()
        await dispose_engine()


async def _announce(bot: Bot) -> None:
    """Перевірити токен до старту опитування — інакше aiogram упаде в циклі."""
    try:
        me = await bot.get_me()
    except Exception as exc:
        # Широкий except навмисно: тут однаково погані і 401 від Telegram
        # (зіпсований токен), і мережа, якої немає. Обидва випадки — привід
        # зупинитися з поясненням, а не крутити polling у циклі помилок.
        logger.error(
            "Telegram не відповів на getMe (%s). Перевір TELEGRAM_BOT_TOKEN і мережу.", exc
        )
        raise SystemExit(0) from exc
    logger.info("Бот @%s запущений: long polling", me.username)


if __name__ == "__main__":
    main()
