import re
from collections.abc import AsyncGenerator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession


def to_asyncpg_url(database_url: str) -> str:
    """Select the asyncpg driver whichever PostgreSQL URL scheme the host provides."""
    return re.sub(r"^postgres(ql)?(\+\w+)?://", "postgresql+asyncpg://", database_url)


async def get_db(request: Request) -> AsyncGenerator[AsyncSession, None]:
    async with request.app.db_client() as session:
        yield session
