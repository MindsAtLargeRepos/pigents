from __future__ import annotations

from collections.abc import AsyncGenerator
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


def _parse_dsn(dsn: str) -> tuple[str, dict[str, bool]]:
    """Extract sslmode from DSN query string and convert to asyncpg connect_args.

    SQLAlchemy passes DSN query params as kwargs to asyncpg.connect(), which does
    not accept sslmode as a keyword argument. env.py already does this translation
    for migrations; this keeps the runtime engine consistent.
    """
    parsed = urlparse(dsn)
    params = parse_qs(parsed.query)
    sslmode = params.pop("sslmode", ["disable"])[0]
    ssl = sslmode not in ("disable", "allow")
    new_query = urlencode({k: v[0] for k, v in params.items()})
    return urlunparse(parsed._replace(query=new_query)), {"ssl": ssl}


def build_engine(dsn: str, pool_size: int = 5, max_overflow: int = 5):  # type: ignore[no-untyped-def]
    url, connect_args = _parse_dsn(dsn)
    return create_async_engine(
        url, pool_size=pool_size, max_overflow=max_overflow, echo=False,
        connect_args=connect_args,
    )


def build_session_factory(engine) -> async_sessionmaker[AsyncSession]:  # type: ignore[no-untyped-def]
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as session:
        yield session
