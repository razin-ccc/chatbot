"""Add conversation summary state, document parent chunks, and case-insensitive user email index

Revision ID: f1a2b3c4d5e6
Revises: e2f4a6b8c0d1
Create Date: 2026-12-31 23:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "e2f4a6b8c0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add conversation summary columns, document_parent_chunks table, and lower(email) unique index."""
    op.add_column(
        "conversations",
        sa.Column("context_summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "conversations",
        sa.Column(
            "summarized_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    op.create_table(
        "document_parent_chunks",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("parent_id", sa.String(length=128), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id", "parent_id", name="uq_document_parent_chunk"
        ),
    )
    op.create_index(
        op.f("ix_document_parent_chunks_document_id"),
        "document_parent_chunks",
        ["document_id"],
        unique=False,
    )

    op.create_index(
        "ix_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
    )


def downgrade() -> None:
    """Revert conversation summary columns, document_parent_chunks table, and lower(email) index."""
    op.drop_index("ix_users_email_lower", table_name="users")
    op.drop_index(
        op.f("ix_document_parent_chunks_document_id"),
        table_name="document_parent_chunks",
    )
    op.drop_table("document_parent_chunks")
    op.drop_column("conversations", "summarized_count")
    op.drop_column("conversations", "context_summary")
