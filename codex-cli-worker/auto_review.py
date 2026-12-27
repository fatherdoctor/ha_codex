"""The chat event for one review by Codex's Auto-review reviewer."""
from __future__ import annotations

from typing import Any, Callable

# Codex's reviewer reports each review it makes in an Auto-review chat (app-server-protocol common.rs at
# rust-v0.166.0). It sends no request: it allows or denies in place of the person.
AUTO_REVIEW_EVENTS = {"item/autoApprovalReview/started", "item/autoApprovalReview/completed"}
AUTO_REVIEW_STATUSES = {"inProgress", "approved", "denied", "timedOut", "aborted"}
AUTO_REVIEW_RISKS = {"low", "medium", "high", "critical"}
AUTO_REVIEW_RATIONALE_LIMIT = 500


def auto_review_event(method: str, params: dict[str, Any], redact: Callable[[str], str]) -> dict[str, Any]:
    """Return the chat event for one review by Codex's reviewer: its id, status, risk, what it checked and why.

    Only known words pass: an unknown status reads as "unknown" and is shown as not allowed. The reviewer's reason is
    model text, so it is redacted and clipped like any other text the chat shows.
    """
    review = params.get("review") if isinstance(params.get("review"), dict) else {}
    action = params.get("action") if isinstance(params.get("action"), dict) else {}
    # A list or an object is not a word, and a set lookup of it would raise, so only text is looked up.
    status = review.get("status") if isinstance(review.get("status"), str) else None
    if method.endswith("/started"):
        status = "inProgress"
    elif status not in AUTO_REVIEW_STATUSES - {"inProgress"}:
        status = "unknown"
    risk = review.get("riskLevel") if isinstance(review.get("riskLevel"), str) else ""
    rationale = review.get("rationale") if isinstance(review.get("rationale"), str) else ""
    return {"type": "auto_review", "review_id": str(params.get("reviewId") or "")[:128], "status": status,
            "risk_level": risk if risk in AUTO_REVIEW_RISKS else "", "action": str(action.get("type") or "")[:40],
            "rationale": redact(rationale)[:AUTO_REVIEW_RATIONALE_LIMIT]}
