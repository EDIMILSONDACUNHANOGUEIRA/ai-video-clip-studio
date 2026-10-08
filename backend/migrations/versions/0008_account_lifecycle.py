"""Consent to the terms and account deletion requests (docs/ACCOUNTS.md, LGPD).

Existing rows are untouched (no consent recorded, no deletion requested). Downgrade removes exactly
what upgrade added.
"""

import sqlalchemy as sa
from alembic import op

revision = "0008_account_lifecycle"
down_revision = "0007_account_security"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users") as users:
        users.add_column(sa.Column("terms_version", sa.String(20), nullable=True))
        users.add_column(sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True))
        users.add_column(sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    with op.batch_alter_table("users") as users:
        users.drop_column("deletion_requested_at")
        users.drop_column("terms_accepted_at")
        users.drop_column("terms_version")
