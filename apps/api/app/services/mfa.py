"""Двофакторна автентифікація: секрет TOTP, коди відновлення, перевірка коду.

Єдиний вхід у таблиці `user_totp` і `user_recovery_codes` (моделі —
`app/models/user_mfa.py`, там же обґрунтування схеми). Маршрути
(`app/api/routes/mfa.py`) і другий крок входу (`app/api/routes/auth.py`)
ходять сюди й самі про формат секрета, вікно кроків і replay не знають.

**Рішення власника, з якого росте весь модуль: 2FA обов'язкова для
адміністраторів, опційна для звичайних людей, і наявним користувачам вхід не
ламається.** Останнє — не побажання, а обмеження на кожну функцію тут: людина
без рядка в `user_totp` проходить `POST /auth/login` рівно так, як проходила
досі, і жодна перевірка цього модуля до неї не застосовується.

🔴 **Захист від повторного використання коду (replay).** Один код TOTP живе 30
секунд і має бути прийнятий **рівно один раз**. Без цього код, підглянутий
через плече або перехоплений на фішинговій сторінці, спрацьовує вдруге в межах
того самого вікна — а вікно тут ще й ширше за одне (±1 крок на розбіжність
годинників), тобто «той самий» код придатний майже півтори хвилини. Тому
`user_totp.last_used_step` пам'ятає **номер кроку** останнього вдалого коду, і
все, що не строго більше за нього, відхиляється. Номер кроку, а не мітка часу:
з мітки неможливо сказати, чи наступний код належить тому самому вікну.

⚠️ **Вікно рівно ±1 крок, і це стеля.** Кожен зайвий крок множить кількість
кодів, придатних одночасно: при ±1 їх три з мільйона, при ±3 — сім. Годинник
телефона синхронізує NTP, тож ±30 секунд покривають реальний розбіг із
запасом; ширше вікно — це вже не про годинник, а про послаблення захисту.

**Коди відновлення — це другий пароль, і поводяться з ними як з паролем.**
Зберігаються тільки argon2-хеші (`hash_password`), показуються рівно один раз
у мить генерації, кожен одноразовий (`used_at`). Генерація нового списку
гасить старий цілком: два робочі списки означали б, що надрукований торік
аркуш, який людина вважає замінeним, і далі відкриває акаунт.
"""

from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import pyotp
from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import APIError, AuthenticationError, ConflictError
from app.core.mfa_crypto import SecretDecryptionError, decrypt_secret, encrypt_secret
from app.core.security import hash_password, verify_password
from app.models import User
from app.models.user import MODERATOR_ROLES
from app.models.user_mfa import UserRecoveryCode, UserTotp
from app.services.auth import InvalidCurrentPasswordError

logger = logging.getLogger(__name__)

#: Довжина кроку TOTP у секундах — 30, як у RFC 6238 §5.2 і як за
#: замовчуванням у кожному застосунку-автентифікаторі. Не налаштування:
#: змінити її означає, що Google Authenticator перестане генерувати придатні
#: коди, бо в `otpauth://`-URI параметр `period` майже ніхто не читає.
TOTP_STEP_SECONDS: Final = 30

#: Скільки цифр у коді — шість, з тієї ж причини, що й крок: це те, що вміють
#: усі застосунки, і те, що люди очікують побачити.
TOTP_DIGITS: Final = 6

#: Абетка кодів відновлення. Без `0`, `1`, `O` і `I`: код людина переписує з
#: аркуша руками, часто поспіхом і не своєю рідною розкладкою, і пара
#: «нуль/літера O» дає найтиповішу помилку вводу з усіх можливих.
_RECOVERY_ALPHABET: Final = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

#: Довжина однієї групи символів у коді відновлення й кількість груп:
#: `XXXX-XXXX` — 8 символів по 5 біт, тобто 40 біт ентропії на код. Перебирати
#: це неможливо навіть без обмеження частоти, а переписати з аркуша — можна.
_RECOVERY_GROUP_SIZE: Final = 4
_RECOVERY_GROUPS: Final = 2


# ─────────────────────────────── помилки ───────────────────────────────
# Типізовані винятки в стилі `app/services/auth.py`: код помилки — частина
# контракту API, і клієнт розгалужується по ньому, а не по тексту.


class InvalidMfaCodeError(AuthenticationError):
    """Код не підійшов — і навмисно не уточнюємо, чому саме.

    Один код на всі випадки: не той TOTP, прострочений крок, уже використаний
    код (replay), неіснуючий код відновлення. Різниця в відповідях тут була б
    підказкою — зокрема, окреме «цей код уже використано» розповідало б
    атакуючому, що підглянутий ним код був правильним.
    """

    code = "invalid_mfa_code"
    message = "Невірний код підтвердження"


class MfaNotEnabledError(ConflictError):
    """2FA в цієї людини не увімкнена — вимикати чи підтверджувати нічого.

    409, а не 404: маршрут існує й доступний, справа в стані **власного**
    акаунта, який ні від кого не секрет (`GET /me/mfa` показує його прямо).
    Те саме міркування, що в `EmailNotVerifiedError`.
    """

    code = "mfa_not_enabled"
    message = "Двофакторна автентифікація не увімкнена"


class MfaAlreadyEnabledError(ConflictError):
    """2FA вже увімкнена — почати підключення заново не можна без вимикання.

    Інакше запит «почати підключення» мовчки замінював би робочий секрет на
    новий: людина, яка натиснула кнопку з цікавості, втратила б доступ із
    телефона, який досі працював.
    """

    code = "mfa_already_enabled"
    message = "Двофакторна автентифікація вже увімкнена"


class MfaSetupNotStartedError(ConflictError):
    """Підтверджувати нема чого: секрет не генерували.

    Окремий код від `mfa_not_enabled`: там 2FA немає й підключення не
    починали, тут — послідовність кроків порушена, і клієнту треба повернути
    людину на перший крок, а не показати «у вас немає 2FA».
    """

    code = "mfa_setup_not_started"
    message = "Спочатку почніть підключення двофакторної автентифікації"


class MfaRequiredForAdminError(APIError):
    """Адміністратор не може вимкнути собі 2FA.

    🔴 Вимога власника «2FA обов'язкова для адмінів» тримається саме тут.
    Без цієї перевірки вона обходилася б одним запитом: адміністратор вимикає
    2FA й далі користується адмінкою без другого фактора — тобто вимога
    існувала б рівно доти, доки її ніхто не пробував обійти.

    403, а не 409: справа не в стані даних, а в тому, що конкретно цій людині
    ця дія заборонена. Вихід у неї є, і він чесний — спершу зняти з себе роль
    (або попросити іншого суперадміна), і аж тоді вимикати.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "mfa_required_for_admin"
    message = "Адміністратор не може вимкнути двофакторну автентифікацію"


class MfaSecretUnreadableError(APIError):
    """Секрет у базі не розшифровується — 2FA цієї людини фактично зламана.

    Реальна причина одна: `JWT_SECRET_KEY` змінили (див.
    `app/core/mfa_crypto.py`). Мовчки віддавати `invalid_mfa_code` не можна —
    людина крутила б телефон, вводячи правильні коди й отримуючи відмову, і
    ніколи б не здогадалася піти по коди відновлення. Тому код окремий і веде
    саме туди.

    503, а не 401: правильний код людини не винен, справа в стані сервера.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "mfa_secret_unreadable"
    message = "Секрет двофакторної автентифікації не читається — скористайтеся кодом відновлення"


# ─────────────────────────────── результати ───────────────────────────────


@dataclass(frozen=True, slots=True)
class MfaSetup:
    """Що віддається людині на кроці «почати підключення».

    Секрет тут у відкритому вигляді — і це єдина мить, коли він взагалі
    покидає сервер: людина мусить його або відсканувати (QR малює фронт із
    `provisioning_uri`), або ввести руками. Повторно він не віддається ніколи.
    """

    secret: str
    provisioning_uri: str


@dataclass(frozen=True, slots=True)
class MfaStatus:
    """Стан 2FA для `GET /me/mfa`: увімкнена й скільки кодів лишилося."""

    enabled: bool
    setup_started: bool
    recovery_codes_left: int
    confirmed_at: datetime | None


class MfaService:
    """Усе, що стосується другого фактора."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ──────────────────────────── читання стану ────────────────────────────

    async def get_totp(self, user: User) -> UserTotp | None:
        """Рядок `user_totp` цієї людини або `None`."""
        totp: UserTotp | None = await self._session.scalar(
            select(UserTotp).where(UserTotp.user_id == user.id)
        )
        return totp

    async def is_enabled(self, user: User) -> bool:
        """Чи 2FA справді увімкнена: рядок є **і** секрет підтверджений кодом.

        🔴 Саме `confirmed_at`, а не існування рядка. Секрет, який згенерували
        й не підтвердили, 2FA не вмикає — інакше людина, яка відкрила сторінку
        підключення й закрила її, не встигнувши відсканувати QR, замкнула б
        себе назовні назавжди: вхід уже вимагає коду, а телефон його не знає.
        """
        totp = await self.get_totp(user)
        return totp is not None and totp.is_confirmed

    async def status(self, user: User) -> MfaStatus:
        """Стан для `GET /me/mfa`.

        Віддає **число** живих кодів, а не самі коди: показувати їх повторно
        не можна ніколи (в базі лежать лише хеші), а «скільки лишилося» —
        єдине, що людині справді треба знати, щоб вирішити, чи час
        перегенерувати список.
        """
        totp = await self.get_totp(user)
        return MfaStatus(
            enabled=totp is not None and totp.is_confirmed,
            setup_started=totp is not None,
            recovery_codes_left=await self.count_recovery_codes(user),
            confirmed_at=totp.confirmed_at if totp is not None else None,
        )

    async def count_recovery_codes(self, user: User) -> int:
        """Скільки невикористаних кодів відновлення лишилося."""
        query = (
            select(func.count())
            .select_from(UserRecoveryCode)
            .where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))
        )
        return int(await self._session.scalar(query) or 0)

    # ─────────────────────────────── підключення ───────────────────────────────

    async def start_setup(self, user: User) -> MfaSetup:
        """Згенерувати секрет і `otpauth://`-URI. 2FA цим ще НЕ вмикається.

        Повторний виклик до підтвердження **перегенеровує** секрет, і це
        навмисно: людина, яка почала підключення на одному телефоні й
        продовжує на іншому, має отримати робочий QR, а не той, що показали
        вчора й ніхто не відсканував. Після підтвердження ж виклик відмовляє
        (`MfaAlreadyEnabledError`) — там ціна протилежна: тиха заміна робочого
        секрета відібрала б доступ із телефона, який досі працює.

        Картинку QR тут не малюємо принципово: `otpauth://`-URI — це рядок, і
        перетворити його на QR — робота фронтенду. Генератор зображень у
        бекенді був би зайвою залежністю заради того, що браузер робить сам.
        """
        totp = await self.get_totp(user)
        if totp is not None and totp.is_confirmed:
            raise MfaAlreadyEnabledError

        secret = pyotp.random_base32()
        if totp is None:
            totp = UserTotp(user_id=user.id, secret_encrypted=encrypt_secret(secret))
            self._session.add(totp)
        else:
            totp.secret_encrypted = encrypt_secret(secret)
            # Новий секрет — нова історія кроків: лічильник replay від старого
            # секрета до нового відношення не має й лише відкидав би перші
            # хвилини кодів, якщо годинники розійшлися в інший бік.
            totp.last_used_step = None
        await self._session.commit()
        logger.info("Користувач id=%s почав підключення 2FA", user.id)
        return MfaSetup(secret=secret, provisioning_uri=_provisioning_uri(secret, user.email))

    async def confirm_setup(self, user: User, code: str) -> list[str]:
        """Підтвердити секрет кодом, увімкнути 2FA й видати коди відновлення.

        Код тут перевіряється **тим самим** шляхом, що й на вході, включно з
        записом кроку в `last_used_step`: інакше код, яким людина щойно
        підтвердила підключення, працював би ще раз на першому ж логіні.

        Повертає список кодів відновлення у відкритому вигляді — **єдиний
        раз**, коли вони існують поза головою людини. У базі лежать лише
        argon2-хеші, і показати їх повторно неможливо в принципі.
        """
        totp = await self.get_totp(user)
        if totp is None:
            raise MfaSetupNotStartedError
        if totp.is_confirmed:
            raise MfaAlreadyEnabledError

        self._verify_totp(totp, code)
        totp.confirmed_at = datetime.now(UTC)
        codes = await self._issue_recovery_codes(user)
        await self._session.commit()
        logger.info("Користувач id=%s увімкнув 2FA", user.id)
        return codes

    async def disable(self, user: User, current_password: str) -> None:
        """Вимкнути 2FA: видалити секрет і всі коди відновлення.

        **Поточний пароль обов'язковий** — рівно з тієї ж причини, що в
        `AuthService.change_password`: без нього викрадений access-токен знімав
        би другий фактор одним запитом, тобто 2FA захищала б рівно доти, доки
        нікому не спало на думку її вимкнути.

        🔴 **Адміністраторові (модератор або суперадмін) відмовляємо** — див.
        `MfaRequiredForAdminError`.

        Рядки саме видаляються, а не позначаються: вимкнена 2FA не має лишати
        по собі придатний секрет. Наступне підключення почнеться з чистого
        аркуша й нового QR.
        """
        if user.role in MODERATOR_ROLES:
            raise MfaRequiredForAdminError
        if not verify_password(current_password, user.password_hash):
            # Той самий виняток, що в `AuthService.change_password`, а не
            # власна копія: для клієнта це буквально та сама ситуація —
            # підсвітити поле «поточний пароль», — і другий код помилки про
            # те саме змусив би фронтенд розгалужуватися там, де різниці немає.
            raise InvalidCurrentPasswordError

        totp = await self.get_totp(user)
        if totp is None or not totp.is_confirmed:
            raise MfaNotEnabledError

        await self._session.delete(totp)
        await self._delete_recovery_codes(user)
        await self._session.commit()
        logger.info("Користувач id=%s вимкнув 2FA", user.id)

    # ──────────────────────────── перевірка коду ────────────────────────────

    async def verify_login_code(self, user: User, code: str) -> None:
        """Другий крок входу: приймає код TOTP **або** код відновлення.

        Порядок перевірки — спершу TOTP, потім відновлення, і він не довільний:
        TOTP — це одне порівняння, а код відновлення — до десятка argon2, тобто
        звичайний вхід не має за них платити.

        Обидві гілки відмовляють однаково (`InvalidMfaCodeError`): різниця в
        відповіді розповідала б, який саме формат сервер очікує й що з
        уведеного було «майже правильним».

        Кидає, якщо код не підійшов; тихо повертається, якщо підійшов, — і в
        цю ж мить робить його непридатним удруге (крок або `used_at`).
        """
        totp = await self.get_totp(user)
        if totp is None or not totp.is_confirmed:
            # Сюди не має доходити: другий крок питають лише в того, у кого
            # 2FA увімкнена. Але якщо дійшло — це не «код невірний», а зламана
            # послідовність, і мовчки пускати всередину не можна.
            raise MfaNotEnabledError

        normalized = _normalize_code(code)
        if normalized.isdigit():
            self._verify_totp(totp, normalized)
            await self._session.commit()
            return

        await self._consume_recovery_code(user, normalized)

    def _verify_totp(self, totp: UserTotp, code: str) -> None:
        """Звірити код TOTP і зафіксувати крок. **Не комітить.**

        Тут же живе захист від replay: `pyotp` уміє сказати лише «код підходить
        для якогось кроку у вікні», тому крок дораховуємо самі й порівнюємо з
        `last_used_step`. Усе, що не **строго більше** за нього, відхиляється —
        включно з тим самим кроком (повтор) і кроком з минулого (той, хто
        відстає, не має відкручувати лічильник назад).
        """
        cleaned = _normalize_code(code)
        if not cleaned.isdigit() or len(cleaned) != TOTP_DIGITS:
            raise InvalidMfaCodeError

        try:
            secret = decrypt_secret(totp.secret_encrypted)
        except SecretDecryptionError as exc:
            logger.error("Секрет TOTP user_id=%s не розшифровується", totp.user_id)
            raise MfaSecretUnreadableError from exc

        step = _matching_step(secret, cleaned)
        if step is None:
            raise InvalidMfaCodeError
        if totp.last_used_step is not None and step <= totp.last_used_step:
            # Replay: цей код (або старіший) уже приймали.
            logger.info("Повторне використання коду TOTP user_id=%s", totp.user_id)
            raise InvalidMfaCodeError

        totp.last_used_step = step

    # ─────────────────────────── коди відновлення ───────────────────────────

    async def regenerate_recovery_codes(self, user: User) -> list[str]:
        """Видати новий список кодів, погасивши старий. Тільки при увімкненій 2FA.

        Старі коди саме видаляються, а не лишаються поруч: два робочі списки
        означали б, що надрукований торік аркуш, який людина вважає замінeним,
        і далі відкриває акаунт.
        """
        if not await self.is_enabled(user):
            raise MfaNotEnabledError
        codes = await self._issue_recovery_codes(user)
        await self._session.commit()
        logger.info("Користувач id=%s перегенерував коди відновлення", user.id)
        return codes

    async def _issue_recovery_codes(self, user: User) -> list[str]:
        """Згенерувати новий список, погасивши попередній. **Не комітить.**"""
        await self._delete_recovery_codes(user)
        codes = [_generate_recovery_code() for _ in range(settings.mfa_recovery_code_count)]
        for code in codes:
            # 🔴 Хешується **нормалізована** форма, а показується форматована.
            # Людина бачить `A7K2-M4XQ` (так його легше переписати з аркуша), а
            # вводить як завгодно — з дефісом, без нього, у нижньому регістрі.
            # Перевірка (`_consume_recovery_code`) звіряє те, що пройшло через
            # `_normalize_code`, тож хеш мусить бути від тієї самої форми —
            # інакше жоден виданий код не підійшов би ніколи.
            self._session.add(
                UserRecoveryCode(user_id=user.id, code_hash=hash_password(_normalize_code(code)))
            )
        await self._session.flush()
        return codes

    async def _delete_recovery_codes(self, user: User) -> None:
        """Прибрати всі коди людини — і використані теж.

        Використані видаляються разом з рештою навмисно: слід від входу веде
        файловий лог, а рядок із хешем витраченого коду не відповідає на жодне
        питання й лишається зайвим секретом у базі.
        """
        stale = await self._session.scalars(
            select(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id)
        )
        for row in stale:
            await self._session.delete(row)
        await self._session.flush()

    async def _consume_recovery_code(self, user: User, code: str) -> None:
        """Знайти живий код, що збігається, і погасити його. Інакше — відмова.

        Перебираємо всі живі коди й порівнюємо argon2: індексу за хешем тут
        бути не може (сіль у кожного своя), а десяток перевірок — це частки
        секунди на дію, яку людина робить, коли загубила телефон.
        """
        rows = (
            await self._session.scalars(
                select(UserRecoveryCode).where(
                    UserRecoveryCode.user_id == user.id,
                    UserRecoveryCode.used_at.is_(None),
                )
            )
        ).all()
        for row in rows:
            if verify_password(code, row.code_hash):
                row.used_at = datetime.now(UTC)
                await self._session.commit()
                logger.info(
                    "Користувач id=%s увійшов кодом відновлення (лишилося %s)",
                    user.id,
                    len(rows) - 1,
                )
                return
        raise InvalidMfaCodeError


# ──────────────────────────────── хелпери ────────────────────────────────


def _provisioning_uri(secret: str, email: str) -> str:
    """`otpauth://`-URI для QR: акаунт — email, видавець — назва сервісу.

    Видавець потрібен не для краси: у застосунку-автентифікаторі в людини
    десятки записів, і без нього вони всі виглядають як просто email.

    ⚠️ Беремо `brand_name`, а **не** `app_name`: у списку записів людина
    шукає назву сервісу, а не назву нашого процесу — суфікс «API» там
    виглядав би як помилка. Сам issuer у секрет не входить, тож його зміна
    не ламає вже налаштовані автентифікатори; вона лише впливає на підпис у
    нових QR-кодах.
    """
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_STEP_SECONDS).provisioning_uri(
        name=email, issuer_name=settings.brand_name
    )


def _matching_step(secret: str, code: str, *, now: float | None = None) -> int | None:
    """Номер кроку, для якого код правильний, або `None`.

    Перебираємо вікно `[-window, +window]` навколо поточного кроку самі, а не
    покладаємося на `TOTP.verify(valid_window=…)`: той віддає лише `True`, а
    нам потрібен саме **номер** кроку — без нього неможливо відрізнити повтор
    від нового коду (див. шапку модуля про replay).

    Порівняння — `secrets.compare_digest`: рядки коротенькі, але звірка коду
    автентифікації за часом виконання не має розповідати, скільки перших цифр
    зійшлося.
    """
    totp = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_STEP_SECONDS)
    current = int((time.time() if now is None else now) // TOTP_STEP_SECONDS)
    window = max(int(settings.totp_valid_window), 0)
    for offset in range(-window, window + 1):
        step = current + offset
        expected = totp.generate_otp(step)
        if secrets.compare_digest(expected, code):
            return step
    return None


def _generate_recovery_code() -> str:
    """Один код відновлення у вигляді `XXXX-XXXX`.

    Дефіс — щоб код було легше переписувати з аркуша; на вводі він
    відкидається (`_normalize_code`), тобто людина може набрати і з ним, і без.
    """
    groups = [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_GROUP_SIZE))
        for _ in range(_RECOVERY_GROUPS)
    ]
    return "-".join(groups)


def _normalize_code(code: str) -> str:
    """Привести введене до канонічного вигляду: без пробілів і дефісів, у ВЕРХНІЙ.

    Люди вводять `1234 56`, `abcd-efgh` і `ABCD EFGH` — усе це той самий код, і
    відмовляти на форматуванні означало б відмовляти тому, хто ввів правильно.
    Верхній регістр безпечний: цифри TOTP він не чіпає, а абетка кодів
    відновлення й так лише з великих літер.
    """
    return code.strip().replace(" ", "").replace("-", "").upper()
