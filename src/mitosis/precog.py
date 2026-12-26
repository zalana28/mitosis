"""PRECOG: speculative futures for a stateful service.

A stateful service spends most of its life idle, waiting for the next request.
PRECOG spends that idle time living in the future: it forks the running service
into K universes (a Virtax Point is the "now") and each universe *executes* one
predicted next request — including its writes. When the real request arrives:

  * a universe that guessed right has already finished: its answer is returned
    immediately and that universe is promoted to be the new primary (its state
    *is* the post-request state — nothing is replayed or rolled back);
  * otherwise the request runs on the primary as usual and every speculative
    universe is discarded.

Speculation is safe here for a reason that only whole-machine fork gives: a
speculative universe's writes never happened anywhere but inside a throwaway
copy of the machine. There is no compensation log and nothing to undo.

This module holds the predictor and the deterministic request traces; the live
controller is scripts/precog_demo.py.
"""

from __future__ import annotations

import hashlib
import random
import statistics
from collections import Counter


class LFUPredictor:
    """Least-surprise predictor: the K most frequent requests of the recent past.

    It only ever sees requests that already happened (`observe`); ties are
    broken by recency so a burst keeps predicting its own members.
    """

    def __init__(self, *, window: int = 8, k: int = 4) -> None:
        if window < 1 or k < 1:
            raise ValueError("window and k must be >= 1")
        self.window = window
        self.k = k
        self.history: list = []

    def observe(self, request) -> None:
        self.history.append(request)
        if len(self.history) > self.window:
            self.history.pop(0)

    def predict(self) -> list:
        counts = Counter(self.history)
        recency = {r: i for i, r in enumerate(self.history)}
        ranked = sorted(counts, key=lambda r: (-counts[r], -recency[r]))
        return ranked[: self.k]


def make_trace(mode: str, steps: int, seed: int, space: int = 12) -> list[int]:
    """Deterministic request trace.

    "skewed"  — bursty, Zipf-like popularity over `space` request types whose
                hot set drifts over time: what real request streams look like
                (a few requests dominate, but not always the same few).
    "uniform" — every request drawn uniformly from a large `space`: an
                unpredictable stream, the control experiment.

    The id of a request says nothing about its popularity (ranks are shuffled),
    so the predictor cannot shortcut from the id.
    """
    rng = random.Random(f"MITOSIS/PRECOG/trace/{mode}/{seed}")
    out: list[int] = []
    recent: list[int] = []
    ranks = list(range(space))
    rng.shuffle(ranks)
    if mode == "uniform":
        return [rng.randrange(space) for _ in range(steps)]
    if mode != "skewed":
        raise ValueError(f"unknown trace mode {mode!r}")
    weights = [1.0 / (r ** 1.1) for r in range(1, space + 1)]
    for step in range(steps):
        if recent and rng.random() < 0.5:
            req = rng.choice(recent[-3:])
        else:
            req = ranks[rng.choices(range(space), weights=weights)[0]]
        out.append(req)
        recent.append(req)
        if step % 6 == 5:  # the hot set drifts: a random request rises to the top
            i = rng.randrange(space)
            ranks[0], ranks[i] = ranks[i], ranks[0]
    return out


def trace_sha256(trace: list[int]) -> str:
    return hashlib.sha256(",".join(str(int(r)) for r in trace).encode()).hexdigest()


def stats(values: list[float]) -> dict | None:
    if not values:
        return None
    return {"n": len(values), "median": round(statistics.median(values), 2), "min": round(min(values), 2), "max": round(max(values), 2)}
