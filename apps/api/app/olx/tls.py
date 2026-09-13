"""TLS-контекст, який не ріже WAF CloudFront.

Розвідка (`docs/olx-api/README.md`, §2.1) встановила, що olx.ua віддає 403 на
HTTP/2 і 200 на HTTP/1.1, і зробила з цього висновок, що `httpx` у режимі за
замовчуванням працюватиме. **Це не так** — перевірено наживо під час цієї
задачі (13.08.2026, український IP, той самий URL `/api/v1/offers/?limit=1`):

| Клієнт | ALPN у ClientHello | User-Agent | Відповідь |
|---|---|---|---|
| `urllib` (розвідка) | немає | Chrome | **200** |
| `curl --http1.1` | `http/1.1` | curl | **200** |
| `http.client` + `create_default_context()` | немає | Chrome | **200** |
| `http.client` + `set_alpn_protocols(["http/1.1"])` | `http/1.1` | Chrome | **403** |
| `httpx` як є (будь-які заголовки) | `http/1.1` | будь-який | **403** |
| `httpx` + контекст без ALPN | немає | `python-httpx/0.28.1` | **403** |
| `httpx` + контекст без ALPN | немає | Chrome | **200** |

Тобто спрацьовують **два незалежні** правила WAF:

1. **ALPN-розширення в TLS ClientHello разом із TLS-фінгерпринтом Python.**
   Саме тут ховалася «HTTP/2-детекція» з розвідки: httpx (точніше httpcore)
   виставляє `set_alpn_protocols(["http/1.1"])` на **кожному** з'єднанні, і
   цього достатньо для 403 — навіть коли HTTP/2 вимкнений і пакета `h2`
   в середовищі взагалі немає. У curl ALPN є теж, але його ClientHello
   інший — фінгерпринт (JA3/JA4) рахується по всьому набору розширень.
2. **User-Agent, який зізнається, що він бібліотека** (`python-httpx/...`).
   Реалістичний UA обов'язковий — це вже не «дешева перестраховка», як
   вважала розвідка, а умова роботи.

**І третє правило — сам набір шифрів.** Прибрати ALPN виявилося достатньо на
macOS (OpenSSL 3.6), але **не** в контейнері `python:3.12-slim-bookworm`
(OpenSSL 3.0): там 403 отримує навіть stdlib-ний `http.client` із дефолтним
контекстом. Різниця — у ClientHello: OpenSSL 3.5+ шле постквантову групу
`X25519MLKEM768`, як сучасний Chrome, а 3.0 — ні, і його «голий» ClientHello
збігається з класичним фінгерпринтом Python-скрапера.

| Контекст (без ALPN, Chrome UA) | macOS, OpenSSL 3.6 | контейнер, OpenSSL 3.0 |
|---|---|---|
| дефолтний | 200 | **403** |
| `maximum_version = TLSv1_2` | — | 200 |
| `OP_NO_TICKET` (без сесійних тікетів) | — | 200 |
| набір шифрів у порядку Chrome | **200** | **200** |

Тобто WAF тримає в блоклисті конкретний фінгерпринт, і будь-яка змістовна
зміна ClientHello з-під нього виводить. З перевірених варіантів обрано набір
шифрів: він не жертвує ні версією TLS, ні відновленням сесій, і водночас це
єдина зміна, яка **робить нас схожими на браузер**, а не просто «іншими».

Звідси й цей модуль: він дає `ssl.SSLContext` без ALPN і з browser-подібним
набором шифрів. Перехопити ALPN деінде неможливо — httpcore виставляє його сам,
уже після того, як контекст переданий у httpx.

⚠️ Це підпірка під чуже правило WAF, а не «правильне налаштування TLS».
Перевірити її можна лише живим запитом: `make test-live`. Якщо колись почнеться
403 на порожньому місці — починати діагностику саме звідси.

⚠️ **І це єдине місце в клієнтах, де межа «403 не обходимо» вже зсунута** — саме
тому воно назване вголос у §12.1 `docs/competitors.md`. Модуль підганяє
TLS-відбиток, і не більше: ні challenge, ні проксі, ні підміни `User-Agent`, ні
headless. Розширювати його в той бік не треба — для цього з 13.09.2026 є М12,
окремий сервіс обходу антибот-перевірки (§2.6 `docs/roadmap.md`).
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import Iterable

import certifi

logger = logging.getLogger(__name__)

#: Набір шифрів TLS 1.2 у тому порядку, в якому їх шле Chrome. Порядок — не
#: косметика: саме він входить у фінгерпринт (JA3), і саме він виводить нас
#: з-під правила WAF (див. докстрінг модуля).
#:
#: Chrome шле ще й статичні RSA-набори (`AES128-GCM-SHA256`, `AES128-SHA`) —
#: ми їх свідомо **не** беремо: вони без forward secrecy, а CloudFront однаково
#: домовляється на TLS 1.3. Тобто ми схожі на браузер рівно настільки,
#: наскільки це не коштує безпеки.
#:
#: На TLS 1.3 цей рядок не впливає (його набори налаштовуються окремо і завжди
#: увімкнені) — але в ClientHello вони перелічені разом, тому фінгерпринт
#: змінюється однаково.
BROWSER_CIPHERS = (
    "ECDHE-ECDSA-AES128-GCM-SHA256:"
    "ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-ECDSA-AES256-GCM-SHA384:"
    "ECDHE-RSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:"
    "ECDHE-RSA-CHACHA20-POLY1305"
)


class NoAlpnSSLContext(ssl.SSLContext):
    """`ssl.SSLContext`, у якого `set_alpn_protocols()` нічого не робить.

    Підклас, а не патч екземпляра, — щоб намір було видно в трасуванні й у
    типах: `isinstance(ctx, NoAlpnSSLContext)` перевіряється тестом.
    """

    #: Що саме ми проігнорували. Потрібне лише для тестів і діагностики:
    #: якщо httpcore колись перестане виставляти ALPN, поле лишиться порожнім.
    ignored_alpn_protocols: tuple[str, ...] = ()

    def set_alpn_protocols(self, alpn_protocols: Iterable[str]) -> None:
        """Проковтнути ALPN: саме через нього CloudFront віддає 403."""
        self.ignored_alpn_protocols = tuple(alpn_protocols)
        logger.debug(
            "ALPN %s проігноровано — інакше OLX відповість 403", self.ignored_alpn_protocols
        )


def build_ssl_context() -> NoAlpnSSLContext:
    """TLS-контекст для запитів у OLX: без ALPN і з browser-подібними шифрами.

    Перевірка сертифікатів **лишається увімкненою** — обходимо ми фінгерпринт,
    а не безпеку. Кореневі сертифікати беремо з `certifi`: це той самий набір,
    яким httpx користується за замовчуванням.
    """
    context = NoAlpnSSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # `PROTOCOL_TLS_CLIENT` вмикає обидва прапорці сам; лишаємо явно, щоб
    # випадкове послаблення було помітним у diff-і.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.set_ciphers(BROWSER_CIPHERS)
    context.load_verify_locations(cafile=certifi.where())
    return context
