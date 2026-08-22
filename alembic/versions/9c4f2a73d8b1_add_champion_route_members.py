"""add persisted champion route members

Revision ID: 9c4f2a73d8b1
Revises: 5f3fd20df338
Create Date: 2026-08-22 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9c4f2a73d8b1"
down_revision: str | None = "5f3fd20df338"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "champion_route_members",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("champion_id", sa.String(length=36), nullable=False),
        sa.Column("listing_id", sa.String(length=36), nullable=False),
        sa.Column("score_id", sa.String(length=36), nullable=False),
        sa.Column("source_profile_id", sa.String(length=100), nullable=False),
        sa.Column("roles", sa.JSON(), nullable=False),
        sa.Column("landed_cost_low", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("landed_cost_high", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("risk_score", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["champion_id"], ["champions.id"]),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.ForeignKeyConstraint(["score_id"], ["candidate_scores.id"]),
        sa.ForeignKeyConstraint(["source_profile_id"], ["search_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("champion_id", "listing_id", name="uq_champion_route_listing"),
    )
    op.create_index(
        op.f("ix_champion_route_members_champion_id"),
        "champion_route_members",
        ["champion_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_champion_route_members_listing_id"),
        "champion_route_members",
        ["listing_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_champion_route_members_source_profile_id"),
        "champion_route_members",
        ["source_profile_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_champion_route_members_source_profile_id"),
        table_name="champion_route_members",
    )
    op.drop_index(
        op.f("ix_champion_route_members_listing_id"),
        table_name="champion_route_members",
    )
    op.drop_index(
        op.f("ix_champion_route_members_champion_id"),
        table_name="champion_route_members",
    )
    op.drop_table("champion_route_members")
