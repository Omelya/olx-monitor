"""TLS-контекст, який не ріже WAF: ClientHello, схожий на браузерний.

Це **свідома копія** `apps/api/app/olx/tls.py`, а не спільна бібліотека, і
причина структурна: `apps/fetcher` — окремий пакет з окремим `pyproject.toml`,
окремим `uv.lock` і окремим образом (§2.6 `docs/roadmap.md`, «інший рантайм»).
Спільний модуль означав би або третій пакет-бібліотеку, який треба збирати й
версіонувати, або монтування `apps/api` в образ фетчера — тобто рівно ту
зв'язність, проти якої окремий сервіс і заводився. Сорок рядків дубля дешевші.

⚠️ Якщо правиш один із двох файлів — подивись на другий. Вони не синхронізуються
автоматично й не повинні: `apps/api` підганяє відбиток під CloudFront перед
OLX, а тут це стартова точка перед довільним доменом.

──────────────────────── звідки взялися саме ці шифри ────────────────────────

Вимір зроблений не тут, а в `apps/api` (13.08.2026, живі запити в olx.ua) — і
саме він є підставою вважати, що легкий рушій цьому сервісу взагалі годиться.
Коротко його підсумок: WAF тримає в блоклисті **фінгерпринт** ClientHello, і
двох змін достатньо, щоб вийти з-під правила:

1. **прибрати ALPN-розширення** — httpcore виставляє `set_alpn_protocols()` на
   кожному з'єднанні, і в парі з Python-івським ClientHello це вже 403;
2. **надіслати набір шифрів у порядку Chrome** — порядок входить у JA3, і це
   єдина з перевірених змін, яка робить нас *схожими на браузер*, а не просто
   *іншими*.

Повна таблиця замірів (сім клієнтів × дві версії OpenSSL) — у докстрінгу
`apps/api/app/olx/tls.py`. Тут вона не повторюється, щоб не розійтися з
оригіналом.

⚠️ Перевірка сертифікатів **лишається увімкненою**. Обходимо ми фінгерпринт, а
не безпеку: сервіс, який ходить у чужі домени з `verify=False`, — це вже не
інструмент, а вразливість.
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import Iterable

import certifi

logger = logging.getLogger(__name__)

#: Набір шифрів TLS 1.2 у порядку Chrome. Порядок — не косметика: саме він
#: входить у JA3. Статичні RSA-набори Chrome шле теж, але ми їх свідомо не
#: беремо — вони без forward secrecy.
BROWSER_CIPHERS = (
    "ECDHE-ECDSA-AES128-GCM-SHA256:"
    "ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-ECDSA-AES256-GCM-SHA384:"
    "ECDHE-RSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:"
    "ECDHE-RSA-CHACHA20-POLY1305"
)

#: Заголовки, з якими ходить справжній браузер. UA задається окремо (з конфігу),
#: бо його міняють, а решта — сталий фон, без якого набір заголовків виглядає
#: як у скрапера навіть при правильному UA.
BROWSER_HEADERS: dict[str, str] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


class NoAlpnSSLContext(ssl.SSLContext):
    """`ssl.SSLContext`, у якого `set_alpn_protocols()` нічого не робить.

    Підклас, а не патч екземпляра, — щоб намір було видно в трасуванні й у
    типах: `isinstance(ctx, NoAlpnSSLContext)` перевіряється тестом.
    """

    #: Що саме ми проігнорували. Потрібне для тестів і діагностики: якщо
    #: httpcore колись перестане виставляти ALPN, поле лишиться порожнім.
    ignored_alpn_protocols: tuple[str, ...] = ()

    def set_alpn_protocols(self, alpn_protocols: Iterable[str]) -> None:
        """Проковтнути ALPN — саме через нього приходить 403."""
        self.ignored_alpn_protocols = tuple(alpn_protocols)
        logger.debug("ALPN %s проігноровано", self.ignored_alpn_protocols)


def build_ssl_context() -> NoAlpnSSLContext:
    """TLS-контекст для зовнішніх запитів: без ALPN, з browser-подібними шифрами."""
    context = NoAlpnSSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # `PROTOCOL_TLS_CLIENT` вмикає обидва прапорці сам; лишаємо явно, щоб
    # випадкове послаблення було помітним у diff-і.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.set_ciphers(BROWSER_CIPHERS)
    context.load_verify_locations(cafile=certifi.where())
    return context
