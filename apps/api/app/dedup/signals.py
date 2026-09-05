"""Рішення «дублікат чи ні» — окремо від того, звідки взялися цифри.

Тут немає ні SQL, ні мережі: на вході `Signals`, на виході вердикт. Так його
можна ганяти на сотнях пар із реальної бази й читати правила очима, не тримаючи
в голові два джойни.

🔴 **Хибне спрацювання гірше за пропущений дублікат.** Користувач, який двічі
побачив одне оголошення, злегка роздратований. Користувач, який **не побачив
потрібного**, втратив те, заради чого прийшов. Тому всі правила побудовані як
кон'юнкції, а не як сума балів: жодна ознака поодинці не робить дублікат.

**Чому не ваговий скор.** Скор дає число, яке неможливо перевірити руками:
«0.87 — це чому?». Набір правил читається як речення («той самий набір фото +
та сама ціна + той самий заголовок»), кожне окремо перевіряється тестом, а
поріг зсувається свідомо, а не підбором коефіцієнта.

## П'ять пасток, кожну з яких видно на живих даних

1. **Короткий опис.** «Продам» проти «Продам» — це `similarity = 1.0` і нуль
   інформації. Текст рахується ознакою лише від `min_description_length`.

2. **Банер магазину замість фото.** Найбільша пастка, і на реальній базі вона
   спрацьовує частіше за всі інші разом. Магазини вставляють у **кожне** своє
   оголошення однакові картинки: банер із гарантією, скан сертифіката, фото
   вітрини. У вибірці хвилі 2 один такий хеш трапився у 17 оголошеннях одного
   продавця — від «iPhone 15 Pro 128 GB» до «iPhone 16 Pro Max 256 GB».
   Тому хеш, який зустрічається в `dedup_common_photo_min_listings` і більше
   оголошень, доказом не вважається взагалі (`app/dedup/detector.py` відкидає
   такі ще на етапі пошуку кандидатів), а вцілілі докази міряються **покриттям**:
   збіглася пара картинок із десяти чи весь набір — це різні речі.

3. **Шаблонний опис магазину.** Той самий продавець пише один текст усьому
   асортименту: «Захисне скло Xiaomi Poco X3» і «Захисне скло iPhone 13» мають
   `similarity(опис) = 1.00` і однакову ціну. Розрізняє їх лише заголовок.

4. **Шаблонний заголовок магазину.** І навпаки: «iPhone 16 Pro Max 256 GB
   Neverlock | Магазин + Гарантія» проти «iPhone 15 Pro Max 256 GB Neverlock |
   Магазин + Гарантія» дає схожість заголовків 0.93, хоча це різні телефони.
   Саме тому заголовок теж ніде не вирішує сам — у таких пар відрізняється ціна.

5. **Однакова адреса.** `map.lat/lon` в OLX навмисно розмиті, а
   `address_normalized` — це «область, місто, район». У Києві таких оголошень
   десятки тисяч. Локація тут лише підтверджує, ніколи не доводить.

**Перепост в іншу категорію** — саме тому `same_category` не є жорсткою умовою
скрізь: для правил зі слабшими ознаками воно потрібне, для правила з повним
збігом набору фото — ні.

## Джерела тут немає навмисно

`Signals` не знає, з якого сайта прийшли два оголошення, і жодне правило нижче
про це не питає. Причина не в тому, що це неважливо, а в тому, що **пари з
різних джерел сюди не доходять**: кандидати відсіюються джерелом ще в
`app/dedup/detector.py` (`_candidate_ids`). Дедуплікація працює **в межах
одного джерела** — розгорнуте обґрунтування в докстрінгу того модуля.

⚠️ Половина ознак нижче цього рішення й вимагає: `same_seller`, `same_category`
і `same_location` порівнюють **непрозорі id з нумерації самого сайта**, тож між
джерелами вони означали б «числа збіглися», а не «той самий продавець». Якщо
міжджерельне порівняння колись увімкнуть, розділяти ознаки на переносні (фото,
текст, ціна) і сайтозалежні доведеться саме тут — інакше правила
підтверджуватимуться підробленими доказами.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from app.core.config import settings


class PhotoEvidence(IntEnum):
    """Наскільки збіглися фотографії (банери магазинів сюди вже не входять)."""

    #: Порівнювати немає чого: хеші ще не пораховані або жодне не зійшлося.
    NONE = 0
    #: Одне фото зійшлося приблизно — у межах допустимої відстані Гемінга.
    NEAR = 1
    #: Одне фото зійшлося побітово: той самий файл на CDN.
    EXACT = 2
    #: Зійшовся практично весь набір: і кілька фото, і висока частка.
    STRONG = 3


class TextEvidence(IntEnum):
    """Наскільки схожі описи. Рахується лише для описів, довших за поріг."""

    NONE = 0
    SIMILAR = 1
    VERY_SIMILAR = 2
    IDENTICAL = 3


@dataclass(frozen=True, slots=True)
class Signals:
    """Усе, що ми знаємо про схожість двох оголошень.

    Дефолти — «нічого не знаємо»: відсутня ознака ніколи не має рахуватися за
    підтвердження.
    """

    #: Скільки фото першого оголошення знайшли пару в другому.
    photo_matches: int = 0
    #: Скільки фото могло зійтися взагалі — менший із двох наборів. Знаменник
    #: покриття; нуль означає «порівнювати не було чого».
    photo_total: int = 0
    #: Найменша відстань Гемінга серед усіх пар фото. `None` — порівнювати нічого.
    photo_distance: int | None = None
    #: `similarity()` описів із pg_trgm. `None` — в одного з них опису немає.
    description_similarity: float | None = None
    #: Довжина коротшого з двох нормалізованих описів.
    description_length: int = 0
    #: `similarity()` заголовків.
    title_similarity: float | None = None
    same_seller: bool = False
    same_price: bool = False
    same_location: bool = False
    same_category: bool = False

    @property
    def photos_compared(self) -> bool:
        """Чи було що порівнювати взагалі.

        ⚠️ Не те саме, що «фото не зійшлися». «Хеші ще не пораховані» — це
        відсутність інформації, а «пораховані й геть різні» — це доказ **проти**
        дублікату. Правило, яке обходиться без фотографій, має спрацьовувати
        тільки в першому випадку.
        """
        return self.photo_total > 0

    @property
    def photo_coverage(self) -> float:
        """Яка частка меншого з двох наборів фото зійшлася.

        Саме частка, а не кількість: два збіги з двох — це той самий товар,
        два збіги з десяти — це два банери магазину серед восьми різних фото.
        """
        if self.photo_total <= 0:
            return 0.0
        return self.photo_matches / self.photo_total

    @property
    def photo(self) -> PhotoEvidence:
        distance = self.photo_distance
        if not self.photo_matches or distance is None:
            return PhotoEvidence.NONE
        if distance > settings.dedup_phash_max_distance:
            return PhotoEvidence.NONE
        if (
            self.photo_matches >= settings.dedup_strong_photo_matches
            and self.photo_coverage >= settings.dedup_strong_photo_coverage
        ):
            return PhotoEvidence.STRONG
        return PhotoEvidence.EXACT if distance == 0 else PhotoEvidence.NEAR

    @property
    def text(self) -> TextEvidence:
        similarity = self.description_similarity
        # Пастка №1: короткий опис збігається сам собою й нічого не означає.
        if similarity is None or self.description_length < settings.dedup_min_description_length:
            return TextEvidence.NONE
        if similarity >= settings.dedup_description_identical:
            return TextEvidence.IDENTICAL
        if similarity >= settings.dedup_description_very_similar:
            return TextEvidence.VERY_SIMILAR
        if similarity >= settings.dedup_description_similar:
            return TextEvidence.SIMILAR
        return TextEvidence.NONE

    @property
    def similar_title(self) -> bool:
        return (self.title_similarity or 0.0) >= settings.dedup_title_similar

    @property
    def same_title(self) -> bool:
        """Практично той самий заголовок — а не «теж про айфон»."""
        return (self.title_similarity or 0.0) >= settings.dedup_title_identical


def verdict(signals: Signals) -> str | None:
    """Назва правила, за яким це дублікат, або `None`.

    Повертається саме назва, а не `True`: у логах і в звіті калібрування треба
    бачити, **чому** оголошення злиплися, інакше зсунути поріг неможливо.
    Порядок перевірок — від найсильніших доказів до найслабших.

    Спільне в усіх правил: **назва**. На реальних даних саме вона відрізняє
    перевиставлене оголошення від сусіднього товару того самого магазину —
    шаблонний опис, шаблонний банер і навіть однакова ціна між ними збігаються,
    а назва ні. Заміряно на базі хвилі 2: у всіх хибних пар схожість заголовків
    ≤ 0.82, у справжніх перепостів — 1.00.
    """
    photo = signals.photo
    text = signals.text

    # Зійшовся практично весь набір фото — і це не банери магазину, їх відсіяли
    # раніше. Назва та сама, і є хоч одне підтвердження, що це та сама пропозиція:
    # той самий продавець (перевиставлення), та сама ціна або той самий текст
    # (перекупник, який забрав чуже оголошення цілком).
    #
    # `same_category` тут навмисно не вимагається: «перепост в іншу категорію» —
    # один із трьох випадків, заради яких усе це робиться, а повний збіг набору
    # фото разом із назвою і так не лишає простору для випадковості.
    if (
        photo >= PhotoEvidence.STRONG
        and signals.same_title
        and (signals.same_seller or signals.same_price or text >= TextEvidence.VERY_SIMILAR)
    ):
        return "photos+title"

    # Одне фото побітово те саме — цього мало само собою (банер магазину теж
    # побітово той самий), тому поруч мають бути і продавець, і ціна, і опис,
    # і назва. Випадок: у товару взагалі одна фотографія.
    if (
        photo >= PhotoEvidence.EXACT
        and signals.same_seller
        and signals.same_price
        and signals.same_title
        and text >= TextEvidence.VERY_SIMILAR
    ):
        return "photo+seller+price+text"

    # Фото не побітово те саме (перестиснуте, з іншим водяним знаком) — умови ті
    # самі плюс категорія.
    if (
        photo >= PhotoEvidence.NEAR
        and signals.same_seller
        and signals.same_price
        and signals.same_title
        and signals.same_category
        and text >= TextEvidence.IDENTICAL
    ):
        return "near-photo+seller+price+text"

    # Хешів ще немає (штатна ситуація: хешування відстає від опитування).
    # Тоді єдиний прийнятний доказ — практично той самий довгий опис **і**
    # практично та сама назва в того самого продавця, у тій самій категорії й
    # за ту саму ціну. Без назви сюди пролізали б шаблонні описи магазинів
    # (пастка №3), без ціни — шаблонні заголовки (пастка №4).
    #
    # ⚠️ `photos_compared`, а не `photo is NONE`: якщо хеші **є** й фотографії
    # виявилися різними, це доказ проти дублікату, а не привід ігнорувати їх.
    # На живих даних без цієї умови сюди потрапляли пари з відстанню 17–24 —
    # два різні апарати одного магазину з однаковою назвою й ціною.
    if (
        not signals.photos_compared
        and text >= TextEvidence.IDENTICAL
        and signals.same_title
        and signals.same_seller
        and signals.same_category
        and signals.same_price
    ):
        return "text+title+seller+price"

    return None
