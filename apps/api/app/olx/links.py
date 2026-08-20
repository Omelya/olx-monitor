"""Посилання на оголошення OLX → числовий id.

Чиста функція над рядком: ні мережі, ні БД, ні Celery. Перевірка, що таке
оголошення справді існує, — робота `OlxClient.check_offer()`, і сюди вона не
заходить: розібрати лінк можна офлайн, а сходити в OLX — ні.

## Код у публічному URL — це base62 від id

`…-ID10X2ds.html` ↔ `id = 930202706`. Тобто заради розбору посилання не треба
ні ходити в OLX, ні тягнути 3.3-мегабайтну HTML-сторінку (§5 розвідки).

Алфавіт (`_ALPHABET` нижче) — **не** стандартний base62. Він майже такий, але
з двома перестановками: `w` і `v` міняються місцями, і так само `W` і `V`.
Це не здогад і не «схоже на»: значення кожного символу виведені прямо з
корпусу зразків — id розкладається в base-62, і цифри розкладу лягають на
символи коду позиційно. На 13 парах `url`/`id` зі справжніх відповідей OLX
розклад зійшовся **без жодного конфлікту**, і той самий алфавіт декодує всі
13 назад в їхні id. Деталі й перевірені пари — у `docs/olx-api/README.md`,
§7.1.

⚠️ **Межа застосовності.** У корпусі трапляються лише 34 з 62 символів, тож
значення решти 28 (`6bceghilnrxyABDEFGHILMNOQUWY`) — екстраполяція «як у
стандартному base62», а не вимірювання. Ця екстраполяція природна (усі
виміряні символи, крім двох пар, стоять рівно на стандартних місцях), але
якщо колись знайдеться посилання, яке декодується не в свій id, дивитися
треба саме сюди. Живий тест у `tests/olx/test_live.py` існує рівно для того,
щоб таке зловити.

Кодування однакове в усіх країнах OLX, тому країну треба перевіряти
**окремо** — див. `OlxLinkForeignCountryError`.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.olx.errors import (
    OlxLinkBadCodeError,
    OlxLinkEmptyError,
    OlxLinkForeignCountryError,
    OlxLinkForeignHostError,
    OlxLinkNotAnOfferError,
)

#: Алфавіт base62, яким OLX кодує id у публічному URL.
#:
#: Відносно стандартного `0-9a-zA-Z` переставлені дві пари: `…uwvxyz…` замість
#: `…uvwxyz…` і `…UWVXYZ` замість `…UVWXYZ`. Виведено з корпусу зразків, не
#: вгадано — див. докстрінг модуля.
_ALPHABET = "0123456789abcdefghijklmnopqrstuwvxyzABCDEFGHIJKLMNOPQRSTUWVXYZ"

#: Зворотний індекс: символ → його значення. Регістр значущий.
_VALUES = {char: value for value, char in enumerate(_ALPHABET)}

_BASE = len(_ALPHABET)

#: `olx_id` у БД — `bigint`, тож усе, що не влазить у знаковий 64-бітний, —
#: сміття, а не id. Ловимо це тут, а не через IntegrityError на вставці.
_MAX_OLX_ID = 2**63 - 1

#: Хости українського OLX. Мобільний застосунок шарить `m.olx.ua`, браузер —
#: `www.olx.ua`, а руками люди пишуть голе `olx.ua`.
_UA_HOSTS = frozenset({"olx.ua", "www.olx.ua", "m.olx.ua"})

#: Сегмент `ID<код>` перед `.html` — саме він несе id. Прив'язка до кінця
#: шляху навмисна: `ID` може випадково трапитися всередині slug-а
#: (`…-IDEALNIY-STAN-ID10X2ds.html`), і без якоря ми б чіплялися за нього.
#:
#: ⚠️ Маркер саме `ID`, у верхньому регістрі, і регістронезалежності тут
#: немає навмисно. У base62 регістр значущий, тож якби ми приймали й
#: `-id10x2ds.html`, то з коду `10x2ds` дістали б **інше число**, ніж із
#: `10X2ds` — і мовчки створили б стеження за чужим оголошенням. OLX завжди
#: віддає `ID` великими; посилання з іншим регістром маркера — не те, що ми
#: бачили, і вгадувати за нього ми не беремося.
_ID_IN_PATH = re.compile(r"-ID([0-9A-Za-z]+)\.html$")

#: Голий код, який людина могла скопіювати без решти URL: `ID10X2ds` або
#: просто `10X2ds`. Префікс — теж строго `ID`, з тієї ж причини, що в
#: `_ID_IN_PATH`: регістр коду значущий, і «здогадливість» тут коштувала б
#: чужого оголошення.
#:
#: Префікс необов'язковий, тому голий код, який сам починається на `ID`,
#: розбереться двояко (`IDEAL` → `ID`+`EAL` або весь `IDEAL`). Обидва
#: прочитання дають валідний base62, вгадати правильне нізвідки, — тому
#: варіант із префіксом перевіряється окремо й лише тоді, коли решта рядка
#: непорожня; інакше беремо рядок цілком.
_BARE_CODE = re.compile(r"^([0-9A-Za-z]+)$")
_BARE_CODE_PREFIXED = re.compile(r"^ID([0-9A-Za-z]+)$")

#: Голий числовий id — найдешевша форма, яку варто приймати: людина, яка вже
#: знає id, не має ганяти його через кодувальник.
_BARE_ID = re.compile(r"^[0-9]+$")


def decode_offer_code(code: str) -> int:
    """`"10X2ds"` → `930202706`. Тільки арифметика, без валідації посилання.

    Кидає `OlxLinkBadCodeError`, якщо в коді є символ поза алфавітом або
    результат виходить за межі `bigint`.
    """
    if not code:
        raise OlxLinkBadCodeError("Код оголошення порожній")

    offer_id = 0
    for char in code:
        value = _VALUES.get(char)
        if value is None:
            raise OlxLinkBadCodeError(f"Символ {char!r} не входить в алфавіт кодування OLX")
        offer_id = offer_id * _BASE + value
        # Перевіряємо в циклі, а не після нього: код довжиною в кілограм
        # символів інакше змусив би Python рахувати гігантське число, перш ніж
        # ми його відкинемо.
        if offer_id > _MAX_OLX_ID:
            raise OlxLinkBadCodeError("Код оголошення завеликий для ідентифікатора OLX")

    if offer_id <= 0:
        raise OlxLinkBadCodeError("Код оголошення декодується в некоректний ідентифікатор")

    return offer_id


def encode_offer_id(offer_id: int) -> str:
    """`930202706` → `"10X2ds"`. Зворотне до `decode_offer_code()`.

    Потрібне не стільки продові, скільки тестам і розвідці: маючи обидва
    напрямки, збіг на корпусі можна перевіряти в обидва боки.
    """
    if offer_id <= 0 or offer_id > _MAX_OLX_ID:
        raise ValueError(f"Ідентифікатор {offer_id} поза допустимим діапазоном OLX")

    chars: list[str] = []
    while offer_id:
        offer_id, remainder = divmod(offer_id, _BASE)
        chars.append(_ALPHABET[remainder])
    return "".join(reversed(chars))


def _host_of(raw: str) -> str | None:
    """Хост посилання в нижньому регістрі, або `None`, якщо його там немає.

    Посилання без схеми (`olx.ua/d/…`) `urlsplit` розбирає як суцільний шлях,
    тому схему підставляємо самі — інакше найпоширеніша форма з мобільного
    застосунку не розібралася б.
    """
    candidate = raw if "//" in raw else f"//{raw}"
    host = urlsplit(candidate, scheme="https").hostname
    return host.lower() if host else None


def _is_olx_host(host: str) -> bool:
    """Чи це взагалі OLX — будь-якої країни.

    Перевіряємо `olx.<tld>` і будь-який піддомен над ним. `olx.com.br` теж
    сюди потрапляє, і це навмисно: краще сказати «OLX іншої країни», ніж
    «це не OLX».
    """
    labels = host.split(".")
    return "olx" in labels[:-1] if len(labels) > 1 else False


def parse_offer_id(raw: str) -> int:
    """Посилання на оголошення OLX (або голий код/id) → числовий id.

    Приймає все, чим людина реально користується: `www.olx.ua`, `olx.ua`,
    `m.olx.ua`; `http`/`https`/без схеми; `/d/uk/obyavlenie/…`,
    `/d/obyavlenie/…`, `/obyavlenie/…` і будь-який мовний сегмент; query та
    фрагмент (OLX дописує `?reason=…&utm_source=…` до розшарених посилань);
    пробіли на краях; голий `ID10X2ds`, `10X2ds` або числовий id.

    Кидає підклас `OlxLinkError` — конкретний, а не спільний, щоб HTTP-шар
    міг пояснити людині, що саме не так. Існування оголошення тут **не**
    перевіряється: для цього є `OlxClient.check_offer()`.
    """
    text = raw.strip()
    if not text:
        raise OlxLinkEmptyError

    # Голий числовий id — окремою гілкою й до всього іншого: інакше «930202706»
    # пішло б у base62 і декодувалося в зовсім інше число.
    if _BARE_ID.match(text):
        offer_id = int(text)
        if offer_id <= 0 or offer_id > _MAX_OLX_ID:
            raise OlxLinkBadCodeError("Ідентифікатор поза допустимим діапазоном OLX")
        return offer_id

    host = _host_of(text)

    # Рядок без крапок у хості — це не URL, а голий код: `ID10X2ds`/`10X2ds`.
    if host is None or "." not in host:
        # Префікс `ID` — це те, як id пише сам OLX, тож коли рядок на нього
        # починається, читаємо його як префікс, а не як частину коду.
        prefixed = _BARE_CODE_PREFIXED.match(text)
        if prefixed:
            return decode_offer_code(prefixed.group(1))
        match = _BARE_CODE.match(text)
        if not match:
            raise OlxLinkForeignHostError
        return decode_offer_code(match.group(1))

    if not _is_olx_host(host):
        raise OlxLinkForeignHostError
    if host not in _UA_HOSTS:
        raise OlxLinkForeignCountryError(
            f"Посилання веде на {host}, а ми стежимо лише за оголошеннями olx.ua"
        )

    # Query і фрагмент відкидає сам `urlsplit`: розшарені посилання приходять
    # із хвостом `?reason=…&utm_source=…`, і людина вставить його як є.
    path = urlsplit(text if "//" in text else f"//{text}", scheme="https").path
    match = _ID_IN_PATH.search(path)
    if not match:
        raise OlxLinkNotAnOfferError

    return decode_offer_code(match.group(1))
