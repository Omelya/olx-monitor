"""Розбір публічних посилань OLX у числовий id. Офлайн, без мережі.

Найсильніший тест тут — перший: він бере **всі** пари `url`/`id` зі справжніх
відповідей OLX (`docs/olx-api/samples/*.json`) і перевіряє, що кожен URL
декодується у свій же id. Це не вигадані дані під власну гіпотезу — саме на
цьому корпусі алфавіт кодування і був виведений (див. докстрінг `links.py` і
`docs/olx-api/README.md`, §7.1).
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from app.olx.errors import (
    OlxLinkBadCodeError,
    OlxLinkEmptyError,
    OlxLinkError,
    OlxLinkForeignCountryError,
    OlxLinkForeignHostError,
    OlxLinkNotAnOfferError,
)
from app.olx.links import decode_offer_code, encode_offer_id, parse_offer_id
from tests.olx.conftest import samples_dir

#: Пари з розвідки, звірені вручну — тримаємо їх окремо від згенерованого
#: корпусу як явний, читабельний якір.
KNOWN_PAIRS = [
    ("10X2ds", 930202706),
    ("10ZTXt", 930885947),
]

_ID_IN_URL = re.compile(r"-ID([0-9A-Za-z]+)\.html$")


def _collect_sample_pairs() -> list[tuple[str, str, int]]:
    """Усі трійки (файл, url, id) зі зразків.

    Обходимо дерево цілком, а не фіксовані шляхи: пари `url`/`id` лежать і в
    `data[]`, і в `listing.ads[]` HTML-препрендера, і структура в різних
    зразках різна.
    """
    pairs: list[tuple[str, str, int]] = []

    def walk(node: Any, source: str) -> None:
        if isinstance(node, dict):
            url, offer_id = node.get("url"), node.get("id")
            if isinstance(url, str) and isinstance(offer_id, int) and "olx" in url:
                pairs.append((source, url, offer_id))
            for value in node.values():
                walk(value, source)
        elif isinstance(node, list):
            for value in node:
                walk(value, source)

    for path in sorted(samples_dir().glob("*.json")):
        walk(json.loads(path.read_text(encoding="utf-8")), path.name)
    return pairs


SAMPLE_PAIRS = _collect_sample_pairs()


def test_sample_corpus_is_not_empty() -> None:
    """Страховка від «зелено, бо нічого не перевіряли».

    Якщо зразки не змонтувалися, табличний тест нижче виродився б у нуль
    випадків і мовчки пройшов — а це рівно та тиха відмова, проти якої весь
    цей файл і написаний.
    """
    assert len(SAMPLE_PAIRS) >= 10


@pytest.mark.parametrize(
    ("source", "url", "expected_id"),
    SAMPLE_PAIRS,
    ids=[f"{source}:{offer_id}" for source, _url, offer_id in SAMPLE_PAIRS],
)
def test_every_sample_url_decodes_to_its_own_id(source: str, url: str, expected_id: int) -> None:
    """Кожен URL зі справжньої відповіді OLX декодується у свій же id."""
    assert parse_offer_id(url) == expected_id, f"розбіжність у {source}: {url}"


@pytest.mark.parametrize(("code", "offer_id"), KNOWN_PAIRS)
def test_known_pairs_round_trip(code: str, offer_id: int) -> None:
    """Дві звірені вручну пари декодуються і кодуються назад."""
    assert decode_offer_code(code) == offer_id
    assert encode_offer_id(offer_id) == code


@pytest.mark.parametrize(
    ("source", "url", "expected_id"),
    SAMPLE_PAIRS,
    ids=[f"{source}:{offer_id}" for source, _url, offer_id in SAMPLE_PAIRS],
)
def test_encoding_round_trips_on_corpus(source: str, url: str, expected_id: int) -> None:
    """`encode(decode(code)) == code` на всьому корпусі.

    Ловить асиметрію алфавіту: якби якийсь символ мав два значення або два
    символи — одне, декодування ще могло б випадково зійтися, а зворотне
    кодування — вже ні.
    """
    code = _ID_IN_URL.search(url)
    assert code is not None, f"у {source} немає сегмента ID: {url}"
    assert encode_offer_id(expected_id) == code.group(1)


# ─────────────────────────── прийнятні форми ───────────────────────────

#: Кожна з цих форм — це шлях, яким посилання реально потрапляє до людини:
#: браузер, мобільний застосунок, чуже повідомлення, ручний ввід.
ACCEPTED = [
    ("https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "канонічний, з браузера"),
    ("http://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "http замість https"),
    ("https://olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "без www"),
    ("https://m.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "мобільний хост"),
    ("olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "без схеми"),
    ("www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "без схеми, з www"),
    ("https://www.olx.ua/d/ru/obyavlenie/foo-ID10X2ds.html", "російський мовний сегмент"),
    ("https://www.olx.ua/d/obyavlenie/foo-ID10X2ds.html", "без мовного сегмента"),
    ("https://www.olx.ua/obyavlenie/foo-ID10X2ds.html", "стара форма, без /d/"),
    (
        "https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html?reason=extended_search_last_seen"
        "&utm_source=share",
        "хвіст, який OLX дописує до розшарених посилань",
    ),
    ("https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html#gallery", "фрагмент"),
    ("  https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds.html  ", "пробіли на краях"),
    ("ID10X2ds", "голий код із префіксом"),
    ("10X2ds", "голий код без префікса"),
    ("930202706", "голий числовий id"),
    ("https://www.OLX.ua/d/uk/obyavlenie/foo-ID10X2ds.html", "хост у змішаному регістрі"),
    (
        "https://www.olx.ua/d/uk/obyavlenie/IDEALNIY-STAN-ID10X2ds.html",
        "«ID» усередині slug-а не збиває якір",
    ),
]


@pytest.mark.parametrize(("raw", "why"), ACCEPTED, ids=[why for _raw, why in ACCEPTED])
def test_accepted_forms(raw: str, why: str) -> None:
    assert parse_offer_id(raw) == 930202706, why


# ─────────────────────────── відхилені форми ───────────────────────────

#: Головне тут — не «кинуло виняток», а **який саме**: людині, яка вставила
#: сторінку пошуку, і людині, яка вставила польський OLX, треба сказати різне.
REJECTED = [
    ("", OlxLinkEmptyError, "порожній рядок"),
    ("   ", OlxLinkEmptyError, "самі пробіли"),
    ("https://www.olx.pl/d/oferta/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.pl"),
    ("https://www.olx.ro/d/oferta/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.ro"),
    ("https://www.olx.bg/d/obyava/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.bg"),
    ("https://www.olx.kz/d/obyavlenie/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.kz"),
    ("https://www.olx.uz/d/obyavlenie/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.uz"),
    ("https://olx.com.br/d/foo-ID10X2ds.html", OlxLinkForeignCountryError, "olx.com.br"),
    ("https://ria.com/uk/foo-ID10X2ds.html", OlxLinkForeignHostError, "не-OLX хост"),
    ("https://example.com/", OlxLinkForeignHostError, "взагалі сторонній сайт"),
    (
        "https://notolx.ua/d/uk/obyavlenie/foo-ID10X2ds.html",
        OlxLinkForeignHostError,
        "хост, що лише схожий на olx",
    ),
    (
        "https://www.olx.ua/uk/elektronika/telefony/",
        OlxLinkNotAnOfferError,
        "сторінка категорії",
    ),
    (
        "https://www.olx.ua/uk/list/q-iphone/",
        OlxLinkNotAnOfferError,
        "сторінка пошуку — найчастіша помилка людини",
    ),
    ("https://www.olx.ua/uk/user/abcdef/", OlxLinkNotAnOfferError, "профіль продавця"),
    ("https://www.olx.ua/", OlxLinkNotAnOfferError, "головна"),
    (
        "https://www.olx.ua/d/uk/obyavlenie/foo-ID.html",
        OlxLinkNotAnOfferError,
        "«ID» без коду — сегмента, по суті, немає",
    ),
    (
        "https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2d$.html",
        OlxLinkNotAnOfferError,
        "символ поза алфавітом ламає сам якір сегмента",
    ),
    ("ID10X2d$", OlxLinkForeignHostError, "голий код із символом поза алфавітом"),
    ("0", OlxLinkBadCodeError, "числовий нуль — id не буває <= 0"),
    ("ID0", OlxLinkBadCodeError, "код, що декодується в нуль"),
    ("99999999999999999999999", OlxLinkBadCodeError, "числовий id за межами bigint"),
    (
        "https://www.olx.ua/d/uk/obyavlenie/foo-ID10X2ds10X2ds10X2ds.html",
        OlxLinkBadCodeError,
        "дуже довгий код — переповнення bigint",
    ),
    (
        "https://www.olx.ua/d/uk/obyavlenie/foo-id10x2ds.html",
        OlxLinkNotAnOfferError,
        "маркер id у нижньому регістрі — не вгадуємо, бо регістр коду значущий",
    ),
]


@pytest.mark.parametrize(
    ("raw", "expected", "why"), REJECTED, ids=[why for _raw, _exc, why in REJECTED]
)
def test_rejected_forms(raw: str, expected: type[OlxLinkError], why: str) -> None:
    """Виняток саме той, що відповідає причині, а не спільний «щось не так»."""
    with pytest.raises(expected) as excinfo:
        parse_offer_id(raw)
    # `type(...) is`, а не `isinstance`: підкласи тут різні гілки, і
    # `isinstance` пропустив би «спільну» помилку замість конкретної.
    assert type(excinfo.value) is expected, why


def test_every_rejection_carries_a_machine_readable_code() -> None:
    """У кожної гілки свій `code` — інакше HTTP-шар не зміг би їх розрізнити."""
    codes = {
        OlxLinkEmptyError.code,
        OlxLinkForeignHostError.code,
        OlxLinkForeignCountryError.code,
        OlxLinkNotAnOfferError.code,
        OlxLinkBadCodeError.code,
    }
    assert len(codes) == 5


def test_foreign_country_message_names_the_host() -> None:
    """Повідомлення має пояснювати, що саме не так, а не просто «помилка»."""
    with pytest.raises(OlxLinkForeignCountryError) as excinfo:
        parse_offer_id("https://www.olx.pl/d/oferta/foo-ID10X2ds.html")
    assert "olx.pl" in str(excinfo.value)


# ─────────────────────────────── межі ───────────────────────────────


def test_decode_rejects_empty_code() -> None:
    with pytest.raises(OlxLinkBadCodeError):
        decode_offer_code("")


def test_decode_rejects_char_outside_alphabet() -> None:
    with pytest.raises(OlxLinkBadCodeError) as excinfo:
        decode_offer_code("10X2d-")
    assert "-" in str(excinfo.value)


def test_decode_rejects_overflow() -> None:
    """Код, довший за будь-який реальний, відкидається, а не рахується вічно."""
    with pytest.raises(OlxLinkBadCodeError):
        decode_offer_code("Z" * 64)


def test_encode_rejects_out_of_range() -> None:
    for value in (0, -1, 2**63):
        with pytest.raises(ValueError):
            encode_offer_id(value)


def test_max_bigint_round_trips() -> None:
    """Рівно на межі `bigint` — ще приймаємо; на одиницю далі — вже ні."""
    largest = 2**63 - 1
    assert decode_offer_code(encode_offer_id(largest)) == largest
    with pytest.raises(OlxLinkBadCodeError):
        parse_offer_id(str(2**63))


def test_alphabet_deviates_from_standard_base62_exactly_where_measured() -> None:
    """Алфавіт — не стандартний base62, і це навмисно.

    Тест фіксує саме дві виміряні перестановки (`v`↔`w`, `V`↔`W`). Якщо хтось
    «виправить» алфавіт на стандартний, бо той виглядає охайніше, — впаде тут
    із поясненням, а не мовчки почне давати чужі id.
    """
    standard = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    from app.olx.links import _ALPHABET

    assert len(set(_ALPHABET)) == 62
    paired = enumerate(zip(_ALPHABET, standard, strict=True))
    differing = {index for index, (ours, theirs) in paired if ours != theirs}
    # 31/32 — це `v`/`w`, 57/58 — `V`/`W`.
    assert differing == {31, 32, 57, 58}
