"""Базовий декларативний клас для всіх моделей."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, MetaData, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase

#: Явні імена констрейнтів — без них Alembic не вміє їх коректно видаляти.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

#: Дефолтне відображення анотацій на типи колонок. Головне тут — `datetime`:
#: домовленість «усі часові мітки — timestamptz у UTC» стає структурною, а не
#: питанням дисципліни на кожній колонці окремо.
TYPE_ANNOTATION_MAP: dict[Any, Any] = {
    datetime: DateTime(timezone=True),
    str: Text,
    # Гроші рахуємо в Numeric, а не float: 14 знаків вистачає навіть на
    # найдорожчу нерухомість у гривнях, 2 — стандартні копійки.
    Decimal: Numeric(14, 2),
    dict[str, Any]: JSONB,
}


class Base(DeclarativeBase):
    """Спільна база: від неї успадковуються всі моделі проєкту."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = TYPE_ANNOTATION_MAP
