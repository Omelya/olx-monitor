"""Кореневий роутер API — сюди підключаються всі підроутери."""

from fastapi import APIRouter

from app.api.routes import (
    admin,
    admin_content,
    admin_overview,
    admin_sources,
    admin_suspicious,
    admin_users,
    auth,
    channels,
    dictionaries,
    filters,
    health,
    listings,
    mfa,
    notifications,
    plans,
    users,
    watches,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
# Одразу після `users`: маршрути 2FA живуть під тим самим префіксом `/me`.
api_router.include_router(mfa.router)
api_router.include_router(filters.router)
api_router.include_router(watches.router)
api_router.include_router(listings.router)
api_router.include_router(channels.router)
api_router.include_router(notifications.router)
api_router.include_router(dictionaries.router)
api_router.include_router(plans.router)
api_router.include_router(admin.router)
# Одразу після `admin`: обидва живуть під префіксом `/admin` і за тим самим
# гейтом. Розбір, чому їх два файли, — у докстрінгу `admin_users.py`.
api_router.include_router(admin_users.router)
# Ще один модуль під тим самим префіксом `/admin`: дашборд навантаження нічого
# не змінює й відкритий модераторові, тоді як `admin_users.py` — дії
# суперадміна над користувачами (див. докстрінг `admin_overview.py`).
api_router.include_router(admin_overview.router)
# Останній під префіксом `/admin`: антифрод так само нічого не змінює й так
# само відкритий модераторові, але це не дашборд про сервіс, а детект, який
# сам називає імена (див. докстрінг `admin_suspicious.py`).
api_router.include_router(admin_suspicious.router)
# Останній із групи `/admin` — і єдиний, що віддає **вміст** чужого акаунта, а
# не числа по ньому. Тому й окремий модуль: він живе за іншим правилом (тільки
# суперадмін, обов'язкова причина, рядок у журналі на кожен виклик), і межа
# між ним і рештою адмінки має бути видна з переліку (див. докстрінг
# `admin_content.py`).
api_router.include_router(admin_content.router)
# Поза групою «про користувачів»: єдиний адмінський модуль, що змінює не
# чийсь акаунт, а поведінку самого сервісу — рантайм-перемикачі джерел
# збору (див. докстрінг `admin_sources.py`).
api_router.include_router(admin_sources.router)
