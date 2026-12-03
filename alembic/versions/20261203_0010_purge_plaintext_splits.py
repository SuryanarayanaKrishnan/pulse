"""purge the old plain-text split and household rows (surya, 2026-12-03)

The /splits and /households routes were removed in 0009's release: couple mode and shared split groups now
go through the end-to-end encrypted share relay. Nothing reads these rows any more, and they hold names,
phone numbers and amounts in readable form, so they are deleted. The tables stay (empty) for now.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Children first: shares and settlements point at members with ON DELETE RESTRICT.
TABLES = (
    "split_shares",
    "settlements",
    "split_expenses",
    "split_members",
    "split_groups",
    "household_members",
    "households",
)


def upgrade() -> None:
    for t in TABLES:
        op.execute(f"DELETE FROM {t}")  # noqa: S608 - fixed table names


def downgrade() -> None:
    # Deleted data cannot be restored.
    pass
