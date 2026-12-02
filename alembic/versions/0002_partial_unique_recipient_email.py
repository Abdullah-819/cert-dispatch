"""unique email per campaign, ignoring invalid rows

Revision ID: 0002
Revises: 0001
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WHERE = sa.text("status != 'invalid'")


def upgrade() -> None:
    with op.batch_alter_table("recipients") as batch:
        batch.drop_constraint("uq_recipient_campaign_email", type_="unique")
    op.create_index(
        "uq_recipient_campaign_email",
        "recipients",
        ["campaign_id", "email"],
        unique=True,
        sqlite_where=WHERE,
        postgresql_where=WHERE,
    )


def downgrade() -> None:
    op.drop_index("uq_recipient_campaign_email", table_name="recipients")
    with op.batch_alter_table("recipients") as batch:
        batch.create_unique_constraint("uq_recipient_campaign_email", ["campaign_id", "email"])
