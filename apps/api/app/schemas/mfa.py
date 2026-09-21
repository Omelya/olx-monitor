"""Схеми двофакторної автентифікації: підключення, підтвердження, стан.

🔴 **Секрет і коди відновлення є рівно у двох схемах цього файлу**
(`MfaSetupRead` і `MfaRecoveryCodes`), і обидві повертаються рівно з одного
маршруту кожна. Ніде більше — ні в стані (`MfaStatusRead`), ні в профілі
(`UserRead`), ні в адмінських відповідях — таємниці немає й бути не може.
Схема тут і є тим бар'єром: моделі SQLAlchemy назовні не віддаються ніколи
(див. `app/schemas/__init__.py`), тож поля, якого немає в схемі, немає й у
відповіді, навіть якщо хтось додасть його в модель.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: Код другого фактора як тип: або шість цифр TOTP, або код відновлення
#: `XXXX-XXXX`. Межі широкі навмисно — нормалізацію (пробіли, дефіси, регістр)
#: робить сервіс (`_normalize_code`), і відмовляти тут на форматуванні
#: означало б відмовляти тому, хто ввів правильно, але з дефісом.
MfaCode = Field(
    min_length=4,
    max_length=32,
    description="Код із застосунку-автентифікатора (6 цифр) або код відновлення",
    examples=["123456"],
)


class MfaSetupRead(BaseModel):
    """Відповідь «почати підключення»: секрет і `otpauth://`-URI.

    🔴 **Єдина мить, коли секрет покидає сервер.** Повторно він не віддається
    ніколи — ні цим маршрутом (після підтвердження він відповідає 409), ні
    будь-яким іншим. Людина, яка загубила секрет до підтвердження, починає
    підключення заново й отримує новий.

    **QR-код малює фронтенд** із `provisioning_uri`. Генератор картинок у
    бекенді був би зайвою залежністю заради того, що браузер робить сам —
    і заразом ще одним місцем, через яке секрет проходить.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "secret": "JBSWY3DPEHPK3PXP",
                    "provisioning_uri": (
                        "otpauth://totp/%D0%97%D0%BD%D0%B0%D0%B9%D0%B4%D0%BE:me%40example.com"
                        "?secret=JBSWY3DPEHPK3PXP&issuer=%D0%97%D0%BD%D0%B0%D0%B9%D0%B4%D0%BE"
                    ),
                }
            ]
        }
    )

    secret: str = Field(
        description=(
            "Секрет у base32 — для ручного вводу в застосунок, якщо камери немає. "
            "Показується **один раз**."
        ),
        examples=["JBSWY3DPEHPK3PXP"],
    )
    provisioning_uri: str = Field(
        description=("`otpauth://`-URI для QR-коду. Малює його клієнт: це рядок, а не картинка."),
        examples=[
            "otpauth://totp/%D0%97%D0%BD%D0%B0%D0%B9%D0%B4%D0%BE:me%40example.com?secret=JBSWY3DPEHPK3PXP"
        ],
    )


class MfaConfirmRequest(BaseModel):
    """Тіло «підтвердити підключення» — код із застосунку."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"code": "123456"}]})

    code: str = MfaCode


class MfaRecoveryCodes(BaseModel):
    """Коди відновлення — **єдина** відповідь, у якій вони існують.

    🔴 Повторно список не віддається ніколи: у базі лежать лише argon2-хеші
    (`app/models/user_mfa.py`), тобто показати його вдруге фізично неможливо.
    Клієнт зобов'язаний дати людині зберегти або роздрукувати їх просто зараз;
    після цього лишається тільки «згенерувати новий список».
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"codes": ["A7K2-M4XQ", "B9N3-PR5T"]}]}
    )

    codes: list[str] = Field(
        description=(
            "Одноразові коди відновлення. Кожен працює рівно один раз і замінює код "
            "із застосунку, якщо телефон загублено. **Показуються один раз.**"
        ),
        examples=[["A7K2-M4XQ", "B9N3-PR5T"]],
    )


class MfaDisableRequest(BaseModel):
    """Тіло «вимкнути 2FA» — поточний пароль.

    Пароль обов'язковий рівно з тієї ж причини, що в `POST /me/password` і
    `DELETE /me`: без нього викрадений access-токен знімав би другий фактор
    одним запитом, тобто 2FA захищала б доти, доки її ніхто не пробував
    вимкнути.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"current_password": "correct-horse-battery"}]}
    )

    current_password: str = Field(description="Поточний пароль", examples=["correct-horse-battery"])


class MfaStatusRead(BaseModel):
    """Стан 2FA власного акаунта.

    ⚠️ **Кодів відновлення тут немає — лише їх кількість.** Це не забутий
    зручний пункт, а межа: маршрут стану клієнт смикає постійно (сторінка
    налаштувань, перевірка перед дією), і таємниця в такій відповіді рано чи
    пізно опинилася б у логах проксі, кеші браузера й трейсі помилки. Число
    відповідає на єдине питання, яке людина тут ставить, — «чи час
    перегенерувати список».
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "enabled": True,
                    "setup_started": True,
                    "recovery_codes_left": 8,
                    "confirmed_at": "2026-09-06T18:20:00Z",
                }
            ]
        }
    )

    enabled: bool = Field(
        description=(
            "Чи 2FA **справді** увімкнена — тобто секрет підтверджено кодом. Згенерований, "
            "але не підтверджений секрет 2FA не вмикає."
        ),
        examples=[True],
    )
    setup_started: bool = Field(
        description=(
            "Чи є незавершене підключення: секрет згенеровано, код ще не введено. "
            "Клієнту це потрібно, щоб запропонувати «продовжити», а не «почати спочатку»."
        ),
        examples=[False],
    )
    recovery_codes_left: int = Field(
        description="Скільки невикористаних кодів відновлення лишилося (самих кодів — ніколи)",
        examples=[8],
    )
    confirmed_at: datetime | None = Field(
        default=None, description="Коли 2FA увімкнули (UTC); `null` — не увімкнена"
    )
