"""
Selectivity-aware plan advisor for two-field range queries in MongoDB.

MongoDB picks a plan with a short "race" between candidate plans
(first past the post). The race never considers a collection scan when an
index exists, so it misses cases where a scan is faster.

This advisor works differently:
  1. It keeps a small random sample of the collection (MongoDB $sample).
  2. For each query it estimates the selectivity of the range on field a
     and on field b from that sample.
  3. It predicts the cost of every available plan with a small linear
     cost model and picks the cheapest one.
  4. The caller runs the query with hint() set to that plan.

Two decision rules are provided:
  - "threshold": use the index whose range is narrowest; scan the
    collection instead if even that range selects more than `threshold`
    of the documents. Needs no calibration.
  - "cost": predict each plan's time with a linear model fitted on a few
    calibration queries, and pick the plan with the lowest prediction.

Plan codes match the original harness:
  1 = aIdx, 2 = bIdx, 3 = coverIdx, 4 = collection scan
"""

import numpy as np

PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL = 1, 2, 3, 4
PLAN_NAMES = {PLAN_A: "aIdx", PLAN_B: "bIdx", PLAN_COVER: "coverIdx", PLAN_COLL: "COLLSCAN"}
HINTS = {PLAN_A: "aIdx", PLAN_B: "bIdx", PLAN_COVER: "coverIdx", PLAN_COLL: [("$natural", 1)]}


# ---------------------------------------------------------------------------
# Selectivity estimation
# ---------------------------------------------------------------------------

class SampleEstimator:
    """Estimates range selectivity from a random sample of (a, b) values."""

    def __init__(self, a_values, b_values):
        self.a = np.sort(np.asarray(a_values))
        self.b = np.sort(np.asarray(b_values))
        self.n = len(self.a)

    @classmethod
    def from_collection(cls, collection, sample_size):
        """Draw a sample with MongoDB's $sample stage."""
        docs = list(collection.aggregate([
            {"$sample": {"size": int(sample_size)}},
            {"$project": {"_id": 0, "a": 1, "b": 1}},
        ]))
        return cls([d["a"] for d in docs], [d["b"] for d in docs])

    @classmethod
    def from_arrays(cls, a_all, b_all, sample_size, rng):
        """Draw a sample from in-memory data (used for offline evaluation)."""
        idx = rng.choice(len(a_all), size=int(sample_size), replace=False)
        return cls(a_all[idx], b_all[idx])

    def _range_fraction(self, sorted_vals, lo, hi):
        # Queries in the harness use lo <= x < hi
        left = np.searchsorted(sorted_vals, lo, side="left")
        right = np.searchsorted(sorted_vals, hi, side="left")
        return (right - left) / self.n

    def estimate(self, a_lo, a_hi, b_lo, b_hi):
        return (self._range_fraction(self.a, a_lo, a_hi),
                self._range_fraction(self.b, b_lo, b_hi))


# ---------------------------------------------------------------------------
# Cost model
# ---------------------------------------------------------------------------

def _features(plan, sa, sb):
    """Features of the linear cost model for one plan.

    Index on a field: time grows with the keys scanned (sel of that field)
    and with the matching documents returned (sa * sb).
    Covering index: scans the a-range in the index, filters b there.
    Collection scan: a fixed cost plus the documents returned.
    """
    both = sa * sb
    if plan == PLAN_A:
        return [sa, both, 1.0]
    if plan == PLAN_B:
        return [sb, both, 1.0]
    if plan == PLAN_COVER:
        return [sa, both, 1.0]
    return [both, 1.0]          # collection scan


class CostModel:
    """One least-squares linear model per plan: time_ms ~ w . features."""

    def __init__(self):
        self.weights = {}

    def fit(self, rows):
        """rows: iterable of (sel_a, sel_b, {plan: time_ms})."""
        by_plan = {}
        for sa, sb, times in rows:
            for plan, t in times.items():
                if t is None or np.isnan(t):
                    continue
                by_plan.setdefault(plan, ([], []))
                by_plan[plan][0].append(_features(plan, sa, sb))
                by_plan[plan][1].append(t)
        for plan, (X, y) in by_plan.items():
            w, *_ = np.linalg.lstsq(np.array(X), np.array(y), rcond=None)
            self.weights[plan] = w
        return self

    def predict(self, plan, sa, sb):
        return float(np.dot(self.weights[plan], _features(plan, sa, sb)))

    def describe(self):
        return {PLAN_NAMES[p]: np.round(w, 2).tolist() for p, w in self.weights.items()}


# ---------------------------------------------------------------------------
# The advisor
# ---------------------------------------------------------------------------

class PlanAdvisor:
    """
    available_plans: the plans that exist on the collection,
                     e.g. {PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL}
    rule:            "threshold" or "cost"
    threshold:       selectivity above which a collection scan is chosen
                     (threshold rule only)
    allow_collscan:  set False to see what the rule does without scans
                     (ablation)
    """

    def __init__(self, available_plans, rule="cost", threshold=0.4,
                 cost_model=None, allow_collscan=True):
        self.available = set(available_plans)
        self.rule = rule
        self.threshold = threshold
        self.cost_model = cost_model
        self.allow_collscan = allow_collscan
        if rule == "cost" and cost_model is None:
            raise ValueError("The cost rule needs a fitted CostModel")

    def _candidates(self):
        c = set(self.available)
        if not self.allow_collscan:
            c.discard(PLAN_COLL)
        return c

    def choose(self, sa, sb):
        cands = self._candidates()
        if self.rule == "cost":
            return min(cands, key=lambda p: (self.cost_model.predict(p, sa, sb), p))

        # threshold rule: use the index with the narrowest range;
        # scan the collection if even that range is wider than the threshold
        sel = {PLAN_A: sa, PLAN_B: sb, PLAN_COVER: sa}
        prefer = {PLAN_COVER: 0, PLAN_A: 1, PLAN_B: 2}   # cover wins ties
        index_plans = [p for p in (PLAN_COVER, PLAN_A, PLAN_B) if p in cands]
        if not index_plans:
            return PLAN_COLL
        best = min(index_plans, key=lambda p: (sel[p], prefer[p]))
        if PLAN_COLL in cands and sel[best] > self.threshold:
            return PLAN_COLL
        return best


# ---------------------------------------------------------------------------
# Helpers for live use with pymongo
# ---------------------------------------------------------------------------

def available_plans_for(collection):
    names = set(collection.index_information().keys())
    plans = {PLAN_COLL}
    for p in (PLAN_A, PLAN_B, PLAN_COVER):
        if PLAN_NAMES[p] in names:
            plans.add(p)
    return plans


def run_with_advice(collection, advisor, estimator, query, projection=None):
    """Estimate, choose a plan and run the query with that hint.

    Returns (plan, documents).
    """
    projection = projection or {"_id": 0, "a": 1, "b": 1}
    sa, sb = estimator.estimate(query["a"]["$gte"], query["a"]["$lt"],
                                query["b"]["$gte"], query["b"]["$lt"])
    plan = advisor.choose(sa, sb)
    docs = list(collection.find(query, projection).hint(HINTS[plan]))
    return plan, docs
