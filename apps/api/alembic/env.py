"""Alembic, налаштований на async engine (asyncpg).

Міграцій поки немає — каталог `versions/` порожній навмисно, першу міграцію
створює наступна задача через `make migration m="..."`.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import get_settings
from app.core.db import CONNECT_ARGS

# Імпорт реєструє всі моделі в Base.metadata — без нього autogenerate порожній.
from app.models import Base

config = context.config

if config.config_file_name is not None:
    # ⚠️ `disable_existing_loggers=False` — не косметика. За замовчуванням
    # `fileConfig` вимикає всі логери, які вже існують і не згадані в
    # alembic.ini, тобто **всі логери застосунку**. У проді це майже непомітно
    # (міграція — окремий процес), а от у тестах міграцію накатує та сама
    # сесія pytest: після неї `app.*` мовчали б до кінця прогону, і жоден тест
    # уже не міг би перевірити попередження в лозі.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# ConfigParser інтерполює "%", тому екрануємо його (паролі бувають різні).
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Згенерувати SQL без підключення до БД (`alembic upgrade head --sql`)."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Підняти async engine і прогнати міграції в ньому."""
    # `connect_args` — той самий набір, що й у движка застосунку: міграція
    # ходить у базу своїм з'єднанням, і без цього пояс сесії в ній приходив би
    # з сервера. Для DDL це майже завжди байдуже, але не завжди: `DEFAULT`,
    # який зводить `timestamptz` до доби, або перерахунок даних усередині
    # міграції порахувалися б у чужому поясі — один раз і назавжди.
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=CONNECT_ARGS,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Звичайний запуск — або прогін на вже відкритому з'єднанні.

    `config.attributes["connection"]` — штатний спосіб Alembic віддати
    міграціям чуже з'єднання. Ним користуються тести (`tests/conftest.py`):
    так вони піднімають схему тією ж міграцією, що й прод, а не окремим
    `create_all`, який має звичку тихо розходитися з нею.
    """
    connection = config.attributes.get("connection")
    if connection is not None:
        do_run_migrations(connection)
        return
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
