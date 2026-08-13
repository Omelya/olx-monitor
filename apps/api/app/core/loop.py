"""Один довгоживучий event loop на процес воркера.

Celery-задачі синхронні, а весь доступ до даних у проєкті асинхронний. Наївне
`asyncio.run()` на кожну задачу створює **новий** цикл щоразу, а пул asyncpg і
клієнт Redis прив'язуються до того циклу, в якому створені: з другої задачі
почалися б помилки «attached to a different loop» або тихі підвисання.

Тому цикл створюється один раз на процес — **ліниво**, тобто вже після
`fork()` прифоркового пулу Celery, — і живе до зупинки воркера. Пули з'єднань
переживають задачі, а не перестворюються на кожну.

В API цей модуль не потрібен: там цикл дає uvicorn.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

_loop: asyncio.AbstractEventLoop | None = None


def get_loop() -> asyncio.AbstractEventLoop:
    """Цикл цього процесу; створюється при першому зверненні."""
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        logger.debug("Створено event loop воркера")
    return _loop


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    """Виконати корутину в циклі процесу й повернути результат."""
    return get_loop().run_until_complete(coro)


def close_loop() -> None:
    """Закрити цикл (викликається на зупинці процесу воркера)."""
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = None
        return
    try:
        _loop.close()
    finally:
        _loop = None
