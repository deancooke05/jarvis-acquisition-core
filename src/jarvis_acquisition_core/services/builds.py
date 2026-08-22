from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import BuildRequirementRecord, ListingRecord, OwnedComponentRecord


def build_progress(session: Session, profile_id: str) -> dict[str, Any]:
    requirements = session.scalars(
        select(BuildRequirementRecord)
        .where(BuildRequirementRecord.profile_id == profile_id)
        .order_by(BuildRequirementRecord.priority.desc())
    ).all()
    if not requirements:
        raise LookupError("Build profile has no configured requirements")

    remaining_low = Decimal("0")
    remaining_high = Decimal("0")
    committed_low = Decimal("0")
    committed_high = Decimal("0")
    estimated_owned = 0
    rows: list[dict[str, Any]] = []
    for requirement in requirements:
        owned = session.scalar(
            select(OwnedComponentRecord)
            .where(OwnedComponentRecord.build_requirement_id == requirement.id)
            .order_by(OwnedComponentRecord.purchased_at.desc())
            .limit(1)
        )
        best = (
            session.get(ListingRecord, requirement.best_listing_id)
            if requirement.best_listing_id
            else None
        )
        if requirement.status == "OWNED":
            if owned and owned.purchase_cost is not None:
                committed_low += owned.purchase_cost
                committed_high += owned.purchase_cost
            else:
                committed_low += requirement.estimated_cost_low or Decimal("0")
                committed_high += requirement.estimated_cost_high or Decimal("0")
                estimated_owned += 1
        elif requirement.status == "REQUIRED":
            remaining_low += (
                best.landed_cost_low
                if best and best.landed_cost_low is not None
                else requirement.estimated_cost_low or Decimal("0")
            )
            remaining_high += (
                best.landed_cost_high
                if best and best.landed_cost_high is not None
                else requirement.estimated_cost_high or Decimal("0")
            )
        rows.append(
            {
                "category": requirement.category,
                "status": requirement.status,
                "priority": requirement.priority,
                "acquisition_profile_id": requirement.acquisition_profile_id,
                "minimum_specification": requirement.minimum_specification,
                "estimated_cost_low": requirement.estimated_cost_low,
                "estimated_cost_high": requirement.estimated_cost_high,
                "best_listing_id": requirement.best_listing_id,
                "best_landed_cost_low": best.landed_cost_low if best else None,
                "best_landed_cost_high": best.landed_cost_high if best else None,
                "owned_component_id": owned.id if owned else None,
                "purchase_cost": owned.purchase_cost if owned else None,
            }
        )
    return {
        "profile_id": profile_id,
        "requirements": rows,
        "owned_count": sum(row["status"] == "OWNED" for row in rows),
        "required_remaining_count": sum(row["status"] == "REQUIRED" for row in rows),
        "committed_cost_low": committed_low,
        "committed_cost_high": committed_high,
        "estimated_remaining_cost_low": remaining_low,
        "estimated_remaining_cost_high": remaining_high,
        "estimated_phase1_total_low": committed_low + remaining_low,
        "estimated_phase1_total_high": committed_high + remaining_high,
        "owned_costs_using_estimates": estimated_owned,
        "note": "Optional and deferred requirements are listed but excluded from Phase-1 remaining totals.",
    }
