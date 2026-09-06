#!/usr/bin/env python
"""Виставити користувачеві роль напряму в БД.

```bash
make admin-grant email=me@example.com role=superadmin
docker compose exec api python scripts/grant_role.py me@example.com superadmin
```

Друкує, що саме змінилося:

```
me@example.com: user → superadmin
```

🔴 **Цей скрипт навмисно обходить правила `app/services/roles.py`** — і саме
для того й існує. Ті правила вимагають, щоб діяч був суперадміном, а скрипт
потрібен рівно тоді, коли **суперадмінів у базі ще нуль**: першого нема кому
призначити зсередини продукту. Курка й яйце розв'язується тут, поза HTTP,
рівно як і в решти сервісів — правкою в базі, тільки з перевіркою email і
словника ролей замість голого `UPDATE`.

Заборони «не собі» й «не останнього суперадміна» він теж не застосовує, і це
не недогляд: обидві стережуть межу **всередині** продукту (щоб адміністратор
не позбавив сервіс керування одним кліком в адмінці). Той, хто дістався до
`docker compose exec` на цій машині, і так має повний доступ до бази — від
нього ці правила нічого не захищають, а от відновити доступ після невдалої
зміни ролі саме цим скриптом і доводиться. Тому: **єдиний спосіб отримати
`superadmin`, коли жодного немає, і єдиний спосіб повернути його, коли всіх
випадково розжалували.**

Робота йде через ту саму сесію, що й у застосунку (`app/core/db.py`), а не
власним з'єднанням: параметри пулу, пояс сесії (`CONNECT_ARGS`) і адреса бази
мають бути тими самими, що в проді, — інакше скрипт полагодить не ту базу або
не так, як це зробив би сервіс.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.core.db import dispose_engine, session_factory
from app.core.errors import APIError
from app.models import User
from app.models.user import Role
from app.services.roles import parse_role


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Виставити користувачеві роль (user / moderator / superadmin).",
        epilog="Приклад: python scripts/grant_role.py me@example.com superadmin",
    )
    parser.add_argument("email", help="Email користувача (регістр і пробіли не важливі)")
    parser.add_argument(
        "role",
        help=f"Нова роль: {', '.join(role.value for role in Role)}",
    )
    return parser


async def grant(email: str, role: Role) -> str:
    """Виставити роль і повернути рядок звіту. Кидає `LookupError`, якщо email невідомий.

    Email нормалізується так само, як при реєстрації (`lower()` + `strip()`):
    у колонці лежить нормалізована форма, і пошук за тим, що людина набрала в
    терміналі, без цього просто не знайшов би нікого — з повідомленням «такого
    користувача немає», яке було б неправдою.
    """
    normalized = email.strip().lower()
    async with session_factory() as session:
        user = await session.scalar(select(User).where(User.email == normalized))
        if user is None:
            raise LookupError(f"Користувача з email {normalized!r} у базі немає")

        previous = user.role
        user.role = role.value
        await session.commit()

    return f"{normalized}: {previous} → {role.value}"


async def _main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        # Роль розбирається **до** походу в базу: помилка в слові «superadmin»
        # має коштувати повідомлення, а не з'єднання й пошуку користувача.
        role = parse_role(args.role)
        print(await grant(args.email, role))
    except APIError as exc:
        # Доменні винятки сервісу несуть готовий український текст — HTTP-код у
        # них тут просто не використовується. Це та сама помилка, яку побачив
        # би користувач майбутнього ендпоінта, і повторювати її формулювання
        # другим рядком у скрипті означало б завести другу правду.
        print(f"Помилка: {exc.message}", file=sys.stderr)
        return 2
    except LookupError as exc:
        print(f"Помилка: {exc}", file=sys.stderr)
        return 2
    finally:
        # Пул треба закрити явно: без цього asyncio на виході лається на
        # незакриті з'єднання, і корисний вивід тоне в трейсбеку.
        await dispose_engine()
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
