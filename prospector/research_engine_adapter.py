"""Contract-exact adapter from Prospector to chidionyema/research-engine (SPEC-v1).

Preserves domain isolation (research-engine I2): Prospector translates an opportunity
candidate into a domain-neutral ResearchRequest (`profile_id="market-demand"`), enforces
fail-closed ResearchDelivery validation (I1 provenance, I3 honest gaps, I4 budget halt),
emits DeliveryEvent receipts for independent grading (I5), enforces Standing Order #2
(refusing legacy claude_cli execution), and guards R2 dossier writes against zero-byte
corruption (Prospector #678).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

DEFAULT_PROFILE_ID = "market-demand"
DEFAULT_BUDGET_TOKENS = 60_000
MIN_DOSSIER_BYTES = 256
BANNED_EXECUTORS = frozenset({"claude_cli", "claude-cli", "claude", "anthropic-cli"})
VALID_DELIVERY_STATUSES = frozenset({"complete", "partial", "budget_stop", "not_found"})
VALID_DELIVERY_USES = frozenset({"verdict", "sale", "decision", "report"})


class ResearchAdapterError(ValueError):
    """Fail-closed contract or integrity violation in the Prospector research adapter."""


@dataclass(frozen=True)
class DossierIntegrityReceipt:
    size_bytes: int
    sha256: str
    valid: bool


def verify_dossier_bytes(raw: bytes | bytearray, *, min_bytes: int = MIN_DOSSIER_BYTES) -> DossierIntegrityReceipt:
    """Fail-closed R2 dossier integrity gate (closes Prospector #678 zero-byte dossiers)."""
    if not isinstance(raw, (bytes, bytearray)):
        raise ResearchAdapterError("ERR_DOSSIER_NOT_BYTES: dossier payload must be raw bytes")
    size = len(raw)
    if size == 0:
        raise ResearchAdapterError("ERR_DOSSIER_ZERO_BYTES: refusing 0-byte dossier (Prospector #678)")
    if size < min_bytes:
        raise ResearchAdapterError(
            f"ERR_DOSSIER_TRUNCATED: {size}B < minimum {min_bytes}B required for a grounded dossier"
        )
    digest = hashlib.sha256(raw).hexdigest()
    return DossierIntegrityReceipt(size_bytes=size, sha256=digest, valid=True)


def assert_executor_allowed(executor: str) -> None:
    """Enforce Standing Order #2 (CLAUDE BANNED #9327): route via research-engine / cloud router."""
    norm = str(executor or "").strip().lower()
    if not norm:
        raise ResearchAdapterError("ERR_EXECUTOR_REQUIRED: explicit research executor required")
    if norm in BANNED_EXECUTORS or "claude" in norm:
        raise ResearchAdapterError(
            f"ERR_STANDING_ORDER_EXECUTOR_BANNED: executor {executor!r} is banned; use research-engine"
        )


def daily_idempotency_key(requester_id: str, subject_ref: str, profile_id: str = DEFAULT_PROFILE_ID, *, now: datetime | None = None) -> str:
    """Deterministic daily key matching chidionyema/research-engine/engine/cli.py."""
    day = (now or datetime.now(timezone.utc)).date().isoformat()
    subject_json = json.dumps({"kind": "external", "ref": subject_ref}, sort_keys=True)
    payload = f"{requester_id}|{subject_json}|{profile_id}|{day}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_research_request(
    subject_ref: str,
    *,
    requester_id: str = "prospector-adapter",
    profile_id: str = DEFAULT_PROFILE_ID,
    priority: int = 1,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    executor: str = "research-engine",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a schema-valid contract/v1/ResearchRequest.json payload."""
    assert_executor_allowed(executor)
    ref = str(subject_ref or "").strip()
    if not ref:
        raise ResearchAdapterError("ERR_EMPTY_SUBJECT_REF: subject_ref is required")
    req_id_str = str(requester_id or "").strip()
    if not req_id_str:
        raise ResearchAdapterError("ERR_EMPTY_REQUESTER: requester_id is required")
    if not isinstance(priority, int) or not (0 <= priority <= 3):
        raise ResearchAdapterError("ERR_INVALID_PRIORITY: priority must be integer 0..3")
    if not isinstance(budget_tokens, int) or budget_tokens < 1:
        raise ResearchAdapterError("ERR_INVALID_BUDGET_TOKENS: budget_tokens must be >= 1")
    prof = str(profile_id or "").strip()
    if not prof:
        raise ResearchAdapterError("ERR_INVALID_PROFILE_ID: profile_id is required")

    ts = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return {
        "id": str(uuid.uuid4()),
        "requester_id": req_id_str,
        "subject": {"kind": "external", "ref": ref},
        "profile_id": prof,
        "priority": priority,
        "budget_tokens": budget_tokens,
        "created_at": ts,
    }


def validate_research_delivery(delivery: Mapping[str, Any]) -> dict[str, Any]:
    """Validate contract/v1/ResearchDelivery.json strictly (fail closed)."""
    if not isinstance(delivery, Mapping):
        raise ResearchAdapterError("ERR_DELIVERY_NOT_OBJECT")
    required = (
        "request_id",
        "artifact_id",
        "claim_manifest",
        "confidence_summary",
        "unanswered",
        "status",
        "delivered_at",
    )
    for key in required:
        if key not in delivery:
            raise ResearchAdapterError(f"ERR_DELIVERY_MISSING_FIELD: {key}")

    status = delivery["status"]
    if status not in VALID_DELIVERY_STATUSES:
        raise ResearchAdapterError(f"ERR_DELIVERY_INVALID_STATUS: {status!r}")

    claims = delivery["claim_manifest"]
    if not isinstance(claims, list) or not all(isinstance(c, str) and c for c in claims):
        raise ResearchAdapterError("ERR_DELIVERY_INVALID_CLAIM_MANIFEST")

    conf = delivery["confidence_summary"]
    if not isinstance(conf, Mapping):
        raise ResearchAdapterError("ERR_DELIVERY_INVALID_CONFIDENCE_SUMMARY")
    for k in ("corroborated", "single_source", "contested"):
        val = conf.get(k)
        if not isinstance(val, int) or val < 0:
            raise ResearchAdapterError(f"ERR_DELIVERY_INVALID_CONFIDENCE_FIELD: {k}")

    unanswered = delivery["unanswered"]
    if not isinstance(unanswered, list):
        raise ResearchAdapterError("ERR_DELIVERY_INVALID_UNANSWERED")
    for item in unanswered:
        if not isinstance(item, Mapping) or not item.get("question_id") or not item.get("coverage_note"):
            raise ResearchAdapterError("ERR_DELIVERY_INVALID_UNANSWERED_ITEM")

    return dict(delivery)


def evaluate_delivery_for_publish(
    delivery: Mapping[str, Any],
    *,
    min_corroborated: int = 3,
    allow_contested: bool = False,
) -> dict[str, Any]:
    """Convert a provenance-gated ResearchDelivery into a Prospector kill/publish decision.

    Enforces:
      - I1 Provenance Gate: requires >= min_corroborated independently corroborated claims.
      - I3 Honest Gaps: any unanswered questions are preserved explicitly on the verdict.
      - I4 Cap-and-Stop: status == 'budget_stop' or 'not_found' NEVER auto-publishes.
    """
    d = validate_research_delivery(delivery)
    status = d["status"]
    conf = d["confidence_summary"]
    unanswered_ids = [u["question_id"] for u in d["unanswered"]]
    reasons: list[str] = []

    if status in ("budget_stop", "not_found"):
        reasons.append(f"RESEARCH_STATUS_{status.upper()}")
    if len(d["claim_manifest"]) == 0:
        reasons.append("ZERO_ADMITTED_CLAIMS")
    if conf["corroborated"] < min_corroborated:
        reasons.append(
            f"INSUFFICIENT_CORROBORATED_CLAIMS:{conf['corroborated']}<{min_corroborated}"
        )
    if not allow_contested and conf["contested"] > 0:
        reasons.append(f"UNRESOLVED_CONTESTED_CLAIMS:{conf['contested']}")

    decision = "PUBLISH_ELIGIBLE" if not reasons else "KILL"
    return {
        "decision": decision,
        "request_id": d["request_id"],
        "artifact_id": d["artifact_id"],
        "claim_count": len(d["claim_manifest"]),
        "corroborated": conf["corroborated"],
        "single_source": conf["single_source"],
        "contested": conf["contested"],
        "unanswered_question_ids": unanswered_ids,
        "kill_reasons": reasons,
    }


def build_delivery_event(
    request_id: str,
    claim_ids: Sequence[str],
    *,
    use: str = "verdict",
    requester_id: str = "prospector-adapter",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build contract/v1/DeliveryEvent.json so research-engine I5 grader scores outward yield."""
    if not request_id:
        raise ResearchAdapterError("ERR_DELIVERY_EVENT_REQUEST_ID_REQUIRED")
    if use not in VALID_DELIVERY_USES:
        raise ResearchAdapterError(f"ERR_DELIVERY_EVENT_INVALID_USE: {use!r}")
    ids = [str(c).strip() for c in claim_ids if str(c).strip()]
    if not ids:
        raise ResearchAdapterError("ERR_DELIVERY_EVENT_EMPTY_CLAIMS")
    ts = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return {
        "request_id": request_id,
        "claim_ids": ids,
        "use": use,
        "requester_id": requester_id,
        "at": ts,
    }
