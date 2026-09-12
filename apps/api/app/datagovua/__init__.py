"""Клієнт відкритих даних `data.gov.ua` — CKAN і завантаження ресурсів.

Окремий пакет, а не модуль у `app/services/`, з тієї ж причини, що `app/olx/`
і `app/autoria/`: тут живе розмова з чужим протоколом (CKAN API + HTTP-качання
великих файлів), а не наша бізнес-логіка. Сервіс, який заливає реєстр розшуку,
лежить у `app/services/stolen_vehicles.py` і про CKAN знає рівно стільки, щоб
попросити URL ресурсу.
"""

from __future__ import annotations

from app.datagovua.client import CkanResource, DataGovUaClient
from app.datagovua.errors import DataGovUaError, ResourceNotFoundError

__all__ = [
    "CkanResource",
    "DataGovUaClient",
    "DataGovUaError",
    "ResourceNotFoundError",
]
