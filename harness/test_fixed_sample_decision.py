#!/usr/bin/env python3
"""Tests for the fixed-sample rule.

    python -m unittest discover -s harness
"""

from __future__ import annotations

import inspect
import statistics
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare_decision_rules
from fixed_sample_decision import (
    FIXED_SAMPLE_RULE,
    decide_fixed_sample,
    decision_fields,
    joint_confidence,
    mean_interval_ms,
    planned_pairs_for_effect,
    summarize_fixed_sample,
    t_critical,
)
from timing_analysis import VERDICT_METHOD, summarize_paired_timing


def around(mean: float, pairs: int, spread: float = 1.0) -> list[float]:
    """Differences with the given mean; ``pairs`` must be even."""

    return [mean + spread, mean - spread] * (pairs // 2)


class IntervalTest(unittest.TestCase):
    def test_t_critical_matches_published_tables(self) -> None:
        for df, confidence, expected in (
            (1, 0.95, 12.706),
            (5, 0.95, 2.571),
            (9, 0.95, 2.262),
            (19, 0.95, 2.093),
            (19, 0.9875, 2.759),
            (30, 0.99, 2.750),
        ):
            with self.subTest(df=df, confidence=confidence):
                self.assertAlmostEqual(t_critical(df, confidence), expected, delta=0.0006)

    def test_joint_confidence(self) -> None:
        self.assertAlmostEqual(joint_confidence(0.95, 1), 0.95)
        self.assertAlmostEqual(joint_confidence(0.95, 4), 0.9875)
        for bad in ({"num_tests": 0}, {"confidence": 1.0}, {"confidence": 0.0}):
            with self.assertRaises(ValueError):
                joint_confidence(**bad)

    def test_interval_uses_the_joint_confidence(self) -> None:
        deltas = around(1.0, 20)
        mean, low, high = mean_interval_ms(deltas, num_tests=4)
        half_width = 2.7586 * statistics.stdev(deltas) / 20**0.5
        self.assertAlmostEqual(mean, 1.0)
        self.assertAlmostEqual(low, 1.0 - half_width, places=4)
        self.assertAlmostEqual(high, 1.0 + half_width, places=4)


class DecisionTest(unittest.TestCase):
    def test_three_outcomes(self) -> None:
        for mean, verdict in ((1.0, "accepted"), (-1.0, "rejected"), (0.1, "not_confirmed"), (-0.1, "not_confirmed")):
            with self.subTest(mean=mean):
                self.assertEqual(decide_fixed_sample(around(mean, 20), planned_pairs=20).verdict, verdict)

    def test_interval_touching_zero_is_not_confirmed(self) -> None:
        self.assertEqual(decide_fixed_sample([0.0] * 10, planned_pairs=10).verdict, "not_confirmed")

    def test_small_confirmed_effect_is_accepted(self) -> None:
        deltas = around(0.01, 20, spread=0.001)
        self.assertEqual(decide_fixed_sample(deltas, planned_pairs=20).verdict, "accepted")

    def test_no_effect_size_reaches_the_verdict(self) -> None:
        for function in (decide_fixed_sample, summarize_fixed_sample):
            self.assertFalse([name for name in inspect.signature(function).parameters if "effect" in name])

    def test_ten_planned_pairs_can_decide(self) -> None:
        self.assertEqual(decide_fixed_sample(around(2.0, 10), planned_pairs=10).verdict, "accepted")

    def test_short_or_extended_run_decides_nothing(self) -> None:
        for count in (0, 1, 8, 12):
            with self.subTest(count=count):
                self.assertEqual(decide_fixed_sample([5.0] * count, planned_pairs=10).verdict, "incomplete")

    def test_correction_can_withhold_a_verdict(self) -> None:
        deltas = around(0.55, 20)
        self.assertEqual(decide_fixed_sample(deltas, planned_pairs=20).verdict, "accepted")
        corrected = decide_fixed_sample(deltas, planned_pairs=20, num_tests=4)
        self.assertEqual(corrected.verdict, "not_confirmed")
        self.assertIn("98.75% CI", corrected.reason)


class PlanningTest(unittest.TestCase):
    def test_known_plans(self) -> None:
        self.assertEqual(planned_pairs_for_effect(1.0, 1.0), 10)
        self.assertEqual(planned_pairs_for_effect(0.0, 1.0), 2)

    def test_plan_grows_with_spread_tests_and_power(self) -> None:
        base = planned_pairs_for_effect(2.0, 1.0)
        self.assertGreater(planned_pairs_for_effect(3.0, 1.0), base)
        self.assertGreater(planned_pairs_for_effect(2.0, 1.0, num_tests=4), base)
        self.assertGreater(planned_pairs_for_effect(2.0, 1.0, power=0.9), base)

    def test_invalid_plan(self) -> None:
        for args in ((-1.0, 1.0), (1.0, 0.0)):
            with self.assertRaises(ValueError):
                planned_pairs_for_effect(*args)


class EvidenceTest(unittest.TestCase):
    control = [100.0] * 20

    def summarize(self, delta: float, **kwargs: object):
        candidate = [100.0 - value for value in around(delta, 20)]
        return summarize_fixed_sample(self.control, candidate, planned_pairs=20, **kwargs)

    def test_failed_checks_reject_a_faster_candidate(self) -> None:
        self.assertEqual(self.summarize(5.0).verdict, "accepted")
        for check in ("build_pass", "compare_pass", "guard_pass"):
            with self.subTest(check=check):
                self.assertEqual(self.summarize(5.0, **{check: False}).verdict, "rejected")

    def test_no_change_class_skips_the_timing(self) -> None:
        self.assertNotIn("change_class", inspect.signature(summarize_fixed_sample).parameters)
        self.assertEqual(self.summarize(-5.0).verdict, "rejected")
        self.assertEqual(self.summarize(0.0).verdict, "not_confirmed")

    def test_record_carries_the_interval_that_decided(self) -> None:
        evidence = self.summarize(0.55, num_tests=4)
        fields = decision_fields(evidence)
        _, low, high = mean_interval_ms(evidence.paired_deltas_ms, num_tests=4)
        self.assertEqual(fields["timing_verdict"], "not_confirmed")
        self.assertEqual(fields["timing_verdict_method"], FIXED_SAMPLE_RULE)
        self.assertEqual((fields["planned_pairs"], fields["num_tests"], fields["confidence"]), ("20", "4", "0.95"))
        self.assertEqual((fields["mean_ci_low_ms"], fields["mean_ci_high_ms"]), (f"{low:.3f}", f"{high:.3f}"))
        self.assertEqual((fields["delta_min_ms_used"], fields["decisive_k"], fields["sign_min"]), ("", "", ""))

    def test_previous_rule_keeps_its_own_record(self) -> None:
        evidence = summarize_paired_timing(self.control, [95.0] * 20)
        self.assertEqual(evidence.verdict_method, VERDICT_METHOD)
        self.assertNotIn("planned_pairs", decision_fields(evidence))


class SimulationTest(unittest.TestCase):
    def test_simulation_calls_the_current_rule(self) -> None:
        trials = compare_decision_rules.TRIALS
        compare_decision_rules.TRIALS = 400
        try:
            self.assertLess(compare_decision_rules.rate(("fixed", 10, 0.0)), 0.07)
            self.assertGreater(compare_decision_rules.rate(("fixed", 24, 10.0)), 0.95)
        finally:
            compare_decision_rules.TRIALS = trials


if __name__ == "__main__":
    unittest.main()
