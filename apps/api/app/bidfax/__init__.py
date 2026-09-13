"""Читання сторінок аукціонних лотів `bidfax.info` (М100, §2.5.8).

За формою — сусід `app/autoria/`: `client.py` (транспорт), `parsing.py`
(чистий розбір), `errors.py`. Але з однією відмінністю, яку варто побачити
відразу.

🔴 **`client.py` тут не ходить на bidfax.** Він ходить у **свій** сервіс M12
(`apps/fetcher`, `POST /fetch`, §2.6 `docs/roadmap.md`), і вже той іде назовні.
Попередня редакція цього файла казала, що клієнта тут немає навмисно — бо
додати його означало б обходити чужий засіб захисту, «а це окремий напрям
(М12), який не ухвалюють мовчки в межах задачі про парсер». Напрям ухвалили
(13.09.2026), сервіс написали — і клієнт зʼявився саме в тій формі, яку та
заборона й лишала дозволеною: **обхід живе в сервісі, а не в клієнті джерела.**
Ні підміни User-Agent, ні TLS-контексту, ні Playwright, ні проксі в цьому
пакеті немає, і заводити їх тут не можна.

⚠️ **Перед правками патернів прочитай докстрінг `parsing.py` і
`tests/bidfax/fixtures/README.md`.** Там записано, що саме доведено тестами, а
що ні: 13.09.2026 сервіс M12 сходив на живий bidfax і **не пройшов** — сайт
віддав JS-перевірку Cloudflare замість сторінки лоту. Тобто фікстури досі
синтетичні, а сумісність патернів із живою розміткою досі не перевірена
жодного разу.
"""

from app.bidfax.client import BidfaxClient, FetchedPage
from app.bidfax.errors import (
    BidfaxBlockedError,
    BidfaxError,
    BidfaxFetcherError,
    BidfaxParseError,
    BidfaxRateLimitError,
    BidfaxTransportError,
    BidfaxVinError,
)
from app.bidfax.parsing import AuctionLotData, parse_lot_page

__all__ = [
    "AuctionLotData",
    "BidfaxBlockedError",
    "BidfaxClient",
    "BidfaxError",
    "BidfaxFetcherError",
    "BidfaxParseError",
    "BidfaxRateLimitError",
    "BidfaxTransportError",
    "BidfaxVinError",
    "FetchedPage",
    "parse_lot_page",
]
