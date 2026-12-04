"""add api token scopes

Revision ID: b7e2a91c4d8f
Revises: a136609cde0f
Create Date: 2026-12-05 06:30:00.000000

"""

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "b7e2a91c4d8f"
down_revision: str | None = "a136609cde0f"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade():
    # NULL/empty scopes mean an unscoped legacy token with the owner's full
    # permissions, so existing rows need no backfill.
    with op.batch_alter_table("long_live_tokens", schema=None) as batch_op:
        batch_op.add_column(sa.Column("scopes", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("long_live_tokens", schema=None) as batch_op:
        batch_op.drop_column("scopes")
