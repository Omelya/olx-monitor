"""Контракт `GET /admin/suspicious`: рядок скорингу, підстави й кластер.

🔴 **Окремий тип, а не `UserRead` і не `AdminUserRead`** — та сама доктрина,
що в `app/schemas/admin.py`, і тут вона діє з подвійною силою. Цей маршрут
показує людей, яких сервіс **підозрює**, а підозра — найгірший контекст для
поля, що приїхало сюди випадково: воно стає доказом у справі, якої ніхто не
відкривав. Щоб адміністратор побачив тут нове поле, його треба дописати руками
в цей файл — саме в цьому й сенс окремого типу.

🔴 **Жодного вмісту чужих даних.** Ні назв фільтрів, ні пошукових запитів, ні
заголовків оголошень: тільки те, що стосується самого сигналу. Закріплено
`tests/test_antifraud.py::test_suspicious_payload_never_leaks_secrets_or_content`.

⚠️ **Виняток рівно один — IP, і він навмисний.** Адреса тут є, хоч в інших
адмінських відповідях її й немає, бо **без неї пояснення не існує**: «5
акаунтів із цієї підмережі» без назви підмережі — це те саме голе число, від
якого весь маршрут і мав відрізнятися. Саме заради цього власник і дозволив
зберігати IP у сирому вигляді (розбір — у `app/models/auth_event.py`), і саме
за це заплачено ретеншеном у 90 днів.

🔴 **`signals` — не «додаткова інформація», а обов'язкова частина відповіді.**
Скор без підстав — це вирок без справи: з ним можна лише погодитися або
проігнорувати, а адміністратор мусить могти **не погодитися**. Автоматичних
санкцій у сервісі немає (рішення власника), тож незгода людини — це і є
єдиний запобіжник, і `signals` — те, з чим вона працює.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.services.antifraud import (
    SignalHit,
    SuspiciousAccount,
    SuspiciousPage,
)


class SuspiciousSignalRead(BaseModel):
    """Одна підстава: що спрацювало, скільки важить і чому саме так.

    Три поля різного призначення, і жодне не замінює інші. `code` читає
    машина (фронт обирає іконку й формулювання), `detail` читає людина,
    `evidence` дає цифри, які можна перевірити самостійно — не повіривши ні
    коду, ні тексту.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "code": "shared_ip",
                    "weight": 10,
                    "detail": "3 акаунти із підмережі 203.0.113.0/24 за 24 год. ⚠️ …",
                    "evidence": {"subnet": "203.0.113.0/24", "accounts": 3},
                }
            ]
        }
    )

    code: str = Field(
        description=(
            "Стабільний код сигналу: `shared_ip`, `email_alias`, "
            "`registration_burst`, `abuse_burst`. Текст пояснення можна "
            "переписати, код — ні."
        ),
        examples=["shared_ip"],
    )
    weight: int = Field(
        description="Скільки цей сигнал додав до скора. Береться з налаштувань.",
        examples=[10],
    )
    detail: str = Field(
        description=(
            "🔴 Пояснення для людини, з цифрами й **із названими межами сигналу**. "
            "Саме за ним адміністратор може не погодитися з висновком."
        ),
    )
    evidence: dict[str, object] = Field(
        description=(
            "Цифри, з яких зроблено висновок: поріг, підрахунок, вікно, ключ "
            "(підмережа або нормалізована пошта). Щоб перевірити висновок, а не "
            "повірити йому."
        ),
        examples=[{"subnet": "203.0.113.0/24", "accounts": 3, "threshold": 3}],
    )

    @classmethod
    def from_hit(cls, hit: SignalHit) -> SuspiciousSignalRead:
        return cls(code=hit.code, weight=hit.weight, detail=hit.detail, evidence=hit.evidence)


class SuspiciousAccountRead(BaseModel):
    """Рядок переліку: акаунт, скор, підстави й кластер пов'язаних.

    Полів акаунта тут навмисно **менше**, ніж у `AdminUserRead`: ні полиці, ні
    агрегатів навантаження, ні лічильників. Цей екран відповідає на одне
    питання — «чому цей акаунт тут», — а решту про людину показує її картка
    (`GET /admin/users/{id}`), куди адміністратор перейде свідомо.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "user_id": 42,
                    "email": "ivan+2@gmail.com",
                    "is_active": True,
                    "created_at": "2026-09-06T10:00:00Z",
                    "score": 50,
                    "signals": [],
                    "cluster": [41, 42, 43],
                    "cluster_size": 3,
                    "last_ip": "203.0.113.7",
                    "last_seen_at": "2026-09-07T09:12:00Z",
                }
            ]
        }
    )

    user_id: int = Field(description="Ідентифікатор акаунта.", examples=[42])
    email: str = Field(description="Пошта акаунта — так, як вона в базі.")
    is_active: bool = Field(
        description=(
            "`false` — акаунт уже заблоковано. Тут це головне поле дії: "
            "заблокований у переліку означає, що з ним уже розібралися."
        ),
        examples=[True],
    )
    created_at: datetime = Field(description="Коли акаунт зареєстровано.")
    score: int = Field(
        description=(
            "Сума ваг спрацьованих сигналів. 🔴 Читати як «наскільки варто "
            "подивитися», а не «наскільки винен»: жодних автоматичних дій за цим "
            "числом сервіс не робить і робити не буде."
        ),
        examples=[50],
    )
    signals: list[SuspiciousSignalRead] = Field(
        description=(
            "🔴 Чому саме цей акаунт тут — перелік підстав із цифрами. **Ніколи "
            "не порожній**: рядок без підстав у цей перелік не потрапляє."
        )
    )
    cluster: list[int] = Field(
        description=(
            "Акаунти, пов'язані з цим прямим спільним ключем (підмережа або "
            "нормалізована пошта), включно з ним самим. Обрізаний до "
            "`ANTIFRAUD_MAX_CLUSTER_SIZE` — повний розмір у `cluster_size`."
        ),
        examples=[[41, 42, 43]],
    )
    cluster_size: int = Field(
        description=(
            "Повний розмір кластера, **не обрізаний**. Якщо він більший за довжину "
            "`cluster` — решту не показано, а не «немає»."
        ),
        examples=[3],
    )
    last_ip: str | None = Field(
        description=(
            "Остання адреса, з якої акаунт щось робив у вікні. ⚠️ Єдине місце "
            "адмінки, де IP показується, — без нього пояснення не має сенсу. "
            "`null`, якщо у вікні від акаунта не було подій з розпізнаною адресою."
        ),
        examples=["203.0.113.7"],
    )
    last_seen_at: datetime | None = Field(
        description="Коли акаунт востаннє щось робив у межах вікна.",
    )

    @classmethod
    def from_account(cls, account: SuspiciousAccount) -> SuspiciousAccountRead:
        return cls(
            user_id=account.user.id,
            email=account.user.email,
            is_active=account.user.is_active,
            created_at=account.user.created_at,
            score=account.score,
            signals=[SuspiciousSignalRead.from_hit(hit) for hit in account.signals],
            cluster=list(account.cluster),
            cluster_size=account.cluster_size,
            last_ip=account.last_ip,
            last_seen_at=account.last_seen_at,
        )


class SuspiciousPageRead(BaseModel):
    """Сторінка переліку. Конверт із `total` — наскрізна конвенція проєкту.

    `window_hours` повертається назад навмисно: параметр підрізається стелею
    (`ANTIFRAUD_MAX_WINDOW_HOURS`), і без відповіді про фактичне вікно клієнт
    підписав би графік числом, якого сервер не використовував.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "items": [],
                    "total": 0,
                    "limit": 20,
                    "offset": 0,
                    "has_more": False,
                    "window_hours": 24,
                }
            ]
        }
    )

    items: list[SuspiciousAccountRead] = Field(
        description="Акаунти, найвищий скор згори. Порожній перелік — нормальна відповідь."
    )
    total: int = Field(description="Скільки всього акаунтів має хоч один сигнал.", examples=[7])
    limit: int = Field(description="Скільки просили.", examples=[20])
    offset: int = Field(description="Скільки пропустили.", examples=[0])
    has_more: bool = Field(description="Чи є ще рядки далі.", examples=[False])
    window_hours: int = Field(
        description="Вікно, за яким **фактично** рахували (уже після стелі).", examples=[24]
    )

    @classmethod
    def from_page(cls, page: SuspiciousPage) -> SuspiciousPageRead:
        return cls(
            items=[SuspiciousAccountRead.from_account(item) for item in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
            has_more=page.has_more,
            window_hours=page.window_hours,
        )
