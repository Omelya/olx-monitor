#!/usr/bin/env python
"""Згенерувати пару ключів VAPID для web-push.

```bash
make vapid-keys                    # у контейнері; друкує два рядки для .env
uv run python scripts/generate_vapid_keys.py
```

Друкує рівно те, що треба вставити в `.env`:

```
VAPID_PUBLIC_KEY=BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnRy1uEkOMe4KosMFVBn_hLoTBXfLcJfE
VAPID_PRIVATE_KEY=8y0FDPWvIiFOBBjhZDVSCVOTU1CzS3ycE0AjEuGSDlU
```

⚠️ **Пара — одна на застосунок, і міняти її після запуску не можна.** Браузер
запам'ятовує публічний ключ у момент підписки; із новим ключем push-сервіс
віддає 403 на кожну стару підписку, і людям доводиться підписуватися заново.
Тому ключі й генерує людина один раз, а не застосунок на старті.

Приватний ключ — це справжній секрет: хто його має, той може слати push усім
підписникам сервісу. У репозиторії йому не місце (`.env` в `.gitignore`).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.webpush import generate_keys  # noqa: E402


def main() -> int:
    public, private = generate_keys()
    print(f"VAPID_PUBLIC_KEY={public}")
    print(f"VAPID_PRIVATE_KEY={private}")
    print(
        "\n# Скопіюй обидва рядки в .env і перезапусти api/worker "
        "(docker compose up -d api worker beat).\n"
        "# Пара одна на застосунок: заміна ключів ламає всі наявні підписки.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
