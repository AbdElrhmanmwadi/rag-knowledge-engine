"""hash refresh tokens and lower-case emails

Revision ID: c7d1e5f9a2b4
Revises: b8d2f1a4c6e0
Create Date: 2026-12-27 00:00:00.000000

Refresh tokens are now stored as SHA-256 digests. Existing rows are hashed in place, so
nobody is signed out by the upgrade. Emails are lower-cased except where two accounts
already differ only by case; those are left for manual review.
"""
from typing import Sequence, Union

from alembic import op


revision: str = "c7d1e5f9a2b4"
down_revision: Union[str, None] = "b8d2f1a4c6e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE refresh_tokens "
        "SET token = encode(sha256(convert_to(token, 'UTF8')), 'hex')"
    )
    op.execute(
        "UPDATE users AS u SET email = lower(u.email) "
        "WHERE u.email <> lower(u.email) AND NOT EXISTS ("
        "SELECT 1 FROM users AS other "
        "WHERE other.id <> u.id AND lower(other.email) = lower(u.email))"
    )


def downgrade() -> None:
    # Digests cannot be turned back into tokens; users simply sign in again.
    op.execute("DELETE FROM refresh_tokens")
