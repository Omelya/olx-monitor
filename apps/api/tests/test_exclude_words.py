"""Виключні слова: семантика збігу і те, що вона робить на рівні `FilterPoller`.

Два різні рівні перевірок, і обидва потрібні.

**Знизу — сам збіг.** Тут живе головна пастка задачі: наївний підрядок
перетворює мінус-слово «ігри» на заборону «тигрів». Помилка тиха — користувач
не бачить того, чого не отримав, — тому пастка перевіряється дослівно, а не
«якось загалом».

**Зверху — прохід по фільтру.** Критерій «готово» з роадмапу сформульований
саме тут: фільтр із мінус-словом **не створює `filter_matches`** для
оголошення, що містить це слово в назві чи описі. Перевіряти це на рівні
`matched_exclusion` було б самообманом: там перевіряється функція, а не те, що
її хтось викликає в правильному місці.

Окремо зафіксовано наслідок, який легко прийняти за баг: відсіяне оголошення
не потрапляє в `listings` цим проходом узагалі. Це навмисно (див. докстрінг
`app/services/polling.py`), і тест тут не «доводить, що так правильно», а
тримає рішення видимим — разом із другою половиною правди: чужий фільтр, який
це оголошення бачить, збереже його своїм проходом.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, FilterMatch, Listing, Notification
from app.services.exclusions import matched_exclusion
from app.services.polling import FilterPoller, PollStatus
from tests.test_polling import FakeOlx, count, make_filter, make_user, offer_payload, search_payload

# ────────────────────────── семантика збігу ──────────────────────────


def test_word_boundary_saves_the_tiger() -> None:
    """Головна пастка: «ігри» не має вбивати «тигри».

    Саме на цьому ламається наївне `word in text`, і саме тому весь модуль
    порівнює нормалізовані тексти обгорнутими в пробіли.
    """
    assert matched_exclusion(["ігри"], "Продам тигри в хорошому стані", "") is None
    assert matched_exclusion(["ігри"], "Настільні ігри", "") == "ігри"


@pytest.mark.parametrize(
    ("word", "title"),
    [
        ("шини", "Продам машини"),
        ("бу", "Абу-Дабі сувенір"),
        ("ігри", "Тигри"),
        ("рама", "Панорама Києва"),
    ],
)
def test_word_inside_another_word_never_matches(word: str, title: str) -> None:
    assert matched_exclusion([word], title, "") is None


def test_case_and_punctuation_do_not_hide_a_word() -> None:
    """Регістр і розділові знаки знімає та сама нормалізація, що й для `listings`."""
    assert matched_exclusion(["ігри"], "НАСТІЛЬНІ ІГРИ, дешево!", "") == "ігри"
    assert matched_exclusion(["запчастини"], "Продам (на запчастини)", "") == "запчастини"
    # Дефіс у нормалізації стає пробілом — з обох боків однаково.
    assert matched_exclusion(["запчастини"], "Авто-запчастини", "") == "запчастини"


def test_phrase_matches_only_where_the_words_stand_together() -> None:
    """Пробіл усередині слова — це фраза, і окремого коду вона не потребує."""
    assert matched_exclusion(["на запчастини"], "Renault", "Продам на запчастини") == (
        "на запчастини"
    )
    assert matched_exclusion(["на запчастини"], "Запчастини на BMW", "") is None


def test_title_and_description_are_checked_separately() -> None:
    """Фраза не має «зшиватися» через межу полів.

    Якби назву й опис склеювали в один рядок, «продам на» + «запчастини»
    давали б збіг, якого в тексті немає ні там, ні там.
    """
    assert matched_exclusion(["продам на"], "Продам", "На запчастини") is None


def test_word_forms_are_not_expanded() -> None:
    """Свідома межа: стемінга немає, «ігри» не покриває «ігор».

    Тест не про правильність, а про видимість рішення: словоформи довелося б
    розкривати словником, а помилки словника так само тихі, як помилки
    підрядка. Кому треба — вписує форми окремо.
    """
    assert matched_exclusion(["ігри"], "Продам набір ігор", "") is None
    assert matched_exclusion(["ігри", "ігор"], "Продам набір ігор", "") == "ігор"


def test_nothing_matches_without_words_or_text() -> None:
    assert matched_exclusion([], "Настільні ігри", "опис") is None
    assert matched_exclusion(["ігри"], None, None) is None
    assert matched_exclusion(["ігри"], "", "") is None


def test_word_of_pure_punctuation_does_not_crash() -> None:
    """Схема таке не пропускає, але в колонку воно могло приїхати прямим SQL."""
    assert matched_exclusion(["!!!", "ігри"], "Настільні ігри", "") == "ігри"


def test_first_matched_word_is_returned_as_the_user_typed_it() -> None:
    """У лог має піти впізнаване слово, а не його нормалізована форма."""
    assert matched_exclusion(["на  запчастини"], "", "Продам на запчастини") == "на  запчастини"


# ───────────────────────── прохід по фільтру ─────────────────────────


async def poll(session: AsyncSession, instance: Filter, olx: FakeOlx) -> PollStatus:
    result = await FilterPoller(session, olx).poll(instance.id)
    return result.status


async def test_excluded_offer_creates_no_match(db_session: AsyncSession) -> None:
    """Критерій «готово» з роадмапу — слово в **назві**."""
    user = await make_user(db_session, "exclude-title@example.com")
    instance = await make_filter(db_session, user, exclude_words=["на запчастини"])
    olx = FakeOlx(
        search_payload(
            [
                offer_payload(1, title="iPhone 15 Pro на запчастини"),
                offer_payload(2, title="iPhone 15 Pro 256GB"),
            ]
        )
    )

    assert await poll(db_session, instance, olx) is PollStatus.OK

    matched = await db_session.scalars(
        select(Listing.olx_id).join(FilterMatch, FilterMatch.listing_id == Listing.id)
    )
    assert set(matched) == {2}


async def test_word_in_description_excludes_too(db_session: AsyncSession) -> None:
    """Критерій «готово» — те саме слово в **описі**."""
    user = await make_user(db_session, "exclude-description@example.com")
    instance = await make_filter(db_session, user, exclude_words=["розбитий"])
    olx = FakeOlx(
        search_payload(
            [
                offer_payload(1, description="Екран <b>розбитий</b>, решта працює"),
                offer_payload(2, description="Стан ідеальний"),
            ]
        )
    )

    assert await poll(db_session, instance, olx) is PollStatus.OK

    matched = await db_session.scalars(
        select(Listing.olx_id).join(FilterMatch, FilterMatch.listing_id == Listing.id)
    )
    assert set(matched) == {2}


async def test_excluded_offer_is_not_stored_at_all(db_session: AsyncSession) -> None:
    """Наслідок відсіву **перед** записом: рядка в `listings` теж немає.

    Це не побічний ефект, а сам порядок дій: платити записом і хешуванням фото
    за оголошення, якого цей фільтр однаково не побачить, немає за що.
    """
    user = await make_user(db_session, "exclude-store@example.com")
    instance = await make_filter(db_session, user, exclude_words=["на запчастини"])
    olx = FakeOlx(search_payload([offer_payload(1, title="iPhone 15 Pro на запчастини")]))

    await poll(db_session, instance, olx)

    assert await count(db_session, Listing) == 0
    assert await count(db_session, FilterMatch) == 0


async def test_another_filter_still_stores_the_same_offer(db_session: AsyncSession) -> None:
    """Друга половина тієї самої правди: відсів пофільтровий, а не глобальний."""
    owner = await make_user(db_session, "exclude-owner@example.com")
    neighbour = await make_user(db_session, "exclude-neighbour@example.com")
    picky = await make_filter(db_session, owner, exclude_words=["на запчастини"])
    lenient = await make_filter(db_session, neighbour, name="усе підряд")
    payload = search_payload([offer_payload(1, title="iPhone 15 Pro на запчастини")])

    await poll(db_session, picky, FakeOlx(payload))
    assert await count(db_session, Listing) == 0

    await poll(db_session, lenient, FakeOlx(payload))
    assert await count(db_session, Listing) == 1
    matched = await db_session.scalars(select(FilterMatch.filter_id))
    assert set(matched) == {lenient.id}


async def test_the_tiger_survives_the_whole_poll(db_session: AsyncSession) -> None:
    """Та сама пастка, але наскрізь: від видачі OLX до `filter_matches`."""
    user = await make_user(db_session, "exclude-tiger@example.com")
    instance = await make_filter(db_session, user, exclude_words=["ігри"])
    olx = FakeOlx(
        search_payload(
            [
                offer_payload(1, title="Тигри — фігурки, набір"),
                offer_payload(2, title="Настільні ігри, лот"),
            ]
        )
    )

    assert await poll(db_session, instance, olx) is PollStatus.OK

    matched = await db_session.scalars(
        select(Listing.olx_id).join(FilterMatch, FilterMatch.listing_id == Listing.id)
    )
    assert set(matched) == {1}


async def test_excluded_offer_never_becomes_a_notification(db_session: AsyncSession) -> None:
    """Не «мовчазне сповіщення», а відсутність збігу — і на другому проході.

    Перший прохід тихий за визначенням (засіяння), тому перевіряти сповіщення
    можна лише на другому: саме там відсів або тримає, або ні.
    """
    user = await make_user(db_session, "exclude-notify@example.com")
    instance = await make_filter(db_session, user, exclude_words=["на запчастини"])
    olx = FakeOlx(search_payload([offer_payload(1, title="iPhone 15 Pro 256GB")]))
    await poll(db_session, instance, olx)

    olx.set_pages(
        search_payload(
            [
                offer_payload(1, title="iPhone 15 Pro 256GB"),
                offer_payload(2, title="iPhone 15 Pro на запчастини"),
            ]
        )
    )
    assert await poll(db_session, instance, olx) is PollStatus.OK

    assert await count(db_session, Notification) == 0
    assert await count(db_session, FilterMatch) == 1


async def test_filter_without_exclusions_sees_everything(db_session: AsyncSession) -> None:
    """Регресія: порожній список не має відсіювати нічого."""
    user = await make_user(db_session, "exclude-empty@example.com")
    instance = await make_filter(db_session, user)
    assert instance.exclude_words == []

    olx = FakeOlx(
        search_payload([offer_payload(1, title="На запчастини"), offer_payload(2)]),
    )
    assert await poll(db_session, instance, olx) is PollStatus.OK

    assert await count(db_session, FilterMatch) == 2


async def test_exclusion_is_case_insensitive_end_to_end(db_session: AsyncSession) -> None:
    """Слово зберігається в нижньому регістрі, видача — як напише продавець."""
    user = await make_user(db_session, "exclude-case@example.com")
    instance = await make_filter(db_session, user, exclude_words=["терміново"])
    # Опис порожній навмисно: слово має спрацювати саме з назви, а в описі за
    # замовчуванням «терміново» вже є — і тест доводив би не те.
    olx = FakeOlx(
        search_payload([offer_payload(1, title="ТЕРМІНОВО! iPhone 15 Pro", description="")])
    )

    await poll(db_session, instance, olx)

    assert await count(db_session, FilterMatch) == 0
