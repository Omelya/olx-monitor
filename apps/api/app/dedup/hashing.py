"""Перцептивний хеш зображення й арифметика навколо нього.

Чистий рівень без БД і без мережі: байти картинки на вході, 64-бітне число на
виході. Саме тому його легко тестувати й легко перевіряти руками.

**dHash, а не pHash.** Різницевий хеш — це «зменшити до 9×8 у відтінках сірого
й записати, який із сусідів світліший». Тридцять рядків, жодних залежностей
крім декодера, і рівно та стійкість, яка нам потрібна: OLX віддає **той самий
файл** із CDN, ми завжди просимо однаковий розмір, тож перевиставлене
оголошення з тими самими фото дає **побітово однаковий** хеш. pHash був би
стійкішим до кропів і поворотів, але тягне за собою DCT (у `imagehash` — через
scipy, ~100 МБ у образ) заради випадку, якого в перепостах майже немає.

**Знаковий BIGINT — головна пастка колонки.** `listing_photos.phash` це
`bigint`, а хеш беззнаковий: половина значень (усі з одиницею в старшому біті)
у нього не влазить. Тому запис іде через `to_signed`, читання — через
`to_unsigned`, і обидва напрямки закриті тестом
(`tests/test_dedup_hashing.py::test_signed_bigint_round_trip`). Обгортати це в
«десь у сервісі не забути відняти 2**64» не можна: помилка тут тиха — хеші
просто перестануть збігатися.

**Відстань Гемінга рахується і тут, і в SQL.** У Python — для однієї пари
(тести, налагодження); у Postgres — коли треба порівняти всі пари фото двох
оголошень одним запитом: `bit_count(a::bit(64) # b::bit(64))`. Обидві реалізації
дають те саме число, бо `#` на `bit(64)` не залежить від знака `bigint`.
"""

from __future__ import annotations

import io
from typing import Final

from PIL import Image, UnidentifiedImageError
from PIL.Image import Resampling

#: Сторона квадрата хеша: 8×8 порівнянь = 64 біти.
HASH_SIZE: Final = 8
#: Скільки бітів у хеші — і водночас максимальна відстань Гемінга.
HASH_BITS: Final = HASH_SIZE * HASH_SIZE

_UINT64: Final = 1 << 64
_INT64_MAX: Final = (1 << 63) - 1
_INT64_MIN: Final = -(1 << 63)


class ImageHashError(ValueError):
    """Картинку не вдалося прочитати або вона порожня.

    Окремий тип, щоб задача хешування могла відрізнити «файл битий» (більше не
    пробуємо) від «мережа не відповіла» (спробуємо пізніше).
    """


def dhash(data: bytes) -> int:
    """Перцептивний хеш картинки — беззнакове 64-бітне число.

    Порівнюється кожен піксель зі своїм правим сусідом на сітці 9×8: біт `1`,
    якщо правий світліший. Абсолютна яскравість у результат не входить взагалі,
    тому перестиснута або трохи інакше освітлена копія дає той самий хеш.

    Кидає `ImageHashError` на будь-якому вводі, який Pillow не бере: битий
    файл, HTML-заглушка замість картинки, «бомба» з мільярдом пікселів.
    """
    if not data:
        raise ImageHashError("порожня відповідь замість картинки")
    try:
        with Image.open(io.BytesIO(data)) as image:
            # `convert` до `resize`: у палітрових і прозорих картинок інакше
            # інтерполюються індекси кольорів, а не яскравість.
            grayscale = image.convert("L").resize((HASH_SIZE + 1, HASH_SIZE), Resampling.LANCZOS)
            # `tobytes`, а не `getdata`: у режимі "L" це рівно по байту на
            # піксель у порядку рядків — і воно не депрекейтнуте в Pillow 12.
            pixels = grayscale.tobytes()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageHashError(
            f"не вдалося прочитати зображення: {type(exc).__name__}: {exc}"
        ) from exc

    bits = 0
    for row in range(HASH_SIZE):
        offset = row * (HASH_SIZE + 1)
        for column in range(HASH_SIZE):
            bits = (bits << 1) | int(pixels[offset + column] < pixels[offset + column + 1])
    return bits


def hamming_distance(first: int, second: int) -> int:
    """Скільки бітів різні. Приймає і знакові, і беззнакові значення.

    Обидва аргументи зводяться до беззнакового вигляду: інакше хеш, прочитаний
    з `bigint`, і хеш, щойно порахований із картинки, дали б відстань 64 там,
    де насправді нуль.
    """
    return int((to_unsigned(first) ^ to_unsigned(second)).bit_count())


def to_signed(value: int) -> int:
    """Беззнаковий 64-бітний хеш → значення, яке приймає `bigint`.

    Без цього хеш зі старшим бітом (тобто кожен другий) не записався б узагалі:
    Postgres відповів би `bigint out of range`.
    """
    if not 0 <= value < _UINT64:
        raise ValueError(f"хеш має бути в межах 0..2**64-1, отримано {value}")
    return value - _UINT64 if value > _INT64_MAX else value


def to_unsigned(value: int) -> int:
    """`bigint` із бази → беззнаковий 64-бітний хеш."""
    if not _INT64_MIN <= value < _UINT64:
        raise ValueError(f"значення {value} не схоже ні на bigint, ні на 64-бітний хеш")
    return value + _UINT64 if value < 0 else value
