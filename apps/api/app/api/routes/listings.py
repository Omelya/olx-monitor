"""Оголошення: те, що можна спитати про конкретне знайдене оголошення.

Поки що тут один маршрут — бенчмарк ціни (місія М8). Роутер власний, а не
всередині `filters.py`, бо питання **не про фільтр**: те саме оголошення могло
дійти до людини і стеженням (`listing_watches`), і будь-яким із її фільтрів, а
відповідь від цього не змінюється. Вішати його на `/filters/{id}/listings/{id}`
означало б вимагати від клієнта фільтр, який відповіді не потрібен, — і
віддавати різні URL для однієї й тієї самої відповіді.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentUser, PriceBenchmarkServiceDep
from app.core.errors import error_responses
from app.schemas.price_benchmark import PriceBenchmarkRead

router = APIRouter(prefix="/listings", tags=["listings"])

ListingId = Path(description="Ідентифікатор оголошення в нашій базі", ge=1, examples=[142])

_VISIBILITY_NOTE = (
    "\n\nВидно лише **свої** оголошення — ті, що знайшов один із фільтрів людини "
    "або за якими вона стежить. Чуже чи неіснуюче оголошення однаково дає `404`."
)


@router.get(
    "/{listing_id}/price-benchmark",
    response_model=PriceBenchmarkRead,
    summary="Ця ціна проти типової для сегмента",
    description=(
        "Порівнює ціну оголошення з **типовою** ціною його сегмента — категорії "
        "в тому самому місті (або ширше, якщо даних у місті замало).\n\n"
        "Типова ціна — це **медіана**, і вона відома з точністю до цінового "
        "кошика, тому у відповіді дві межі — `median_low` і `median_high`, — а не "
        "одне число. Ціна всередині цих меж дає вердикт `within` («у межах "
        "типової»), а не вимушений вибір між «вище» й «нижче».\n\n"
        "**Валюта не перераховується.** Розподіл береться лише за оголошеннями в "
        "тій самій валюті: складати кошики різних валют в один розподіл не можна. "
        "Якщо даних саме в цій валюті замало — відповідь `unknown`.\n\n"
        '`verdict: "unknown"` — це **відповідь, а не помилка**: сегмент без даних '
        "(або з даними, яких замало для висновку) чесно каже «не знаю», з "
        "`listings: 0` і `scope: null`. Порожній діапазон чи нуль замість числа тут "
        "не віддається ніколи.\n\n"
        "Поле `scope` показує, наскільки широко довелося брати зріз: `city` → "
        "`region` → `country`. Відповідь по країні й відповідь по місту — різні за "
        "вагою твердження, і клієнт має бачити, яке з них отримав." + _VISIBILITY_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_listing_price_benchmark(
    user: CurrentUser,
    benchmark: PriceBenchmarkServiceDep,
    listing_id: int = ListingId,
) -> PriceBenchmarkRead:
    result = await benchmark.for_listing(user.id, listing_id)
    return PriceBenchmarkRead(
        verdict=result.verdict,
        price=result.price,
        currency=result.currency,
        median_low=result.median_low,
        median_high=result.median_high,
        listings=result.listings,
        scope=result.scope,
        window_days=result.window_days,
    )
