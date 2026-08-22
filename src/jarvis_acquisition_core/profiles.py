from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import BuildRequirementRecord, SearchProfileRecord, SearchQueryRecord
from .schemas import SearchProfile


class ProfileError(ValueError):
    pass


def validate_ai_query_suggestion(profile: SearchProfile, value: str) -> str | None:
    query = " ".join(value.split())
    if (
        not 3 <= len(query) <= 200
        or "http://" in query.casefold()
        or "https://" in query.casefold()
    ):
        return None
    query_tokens = set(re.findall(r"[a-z0-9]{3,}", query.casefold()))
    anchors = " ".join(
        [
            profile.category,
            profile.objective,
            *profile.required_capabilities,
            *profile.preferred_capabilities,
            *profile.synonyms,
            *profile.aliases,
            *profile.known_compatible,
            *(text for _, text in profile.iter_queries()),
        ]
    )
    anchor_tokens = set(re.findall(r"[a-z0-9]{3,}", anchors.casefold()))
    return query if query_tokens & anchor_tokens else None


def load_profiles(directory: Path) -> dict[str, SearchProfile]:
    if not directory.exists():
        raise ProfileError(f"Profile directory does not exist: {directory}")
    loaded: dict[str, SearchProfile] = {}
    for path in sorted(directory.glob("*.y*ml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        items = document.get("profiles", []) if isinstance(document, dict) else document
        if not isinstance(items, list):
            raise ProfileError(f"{path} must contain a list or a profiles list")
        for item in items:
            profile = SearchProfile.model_validate(item)
            if profile.id in loaded:
                raise ProfileError(f"Duplicate profile id {profile.id}")
            loaded[profile.id] = profile
    if not loaded:
        raise ProfileError("No profiles were found")
    return loaded


def profile_hash(profile: SearchProfile) -> str:
    payload = json.dumps(profile.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def sync_profiles(session: Session, profiles: dict[str, SearchProfile]) -> None:
    for profile in profiles.values():
        record = session.get(SearchProfileRecord, profile.id)
        data = profile.model_dump(mode="json")
        digest = profile_hash(profile)
        if record is None:
            record = SearchProfileRecord(
                id=profile.id,
                name=profile.name,
                enabled=profile.enabled,
                priority=profile.priority,
                category=profile.category,
                objective=profile.objective,
                description=profile.description,
                config=data,
                config_hash=digest,
                completion_status=profile.completion_status,
            )
            session.add(record)
        else:
            record.name = profile.name
            if record.completion_status != "FULFILLED":
                record.enabled = profile.enabled
                record.priority = profile.priority
                record.completion_status = profile.completion_status
            record.category = profile.category
            record.objective = profile.objective
            record.description = profile.description
            record.config = data
            record.config_hash = digest

        # No ORM relationship is required for this sync path, so make the parent
        # row durable in the current transaction before inserting FK children.
        session.flush()

        existing_queries = {
            query.query_text.casefold(): query
            for query in session.scalars(
                select(SearchQueryRecord).where(SearchQueryRecord.profile_id == profile.id)
            )
        }
        configured: set[str] = set()
        for layer, text in profile.iter_queries():
            key = text.casefold()
            configured.add(key)
            query = existing_queries.get(key)
            if query is None:
                session.add(
                    SearchQueryRecord(
                        profile_id=profile.id,
                        query_text=text,
                        layer=layer.value,
                        enabled=True,
                        base_weight=1.0,
                        learned_weight=1.0,
                    )
                )
            else:
                query.layer = layer.value
                if query.layer != "AI_SUGGESTED":
                    query.enabled = True
        for key, query in existing_queries.items():
            if key not in configured and query.layer != "AI_SUGGESTED":
                query.enabled = False

        existing_requirements = {
            requirement.category: requirement
            for requirement in session.scalars(
                select(BuildRequirementRecord).where(
                    BuildRequirementRecord.profile_id == profile.id
                )
            )
        }
        for requirement_spec in profile.build_requirements:
            requirement = existing_requirements.get(requirement_spec.category)
            estimate = requirement_spec.estimated_cost
            if requirement is None:
                session.add(
                    BuildRequirementRecord(
                        profile_id=profile.id,
                        category=requirement_spec.category,
                        acquisition_profile_id=requirement_spec.acquisition_profile_id,
                        status=requirement_spec.status,
                        priority=requirement_spec.priority,
                        minimum_specification=requirement_spec.minimum_specification,
                        estimated_cost_low=estimate.low,
                        estimated_cost_high=estimate.high,
                    )
                )
            else:
                if requirement.status != "OWNED":
                    requirement.status = requirement_spec.status
                requirement.priority = requirement_spec.priority
                requirement.acquisition_profile_id = requirement_spec.acquisition_profile_id
                requirement.minimum_specification = requirement_spec.minimum_specification
                requirement.estimated_cost_low = estimate.low
                requirement.estimated_cost_high = estimate.high
