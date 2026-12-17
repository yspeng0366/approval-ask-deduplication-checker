import math
import unittest

from src.approval_asks import AskRecord, VERDICTS, audit, normalize_topic

NOW = 1_000_000.0  # example epoch seconds


def ask(ask_id="ask-1", topic="release the build", **kw):
    base = dict(gate_state="pending", asked_at=NOW - 3600,
                expires_at=NOW + 3600, answered=False)
    base.update(kw)
    return AskRecord(ask_id=ask_id, topic=topic, **base)


def verdicts(out):
    return [r["verdict"] for r in out["results"]]


class TestStillNeeded(unittest.TestCase):
    def test_single_pending_ask(self):
        out = audit([ask()], NOW)
        self.assertEqual(verdicts(out), ["still_needed"])
        self.assertEqual(out["overall"], "still_needed")
        self.assertEqual(out["briefing_ask_ids"], [])

    def test_blocked_gate_kept_but_not_nudged(self):
        out = audit([ask(gate_state="blocked")], NOW)
        self.assertEqual(verdicts(out), ["still_needed"])
        self.assertIn("do not nudge", out["results"][0]["reasons"][0])

    def test_expiry_exactly_now_not_yet_stale(self):
        out = audit([ask(expires_at=NOW)], NOW)
        self.assertEqual(verdicts(out), ["still_needed"])

    def test_no_expiry_recorded_is_fine(self):
        out = audit([ask(expires_at=None)], NOW)
        self.assertEqual(verdicts(out), ["still_needed"])

    def test_empty_input_is_empty_not_success(self):
        out = audit([], NOW)
        self.assertEqual(out["overall"], "empty")
        self.assertEqual(out["results"], [])
        self.assertEqual(sum(out["summary"].values()), 0)


class TestCancelStale(unittest.TestCase):
    def test_answered_ask_is_stale(self):
        out = audit([ask(answered=True)], NOW)
        self.assertEqual(verdicts(out), ["cancel_stale_ask"])
        self.assertEqual(out["overall"], "action_needed")

    def test_gate_cleared_itself_is_stale(self):
        out = audit([ask(gate_state="cleared")], NOW)
        self.assertEqual(verdicts(out), ["cancel_stale_ask"])
        self.assertIn("cleared itself", out["results"][0]["reasons"][0])

    def test_expired_ask_is_stale(self):
        out = audit([ask(expires_at=NOW - 1)], NOW)
        self.assertEqual(verdicts(out), ["cancel_stale_ask"])

    def test_expired_and_still_nudged_called_out(self):
        out = audit([ask(expires_at=NOW - 100,
                         last_nudged_at=NOW - 50)], NOW)
        self.assertEqual(verdicts(out), ["cancel_stale_ask"])
        self.assertIn("still nudged", out["results"][0]["reasons"][0])

    def test_nudge_before_expiry_not_called_out(self):
        out = audit([ask(expires_at=NOW - 100,
                         last_nudged_at=NOW - 200)], NOW)
        self.assertNotIn("still nudged", out["results"][0]["reasons"][0])


class TestInsufficientEvidence(unittest.TestCase):
    def test_missing_answered_never_cancels(self):
        # Even with a cleared gate, unrecorded answered => no cancel.
        out = audit([ask(answered=None, gate_state="cleared")], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_unknown_gate_never_cancels(self):
        out = audit([ask(gate_state="unknown", answered=True)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_missing_gate_and_asked_at(self):
        out = audit([ask(gate_state=None, asked_at=None)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])
        self.assertGreaterEqual(len(out["results"][0]["reasons"]), 2)

    def test_empty_topic_is_insufficient(self):
        out = audit([ask(topic="   ")], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_expires_before_asked_is_contradiction(self):
        out = audit([ask(asked_at=NOW - 10, expires_at=NOW - 20)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_future_asked_at_is_contradiction(self):
        out = audit([ask(asked_at=NOW + 10, expires_at=NOW + 20)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_future_nudge_is_contradiction(self):
        out = audit([ask(last_nudged_at=NOW + 10)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_nudge_before_asked_is_contradiction(self):
        out = audit([ask(last_nudged_at=NOW - 7200)], NOW)
        self.assertEqual(verdicts(out), ["insufficient_evidence"])

    def test_overall_insufficient_only(self):
        out = audit([ask(answered=None)], NOW)
        self.assertEqual(out["overall"], "insufficient_evidence")


class TestDuplicates(unittest.TestCase):
    def test_later_same_topic_is_duplicate(self):
        out = audit([ask("a"), ask("b", asked_at=NOW - 60)], NOW)
        self.assertEqual(verdicts(out), ["still_needed", "duplicate_ask"])
        self.assertEqual(out["results"][1]["evidence"]["duplicate_of"], "a")

    def test_topic_normalization_case_and_space(self):
        out = audit([ask("a", topic="Release  the Build"),
                     ask("b", topic=" release the build ",
                         asked_at=NOW - 60)], NOW)
        self.assertEqual(verdicts(out)[1], "duplicate_ask")
        self.assertEqual(normalize_topic(" A  B "), "a b")

    def test_earliest_wins_regardless_of_input_order(self):
        out = audit([ask("late", asked_at=NOW - 60),
                     ask("early", asked_at=NOW - 7200)], NOW)
        self.assertEqual(verdicts(out), ["duplicate_ask", "still_needed"])
        self.assertEqual(out["results"][0]["evidence"]["duplicate_of"],
                         "early")

    def test_same_asked_at_first_input_wins(self):
        out = audit([ask("a"), ask("b")], NOW)
        self.assertEqual(verdicts(out), ["still_needed", "duplicate_ask"])

    def test_cancelled_earliest_promotes_next(self):
        out = audit([ask("a", gate_state="cleared"),
                     ask("b", asked_at=NOW - 60)], NOW)
        self.assertEqual(verdicts(out),
                         ["cancel_stale_ask", "still_needed"])

    def test_insufficient_record_not_a_duplicate_anchor(self):
        out = audit([ask("a", answered=None),
                     ask("b", asked_at=NOW - 60)], NOW)
        self.assertEqual(verdicts(out),
                         ["insufficient_evidence", "still_needed"])

    def test_different_topics_not_duplicates(self):
        out = audit([ask("a"), ask("b", topic="buy more disks")], NOW)
        self.assertEqual(verdicts(out), ["still_needed", "still_needed"])


class TestMerge(unittest.TestCase):
    def test_threshold_reached_merges(self):
        asks = [ask(f"a{i}", topic=f"topic {i}") for i in range(3)]
        out = audit(asks, NOW)
        self.assertEqual(verdicts(out), ["merge_into_briefing"] * 3)
        self.assertEqual(out["briefing_ask_ids"], ["a0", "a1", "a2"])
        self.assertEqual(out["overall"], "action_needed")

    def test_below_threshold_stays(self):
        asks = [ask(f"a{i}", topic=f"topic {i}") for i in range(2)]
        out = audit(asks, NOW)
        self.assertEqual(verdicts(out), ["still_needed"] * 2)

    def test_custom_threshold(self):
        asks = [ask(f"a{i}", topic=f"topic {i}") for i in range(2)]
        out = audit(asks, NOW, merge_threshold=2)
        self.assertEqual(verdicts(out), ["merge_into_briefing"] * 2)

    def test_duplicates_do_not_count_toward_merge(self):
        asks = [ask("a"), ask("b"), ask("c", topic="other")]
        out = audit(asks, NOW)  # survivors: a, c -> below 3
        self.assertEqual(verdicts(out),
                         ["still_needed", "duplicate_ask", "still_needed"])

    def test_blocked_asks_not_merged(self):
        asks = [ask(f"a{i}", topic=f"topic {i}") for i in range(2)]
        asks.append(ask("blk", topic="blocked thing",
                        gate_state="blocked"))
        out = audit(asks, NOW)  # only 2 mergeable -> below threshold
        self.assertEqual(verdicts(out), ["still_needed"] * 3)
        self.assertEqual(out["briefing_ask_ids"], [])


class TestValidation(unittest.TestCase):
    def test_duplicate_ask_id_raises(self):
        with self.assertRaises(ValueError):
            audit([ask("a"), ask("a", topic="other")], NOW)

    def test_bool_as_time_raises(self):
        with self.assertRaises(TypeError):
            audit([ask(asked_at=True)], NOW)

    def test_nan_and_inf_raise(self):
        with self.assertRaises(ValueError):
            audit([ask(expires_at=math.nan)], NOW)
        with self.assertRaises(ValueError):
            audit([ask()], math.inf)

    def test_negative_time_raises(self):
        with self.assertRaises(ValueError):
            audit([ask(asked_at=-1)], NOW)

    def test_bad_gate_state_raises(self):
        with self.assertRaises(ValueError):
            audit([ask(gate_state="maybe")], NOW)

    def test_answered_must_be_bool(self):
        with self.assertRaises(TypeError):
            audit([ask(answered="yes")], NOW)

    def test_merge_threshold_validation(self):
        with self.assertRaises(ValueError):
            audit([ask()], NOW, merge_threshold=1)
        with self.assertRaises(TypeError):
            audit([ask()], NOW, merge_threshold=True)

    def test_asks_must_be_list_of_records(self):
        with self.assertRaises(TypeError):
            audit("nope", NOW)
        with self.assertRaises(TypeError):
            audit([{"ask_id": "a"}], NOW)

    def test_empty_ask_id_raises(self):
        with self.assertRaises(ValueError):
            audit([ask(ask_id=" ")], NOW)

    def test_summary_counts_all_verdicts(self):
        asks = [ask("a", answered=True), ask("b", topic="x"),
                ask("c", topic="x", asked_at=NOW - 60),
                ask("d", topic="y", answered=None)]
        out = audit(asks, NOW)
        self.assertEqual(set(out["summary"]), set(VERDICTS))
        self.assertEqual(sum(out["summary"].values()), 4)
        self.assertEqual(out["summary"]["cancel_stale_ask"], 1)
        self.assertEqual(out["summary"]["duplicate_ask"], 1)


if __name__ == "__main__":
    unittest.main()
