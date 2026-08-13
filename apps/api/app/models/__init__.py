"""SQLAlchemy-моделі.

Поки що порожньо — таблиці й перша міграція з'являться в наступній задачі.
Кожну нову модель треба імпортувати сюди, інакше Alembic autogenerate її
не побачить.
"""

from app.models.base import Base

__all__ = ["Base"]
