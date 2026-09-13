"""Підставний сервер: справжній HTTP на локальному порту, який рахує звернення.

Навіщо справжній, а не мок транспорту. §2.6 п. 5 вимагає тест, який падає, коли
сервіс ходить назовні **частіше за поріг**, а задача #934 додає: «проти
підставного сервера, а не проти bidfax», і «перевіряти інтервали між запитами».
Мок `Transport` цього не перевіряє за побудовою — він показує, що ми правильно
викликали власний код, і мовчки прийняв би будь-яку помилку рівнем нижче
(наприклад, обхід черги всередині `HttpxTransport`). Сервер нижче бачить рівно
те, що бачить чужий сайт: скільки насправді прийшло запитів і з якими паузами.

Реалізація — `http.server` зі стандартної бібліотеки в окремому потоці. Не
`uvicorn` і не другий FastAPI: тут потрібні тридцять рядків, які точно
проставляють час, а не фреймворк.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Self


@dataclass
class Journal:
    """Що саме сервер побачив. Спільний між потоками, тому під локом."""

    #: Моменти (`time.monotonic`) кожного звернення, у порядку надходження.
    hits: list[float] = field(default_factory=list)
    #: Шляхи звернень — щоб тест бачив, що ходили саме туди, куди думав.
    paths: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, path: str) -> int:
        with self.lock:
            self.hits.append(time.monotonic())
            self.paths.append(path)
            return len(self.hits)

    @property
    def count(self) -> int:
        with self.lock:
            return len(self.hits)

    def gaps(self) -> list[float]:
        """Паузи між сусідніми зверненнями — те, заради чого все це й є."""
        with self.lock:
            # `strict=` тут не можна: списки за побудовою різної довжини.
            return [b - a for a, b in zip(self.hits, self.hits[1:])]  # noqa: B905


class _Handler(BaseHTTPRequestHandler):
    journal: Journal
    #: Статус, який віддавати. `503` дозволяє перевірити бекоф і ретраї.
    status: int = 200
    #: Скільки перших звернень віддати `status`, далі — 200. `0` — завжди.
    fail_first: int = 0

    def do_GET(self) -> None:  # ім'я методу диктує BaseHTTPRequestHandler
        number = self.journal.record(self.path)
        status = self.status if (self.fail_first == 0 or number <= self.fail_first) else 200
        body = f"<html><body>hit {number} {self.path}</body></html>".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Мовчки: інакше кожен запит сипле в stderr прогону."""


class Stand:
    """Підставний сервер як контекстний менеджер.

    ```python
    with Stand() as stand:
        ...  # stand.url("/lot/1"), stand.journal.count, stand.journal.gaps()
    ```
    """

    def __init__(self, *, status: int = 200, fail_first: int = 0) -> None:
        self.journal = Journal()
        handler = type(
            "BoundHandler",
            (_Handler,),
            {"journal": self.journal, "status": status, "fail_first": fail_first},
        )
        # Порт 0 — хай ядро дасть вільний: два тести поспіль не мають воювати
        # за один номер, а зайняті порти в цьому середовищі — звичайна справа.
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def url(self, path: str = "/") -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
