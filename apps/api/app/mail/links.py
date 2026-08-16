"""Посилання, які їдуть у листі.

Ведуть вони на **фронтенд**, а не в API, і це важливо: лист відкривають на
телефоні, у поштовому клієнті, де жодної сесії немає, — і людина має побачити
сторінку українською з кнопкою, а не JSON. Сам перехід нічого не змінює:
підтвердження й відписка відбуваються, коли натиснуто кнопку (POST), бо
сканери посилань у корпоративній пошті ходять за кожним `https://` у листі й
гасили б одноразові коди замість людей.

`PUBLIC_WEB_URL` за замовчуванням — `http://localhost:3000`, тобто dev-стек.
На проді це домен фронтенду; помилитися тут означає розіслати листи з
посиланнями в нікуди, тому змінна винесена в `.env.example` окремим рядком.
"""

from __future__ import annotations

from urllib.parse import quote

from app.core.config import settings

#: Сторінки фронтенду. Публічні (не за автентифікацією) — див. `middleware.ts`.
CONFIRM_PATH = "/email/confirm"
UNSUBSCRIBE_PATH = "/email/unsubscribe"


def confirm_url(token: str) -> str:
    """Посилання підтвердження адреси."""
    return f"{settings.web_url}{CONFIRM_PATH}?token={quote(token, safe='')}"


def unsubscribe_url(token: str) -> str:
    """Посилання відписки — воно ж значення заголовка `List-Unsubscribe`."""
    return f"{settings.web_url}{UNSUBSCRIBE_PATH}?token={quote(token, safe='')}"
