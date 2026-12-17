# approval-ask-deduplication-checker

Offline, pure-function audit of **pending approval asks**: the
"please approve / release / decide this" requests an agent or a
workflow leaves in front of a human. It answers one question per
ask — is this still worth the human's attention?

## The problem

Approval asks rot quietly:

- the same matter gets asked again while the first ask is still
  open, so the human sees (and may answer) it twice;
- the gate that blocked the work **clears itself** — a check passes
  on retry, a limit resets — but nobody withdraws the old ask, so
  the human is asked to release something that no longer needs
  releasing;
- an ask expires, yet reminders keep nudging about it;
- a dozen individually-valid asks arrive one by one instead of as
  one briefing the human can clear in a single pass.

This tool classifies structured ask records you already collected.
It never connects to anything, never sends a message, and never
cancels anything itself — it only labels.

## Input

One `AskRecord` per ask, plus `now` (epoch seconds, one clock the
caller keeps consistent across records):

| field | meaning |
|---|---|
| `ask_id` | caller-side unique id (example `"ask-1"`) |
| `topic` | what the ask covers; duplicates match on the normalized topic (case/whitespace-insensitive) |
| `gate_state` | `"pending"` / `"cleared"` (gate cleared itself) / `"blocked"` (blocked on something else) / `"unknown"` or `None` |
| `asked_at` | epoch seconds, or `None` if not recorded |
| `expires_at` | epoch seconds, or `None` for no expiry |
| `answered` | whether the human already answered, or `None` if not recorded |
| `last_nudged_at` | last reminder time, or `None` |

## Verdicts

| verdict | meaning |
|---|---|
| `duplicate_ask` | same normalized topic as an earlier still-open ask; keep the earliest, withdraw this one |
| `cancel_stale_ask` | already answered, gate cleared itself, or expired (post-expiry nudging is called out) |
| `merge_into_briefing` | at least `merge_threshold` asks (default 3, example) still needed; batch them into one briefing |
| `still_needed` | gate still pending, not expired, not a duplicate |
| `insufficient_evidence` | evidence missing or contradictory — **never** treated as cancellable |

Key rules:

- **Missing evidence never cancels.** Unrecorded `answered`, unknown
  `gate_state`, missing `asked_at`, an empty topic, or contradictory
  times (expiry before the ask, timestamps in the future) all yield
  `insufficient_evidence`, even if another field looks stale. There
  is deliberately no "guess anyway" mode.
- Duplicate detection only considers asks that survived the
  stale/insufficient stages, so cancelling the earliest ask promotes
  the next one instead of flagging it as a duplicate of a dead ask.
- Asks whose gate is `"blocked"` on something else stay
  `still_needed` (do not nudge yet) and are kept out of briefings —
  a decision that cannot take effect yet does not belong in front
  of the human.
- Precedence: `insufficient_evidence` > `cancel_stale_ask` >
  `duplicate_ask` > `merge_into_briefing` > `still_needed`.
- An empty input list reports `overall: "empty"` — no records is
  not proof that nothing needs attention.

## Usage

```python
from src.approval_asks import AskRecord, audit

# All ids, topics, and times below are illustrative examples.
now = 1_000_000.0
asks = [
    AskRecord("ask-1", "release the build", gate_state="pending",
              asked_at=now - 3600, expires_at=now + 3600,
              answered=False),
    AskRecord("ask-2", "Release  the build", gate_state="pending",
              asked_at=now - 60, expires_at=now + 3600,
              answered=False),
    AskRecord("ask-3", "rotate the keys", gate_state="cleared",
              asked_at=now - 7200, answered=False),
]
out = audit(asks, now)
print(out["overall"])                       # "action_needed"
print([r["verdict"] for r in out["results"]])
# ["still_needed", "duplicate_ask", "cancel_stale_ask"]
print(out["summary"], out["briefing_ask_ids"])
```

`merge_threshold` is a keyword argument; see `config.example.yaml`
for the example shape. Every number in this README and the config
is an example, not a real workflow value.

## How this differs from nearby tools

- **Approval gates / gateways** (MCP approval gates, Teams approval
  routers) decide in real time whether an action may proceed; this
  tool audits the *asks themselves* afterwards, offline, in batch.
- **Approval workflow engines** model multi-level state machines and
  escalations; they do not check whether yesterday's asks became
  duplicates or stale.
- **Duplicate detectors** in expense/vendor systems match business
  documents (invoices, vendors); this tool matches approval topics
  and gate states, with a conservative insufficient-evidence rule.
- **Idempotency layers** dedupe network callbacks; this tool dedupes
  human-facing requests, which is a different failure (the human,
  not the server, gets asked twice).

## Scope

Shell project: structure, interface, and the pure classification
core with tests. No network code, no credentials, no real data.
Invalid input (bool-as-number, NaN/Inf, negative times, duplicate
`ask_id`, unknown `gate_state` value) raises `TypeError` /
`ValueError`. Timestamps are epoch seconds; keeping one consistent
clock across records is the caller's job.

## Tests

```bash
python3 -m py_compile src/approval_asks.py tests/test_approval_asks.py
python3 -m unittest discover -s tests -v
```

41 tests covering every verdict, precedence, duplicate promotion,
merge boundaries, and invalid input.

## License

MIT
