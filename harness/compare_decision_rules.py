#!/usr/bin/env python3
"""Compare the v1 gate with the fixed-sample rule on the published timing noise.

Pairs are drawn with replacement from the 30 byte-identical null candidates in
publication_v2, as a percentage of each control median, with a random sign so
that the true effect is exactly zero. A known effect is then added. Nothing in
publication_v2 is changed and no recorded verdict is re-judged.

    python harness/compare_decision_rules.py
"""

from __future__ import annotations

import json
import random
import statistics
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from fixed_sample_decision import decide_fixed_sample
from timing_analysis import DEFAULT_SAMPLE_ESCALATION_STEPS, summarize_paired_timing

EVIDENCE = (
    Path(__file__).resolve().parents[1]
    / "v2_fmt_public_formal_experiment/publication_v2/candidate_evidence.jsonl"
)
EFFECTS = (0.0, 1.0, 2.0, 3.0, 5.0, 6.5, 10.0)
TRIALS = 4000
MIN_EFFECT = 0.5
V1_VARIANTS = {"v1": {}, "v1_no_sign": {"sign_min": 0.0}, "v1_no_width": {"decisive_k": 0.0}}


def noise_pool() -> list[float]:
    pool: list[float] = []
    for line in EVIDENCE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["oracle_label"] == "FALSE":
            judge = row["final_judge"]
            pool += [100.0 * float(v) / judge["control_median_ms"] for v in judge["paired_deltas_ms"].split(",")]
    return pool


def v1_ladder(draw, **relaxed: float) -> bool:
    """The v1 gate with its 4/8/12 escalation; control median scaled to 100 ms."""

    deltas: list[float] = []
    for depth in DEFAULT_SAMPLE_ESCALATION_STEPS:
        deltas += [draw() for _ in range(depth - len(deltas))]
        result = summarize_paired_timing([100.0] * depth, [100.0 - d for d in deltas], required_pairs=4, **relaxed)
        if result.verdict != "NOISY_PENDING":
            return result.verdict == "accepted"
    return False


def rate(job: tuple[str, int, float]) -> float:
    rule, pairs, effect = job
    rng = random.Random(f"{rule}/{pairs}/{effect}")
    pool = noise_pool()

    def draw() -> float:
        return rng.choice((-1.0, 1.0)) * rng.choice(pool) + effect

    hits = 0
    for _ in range(TRIALS):
        if rule in V1_VARIANTS:
            hits += v1_ladder(draw, **V1_VARIANTS[rule])
        else:
            decision = decide_fixed_sample(
                [draw() for _ in range(pairs)], planned_pairs=pairs, min_effect_ms=MIN_EFFECT
            )
            hits += decision.verdict == "accepted"
    return hits / TRIALS


def main() -> None:
    pool = noise_pool()
    print(f"noise pool: {len(pool)} pairs, sd {statistics.stdev(pool):.2f}% of the control median")
    print("share of runs accepted automatically, by true effect")
    print("rule".ljust(24) + "".join(f"{e:>8.1f}%" for e in EFFECTS))
    rules = (
        ("v1", 12, "v1, ladder 4/8/12"),
        ("v1_no_sign", 12, "v1, no sign threshold"),
        ("v1_no_width", 12, "v1, no decisive_k"),
        ("fixed", 16, "fixed sample, 16 pairs"),
        ("fixed", 24, "fixed sample, 24 pairs"),
    )
    with ProcessPoolExecutor() as workers:
        rates = list(workers.map(rate, [(r, n, e) for r, n, _ in rules for e in EFFECTS]))
    for i, (_, _, label) in enumerate(rules):
        row = rates[i * len(EFFECTS) : (i + 1) * len(EFFECTS)]
        print(label.ljust(24) + "".join(f"{100 * value:>8.1f}%" for value in row))


if __name__ == "__main__":
    main()
