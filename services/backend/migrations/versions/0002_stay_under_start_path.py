"""sources.stay_under_start_path

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10 09:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing sources keep crawling the whole host.
    op.add_column(
        'sources',
        sa.Column('stay_under_start_path', sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column('sources', 'stay_under_start_path')
