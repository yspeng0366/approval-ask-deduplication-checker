"""Offline audit of pending approval asks.

Pure functions over structured records the caller already collected.
No network, no messaging, no account data: this module only decides
whether an "ask" (a request for a human to approve / release / decide
something) is still worth keeping in front of that human.

The failure modes it catches, all seen in real agent operations:

- the same matter is asked about again while the first ask is still
  open (``duplicate_ask``);
- the gate that blocked the work cleared itself, or the human already
  answered, yet the old ask was never withdrawn
  (``cancel_stale_ask``);
- an ask expired but is still being nudged (also
  ``cancel_stale_ask``, with the post-expiry nudge called out);
- many still-valid asks pile up and should be batched into one
  briefing instead of arriving one by one (``merge_into_briefing``).

Hard rule: missing or contradictory evidence is never a reason to
cancel. Such records get ``insufficient_evidence`` so a human (or a
better-instrumented caller) decides, instead of the tool silently
dropping a live ask.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional

VERDICTS = (
    "duplicate_ask",
    "cancel_stale_ask",
    "merge_into_briefing",
    "still_needed",
    "insufficient_evidence",
)

GATE_STATES = ("pending", "cleared", "blocked", "unknown")

_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class AskRecord:
    """One pending approval ask.

    ``ask_id``: caller-side unique id (example: ``"ask-1"``).
    ``topic``: what the ask is about; duplicates are detected on the
    normalized topic (case / whitespace insensitive).
    ``gate_state``: ``"pending"`` (still blocked on the human),
    ``"cleared"`` (the gate cleared itself, no human action needed),
    ``"blocked"`` (blocked on something other than this ask), or
    ``"unknown"`` / ``None`` when the caller does not know.
    ``asked_at`` / ``expires_at`` / ``last_nudged_at``: epoch seconds
    on one clock the caller keeps consistent; ``None`` = not recorded.
    ``answered``: whether the human already answered; ``None`` =
    not recorded.
    """

    ask_id: str
    topic: str
    gate_state: Optional[str] = None
    asked_at: Optional[float] = None
    expires_at: Optional[float] = None
    answered: Optional[bool] = None
    last_nudged_at: Optional[float] = None


def _check_time(name: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number or None")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if value < 0:
        raise ValueError(f"{name} must be >= 0")


def _validate(rec: Any) -> None:
    if not isinstance(rec, AskRecord):
        raise TypeError("asks must be AskRecord instances")
    if not isinstance(rec.ask_id, str) or not rec.ask_id.strip():
        raise ValueError("ask_id must be a non-empty string")
    if not isinstance(rec.topic, str):
        raise TypeError("topic must be a string")
    if rec.gate_state is not None and rec.gate_state not in GATE_STATES:
        raise ValueError(f"gate_state must be one of {GATE_STATES} or None")
    if rec.answered is not None and not isinstance(rec.answered, bool):
        raise TypeError("answered must be a bool or None")
    _check_time("asked_at", rec.asked_at)
    _check_time("expires_at", rec.expires_at)
    _check_time("last_nudged_at", rec.last_nudged_at)


def normalize_topic(topic: str) -> str:
    """Case / whitespace normalization used for duplicate detection."""
    return _WS.sub(" ", topic.strip().lower())


def _evidence_problems(rec: AskRecord, now: float) -> list[str]:
    """Reasons this record cannot be safely judged (never cancel)."""
    problems = []
    if not normalize_topic(rec.topic):
        problems.append("topic is empty; cannot tell what this ask covers")
    if rec.answered is None:
        problems.append("answered is not recorded")
    if rec.gate_state is None or rec.gate_state == "unknown":
        problems.append("gate_state is unknown")
    if rec.asked_at is None:
        problems.append("asked_at is not recorded")
    else:
        if rec.asked_at > now:
            problems.append("asked_at is in the future (clock mismatch?)")
        if rec.expires_at is not None and rec.expires_at < rec.asked_at:
            problems.append("expires_at is before asked_at")
        if (rec.last_nudged_at is not None
                and rec.last_nudged_at < rec.asked_at):
            problems.append("last_nudged_at is before asked_at")
    if rec.last_nudged_at is not None and rec.last_nudged_at > now:
        problems.append("last_nudged_at is in the future (clock mismatch?)")
    return problems


def _stale_reason(rec: AskRecord, now: float) -> Optional[str]:
    if rec.answered:
        return "already answered; the ask should have been withdrawn"
    if rec.gate_state == "cleared":
        return "gate cleared itself; no human decision is needed anymore"
    if rec.expires_at is not None and rec.expires_at < now:
        if (rec.last_nudged_at is not None
                and rec.last_nudged_at > rec.expires_at):
            return "ask expired but was still nudged after expiry"
        return "ask expired without an answer"
    return None


def audit(asks: list[AskRecord], now: float, *,
          merge_threshold: int = 3) -> dict:
    """Audit pending approval asks at time ``now`` (epoch seconds).

    ``merge_threshold`` (example default 3): when at least this many
    asks remain ``still_needed`` after stale/duplicate removal, they
    are re-labelled ``merge_into_briefing`` so the caller can batch
    them into one briefing instead of pinging one by one.

    Returns ``{"overall", "results", "summary", "briefing_ask_ids"}``
    where ``results`` preserves input order and each entry is
    ``{"ask_id", "verdict", "reasons", "evidence"}``. ``overall`` is
    ``"empty"`` for no input (an empty list is not proof that nothing
    needs attention), ``"action_needed"`` when any ask is stale,
    duplicated, or mergeable, ``"insufficient_evidence"`` when the
    only findings are unjudgeable records, else ``"still_needed"``.

    Precedence per record: insufficient_evidence > cancel_stale_ask
    > duplicate_ask > merge_into_briefing > still_needed. Duplicate
    detection only considers records that survived the first two
    stages, so cancelling the earliest ask promotes the next one
    instead of flagging it as a duplicate of a dead ask.
    """
    if not isinstance(asks, list):
        raise TypeError("asks must be a list")
    _check_time("now", now)
    if now is None:
        raise TypeError("now must be a number")
    if isinstance(merge_threshold, bool) or not isinstance(merge_threshold, int):
        raise TypeError("merge_threshold must be an int")
    if merge_threshold < 2:
        raise ValueError("merge_threshold must be >= 2")

    seen_ids: set[str] = set()
    for rec in asks:
        _validate(rec)
        if rec.ask_id in seen_ids:
            raise ValueError(f"duplicate ask_id: {rec.ask_id!r}")
        seen_ids.add(rec.ask_id)

    results: list[dict] = []
    for rec in asks:
        problems = _evidence_problems(rec, now)
        if problems:
            verdict, reasons = "insufficient_evidence", problems
        else:
            stale = _stale_reason(rec, now)
            if stale is not None:
                verdict, reasons = "cancel_stale_ask", [stale]
            else:
                verdict = "still_needed"
                reasons = ["gate still pending and ask not expired"]
                if rec.gate_state == "blocked":
                    reasons = ["gate is blocked on something else; "
                               "keep the ask but do not nudge yet"]
        results.append({
            "ask_id": rec.ask_id,
            "verdict": verdict,
            "reasons": reasons,
            "evidence": {
                "topic": rec.topic,
                "normalized_topic": normalize_topic(rec.topic),
                "gate_state": rec.gate_state,
                "asked_at": rec.asked_at,
                "expires_at": rec.expires_at,
                "answered": rec.answered,
                "last_nudged_at": rec.last_nudged_at,
            },
        })

    # Duplicate pass: among surviving asks, earliest per topic wins.
    by_topic: dict[str, list[int]] = {}
    for idx, (rec, res) in enumerate(zip(asks, results)):
        if res["verdict"] == "still_needed":
            by_topic.setdefault(normalize_topic(rec.topic), []).append(idx)
    for idxs in by_topic.values():
        if len(idxs) < 2:
            continue
        ordered = sorted(idxs, key=lambda i: (asks[i].asked_at, i))
        keeper = ordered[0]
        for idx in ordered[1:]:
            results[idx]["verdict"] = "duplicate_ask"
            results[idx]["reasons"] = [
                "same topic as an earlier still-open ask; "
                "keep the earliest and withdraw this one"
            ]
            results[idx]["evidence"]["duplicate_of"] = asks[keeper].ask_id

    # Merge pass: many surviving asks -> one briefing. Asks whose gate
    # is blocked on something else stay out of the briefing: putting
    # them in front of the human now would ask for a decision that
    # cannot take effect yet.
    survivors = [r for r in results
                 if r["verdict"] == "still_needed"
                 and r["evidence"]["gate_state"] != "blocked"]
    briefing_ids: list[str] = []
    if len(survivors) >= merge_threshold:
        for res in survivors:
            res["verdict"] = "merge_into_briefing"
            res["reasons"] = [
                f"{len(survivors)} asks still needed; batch them into "
                "one briefing instead of asking one by one"
            ]
            briefing_ids.append(res["ask_id"])

    summary = {v: 0 for v in VERDICTS}
    for res in results:
        summary[res["verdict"]] += 1

    if not results:
        overall = "empty"
    elif (summary["cancel_stale_ask"] or summary["duplicate_ask"]
            or summary["merge_into_briefing"]):
        overall = "action_needed"
    elif summary["insufficient_evidence"]:
        overall = "insufficient_evidence"
    else:
        overall = "still_needed"

    return {
        "overall": overall,
        "results": results,
        "summary": summary,
        "briefing_ask_ids": briefing_ids,
    }
