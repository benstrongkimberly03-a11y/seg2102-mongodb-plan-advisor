"""
Live check of the plan advisor against a running MongoDB 7.0 server.

What it does, for each index setup (cover, both, single):
  1. Loads the cover run's 100,000 documents into advisor_dev.uniform
     (a separate database; experiment0 is not touched).
  2. Draws one $sample of the collection for selectivity estimates.
  3. Calibrates the cost model on 50 queries from one saved query set.
  4. Runs queries from a different saved query set. For every query it records:
       - the time of every forced plan (explain, as the original harness does);
       - MongoDB's own choice;
       - the advisor's choice and how long the advice took;
       - client-side wall time of the default query (plan cache cleared first)
         and of the advised query (hint + advice time).

Usage (from the repository root, with MongoDB running):
    .\\venv\\Scripts\\python.exe advisor\\live_eval.py
    .\\venv\\Scripts\\python.exe advisor\\live_eval.py --limit 200      # quick test
Outputs go to results/advisor_live/.
"""

import argparse
import csv
import glob
import json
import os
import time

import numpy as np

from advisor import CostModel, PlanAdvisor, SampleEstimator, HINTS, PLAN_NAMES
from bench_common import (REPO, build_collection, clear_plan_cache, connect, explain_time,
                          load_arrays, make_query, mongo_choice, percentile,
                          plans_for_setup, set_indexes, timed_find)
from offline_eval import load_queries


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setups", nargs="+", default=["cover", "both", "single"])
    ap.add_argument("--limit", type=int, default=1000, help="test queries per setup")
    ap.add_argument("--sample", type=int, default=1000)
    ap.add_argument("--calib", type=int, default=50)
    ap.add_argument("--db", default="advisor_dev")
    ap.add_argument("--uri", default="mongodb://localhost/")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=os.path.join(REPO, "results", "advisor_live"))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    rng = np.random.default_rng(args.seed)
    client = connect(args.uri)
    db = client[args.db]
    coll = db["uniform"]

    base = os.path.join(REPO, "results", "cover")
    a_all, b_all = load_arrays(os.path.join(base, "assets", "dataset", "uniform_dist.txt"))
    qfiles = sorted(glob.glob(os.path.join(base, "assets", "query", "uniform", "query_*.txt")))
    test_q = load_queries(qfiles[0])
    calib_q = load_queries(qfiles[1])

    print("MongoDB server version:", client.server_info()["version"])
    t0 = time.time()
    n = build_collection(coll, a_all, b_all)
    print("Loaded {} documents into {}.uniform in {:.1f} s".format(n, args.db, time.time() - t0))

    summary = {}
    for setup in args.setups:
        plans = sorted(plans_for_setup(setup))
        print("\n== Setup: {}  indexes: {}".format(setup, set_indexes(coll, setup)))

        # 1. sample for selectivity estimates
        t = time.perf_counter()
        est = SampleEstimator.from_collection(coll, args.sample)
        sample_ms = (time.perf_counter() - t) * 1000
        print("$sample of {} documents: {:.1f} ms".format(args.sample, sample_ms))

        # 2. calibration
        t = time.perf_counter()
        rows = []
        for i in rng.choice(len(calib_q), size=args.calib, replace=False):
            a_lo, a_hi, b_lo, b_hi, _, _ = calib_q[int(i)]
            q = make_query(a_lo, a_hi, b_lo, b_hi)
            sa = coll.count_documents({"a": q["a"]}) / n
            sb = coll.count_documents({"b": q["b"]}) / n
            rows.append((sa, sb, {p: explain_time(coll, q, p) for p in plans}))
        model = CostModel().fit(rows)
        calib_s = time.perf_counter() - t
        print("Calibration on {} queries: {:.1f} s  model: {}".format(args.calib, calib_s, model.describe()))
        advisor = PlanAdvisor(plans, rule="cost", cost_model=model)

        # 3. test queries
        order = rng.permutation(len(test_q))[:args.limit]
        out_rows = []
        for k, i in enumerate(order):
            a_lo, a_hi, b_lo, b_hi, b_i, a_i = test_q[int(i)]
            q = make_query(a_lo, a_hi, b_lo, b_hi)

            forced = {p: explain_time(coll, q, p) for p in plans}
            best_t, best_p = min((forced[p], p) for p in plans)
            m_plan = mongo_choice(coll, q)

            t = time.perf_counter()
            sa, sb = est.estimate(a_lo, a_hi, b_lo, b_hi)
            a_plan = advisor.choose(sa, sb)
            advice_ms = (time.perf_counter() - t) * 1000

            clear_plan_cache(db, "uniform")
            wall_default, n1 = timed_find(coll, q)
            wall_advised, n2 = timed_find(coll, q, HINTS[a_plan])
            assert n1 == n2, "advised query returned a different number of documents"

            def factor(p):
                return forced[p] / best_t if best_t != 0 else 1.0

            out_rows.append({
                "b_i": b_i, "a_i": a_i, "est_sel_a": round(sa, 4), "est_sel_b": round(sb, 4),
                **{"t_" + PLAN_NAMES[p]: forced[p] for p in plans},
                "best_plan": PLAN_NAMES[best_p], "mongo_plan": PLAN_NAMES[m_plan],
                "advisor_plan": PLAN_NAMES[a_plan],
                "mongo_correct": int(m_plan == best_p), "advisor_correct": int(a_plan == best_p),
                "mongo_impact": round(factor(m_plan), 4), "advisor_impact": round(factor(a_plan), 4),
                "advice_ms": round(advice_ms, 4),
                "wall_default_ms": round(wall_default, 3),
                "wall_advised_ms": round(wall_advised + advice_ms, 3),
                "docs_returned": n1,
            })
            if (k + 1) % 100 == 0:
                print("  {}/{} queries".format(k + 1, len(order)))

        path = os.path.join(args.out, "{}_live.csv".format(setup))
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
            w.writeheader()
            w.writerows(out_rows)

        col = lambda k: [r[k] for r in out_rows]
        s = {
            "queries": len(out_rows),
            "sample_ms": round(sample_ms, 2),
            "calibration_s": round(calib_s, 2),
            "cost_model": model.describe(),
            "mongo_accuracy": round(100 * np.mean(col("mongo_correct")), 2),
            "advisor_accuracy": round(100 * np.mean(col("advisor_correct")), 2),
            "mongo_impact": round(float(np.mean(col("mongo_impact"))), 4),
            "advisor_impact": round(float(np.mean(col("advisor_impact"))), 4),
            "advice_ms_mean": round(float(np.mean(col("advice_ms"))), 4),
            "wall_default_total_s": round(sum(col("wall_default_ms")) / 1000, 2),
            "wall_advised_total_s": round(sum(col("wall_advised_ms")) / 1000, 2),
            "wall_default_p95_ms": round(percentile(col("wall_default_ms"), 95), 2),
            "wall_advised_p95_ms": round(percentile(col("wall_advised_ms"), 95), 2),
        }
        summary[setup] = s
        print("MongoDB : accuracy {mongo_accuracy}%  impact {mongo_impact}  wall total {wall_default_total_s} s  p95 {wall_default_p95_ms} ms".format(**s))
        print("Advisor : accuracy {advisor_accuracy}%  impact {advisor_impact}  wall total {wall_advised_total_s} s  p95 {wall_advised_p95_ms} ms".format(**s))
        print("Advice overhead per query: {} ms".format(s["advice_ms_mean"]))

    with open(os.path.join(args.out, "live_summary.json"), "w") as f:
        json.dump({"server_version": client.server_info()["version"], "setups": summary}, f, indent=2)
    print("\nSaved results to", args.out)


if __name__ == "__main__":
    main()
