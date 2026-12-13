"""Shared helpers for the live scripts (live_eval, ext_bench, cache_concurrency).

All live scripts use their own databases (advisor_dev, advisor_ext), so they
never touch the baseline database experiment0.
"""

import os
import sys
import time

import numpy as np
from pymongo import MongoClient

from advisor import (PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL, HINTS, PLAN_NAMES)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "experiment"))

SETUP_INDEXES = {
    "cover": ["aIdx", "bIdx", "coverIdx"],
    "both": ["aIdx", "bIdx"],
    "single": ["bIdx"],
}
PROJECTION = {"_id": 0, "a": 1, "b": 1}


def connect(uri="mongodb://localhost/"):
    client = MongoClient(uri)
    client.admin.command("ping")
    return client


def load_arrays(path):
    data = np.loadtxt(path, delimiter=",", dtype=np.int64)
    return data[:, 0], data[:, 1]


def build_collection(coll, a_all, b_all, batch=50_000):
    """Drop and reload the collection from arrays."""
    coll.drop()
    n = len(a_all)
    for start in range(0, n, batch):
        a_part = a_all[start:start + batch].tolist()
        b_part = b_all[start:start + batch].tolist()
        coll.insert_many([{"a": a, "b": b} for a, b in zip(a_part, b_part)], ordered=False)
    return coll.estimated_document_count()


def set_indexes(coll, setup):
    """Make the collection's indexes match one of the three setups."""
    wanted = SETUP_INDEXES[setup]
    existing = set(coll.index_information().keys()) - {"_id_"}
    for name in existing - set(wanted):
        coll.drop_index(name)
    if "aIdx" in wanted and "aIdx" not in existing:
        coll.create_index("a", name="aIdx")
    if "bIdx" in wanted and "bIdx" not in existing:
        coll.create_index("b", name="bIdx")
    if "coverIdx" in wanted and "coverIdx" not in existing:
        coll.create_index([("a", 1), ("b", 1)], name="coverIdx")
    return sorted(coll.index_information().keys())


def plans_for_setup(setup):
    return {"cover": {PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL},
            "both": {PLAN_A, PLAN_B, PLAN_COLL},
            "single": {PLAN_B, PLAN_COLL}}[setup]


def make_query(a_lo, a_hi, b_lo, b_hi):
    # Same form as experiment/save_load.py load_query()
    return {"a": {"$gte": int(a_lo), "$lt": int(a_hi)},
            "b": {"$gte": int(b_lo), "$lt": int(b_hi)}}


def explain_time(coll, query, plan):
    """Server-side execution time (ms) of one forced plan, as the harness measures it."""
    ex = coll.find(query, PROJECTION).hint(HINTS[plan]).explain()
    return ex["executionStats"]["executionTimeMillis"]


def mongo_choice(coll, query):
    """The plan MongoDB's optimizer picks (explain always re-plans)."""
    wp = str(coll.find(query, PROJECTION).explain()["queryPlanner"]["winningPlan"])
    for name, code in (("coverIdx", PLAN_COVER), ("aIdx", PLAN_A), ("bIdx", PLAN_B)):
        if name in wp:
            return code
    return PLAN_COLL


def clear_plan_cache(db, coll_name):
    db.command("planCacheClear", coll_name)


def timed_find(coll, query, hint=None):
    """Client-side wall time (ms) to run a query and fetch all results."""
    t0 = time.perf_counter()
    cur = coll.find(query, PROJECTION)
    if hint is not None:
        cur = cur.hint(hint)
    n = sum(1 for _ in cur)
    return (time.perf_counter() - t0) * 1000.0, n


def percentile(xs, p):
    return float(np.percentile(np.asarray(xs, dtype=float), p)) if len(xs) else float("nan")


def plan_name(p):
    return PLAN_NAMES[p]
