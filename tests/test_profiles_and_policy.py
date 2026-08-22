from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from jarvis_acquisition_core.capabilities import (
    CapabilityDenied,
    CapabilityPolicy,
    HumanApproval,
)
from jarvis_acquisition_core.enums import Capability, QueryLayer
from jarvis_acquisition_core.profiles import load_profiles


def test_all_seed_profiles_validate(settings) -> None:
    profiles = load_profiles(settings.profile_dir)
    assert set(profiles) == {
        "jarvis_core_platform",
        "epyc_rome_cpu",
        "h11ssl_rev2",
        "ecc_ddr4_ram",
        "4u_server_chassis",
        "sp3_cooler",
        "phase1_cuda_gpu",
        "high_vram_nvidia_gpu",
        "server_psu",
        "hba",
        "10gbe_nic",
        "storage_chassis",
    }
    core = profiles["jarvis_core_platform"]
    assert core.priority == 100
    assert {layer for layer, _ in core.iter_queries()} >= {
        QueryLayer.EXACT,
        QueryLayer.FAMILY,
        QueryLayer.BUNDLE,
        QueryLayer.DONOR,
        QueryLayer.BADLY_DESCRIBED,
    }
    dumped = core.model_dump_json().casefold()
    assert "power efficiency" not in dumped
    assert "noise" not in dumped


def test_profile_query_deduplication(container) -> None:
    profile = container.profiles["h11ssl_rev2"]
    queries = [text.casefold() for _, text in profile.iter_queries()]
    assert len(queries) == len(set(queries))


def test_capability_policy_denies_all_financial_actions_even_with_approval() -> None:
    policy = CapabilityPolicy()
    for capability in (
        Capability.PURCHASE,
        Capability.PAYMENT,
        Capability.FINANCIAL_COMMITMENT,
        Capability.BID,
    ):
        approval = HumanApproval.issue(capability, approved_by="Dean", reason="test")
        with pytest.raises(CapabilityDenied):
            policy.assert_allowed(capability, approval)


def test_external_write_needs_single_use_non_expired_approval() -> None:
    policy = CapabilityPolicy()
    with pytest.raises(CapabilityDenied):
        policy.assert_allowed(Capability.SEND_SELLER_MESSAGE)
    approval = HumanApproval.issue(
        Capability.SEND_SELLER_MESSAGE,
        approved_by="Dean",
        reason="reviewed exact draft",
    )
    policy.assert_allowed(Capability.SEND_SELLER_MESSAGE, approval)
    with pytest.raises(CapabilityDenied):
        policy.assert_allowed(Capability.SEND_SELLER_MESSAGE, approval)
    expired = HumanApproval(
        capability=Capability.SEND_OFFER,
        approved_by="Dean",
        reason="test",
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
        approval_id="expired",
    )
    with pytest.raises(CapabilityDenied):
        policy.assert_allowed(Capability.SEND_OFFER, expired)


def test_autonomous_analysis_is_allowed() -> None:
    CapabilityPolicy().assert_allowed(Capability.ANALYSE)
