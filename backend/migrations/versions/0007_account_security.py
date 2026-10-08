"""Email confirmation, password reset and session versioning (docs/ACCOUNTS.md).

Accounts that already exist keep working: those with an email are marked as confirmed at their
creation time (they were created by an administrator or before confirmation existed) and every
account starts at session epoch 0, the value carried by sessions issued before this migration.
Downgrade removes exactly what upgrade added.
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_account_security"
down_revision = "0006_accounts_quotas"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users") as users:
        users.add_column(sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
        users.add_column(sa.Column("session_epoch", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE users SET email_verified_at = created_at WHERE email IS NOT NULL")
    op.create_table(
        "account_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("new_email", sa.String(320), nullable=True),
        sa.Column("session_epoch", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("purpose IN ('verify_email', 'reset_password', 'change_email')",
                           name="ck_account_tokens_purpose"),
        sa.UniqueConstraint("token_hash", name="uq_account_tokens_token_hash"),
    )
    op.create_index("ix_account_tokens_user_purpose", "account_tokens", ["user_id", "purpose"])


def downgrade():
    op.drop_index("ix_account_tokens_user_purpose", table_name="account_tokens")
    op.drop_table("account_tokens")
    with op.batch_alter_table("users") as users:
        users.drop_column("session_epoch")
        users.drop_column("email_verified_at")
