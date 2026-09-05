"""Дедуплікація оголошень: те саме оголошення — одне сповіщення.

Одне й те саме оголошення висить на OLX по кілька разів: перевиставлене після
закінчення строку, перепощене в іншу категорію, виставлене перекупником із тими
самими фото. Користувач має отримати про це одне сповіщення, а не три.

Пакет ділиться на чотири рівні, і кожен можна читати окремо:

* `hashing` — байти картинки → 64-бітний перцептивний хеш (без БД і мережі);
* `fetcher` — завантаження картинок із CDN OLX (без БД);
* `photos` — прохід «фото без хеша → хеш у базі»;
* `signals` — правила «дублікат чи ні» (без БД);
* `detector` — кандидати з індексів, ознаки одним запитом, запис
  `listings.duplicate_of_id` і глушіння повторних сповіщень.

Дедуплікація — це **п'ятий** рубіж новизни поверх чотирьох із
`app/services/polling.py`, а не заміна жодному з них.

🔴 **Межа пошуку — одне джерело.** Оголошення з різних `listings.source` не
порівнюються між собою ніколи: те саме авто на OLX і на AUTO.RIA лишиться двома
оголошеннями, і користувач отримає про нього два сповіщення. Це свідоме
рішення, а не недогляд — половина ознак дедупу побудована на непрозорих id з
нумерації самого сайта й між джерелами означала б «числа збіглися». Підстави,
ціна й умови перегляду — у докстрінгу `app/dedup/detector.py`.
"""

from app.dedup.detector import Candidate, DuplicateDetector, Match
from app.dedup.fetcher import (
    PhotoFetcher,
    PhotoFetchError,
    PhotoUnavailableError,
    render_photo_url,
)
from app.dedup.hashing import (
    HASH_BITS,
    ImageHashError,
    dhash,
    hamming_distance,
    to_signed,
    to_unsigned,
)
from app.dedup.photos import HashingReport, PhotoHasher
from app.dedup.signals import PhotoEvidence, Signals, TextEvidence, verdict

__all__ = [
    "HASH_BITS",
    "Candidate",
    "DuplicateDetector",
    "HashingReport",
    "ImageHashError",
    "Match",
    "PhotoEvidence",
    "PhotoFetchError",
    "PhotoFetcher",
    "PhotoHasher",
    "PhotoUnavailableError",
    "Signals",
    "TextEvidence",
    "dhash",
    "hamming_distance",
    "render_photo_url",
    "to_signed",
    "to_unsigned",
    "verdict",
]
