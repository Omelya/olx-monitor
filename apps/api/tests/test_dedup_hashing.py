"""Перцептивний хеш: арифметика знакового BIGINT, відстань Гемінга, стійкість.

Ні бази, ні мережі — рівно те, заради чого `app/dedup/hashing.py` не знає ні
про SQLAlchemy, ні про httpx. Картинки генеруються тут же, тому тести
детерміновані й не залежать від того, що сьогодні лежить на CDN OLX.
"""

from __future__ import annotations

import io
from collections.abc import Callable

import pytest
from PIL import Image

from app.dedup.hashing import (
    HASH_BITS,
    ImageHashError,
    dhash,
    hamming_distance,
    to_signed,
    to_unsigned,
)

_INT64_MAX = (1 << 63) - 1


# ─────────────────────────── знаковий BIGINT ───────────────────────────
# Головна пастка колонки `listing_photos.phash`: хеш беззнаковий, а BIGINT —
# ні. Половина всіх можливих хешів (усі зі старшим бітом) без перетворення
# просто не запишеться, а помилка буде тихою — хеші перестануть збігатися.


@pytest.mark.parametrize(
    "value",
    [
        0,
        1,
        _INT64_MAX,
        # ⚠️ Саме тут ламається наївна реалізація: старший біт увімкнений.
        1 << 63,
        (1 << 63) + 1,
        0xFFFFFFFFFFFFFFFF,
        0x8000000000000000,
        0xC3A5F17B92E04D68,
    ],
)
def test_signed_bigint_round_trip(value: int) -> None:
    """Беззнаковий хеш → BIGINT → беззнаковий хеш дає те саме число."""
    stored = to_signed(value)
    assert -(2**63) <= stored <= _INT64_MAX, "значення не влізло б у bigint"
    assert to_unsigned(stored) == value


def test_high_bit_hash_becomes_negative() -> None:
    """Хеш зі старшим бітом лягає в базу від'ємним — інакше він туди не лягає."""
    assert to_signed(1 << 63) == -(2**63)
    assert to_signed(0xFFFFFFFFFFFFFFFF) == -1
    assert to_unsigned(-1) == 0xFFFFFFFFFFFFFFFF


def test_values_outside_the_range_are_rejected() -> None:
    """Мовчки обрізати зайві біти не можна: це був би зіпсований хеш."""
    with pytest.raises(ValueError):
        to_signed(1 << 64)
    with pytest.raises(ValueError):
        to_signed(-1)
    with pytest.raises(ValueError):
        to_unsigned(1 << 64)


# ───────────────────────────── відстань Гемінга ─────────────────────────────


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (0, 0, 0),
        (0b1011, 0b1011, 0),
        (0b0000, 0b1111, 4),
        (0b1010, 0b0101, 4),
        (0, 0xFFFFFFFFFFFFFFFF, HASH_BITS),
        (1 << 63, 0, 1),
        # Той самий хеш, записаний як знаковий і як беззнаковий, — відстань 0,
        # а не 64: без зведення до спільного вигляду дедуплікація не працювала б
        # рівно на половині хешів.
        (-1, 0xFFFFFFFFFFFFFFFF, 0),
        (-(2**63), 1 << 63, 0),
        (to_signed(0xC3A5F17B92E04D68), 0xC3A5F17B92E04D68, 0),
    ],
)
def test_hamming_distance_on_known_pairs(first: int, second: int, expected: int) -> None:
    assert hamming_distance(first, second) == expected
    assert hamming_distance(second, first) == expected


def test_one_flipped_bit_is_distance_one() -> None:
    value = 0xC3A5F17B92E04D68
    for bit in (0, 17, 42, 63):
        assert hamming_distance(value, value ^ (1 << bit)) == 1


# ─────────────────────────────── сам хеш ───────────────────────────────


def photo(
    pixel: Callable[[int, int], tuple[int, int, int]],
    *,
    size: tuple[int, int] = (200, 150),
    quality: int = 85,
    fmt: str = "JPEG",
) -> bytes:
    """Детермінована «фотографія» — байти, які віддав би CDN."""
    raw = bytes(
        channel
        for y in range(size[1])
        for x in range(size[0])
        for channel in pixel(x * 200 // size[0], y * 150 // size[1])
    )
    image = Image.frombytes("RGB", size, raw)
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, quality=quality)
    return buffer.getvalue()


def phone(x: int, y: int) -> tuple[int, int, int]:
    """Щось із деталями в обох напрямках — як справжнє фото товару."""
    return ((x * 7 + y * 3) % 256, (x * x // 11 + y * 5) % 256, (x + y * y // 7) % 256)


def sofa(x: int, y: int) -> tuple[int, int, int]:
    """Зовсім інша картинка."""
    return ((y * 11) % 256, (x * 2 + 60) % 256, (255 - x) % 256)


def test_the_same_bytes_give_the_same_hash() -> None:
    data = photo(phone)
    assert dhash(data) == dhash(data)


def test_hash_fits_into_64_bits() -> None:
    assert 0 <= dhash(photo(phone)) < 2**64


def test_recompressed_copy_stays_within_the_threshold() -> None:
    """Те саме фото, перестиснуте вдвічі гірше, лишається тим самим фото.

    Саме цей випадок і трапляється в перепостах: OLX віддає картинку з іншим
    рівнем стиснення, а очима це та сама фотографія.
    """
    original = dhash(photo(phone, quality=92))
    recompressed = dhash(photo(phone, quality=45))
    assert hamming_distance(original, recompressed) <= 6


def test_rescaled_copy_stays_within_the_threshold() -> None:
    """Той самий кадр в іншому розмірі теж має лишитися тим самим."""
    small = dhash(photo(phone, size=(200, 150)))
    large = dhash(photo(phone, size=(400, 300)))
    assert hamming_distance(small, large) <= 6


def test_png_and_jpeg_of_the_same_picture_agree() -> None:
    assert hamming_distance(dhash(photo(phone, fmt="PNG")), dhash(photo(phone))) <= 6


def test_different_pictures_are_far_apart() -> None:
    """Ключова властивість: різні фото мають бути далеко за порогом."""
    assert hamming_distance(dhash(photo(phone)), dhash(photo(sofa))) > 6


# ────────────────────────────── биті картинки ──────────────────────────────


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="порожня відповідь"),
        pytest.param(b"<html>404 Not Found</html>", id="HTML замість картинки"),
        pytest.param(b"\xff\xd8\xff\xe0" + b"\x00" * 64, id="обірваний JPEG"),
        pytest.param(bytes(range(256)), id="випадкові байти"),
    ],
)
def test_broken_image_raises_a_typed_error(data: bytes) -> None:
    """Не `Exception` абиякого типу: задача хешування розрізняє причини."""
    with pytest.raises(ImageHashError):
        dhash(data)
