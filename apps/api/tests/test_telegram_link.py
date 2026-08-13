"""Друга половина прив'язки: `/start <token>` у боті.

Тут немає ні access-токена, ні `user_id` — єдиний доказ, хто ти, це
одноразовий код. Тому найважливіші тести цього файлу про те, чого зробити
**не можна**: прив'язатися простроченим кодом, використати код двічі й
перехопити чужий чат.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import ChannelType, NotificationChannel, TelegramAccount, User
from app.services.channels import ChannelService
from app.services.telegram_link import LinkResult, LinkStatus, link_telegram_chat
from app.telegram.handlers import _reply_text

CHAT_ID = 777001


async def make_user(session: AsyncSession, email: str) -> User:
    user = User(email=email, password_hash="argon2id$fake")
    session.add(user)
    await session.commit()
    return user


async def issue_token(session: AsyncSession, user: User) -> str:
    return (await ChannelService(session).issue_telegram_link_token(user.id)).token


# ────────────────────────────── успішний шлях ──────────────────────────────


async def test_start_with_token_links_the_chat(db_session: AsyncSession) -> None:
    """Код гасне, `chat_id` записується, канал `telegram` вмикається."""
    user = await make_user(db_session, "start@example.com")
    token = await issue_token(db_session, user)

    result = await link_telegram_chat(db_session, token=token, chat_id=CHAT_ID, username="@vlad")

    assert result.status is LinkStatus.LINKED
    assert result.email == "start@example.com"
    account = (await db_session.scalars(select(TelegramAccount))).one()
    assert account.telegram_chat_id == CHAT_ID
    # «@» у колонці не зберігаємо: у Telegram username завжди без нього.
    assert account.telegram_username == "vlad"
    assert account.linked_at is not None
    assert account.link_token is None
    assert account.link_token_expires_at is None
    channel = (await db_session.scalars(select(NotificationChannel))).one()
    assert channel.type is ChannelType.TELEGRAM
    assert channel.is_active is True
    assert channel.config == {"telegram_account_id": account.id, "chat_id": CHAT_ID}


async def test_link_without_username_is_fine(db_session: AsyncSession) -> None:
    """У Telegram можна жити без @username — прив'язці це не заважає."""
    user = await make_user(db_session, "anon@example.com")
    token = await issue_token(db_session, user)

    result = await link_telegram_chat(db_session, token=token, chat_id=CHAT_ID, username=None)

    assert result.ok
    account = (await db_session.scalars(select(TelegramAccount))).one()
    assert account.telegram_username is None


# ─────────────────────────────── відмови ───────────────────────────────


async def test_unknown_token_links_nothing(db_session: AsyncSession) -> None:
    await make_user(db_session, "unknown@example.com")

    result = await link_telegram_chat(db_session, token="ніколи-не-існував", chat_id=CHAT_ID)

    assert result.status is LinkStatus.UNKNOWN
    assert await db_session.scalar(select(func.count()).select_from(NotificationChannel)) == 0


async def test_empty_token_links_nothing(db_session: AsyncSession) -> None:
    """`/start` без коду не має випадково прив'язати перше-ліпше запрошення."""
    user = await make_user(db_session, "empty@example.com")
    await issue_token(db_session, user)

    result = await link_telegram_chat(db_session, token="   ", chat_id=CHAT_ID)

    assert result.status is LinkStatus.UNKNOWN
    assert await db_session.scalar(select(func.count()).select_from(NotificationChannel)) == 0


async def test_expired_token_is_refused_and_cleaned_up(db_session: AsyncSession) -> None:
    """Прострочене запрошення не прив'язує й не лишається в базі."""
    user = await make_user(db_session, "expired@example.com")
    token = await issue_token(db_session, user)
    invitation = (await db_session.scalars(select(TelegramAccount))).one()
    invitation.link_token_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    result = await link_telegram_chat(db_session, token=token, chat_id=CHAT_ID)

    assert result.status is LinkStatus.EXPIRED
    assert await db_session.scalar(select(func.count()).select_from(TelegramAccount)) == 0
    assert await db_session.scalar(select(func.count()).select_from(NotificationChannel)) == 0


async def test_token_works_exactly_once(db_session: AsyncSession) -> None:
    """Повторне натискання того самого посилання нічого не змінює."""
    user = await make_user(db_session, "once@example.com")
    token = await issue_token(db_session, user)
    assert (await link_telegram_chat(db_session, token=token, chat_id=CHAT_ID)).ok

    second = await link_telegram_chat(db_session, token=token, chat_id=999999)

    assert second.status is LinkStatus.UNKNOWN
    account = (await db_session.scalars(select(TelegramAccount))).one()
    assert account.telegram_chat_id == CHAT_ID


async def test_chat_of_another_user_is_not_hijacked(db_session: AsyncSession) -> None:
    """Один Telegram не може отримувати сповіщення двох різних акаунтів."""
    owner = await make_user(db_session, "owner@example.com")
    await link_telegram_chat(
        db_session, token=await issue_token(db_session, owner), chat_id=CHAT_ID
    )
    stranger = await make_user(db_session, "stranger@example.com")
    stranger_token = await issue_token(db_session, stranger)

    result = await link_telegram_chat(db_session, token=stranger_token, chat_id=CHAT_ID)

    assert result.status is LinkStatus.TAKEN
    account = (
        await db_session.scalars(
            select(TelegramAccount).where(TelegramAccount.telegram_chat_id == CHAT_ID)
        )
    ).one()
    assert account.user_id == owner.id
    channels = list(await db_session.scalars(select(NotificationChannel)))
    assert [channel.user_id for channel in channels] == [owner.id]


# ─────────────────────────── повторна прив'язка ───────────────────────────


async def test_relinking_the_same_chat_does_not_duplicate_rows(
    db_session: AsyncSession,
) -> None:
    """Той самий користувач, той самий чат — один акаунт і один канал."""
    user = await make_user(db_session, "again@example.com")
    await link_telegram_chat(db_session, token=await issue_token(db_session, user), chat_id=CHAT_ID)

    result = await link_telegram_chat(
        db_session, token=await issue_token(db_session, user), chat_id=CHAT_ID, username="new"
    )

    assert result.ok
    account = (await db_session.scalars(select(TelegramAccount))).one()
    assert account.telegram_username == "new"
    channel = (await db_session.scalars(select(NotificationChannel))).one()
    assert channel.is_active is True


async def test_relinking_switches_a_disabled_channel_back_on(
    db_session: AsyncSession,
) -> None:
    """Канал вимкнувся через блокування бота — повторна прив'язка його вмикає."""
    user = await make_user(db_session, "revive@example.com")
    await link_telegram_chat(db_session, token=await issue_token(db_session, user), chat_id=CHAT_ID)
    channel = (await db_session.scalars(select(NotificationChannel))).one()
    channel.is_active = False
    await db_session.commit()

    await link_telegram_chat(db_session, token=await issue_token(db_session, user), chat_id=CHAT_ID)

    await db_session.refresh(channel)
    assert channel.is_active is True


def test_every_outcome_has_a_human_reply() -> None:
    """У бота має бути текст на кожен наслідок — і на новий теж.

    `_REPLIES` — це словник за статусом: додати значення в `LinkStatus` і
    забути про відповідь означає KeyError у живому боті, а не мовчання.
    """
    for status in LinkStatus:
        reply = _reply_text(LinkResult(status=status, email="me@example.com"))
        assert reply.strip()

    assert "me@example.com" in _reply_text(
        LinkResult(status=LinkStatus.LINKED, email="me@example.com")
    )


async def test_issued_token_has_a_short_life(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "ttl@example.com")

    link = await ChannelService(db_session).issue_telegram_link_token(user.id)

    assert link.expires_at > datetime.now(UTC)
    assert link.expires_at <= datetime.now(UTC) + timedelta(
        seconds=settings.telegram_link_token_ttl_seconds + 5
    )
    # Код має бути придатним для `?start=` у deep link: лише [A-Za-z0-9_-].
    assert link.token.replace("_", "").replace("-", "").isalnum()
    assert len(link.token) <= 64
