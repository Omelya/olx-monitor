"""Криптографія web-push проти самих стандартів.

Тут перевіряється те, що неможливо перевірити «на око»: чи справді браузер
зможе розшифрувати те, що ми надіслали. Помилка в цій частині виглядає як
«push-сервіс відповів 201, а на пристрої тиша» — тобто мовчазна втрата
сповіщень без жодного сліду в логах.

Головний тест файлу — **вектор із RFC 8291, §5**: стандарт наводить повний
приклад із фіксованими ключами, salt і готовим тілом запиту. Збіг байт у байт
означає, що реалізація сумісна не з нашим уявленням про неї, а з тим, що
очікує будь-який браузер.

Решта — межі, на яких легко мовчки зламатися: розмір навантаження (4 КБ — це
вимога, а не рекомендація), формат підпису ES256 (сирі r‖s, а не DER) і
`aud`, який має бути origin-ом, а не endpoint-ом із ідентифікатором підписки.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric import utils as asym_utils

from app.core.config import settings
from app.models import NotificationSourceKind, NotificationType
from app.notifications import NBSP, ListingView, PriceShift, format_grace_period
from app.services.price_drop import PriceDrop
from app.webpush import (
    MAX_BODY_BYTES,
    MAX_PLAINTEXT_BYTES,
    WebPushPayloadTooLargeError,
    b64url_decode,
    b64url_encode,
    build_listing_push,
    build_test_push,
    encrypt,
    generate_keys,
    vapid_authorization,
)
from app.webpush.crypto import VAPID_TOKEN_TTL_SECONDS, load_private_key
from tests.webpush_fakes import UA_AUTH_SECRET, UA_PUBLIC_KEY

# ───────────────────── вектор із RFC 8291, §5 ─────────────────────

_RFC_PLAINTEXT = b"When I grow up, I want to be a watermelon"
_RFC_SALT = "DGv6ra1nlYgDCS1FRnbzlw"
_RFC_SENDER_PRIVATE_KEY = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
#: Тіло запиту з прикладу — те, що RFC друкує під «Content-Encoding: aes128gcm».
_RFC_BODY = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)


def test_encryption_matches_the_rfc_vector() -> None:
    """Байт у байт із прикладом стандарту — інакше браузер нас не зрозуміє."""
    body = encrypt(
        _RFC_PLAINTEXT,
        p256dh=UA_PUBLIC_KEY,
        auth=UA_AUTH_SECRET,
        salt=b64url_decode(_RFC_SALT),
        sender_key=load_private_key(_RFC_SENDER_PRIVATE_KEY),
    )

    assert b64url_encode(body) == _RFC_BODY


def test_every_message_gets_a_fresh_salt_and_key() -> None:
    """Два однакові тексти дають різні тіла: salt і ефемерна пара нові щоразу.

    Повторення тут — це не «негарно», а пряме порушення умов AES-GCM: та сама
    пара (ключ, nonce) на двох повідомленнях розкриває їхній XOR.
    """
    first = encrypt(b"same", p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)
    second = encrypt(b"same", p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)

    assert first != second
    assert first[:16] != second[:16]


def test_oversized_payload_is_refused_before_the_network() -> None:
    """4 КБ — вимога RFC 8291, §4, а не порада: більше не приймає ніхто."""
    with pytest.raises(WebPushPayloadTooLargeError):
        encrypt(b"x" * (MAX_PLAINTEXT_BYTES + 1), p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)


def test_the_biggest_allowed_payload_fits_exactly_in_the_budget() -> None:
    """Стеля відкритого тексту порахована так, щоб тіло було рівно 4096."""
    body = encrypt(b"x" * MAX_PLAINTEXT_BYTES, p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)

    assert len(body) == MAX_BODY_BYTES


@pytest.mark.parametrize(
    ("p256dh", "auth"),
    [
        ("not-a-key", UA_AUTH_SECRET),
        (UA_PUBLIC_KEY, "c2hvcnQ"),  # 5 байтів замість 16
    ],
)
def test_broken_subscription_keys_are_rejected(p256dh: str, auth: str) -> None:
    """Крива підписка — це `ValueError`, тобто 422, а не 500 на доставці."""
    with pytest.raises(ValueError):
        encrypt(b"payload", p256dh=p256dh, auth=auth)


# ───────────────────────── VAPID (RFC 8292) ─────────────────────────


def test_vapid_header_is_signed_by_our_key() -> None:
    """Підпис ES256 — сирі r‖s, а не DER; інакше це 401 на кожен запит."""
    public, private = generate_keys()
    key = load_private_key(private)
    endpoint = "https://fcm.googleapis.com/fcm/send/abc123"

    header = vapid_authorization(
        endpoint, private_key=key, public_key=public, subject="mailto:admin@example.com"
    )

    scheme, _, params = header.partition(" ")
    parts = dict(item.strip().split("=", 1) for item in params.split(","))
    assert scheme == "vapid"
    assert parts["k"] == public
    signed, _, signature = parts["t"].rpartition(".")
    raw = b64url_decode(signature)
    key.public_key().verify(
        asym_utils.encode_dss_signature(
            int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
        ),
        signed.encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )


def test_vapid_audience_is_the_origin_not_the_endpoint() -> None:
    """У endpoint лежить ідентифікатор підписки — у токен йому не можна."""
    public, private = generate_keys()
    endpoint = "https://updates.push.services.mozilla.com/wpush/v2/gAAAAAsecret"

    header = vapid_authorization(
        endpoint,
        private_key=load_private_key(private),
        public_key=public,
        subject="mailto:admin@example.com",
        now=1_800_000_000.0,
    )

    claims = _claims(header)
    assert claims["aud"] == "https://updates.push.services.mozilla.com"
    assert "secret" not in header
    assert claims["exp"] == 1_800_000_000 + VAPID_TOKEN_TTL_SECONDS


def test_vapid_token_lives_no_longer_than_a_day() -> None:
    """RFC 8292, §2: `exp` далі ніж на добу вперед push-сервіси відкидають."""
    assert VAPID_TOKEN_TTL_SECONDS <= 24 * 60 * 60


def _claims(header: str) -> dict[str, object]:
    token = dict(item.strip().split("=", 1) for item in header.partition(" ")[2].split(","))["t"]
    payload: dict[str, object] = json.loads(b64url_decode(token.split(".")[1]))
    return payload


# ───────────────────────── формат навантаження ─────────────────────────


def _view(**overrides: object) -> ListingView:
    fields: dict[str, object] = {
        "title": "iPhone 15 Pro 256GB",
        "price": "25 000 грн",
        "location": "Київ, Солом'янський",
        "seller": "Приватна особа",
        "seller_is_business": False,
        "published": "14 серпня, 21:35",
        "source_name": "iPhone 15",
        "source_kind": NotificationSourceKind.FILTER,
        "description": None,
        "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDabcdef.html",
        "photo_url": "https://ireland.apollo.olxcdn.com/v1/files/photo;s=400x400",
    }
    fields.update(overrides)
    return ListingView(**fields)  # type: ignore[arg-type]


def test_push_carries_a_link_and_the_facts_but_no_description() -> None:
    """Коротке й посилання — саме те, що влазить у системне сповіщення."""
    message = build_listing_push(_view()).as_dict()

    assert message["title"] == "iPhone 15 Pro 256GB"
    assert message["body"] == "25 000 грн · Київ, Солом'янський · «iPhone 15»"
    assert message["url"] == "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDabcdef.html"
    assert message["image"].endswith("s=400x400")
    # Опису немає взагалі: у шторці він однаково не поміститься, а бюджет з'їдає.
    assert "description" not in message


def test_watch_push_says_watch_instead_of_repeating_the_title() -> None:
    """Назва джерела стеження — це заголовок, який уже стоїть у `title`.

    Повторювати його в тілі означало б витратити бюджет у 4 КБ на те саме
    двічі, а рядок ««iPhone 15 Pro 256GB»» поруч із таким же заголовком читався
    б як помилка.
    """
    message = build_listing_push(
        _view(source_name="iPhone 15 Pro 256GB", source_kind=NotificationSourceKind.WATCH)
    ).as_dict()

    assert message["body"] == "25 000 грн · Київ, Солом'янський · Стеження"
    assert message["title"] == "iPhone 15 Pro 256GB"


def test_notifications_about_one_listing_collapse_into_one() -> None:
    """`tag` однаковий для того самого оголошення — шторка не засипається."""
    first = build_listing_push(_view()).as_dict()
    second = build_listing_push(_view(source_name="Інший фільтр")).as_dict()

    assert first["tag"] == second["tag"]
    assert (
        first["tag"]
        != build_listing_push(_view(url="https://olx.ua/d/x-IDzzz.html")).as_dict()["tag"]
    )


def test_an_absurd_listing_still_fits_in_the_budget() -> None:
    """Заголовок-простирадло не має ламати відправку — лише вкоротитися."""
    message = build_listing_push(
        _view(
            title="Продам " + "дуже довгий заголовок " * 400,
            source_name="ф" * 400,
            photo_url="https://cdn.example/" + "p" * 3000,
        )
    )

    assert len(message) <= MAX_PLAINTEXT_BYTES
    # Посилання ціле: обрізаний URL веде в нікуди, і сповіщення втрачає сенс.
    assert message.as_dict()["url"].endswith(".html")
    encrypt(message.payload, p256dh=UA_PUBLIC_KEY, auth=UA_AUTH_SECRET)


def test_a_photoless_listing_has_no_empty_image() -> None:
    assert "image" not in build_listing_push(_view(photo_url=None)).as_dict()


def test_test_push_points_at_the_channels_page() -> None:
    message = build_test_push().as_dict()

    assert message["url"] == "/channels"
    assert settings.brand_name in message["title"]


def test_payload_is_compact_utf8_json() -> None:
    """Кирилиця в UTF-8, а не `\\uXXXX`: удвічі дешевше в тому самому бюджеті."""
    payload = build_listing_push(_view()).payload

    assert b"\\u" not in payload
    assert "Київ".encode() in payload
    assert urlsplit(json.loads(payload)["url"]).netloc == "www.olx.ua"


# ─────────────────────────── події стеження ───────────────────────────
#
# Чотири типи подій, і на кожен — що push каже і чого в ньому НЕМАЄ. Плюс
# наскрізні межі каналу: бюджет 4 КБ і заборона дублювати заголовок у тілі.


def _watch_push(
    event_type: NotificationType, key: str | None = None, **overrides: object
) -> dict[str, Any]:
    """Push про подію стеження — так, як його складає канал.

    Назва джерела у стеження дорівнює заголовку оголошення: саме тому push і
    не має права повторювати її в тілі (див. `_source_fact()`).
    """
    view = _view(
        source_kind=NotificationSourceKind.WATCH,
        source_name="iPhone 15 Pro 256GB",
        **overrides,
    )
    return build_listing_push(
        view,
        event_type=event_type,
        price_shift=PriceShift.parse(key) if key is not None else None,
    ).as_dict()


def test_push_about_a_price_drop_shows_both_prices_from_the_event() -> None:
    """Ціни — з події, а не з оголошення, і різниця при них — теж факт події."""
    message = _watch_push(NotificationType.PRICE_CHANGE, "29500.00→27800.00 UAH")

    assert "Ціна впала" in message["body"]
    assert f"29{NBSP}500{NBSP}грн → 27{NBSP}800{NBSP}грн" in message["body"]
    assert f"(дешевше на 1{NBSP}700{NBSP}грн, 5,8%)" in message["body"]
    # Поточної ціни оголошення в тілі немає.
    assert "25 000 грн" not in message["body"]


def test_push_about_a_price_rise_says_so() -> None:
    message = _watch_push(NotificationType.PRICE_CHANGE, "27800.00→29500.00 UAH")

    assert "Ціна зросла" in message["body"]
    assert "Ціна впала" not in message["body"]
    assert f"(дорожче на 1{NBSP}700{NBSP}грн, 6,1%)" in message["body"]
    assert "дешевше" not in message["body"]


def test_push_about_content_change_keeps_the_current_price() -> None:
    message = _watch_push(NotificationType.CONTENT_CHANGE)

    assert "Опис змінено" in message["body"]
    assert "25 000 грн" in message["body"]
    assert "→" not in message["body"]


def test_push_about_a_removed_listing_promises_further_checks() -> None:
    """🔴 Тривалість відстрочки має доїхати навіть у шторку."""
    message = _watch_push(NotificationType.LISTING_REMOVED)

    assert "Оголошення знято" in message["body"]
    assert format_grace_period() in message["body"]
    assert "повернеться" in message["body"]


def test_push_about_a_restored_listing_shows_the_current_price() -> None:
    message = _watch_push(NotificationType.LISTING_RESTORED)

    assert "Оголошення повернулося" in message["body"]
    assert "25 000 грн" in message["body"]
    assert format_grace_period() not in message["body"]


def test_watch_push_never_repeats_the_title_in_the_body() -> None:
    """Бюджет у 4 КБ не витрачається на те саме двічі — межа каналу."""
    for event_type in (
        NotificationType.PRICE_CHANGE,
        NotificationType.CONTENT_CHANGE,
        NotificationType.LISTING_REMOVED,
        NotificationType.LISTING_RESTORED,
    ):
        message = _watch_push(event_type)
        assert message["title"] == "iPhone 15 Pro 256GB"
        assert "iPhone 15 Pro 256GB" not in message["body"]


def test_watch_push_stays_within_the_budget() -> None:
    """Стеля 4 КБ — це те, що push-сервіс зобов'язаний прийняти, а не «приблизно»."""
    message = build_listing_push(
        _view(
            source_kind=NotificationSourceKind.WATCH,
            title="Дуже довгий заголовок " * 60,
            location="Місто " * 100,
        ),
        event_type=NotificationType.LISTING_REMOVED,
    )

    assert len(message) <= MAX_PLAINTEXT_BYTES


def test_unreadable_price_key_still_produces_a_push() -> None:
    """Нечитабельний ключ — не привід не доставити."""
    message = _watch_push(NotificationType.PRICE_CHANGE, "зовсім не ключ")

    assert "Ціна змінилася" in message["body"]
    assert "25 000 грн" in message["body"]


def test_new_listing_push_is_untouched_by_this_task() -> None:
    """Макет «знайшли нове» не змінюється — тіло лишається таким же."""
    message = build_listing_push(_view()).as_dict()

    assert message["body"] == "25 000 грн · Київ, Солом'янський · «iPhone 15»"


# ─────────────────────── падіння ціни у фільтра ───────────────────────
#
# Інша подія, ніж «ціна змінилася» вище: там стеження й напрямок у будь-який
# бік, тут фільтр із порогами проти спаму (`app/services/price_drop.py`). Поля
# в події різні (`app/channels/base.py`), а «було → стало» push має показати в
# обох випадках — рівно як Telegram і лист.

#: Те саме падіння, що в тестах Telegram і пошти, — щоб різницю було видно.
DROP = PriceDrop(was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH")


def test_filter_price_drop_push_shows_both_prices_and_the_difference() -> None:
    """Ціни — з події, а не з оголошення: воно могло подешевшати ще раз у черзі."""
    message = build_listing_push(
        _view(), event_type=NotificationType.PRICE_DROP, price_drop=DROP
    ).as_dict()

    pair = f"29{NBSP}500{NBSP}грн → 27{NBSP}800{NBSP}грн"
    difference = f"(дешевше на 1{NBSP}700{NBSP}грн, 5,8%)"
    assert message["body"] == f"{pair} {difference} · Київ, Солом'янський · «iPhone 15»"
    # Поточної ціни оголошення в тілі немає.
    assert "25 000 грн" not in message["body"]


def test_filter_price_drop_push_stays_far_inside_the_budget() -> None:
    """Різниця коштує байти, і рахувати їх треба, а не боятися на око.

    Саме бюджетом виправдовували її відсутність у push, поки Telegram і лист
    її показували, — а це вже розбіжність у фактах, якої критерій М3 не
    дозволяє (`tests/test_channels_agree.py`).
    """
    message = build_listing_push(_view(), event_type=NotificationType.PRICE_DROP, price_drop=DROP)

    assert len(message) < MAX_PLAINTEXT_BYTES // 4


def test_filter_price_drop_push_needs_no_caption() -> None:
    """Те саме рішення, що в Telegram і в листі: про подію каже сама ціна.

    Підпис «Ціна впала» тут був би повтором ціни, що стоїть поруч, — і це вже
    різниця в розмітці, а не у фактах: `event_title()` віддає для `price_drop`
    `None` в усіх трьох каналах (`app/notifications/events.py`).
    """
    body = build_listing_push(
        _view(), event_type=NotificationType.PRICE_DROP, price_drop=DROP
    ).as_dict()["body"]

    assert "Ціна впала" not in body
    assert "Ціна змінилася" not in body


def test_unreadable_drop_key_still_produces_a_push() -> None:
    """Ключ не прочитався — push усе одно йде, з поточною ціною."""
    body = build_listing_push(_view(), event_type=NotificationType.PRICE_DROP).as_dict()["body"]

    assert body == "25 000 грн · Київ, Солом'янський · «iPhone 15»"
