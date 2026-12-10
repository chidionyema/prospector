"""Adversarial tests for Prospector -> chidionyema/research-engine adapter & R2 integrity gate."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from prospector.research_engine_adapter import (
    DEFAULT_PROFILE_ID,
    ResearchAdapterError,
    assert_executor_allowed,
    build_delivery_event,
    build_research_request,
    daily_idempotency_key,
    evaluate_delivery_for_publish,
    validate_research_delivery,
    verify_dossier_bytes,
)


def _good_delivery(**overrides):
    base = {
        "request_id": str(uuid.uuid4()),
        "artifact_id": str(uuid.uuid4()),
        "claim_manifest": ["clm-1", "clm-2", "clm-3", "clm-4"],
        "confidence_summary": {"corroborated": 3, "single_source": 1, "contested": 0},
        "unanswered": [],
        "status": "complete",
        "delivered_at": "2026-12-06T14:30:00+00:00",
    }
    base.update(overrides)
    return base


def test_build_research_request_matches_contract_v1():
    req = build_research_request("UK care-home compliance audit software", priority=1)
    assert req["profile_id"] == DEFAULT_PROFILE_ID
    assert req["subject"] == {"kind": "external", "ref": "UK care-home compliance audit software"}
    assert req["budget_tokens"] == 60_000
    assert 0 <= req["priority"] <= 3
    uuid.UUID(req["id"])


def test_build_research_request_refuses_banned_claude_cli():
    with pytest.raises(ResearchAdapterError, match="ERR_STANDING_ORDER_EXECUTOR_BANNED"):
        build_research_request("UK probate audits", executor="claude_cli")


def test_assert_executor_allowed_refuses_empty_and_claude_variants():
    for bad in ("", "claude", "claude-cli", "my-claude-wrapper"):
        with pytest.raises(ResearchAdapterError):
            assert_executor_allowed(bad)


def test_daily_idempotency_key_is_deterministic_within_same_utc_day():
    t1 = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 6, 22, 30, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 7, 0, 1, tzinfo=timezone.utc)
    assert daily_idempotency_key("prospector", "subj-a", now=t1) == daily_idempotency_key("prospector", "subj-a", now=t2)
    assert daily_idempotency_key("prospector", "subj-a", now=t1) != daily_idempotency_key("prospector", "subj-a", now=t3)


def test_build_research_request_refuses_invalid_inputs():
    with pytest.raises(ResearchAdapterError):
        build_research_request("   ")
    with pytest.raises(ResearchAdapterError):
        build_research_request("valid", priority=9)
    with pytest.raises(ResearchAdapterError):
        build_research_request("valid", budget_tokens=0)


def test_evaluate_delivery_publishes_when_corroborated_and_uncontested():
    res = evaluate_delivery_for_publish(_good_delivery())
    assert res["decision"] == "PUBLISH_ELIGIBLE"
    assert res["kill_reasons"] == []
    assert res["corroborated"] == 3


def test_evaluate_delivery_kills_on_budget_stop_and_not_found():
    for status in ("budget_stop", "not_found"):
        res = evaluate_delivery_for_publish(_good_delivery(status=status))
        assert res["decision"] == "KILL"
        assert f"RESEARCH_STATUS_{status.upper()}" in res["kill_reasons"]


def test_evaluate_delivery_kills_when_corroborated_below_floor():
    res = evaluate_delivery_for_publish(
        _good_delivery(confidence_summary={"corroborated": 2, "single_source": 5, "contested": 0}),
        min_corroborated=3,
    )
    assert res["decision"] == "KILL"
    assert any("INSUFFICIENT_CORROBORATED_CLAIMS" in r for r in res["kill_reasons"])


def test_evaluate_delivery_kills_on_unresolved_contested_claims():
    res = evaluate_delivery_for_publish(
        _good_delivery(confidence_summary={"corroborated": 4, "single_source": 0, "contested": 1})
    )
    assert res["decision"] == "KILL"
    assert "UNRESOLVED_CONTESTED_CLAIMS:1" in res["kill_reasons"]


def test_evaluate_delivery_preserves_i3_honest_unanswered_gaps():
    res = evaluate_delivery_for_publish(
        _good_delivery(
            status="partial",
            unanswered=[{"question_id": "q4", "coverage_note": "no public pricing found"}],
        )
    )
    assert res["unanswered_question_ids"] == ["q4"]


def test_validate_research_delivery_refuses_malformed_payloads():
    with pytest.raises(ResearchAdapterError):
        validate_research_delivery({})
    with pytest.raises(ResearchAdapterError):
        validate_research_delivery(_good_delivery(status="invented"))
    with pytest.raises(ResearchAdapterError):
        validate_research_delivery(_good_delivery(confidence_summary={"corroborated": -1, "single_source": 0, "contested": 0}))


def test_build_delivery_event_matches_contract_v1():
    ev = build_delivery_event("11111111-1111-1111-1111-111111111111", ["clm-1", "clm-2"], use="verdict")
    assert ev["use"] == "verdict"
    assert ev["claim_ids"] == ["clm-1", "clm-2"]
    with pytest.raises(ResearchAdapterError):
        build_delivery_event("11111111-1111-1111-1111-111111111111", [], use="verdict")
    with pytest.raises(ResearchAdapterError):
        build_delivery_event("11111111-1111-1111-1111-111111111111", ["clm-1"], use="invalid")


def test_verify_dossier_bytes_blocks_zero_byte_and_truncated_r2_uploads():
    with pytest.raises(ResearchAdapterError, match="ERR_DOSSIER_ZERO_BYTES"):
        verify_dossier_bytes(b"")
    with pytest.raises(ResearchAdapterError, match="ERR_DOSSIER_TRUNCATED"):
        verify_dossier_bytes(b"tiny")
    rcpt = verify_dossier_bytes(b"# Grounded Dossier\n" + b"x" * 300)
    assert rcpt.valid is True
    assert rcpt.size_bytes == 319
    assert len(rcpt.sha256) == 64
