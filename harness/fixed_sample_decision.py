#!/usr/bin/env python3
"""Fixed-sample promotion rule for paired timing (current default).

The t interval of the mean paired difference decides alone, on fresh
confirmation pairs whose number was fixed before the run:

* ``accepted``: the whole interval is on the faster side of zero;
* ``rejected``: the whole interval is on the slower side, or the build, the
  correctness check or a guard metric failed;
* ``not_confirmed``: the interval contains zero;
* ``incomplete``: the run did not produce the planned pairs, so it decides
  nothing.

The effect declared before the run plans the number of pairs and nothing else.
There is no fixed minimum number of pairs and no escalation ladder: looking at
the data, then buying more pairs and judging again, is a second look at the same
question. No class of change skips the timing.

When any one of several intervals can decide, pass their number as
``num_tests``: each is then computed at ``1 - (1 - confidence) / num_tests``
(Bonferroni). When all of them must hold, leave it at 1.

Sign consistency, the bootstrap interval of the median and the permutation
p-value are still recorded, but they do not decide anything.

This module stands alone: ``control_loop.py`` does not call it.
``timing_analysis.py`` keeps the previous rule byte for byte. Frozen studies
refer to that file by hash and select it as ``LEGACY_RULE``.
"""

from __future__ import annotations

import dataclasses
import functools
import math
import statistics

from timing_analysis import (
    VERDICT_METHOD as LEGACY_RULE,
    PairedTimingEvidence,
    evidence_fields,
    min_detectable_effect_ms,
    summarize_paired_timing,
)


FIXED_SAMPLE_RULE = "paired_mean_t_fixed_n_v3"
DECISION_RULES = (FIXED_SAMPLE_RULE, LEGACY_RULE)
DEFAULT_CONFIDENCE = 0.95
DEFAULT_POWER = 0.80


@dataclasses.dataclass(frozen=True)
class FixedSampleDecision:
    verdict: str
    reason: str
    mean_ms: float | None
    ci_low_ms: float | None
    ci_high_ms: float | None


@dataclasses.dataclass(frozen=True)
class FixedSampleEvidence(PairedTimingEvidence):
    """The usual evidence record plus the interval the verdict was read from."""

    confidence: float = DEFAULT_CONFIDENCE
    num_tests: int = 1
    mean_ci_low_ms: float | None = None
    mean_ci_high_ms: float | None = None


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


@functools.lru_cache(maxsize=None)
def t_critical(df: int, confidence: float = DEFAULT_CONFIDENCE) -> float:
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


def joint_confidence(confidence: float = DEFAULT_CONFIDENCE, num_tests: int = 1) -> float:
    """Confidence of each interval when any one of ``num_tests`` can decide."""

    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    if num_tests < 1:
        raise ValueError("num_tests must be >= 1")
    return 1.0 - (1.0 - confidence) / num_tests


def mean_interval_ms(
    deltas_ms: list[float], confidence: float = DEFAULT_CONFIDENCE, num_tests: int = 1
) -> tuple[float, float, float]:
    """Return (mean, CI low, CI high) of the paired differences."""

    if len(deltas_ms) < 2:
        raise ValueError("at least two pairs are required")
    mean = statistics.fmean(deltas_ms)
    critical = t_critical(len(deltas_ms) - 1, joint_confidence(confidence, num_tests))
    half_width = critical * statistics.stdev(deltas_ms) / math.sqrt(len(deltas_ms))
    return mean, mean - half_width, mean + half_width


def planned_pairs_for_effect(
    paired_stdev_ms: float,
    effect_ms: float,
    *,
    confidence: float = DEFAULT_CONFIDENCE,
    num_tests: int = 1,
    power: float = DEFAULT_POWER,
) -> int:
    """Pairs that detect a true ``effect_ms`` with about ``power``.

    ``paired_stdev_ms`` is the largest spread seen across the A/A sessions.
    """

    if paired_stdev_ms < 0.0 or effect_ms <= 0.0:
        raise ValueError("stdev must be >= 0 and effect must be > 0")
    if not 0.0 < power < 1.0:
        raise ValueError("power must be between 0 and 1")
    level = joint_confidence(confidence, num_tests)
    normal = statistics.NormalDist()
    z_level, z_power = normal.inv_cdf(0.5 + level / 2.0), normal.inv_cdf(power)
    # The normal approximation is slightly too small; the t value adds a few pairs.
    pairs = max(2, math.ceil(((z_level + z_power) * paired_stdev_ms / effect_ms) ** 2))
    while math.sqrt(pairs) * effect_ms < (t_critical(pairs - 1, level) + z_power) * paired_stdev_ms:
        pairs += 1
    return pairs


def decide_fixed_sample(
    deltas_ms: list[float],
    *,
    planned_pairs: int,
    confidence: float = DEFAULT_CONFIDENCE,
    num_tests: int = 1,
) -> FixedSampleDecision:
    """Judge one completed run. Positive differences mean the candidate is faster."""

    if planned_pairs < 2:
        raise ValueError("planned_pairs must be >= 2")
    level = joint_confidence(confidence, num_tests)
    count = len(deltas_ms)
    if count < 2:
        return FixedSampleDecision(
            "incomplete", f"only {count} of {planned_pairs} planned pairs completed.", None, None, None
        )
    mean, low, high = mean_interval_ms(deltas_ms, confidence, num_tests)
    summary = f"mean paired delta={mean:.3f}ms, {100.0 * level:.6g}% CI [{low:.3f}, {high:.3f}]ms, {count} pairs"
    if count != planned_pairs:
        verdict = "incomplete"
        detail = f"{planned_pairs} pairs were planned, so this run decides nothing."
    elif low > 0.0:
        verdict = "accepted"
        detail = "the whole interval is on the faster side of zero."
    elif high < 0.0:
        verdict = "rejected"
        detail = "the whole interval is on the slower side of zero."
    else:
        verdict = "not_confirmed"
        detail = (
            "the interval contains zero, so the candidate is not confirmed at this resolution. "
            "This is not evidence of no effect; a new attempt needs fresh pairs."
        )
    return FixedSampleDecision(verdict, f"{summary}; {detail}", mean, low, high)


def summarize_fixed_sample(
    control_samples_ms: list[float],
    candidate_samples_ms: list[float],
    *,
    planned_pairs: int,
    build_pass: bool = True,
    compare_pass: bool = True,
    guard_pass: bool = True,
    confidence: float = DEFAULT_CONFIDENCE,
    num_tests: int = 1,
    verdict_context: str = "",
) -> FixedSampleEvidence:
    """Return the usual evidence record with its verdict set by the fixed-sample rule."""

    evidence = summarize_paired_timing(
        control_samples_ms,
        candidate_samples_ms,
        build_pass=build_pass,
        compare_pass=compare_pass,
        verdict_context=verdict_context,
    )
    decision = decide_fixed_sample(
        evidence.paired_deltas_ms, planned_pairs=planned_pairs, confidence=confidence, num_tests=num_tests
    )
    verdict, reason = decision.verdict, decision.reason
    if not (build_pass and compare_pass):
        # The previous rule already rejects these, whatever the timing.
        verdict, reason = evidence.verdict, evidence.reason
    elif not guard_pass:
        verdict, reason = "rejected", f"a guard metric failed; {decision.reason}"
    record = {field.name: getattr(evidence, field.name) for field in dataclasses.fields(evidence)}
    # The tier, its constants, the minimum effect and the ladder belong to the previous rule.
    record.update(
        verdict=verdict,
        reason=reason,
        verdict_method=FIXED_SAMPLE_RULE,
        required_pairs=planned_pairs,
        confidence_tier_name=None,
        confidence_margin_ms=None,
        confidence_ci_width_ms=None,
        confidence_decisiveness=None,
        delta_min_ms_used=None,
        decisive_k_used=None,
        sign_min_used=None,
        escalation_steps_used=(),
        mde_ms=min_detectable_effect_ms(
            evidence.paired_stdev_ms,
            evidence.paired_sample_count,
            alpha=1.0 - joint_confidence(confidence, num_tests),
        ),
        power_at_observed_effect=None,
    )
    return FixedSampleEvidence(
        **record,
        confidence=confidence,
        num_tests=num_tests,
        mean_ci_low_ms=decision.ci_low_ms,
        mean_ci_high_ms=decision.ci_high_ms,
    )


def decision_fields(evidence: PairedTimingEvidence, **kwargs: object) -> dict[str, str]:
    """``evidence_fields`` plus the numbers the fixed-sample rule used."""

    fields = evidence_fields(evidence, **kwargs)
    if not isinstance(evidence, FixedSampleEvidence):
        return fields
    fields["planned_pairs"] = str(evidence.required_pairs)
    fields["confidence"] = f"{evidence.confidence:g}"
    fields["num_tests"] = str(evidence.num_tests)
    if evidence.mean_ci_low_ms is not None and evidence.mean_ci_high_ms is not None:
        fields["mean_ci_low_ms"] = f"{evidence.mean_ci_low_ms:.3f}"
        fields["mean_ci_high_ms"] = f"{evidence.mean_ci_high_ms:.3f}"
    return fields
