"""Правила «дублікат чи ні» — таблиця рішень без бази.

Кожен тест тут — це речення, яке має читатися вголос: «весь набір фото плюс та
сама назва — дублікат», «схожа назва без нічого — не дублікат». Саме тому
вердикт живе окремо від SQL: інакше перевірити його межі було б неможливо.

🔴 Більша половина файлу — про те, що дублікатом **не** є, і майже кожен такий
випадок узятий із живої бази хвилі 2. Так і має бути: хибне спрацювання коштує
дорожче за пропущений дубль.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.dedup.signals import PhotoEvidence, Signals, TextEvidence, verdict

#: Довгий опис — короткий текстовою ознакою не рахується взагалі.
LONG = settings.dedup_min_description_length + 40


def signals(**overrides: object) -> Signals:
    """Порожні ознаки з точковими змінами — щоб у тесті було видно тільки суть."""
    return Signals(**overrides)  # type: ignore[arg-type]


def whole_set(matches: int = 5, distance: int = 0, **overrides: object) -> Signals:
    """Зійшовся весь набір фото — найсильніший доказ, який у нас буває."""
    return signals(photo_matches=matches, photo_total=matches, photo_distance=distance, **overrides)


# ────────────────────────────── рівні доказів ──────────────────────────────


def test_photo_evidence_levels() -> None:
    assert signals().photo is PhotoEvidence.NONE
    assert signals(photo_matches=1, photo_total=1, photo_distance=0).photo is PhotoEvidence.EXACT
    assert signals(photo_matches=1, photo_total=1, photo_distance=4).photo is PhotoEvidence.NEAR
    assert whole_set(matches=2).photo is PhotoEvidence.STRONG
    # За порогом відстані фото перестає бути доказом узагалі.
    beyond = settings.dedup_phash_max_distance + 1
    assert whole_set(distance=beyond).photo is PhotoEvidence.NONE


def test_two_matches_out_of_ten_are_not_a_whole_set() -> None:
    """Два збіги з десяти — це пара банерів магазину, а не той самий товар."""
    weak = signals(photo_matches=2, photo_total=10, photo_distance=0)
    assert weak.photo_coverage < settings.dedup_strong_photo_coverage
    assert weak.photo is PhotoEvidence.EXACT


def test_compared_and_different_is_not_the_same_as_not_compared() -> None:
    """«Хешів немає» і «хеші є, але різні» — це різні речі, а не одна."""
    assert signals().photos_compared is False
    assert signals(photo_total=6, photo_distance=22).photos_compared is True


def test_short_description_is_never_evidence() -> None:
    """«Продам» проти «Продам» — це similarity 1.0 і нуль інформації."""
    assert signals(description_similarity=1.0, description_length=5).text is TextEvidence.NONE
    assert signals(description_similarity=1.0, description_length=LONG).text is (
        TextEvidence.IDENTICAL
    )


def test_missing_description_is_not_evidence() -> None:
    assert signals(description_similarity=None, description_length=LONG).text is TextEvidence.NONE


# ─────────────────────────────── це дублікат ───────────────────────────────


def test_whole_photo_set_plus_same_title_and_seller() -> None:
    """Реальна знахідка з бази: магазин перезалив ті самі 5 фото під новою ціною."""
    assert verdict(whole_set(title_similarity=1.0, same_seller=True)) == "photos+title"


def test_whole_photo_set_plus_same_title_and_price() -> None:
    """Перекупник: продавець інший, але набір фото й ціна ті самі."""
    assert verdict(whole_set(title_similarity=0.95, same_price=True)) == "photos+title"


def test_whole_photo_set_plus_same_title_and_text() -> None:
    """Перепост в іншу категорію: категорія інша, фото, назва й текст ті самі."""
    assert (
        verdict(
            whole_set(title_similarity=1.0, description_similarity=0.85, description_length=LONG)
        )
        == "photos+title"
    )


def test_single_photo_item_needs_everything_else() -> None:
    """У товару одна фотографія — тоді потрібні і продавець, і ціна, і текст."""
    assert (
        verdict(
            signals(
                photo_matches=1,
                photo_total=1,
                photo_distance=0,
                title_similarity=1.0,
                description_similarity=0.9,
                description_length=LONG,
                same_seller=True,
                same_price=True,
            )
        )
        == "photo+seller+price+text"
    )


def test_recompressed_photo_needs_the_full_set_of_conditions() -> None:
    assert (
        verdict(
            signals(
                photo_matches=1,
                photo_total=1,
                photo_distance=4,
                title_similarity=1.0,
                description_similarity=0.95,
                description_length=LONG,
                same_seller=True,
                same_price=True,
                same_category=True,
            )
        )
        == "near-photo+seller+price+text"
    )


def test_repost_before_the_hashes_caught_up() -> None:
    """Хеші ще не пораховані — рятує повний збіг тексту, назви, ціни й продавця."""
    assert (
        verdict(
            signals(
                description_similarity=0.98,
                description_length=LONG,
                title_similarity=1.0,
                same_seller=True,
                same_category=True,
                same_price=True,
            )
        )
        == "text+title+seller+price"
    )


# ────────────────────────── це НЕ дублікат ──────────────────────────
# Найважливіша половина. Кожен випадок узятий із того, що реально трапляється
# у видачі OLX, — більшість заміряна на базі хвилі 2.


def test_shop_banner_shared_by_two_listings_proves_nothing() -> None:
    """Два збіги з десяти фото — банер магазину серед восьми різних картинок."""
    assert (
        verdict(
            signals(
                photo_matches=2,
                photo_total=10,
                photo_distance=0,
                title_similarity=1.0,
                same_seller=True,
                same_price=True,
            )
        )
        is None
    )


def test_whole_photo_set_without_a_matching_title_proves_nothing() -> None:
    """Магазин скла: 7 однакових фото, однаковий опис, однакова ціна — різні товари.

    «Защитное стекло на iPhone 12 Pro Max 11» проти «Захисне скло iPhone 15
    15 Plus». Заміряно: схожість заголовків 0.50.
    """
    assert (
        verdict(
            whole_set(
                matches=7,
                title_similarity=0.50,
                description_similarity=1.0,
                description_length=LONG,
                same_seller=True,
                same_price=True,
                same_category=True,
            )
        )
        is None
    )


def test_whole_photo_set_and_title_without_any_confirmation() -> None:
    """Ні продавця, ні ціни, ні тексту — самих фото з назвою мало."""
    assert verdict(whole_set(title_similarity=1.0)) is None


def test_shop_template_title_with_a_different_model() -> None:
    """«iPhone 16 Pro Max … | Магазин» проти «iPhone 15 Pro Max … | Магазин».

    Шаблон у заголовку витягує схожість до 0.93, хоча це різні телефони.
    Розрізняє їх ціна — і те, що зійшлися лише банери, а не весь набір.
    """
    assert (
        verdict(
            signals(
                photo_matches=2,
                photo_total=6,
                photo_distance=0,
                title_similarity=0.93,
                description_similarity=0.98,
                description_length=LONG,
                same_seller=True,
                same_category=True,
            )
        )
        is None
    )


def test_different_photos_beat_identical_text() -> None:
    """Хеші є, фото геть різні — це доказ ПРОТИ дублікату, а не привід їх ігнорувати.

    Заміряно на базі: у магазину знайшлися пари з однаковою назвою, однаковою
    ціною й описом 0.96 — і відстанню між фото 17–24. Це два різні апарати.
    """
    assert (
        verdict(
            signals(
                photo_matches=0,
                photo_total=6,
                photo_distance=22,
                title_similarity=1.0,
                description_similarity=0.99,
                description_length=LONG,
                same_seller=True,
                same_category=True,
                same_price=True,
            )
        )
        is None
    )


def test_one_stock_photo_alone_proves_nothing() -> None:
    """Двоє продавців легко ставлять ту саму картинку виробника."""
    assert verdict(signals(photo_matches=1, photo_total=1, photo_distance=0)) is None


def test_same_seller_and_price_without_photos_or_text() -> None:
    """Магазин з однаковим асортиментом — це не перепост."""
    assert verdict(signals(same_seller=True, same_price=True, same_category=True)) is None


def test_boilerplate_description_of_a_shop() -> None:
    """Той самий шаблонний опис до різних товарів — реальний випадок із бази.

    «Захисне скло Xiaomi Poco X3» і «Захисне скло iPhone 13» від одного
    продавця за однакову ціну мають `similarity(опис) = 1.00`. Розрізняє їх
    рівно заголовок.
    """
    assert (
        verdict(
            signals(
                description_similarity=1.0,
                description_length=LONG,
                title_similarity=0.67,
                same_seller=True,
                same_category=True,
                same_price=True,
            )
        )
        is None
    )


def test_similar_title_alone_proves_nothing() -> None:
    """«iPhone 15 Pro 256 Gb Blue Titanium» у двох різних продавців."""
    assert verdict(signals(title_similarity=0.9, same_category=True, same_location=True)) is None


def test_far_photos_are_not_evidence() -> None:
    assert (
        verdict(
            whole_set(
                distance=settings.dedup_phash_max_distance + 1,
                title_similarity=1.0,
                same_seller=True,
                same_price=True,
            )
        )
        is None
    )


def test_nothing_is_never_a_duplicate() -> None:
    assert verdict(signals()) is None


@pytest.mark.parametrize("similarity", [0.0, 0.3, 0.55, 0.79, 0.91])
def test_text_alone_is_never_enough_below_the_threshold(similarity: float) -> None:
    assert (
        verdict(
            signals(
                description_similarity=similarity,
                description_length=LONG,
                title_similarity=1.0,
                same_seller=True,
                same_category=True,
                same_price=True,
            )
        )
        is None
    )
