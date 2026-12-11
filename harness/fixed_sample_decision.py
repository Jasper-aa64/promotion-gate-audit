#!/usr/bin/env python3
"""Fixed-sample promotion rule for paired timing (current default).

A candidate is accepted when both conditions hold on a number of pairs that was
chosen before the run:

1. the 95% t interval of the mean paired difference lies above zero;
2. the mean paired difference reaches the minimum worthwhile effect.

Sign consistency, the bootstrap interval of the median and the permutation
p-value are still recorded, but they do not decide anything. There is no
4/8/12 escalation ladder: looking at the data, then buying more pairs and
judging again, is a second look at the same question.

``timing_analysis.py`` keeps the previous rule byte for byte. Frozen studies
refer to that file by hash and select it as ``LEGACY_RULE``.
"""

from __future__ import annotations

import dataclasses
import math
import statistics

from timing_analysis import (
    VERDICT_METHOD as LEGACY_RULE,
    PairedTimingEvidence,
    evidence_fields,
    summarize_paired_timing,
)


FIXED_SAMPLE_RULE = "paired_mean_t95_fixed_n_v2"
DECISION_RULES = (FIXED_SAMPLE_RULE, LEGACY_RULE)
# Fewer pairs than this can rank candidates but cannot promote one.
MIN_CONFIRMATION_PAIRS = 16
DEFAULT_MIN_EFFECT_RATIO = 0.005


@dataclasses.dataclass(frozen=True)
class FixedSampleDecision:
    verdict: str
    reason: str
    mean_ms: float | None
    ci_low_ms: float | None
    ci_high_ms: float | None


def _t_central_probability(t: float, df: int) -> float:
    """P(|T| <= t) for integer df (finite series, Abramowitz & Stegun 26.7.3-4)."""

    theta = math.atan(t / math.sqrt(df))
    cos2 = math.cos(theta) ** 2
    if df % 2:
        if df == 1:
            return 2.0 * theta / math.pi
        term = total = math.cos(theta)
        for k in range(3, df - 1, 2):
            term *= cos2 * (k - 1) / k
            total += term
        return 2.0 / math.pi * (theta + math.sin(theta) * total)
    term = total = 1.0
    for k in range(2, df - 1, 2):
        term *= cos2 * (k - 1) / k
        total += term
    return math.sin(theta) * total


def t_critical(df: int, confidence: float = 0.95) -> float:
    """Two-sided Student-t critical value, standard library only."""

    if df < 1:
        raise ValueError("df must be >= 1")
    low, high = 0.0, 1000.0
    for _ in range(80):
        middle = (low + high) / 2.0
        if _t_central_probability(middle, df) < confidence:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


def mean_interval_ms(deltas_ms: list[float], confidence: float = 0.95) -> tuple[float, float, float]:
    """Return (mean, CI low, CI high) of the paired differences."""

    if len(deltas_ms) < 2:
        raise ValueError("at least two pairs are required")
    mean = statistics.fmean(deltas_ms)
    half_width = t_critical(len(deltas_ms) - 1, confidence) * statistics.stdev(deltas_ms) / math.sqrt(len(deltas_ms))
    return mean, mean - half_width, mean + half_width


def planned_pairs_for_effect(paired_stdev_ms: float, effect_ms: float) -> int:
    """Pairs for about 80% power at ``effect_ms``; the stdev comes from an A/A run."""

    if paired_stdev_ms < 0.0 or effect_ms <= 0.0:
        raise ValueError("stdev must be >= 0 and effect must be > 0")
    return max(MIN_CONFIRMATION_PAIRS, math.ceil((2.8 * paired_stdev_ms / effect_ms) ** 2) + 2)


def decide_fixed_sample(deltas_ms: list[float], *, planned_pairs: int, min_effect_ms: float) -> FixedSampleDecision:
    """Judge one completed run. Positive differences mean the candidate is faster."""

    count = len(deltas_ms)
    if count < 2:
        return FixedSampleDecision("neutral", f"only {count} of {planned_pairs} planned pairs completed.", None, None, None)
    mean, low, high = mean_interval_ms(deltas_ms)
    summary = f"mean paired delta={mean:.3f}ms, 95% CI [{low:.3f}, {high:.3f}]ms, {count} pairs"
    if count != planned_pairs:
        return FixedSampleDecision(
            "neutral", f"{summary}; {planned_pairs} pairs were planned, so this run decides nothing.", mean, low, high
        )
    if planned_pairs < MIN_CONFIRMATION_PAIRS:
        return FixedSampleDecision(
            "neutral",
            f"{summary}; screening only, promotion needs at least {MIN_CONFIRMATION_PAIRS} planned pairs.",
            mean,
            low,
            high,
        )
    if low > 0.0 and mean >= min_effect_ms:
        return FixedSampleDecision(
            "accepted", f"{summary}; above zero and at least the minimum effect {min_effect_ms:.3f}ms.", mean, low, high
        )
    if high < min_effect_ms:
        return FixedSampleDecision(
            "rejected", f"{summary}; the whole interval is below the minimum effect {min_effect_ms:.3f}ms.", mean, low, high
        )
    return FixedSampleDecision(
        "neutral",
        f"{summary}; not confirmed at this resolution (minimum effect {min_effect_ms:.3f}ms). "
        "This is not evidence of no effect; a new attempt needs a larger plan and fresh pairs.",
        mean,
        low,
        high,
    )


def summarize_fixed_sample(
    control_samples_ms: list[float],
    candidate_samples_ms: list[float],
    *,
    planned_pairs: int,
    build_pass: bool = True,
    compare_pass: bool = True,
    change_class: str = "class_b",
    min_effect_ms: float | None = None,
    verdict_context: str = "",
) -> PairedTimingEvidence:
    """Return the usual evidence record with its verdict set by the fixed-sample rule."""

    evidence = summarize_paired_timing(
        control_samples_ms,
        candidate_samples_ms,
        build_pass=build_pass,
        compare_pass=compare_pass,
        change_class=change_class,
        delta_min_ms=min_effect_ms,
        verdict_context=verdict_context,
    )
    if build_pass and compare_pass and evidence.verdict != "accepted_class_a":
        decision = decide_fixed_sample(
            evidence.paired_deltas_ms,
            planned_pairs=planned_pairs,
            min_effect_ms=evidence.delta_min_ms_used or 0.0,
        )
        evidence = dataclasses.replace(evidence, verdict=decision.verdict, reason=decision.reason)
    # The tier, its two constants and the ladder belong to the previous rule.
    return dataclasses.replace(
        evidence,
        verdict_method=FIXED_SAMPLE_RULE,
        required_pairs=planned_pairs,
        confidence_tier_name=None,
        confidence_margin_ms=None,
        confidence_ci_width_ms=None,
        confidence_decisiveness=None,
        decisive_k_used=None,
        sign_min_used=None,
        escalation_steps_used=(),
    )


def decision_fields(evidence: PairedTimingEvidence, **kwargs: object) -> dict[str, str]:
    """``evidence_fields`` plus the numbers the fixed-sample rule used."""

    fields = evidence_fields(evidence, **kwargs)
    if evidence.verdict_method != FIXED_SAMPLE_RULE:
        return fields
    fields["planned_pairs"] = str(evidence.required_pairs)
    if len(evidence.paired_deltas_ms) >= 2:
        _, low, high = mean_interval_ms(evidence.paired_deltas_ms)
        fields["mean_ci_low_ms"] = f"{low:.3f}"
        fields["mean_ci_high_ms"] = f"{high:.3f}"
    return fields
