"""
Plan cache and concurrent clients: end-to-end latency, p95 and throughput.

The baseline harness only uses explain(), which always re-plans, so the plan
cache never comes into play. Real applications run find() and MongoDB caches
the winning plan per query shape. All our queries have the same shape
(range on a and range on b), so one cached plan is reused for very different
selectivities.

Part A (plan cache, one client):
  - default, cache cleared before every query (what the paper measures)
  - default, cache ON (normal production behaviour)
  - advisor (hint chosen per query from the sample estimate)

Part B (concurrent clients): 1, 2, 4 and 8 threads run the same queries,
default (cache on) vs advisor; we report throughput and p50/p95 latency.

Usage (from the repository root, after live_eval.py has loaded advisor_dev.uniform):
    .\\venv\\Scripts\\python.exe advisor\\cache_concurrency.py
Outputs go to results/cache_concurrency/.
"""

import argparse
import glob
import json
import os
import threading
import time

import numpy as np

from advisor import CostModel, PlanAdvisor, SampleEstimator, HINTS
from bench_common import (REPO, build_collection, clear_plan_cache, connect, explain_time,
                          load_arrays, make_query, percentile, plans_for_setup,
                          set_indexes, timed_find)
from offline_eval import load_queries


def latency_stats(lat_ms, wall_s):
    return {"queries": len(lat_ms),
            "total_s": round(wall_s, 2),
            "throughput_qps": round(len(lat_ms) / wall_s, 2),
            "mean_ms": round(float(np.mean(lat_ms)), 2),
            "p50_ms": round(percentile(lat_ms, 50), 2),
            "p95_ms": round(percentile(lat_ms, 95), 2),
            "p99_ms": round(percentile(lat_ms, 99), 2),
            "max_ms": round(float(np.max(lat_ms)), 2)}


def run_parallel(coll, queries, threads, advise=None):
    """Runs all queries split over `threads` workers. Returns (latencies, wall seconds)."""
    lat = [None] * len(queries)
    nxt = {"i": 0}
    lock = threading.Lock()

    def worker():
        while True:
            with lock:
                i = nxt["i"]
                nxt["i"] += 1
            if i >= len(queries):
                return
            q, bounds = queries[i]
            t0 = time.perf_counter()
            hint = HINTS[advise(bounds)] if advise else None
            ms, _ = timed_find(coll, q, hint)
            lat[i] = (time.perf_counter() - t0) * 1000.0

    ts = [threading.Thread(target=worker) for _ in range(threads)]
    t0 = time.perf_counter()
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return lat, time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", default="both", choices=["cover", "both", "single"])
    ap.add_argument("--queries", type=int, default=1000)
    ap.add_argument("--threads", type=int, nargs="+", default=[1, 2, 4, 8])
    ap.add_argument("--sample", type=int, default=1000)
    ap.add_argument("--calib", type=int, default=50)
    ap.add_argument("--db", default="advisor_dev")
    ap.add_argument("--uri", default="mongodb://localhost/")
    ap.add_argument("--seed", type=int, default=3)
    args = ap.parse_args()

    out = os.path.join(REPO, "results", "cache_concurrency")
    os.makedirs(out, exist_ok=True)
    rng = np.random.default_rng(args.seed)
    client = connect(args.uri)
    db = client[args.db]
    coll = db["uniform"]

    base = os.path.join(REPO, "results", "cover")
    if coll.estimated_document_count() != 100000:
        a_all, b_all = load_arrays(os.path.join(base, "assets", "dataset", "uniform_dist.txt"))
        build_collection(coll, a_all, b_all)
    n = coll.estimated_document_count()
    plans = sorted(plans_for_setup(args.setup))
    print("MongoDB", client.server_info()["version"], " setup:", args.setup, set_indexes(coll, args.setup))

    qfiles = sorted(glob.glob(os.path.join(base, "assets", "query", "uniform", "query_*.txt")))
    raw = load_queries(qfiles[2])
    pick = rng.permutation(len(raw))[:args.queries]
    workload = []
    for i in pick:
        a_lo, a_hi, b_lo, b_hi, _, _ = raw[int(i)]
        workload.append((make_query(a_lo, a_hi, b_lo, b_hi), (a_lo, a_hi, b_lo, b_hi)))

    # advisor: sample + calibration on another query set
    est = SampleEstimator.from_collection(coll, args.sample)
    calib = load_queries(qfiles[1])
    rows = []
    for i in rng.choice(len(calib), size=args.calib, replace=False):
        a_lo, a_hi, b_lo, b_hi, _, _ = calib[int(i)]
        q = make_query(a_lo, a_hi, b_lo, b_hi)
        sa = coll.count_documents({"a": q["a"]}) / n
        sb = coll.count_documents({"b": q["b"]}) / n
        rows.append((sa, sb, {p: explain_time(coll, q, p) for p in plans}))
    advisor = PlanAdvisor(plans, rule="cost", cost_model=CostModel().fit(rows))
    advise = lambda bnd: advisor.choose(*est.estimate(*bnd))

    # warm-up so the first mode does not pay for a cold cache
    for q, _ in workload[:50]:
        timed_find(coll, q)

    results = {"setup": args.setup, "queries": len(workload), "part_a": {}, "part_b": {}}

    # ---- Part A: plan cache, single client
    print("\nPart A: plan cache (1 client)")
    lat = []
    t0 = time.perf_counter()
    for q, _ in workload:
        clear_plan_cache(db, "uniform")
        t1 = time.perf_counter()
        timed_find(coll, q)
        lat.append((time.perf_counter() - t1) * 1000)
    results["part_a"]["default_cache_cleared"] = latency_stats(lat, time.perf_counter() - t0)

    clear_plan_cache(db, "uniform")
    lat, wall = run_parallel(coll, workload, 1)
    results["part_a"]["default_cache_on"] = latency_stats(lat, wall)
    try:
        cached = list(coll.aggregate([{"$planCacheStats": {}}]))
        results["part_a"]["cache_entries"] = len(cached)
        results["part_a"]["cached_plans"] = [str(c.get("cachedPlan", c.get("planCacheKey")))[:300] for c in cached]
    except Exception as e:  # $planCacheStats needs MongoDB 4.2+
        results["part_a"]["cache_entries"] = "n/a ({})".format(e)

    lat, wall = run_parallel(coll, workload, 1, advise)
    results["part_a"]["advisor"] = latency_stats(lat, wall)
    for k, v in results["part_a"].items():
        if isinstance(v, dict):
            print("  {:<24s} total {total_s:7.2f} s   mean {mean_ms:7.2f} ms   p95 {p95_ms:7.2f} ms".format(k, **v))

    # ---- Part B: concurrent clients
    print("\nPart B: concurrent clients")
    for t in args.threads:
        for mode in ("default", "advisor"):
            clear_plan_cache(db, "uniform")
            lat, wall = run_parallel(coll, workload, t, advise if mode == "advisor" else None)
            s = latency_stats(lat, wall)
            results["part_b"]["{}_{}t".format(mode, t)] = s
            print("  {:<8s} {} threads: {throughput_qps:7.2f} q/s   p50 {p50_ms:7.2f} ms   p95 {p95_ms:7.2f} ms".format(mode, t, **s))

    results["server_version"] = client.server_info()["version"]
    with open(os.path.join(out, "results_{}.json".format(args.setup)), "w") as f:
        json.dump(results, f, indent=2)
    print("\nSaved to", out)


if __name__ == "__main__":
    main()
