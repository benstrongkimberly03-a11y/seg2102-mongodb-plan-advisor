"""
Extension benchmark: other data distributions and a larger dataset.

For one data distribution and size it:
  1. Generates the data with the original authors' generators
     (experiment/db_builder.py), so normal and zipfian data match the paper's code.
  2. Loads it into advisor_ext.<name> and creates the indexes of one setup.
  3. Builds one query per grid cell. Instead of the harness's random retries
     (which can take hours on skewed data), each range is cut directly from the
     sorted values, so its selectivity lands in the wanted cell.
  4. For every cell, records the time of every forced plan, MongoDB's choice
     and the advisor's choice (cost model calibrated on separate queries).

Usage (from the repository root):
    .\\venv\\Scripts\\python.exe advisor\\ext_bench.py --dist normal
    .\\venv\\Scripts\\python.exe advisor\\ext_bench.py --dist zipfian
    .\\venv\\Scripts\\python.exe advisor\\ext_bench.py --dist uniform --size 1000000 --grid 20
Outputs go to results/extensions/<dist>_<size>_<setup>/.
"""

import argparse
import json
import os
import time

import numpy as np

from advisor import CostModel, PlanAdvisor, SampleEstimator, PLAN_COLL, PLAN_NAMES
from bench_common import (REPO, build_collection, connect, explain_time, load_arrays,
                          make_query, mongo_choice, plans_for_setup, set_indexes)
from offline_eval import comprehensive_metrics, save_charts

import db_builder  # authors' generators (experiment/ is on sys.path via bench_common)


def generate(dist, size, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        print("Generating {} data with {} documents...".format(dist, size))
        gen = {"uniform": db_builder.generate_uniform_dataset,
               "normal": db_builder.generate_normal_dataset,
               "zipfian": db_builder.generate_zipfian_dataset,
               "linear": db_builder.generate_linear_dataset}[dist]
        gen(size, path)
    return load_arrays(path)


def range_for(sorted_vals, target_sel, rng):
    """[lo, hi) on one field whose selectivity is close to target_sel."""
    n = len(sorted_vals)
    k = max(1, int(round(target_sel * n)))
    start = int(rng.integers(0, n - k + 1))
    lo = int(sorted_vals[start])
    hi = int(sorted_vals[start + k - 1]) + 1
    actual = (np.searchsorted(sorted_vals, hi, "left") - np.searchsorted(sorted_vals, lo, "left")) / n
    return lo, hi, actual


def make_cell_queries(a_sorted, b_sorted, g, rng, tries=50):
    """One query per cell (b_i, a_i). Cells that skewed data cannot reach are skipped."""
    out = {}
    for b_i in range(g):
        for a_i in range(g):
            for _ in range(tries):
                b_lo, b_hi, sb = range_for(b_sorted, rng.uniform(b_i / g, (b_i + 1) / g), rng)
                if min(int(sb * g), g - 1) != b_i:
                    continue
                a_lo, a_hi, sa = range_for(a_sorted, rng.uniform(a_i / g, (a_i + 1) / g), rng)
                if min(int(sa * g), g - 1) != a_i:
                    continue
                out[(b_i, a_i)] = (a_lo, a_hi, b_lo, b_hi, sa, sb)
                break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", default="normal", choices=["uniform", "normal", "zipfian", "linear"])
    ap.add_argument("--size", type=int, default=100000)
    ap.add_argument("--grid", type=int, default=50)
    ap.add_argument("--setup", default="both", choices=["cover", "both", "single"])
    ap.add_argument("--sample", type=int, default=1000)
    ap.add_argument("--calib", type=int, default=50)
    ap.add_argument("--db", default="advisor_ext")
    ap.add_argument("--uri", default="mongodb://localhost/")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = np.random.default_rng(args.seed)
    name = "{}_{}_{}".format(args.dist, args.size, args.setup)
    out = os.path.join(REPO, "results", "extensions", name)
    os.makedirs(out, exist_ok=True)
    t_start = time.time()

    a_all, b_all = generate(args.dist, args.size,
                            os.path.join(REPO, "results", "extensions", "datasets",
                                         "{}_{}.txt".format(args.dist, args.size)))
    client = connect(args.uri)
    coll = client[args.db]["{}_{}".format(args.dist, args.size)]
    print("MongoDB", client.server_info()["version"])
    t = time.time()
    n = build_collection(coll, a_all, b_all)
    print("Loaded {} documents in {:.1f} s".format(n, time.time() - t))
    plans = sorted(plans_for_setup(args.setup))
    print("Indexes:", set_indexes(coll, args.setup))

    a_sorted, b_sorted = np.sort(a_all), np.sort(b_all)
    est = SampleEstimator.from_collection(coll, args.sample)

    # calibration on separate random queries (not the grid queries)
    rows = []
    for _ in range(args.calib):
        a_lo, a_hi, sa = range_for(a_sorted, rng.uniform(0, 1), rng)
        b_lo, b_hi, sb = range_for(b_sorted, rng.uniform(0, 1), rng)
        q = make_query(a_lo, a_hi, b_lo, b_hi)
        rows.append((sa, sb, {p: explain_time(coll, q, p) for p in plans}))
    model = CostModel().fit(rows)
    advisor = PlanAdvisor(plans, rule="cost", cost_model=model)
    print("Cost model:", model.describe())

    g = args.grid
    cells = make_cell_queries(a_sorted, b_sorted, g, rng)
    print("{} of {} cells reachable with this data".format(len(cells), g * g))

    times = np.full((g, g, 4), np.nan)
    mongo = np.zeros((g, g), dtype=int)
    adv = np.zeros((g, g), dtype=int)
    done = 0
    for (b_i, a_i), (a_lo, a_hi, b_lo, b_hi, sa, sb) in cells.items():
        q = make_query(a_lo, a_hi, b_lo, b_hi)
        for p in plans:
            times[b_i, a_i, p - 1] = explain_time(coll, q, p)
        mongo[b_i, a_i] = mongo_choice(coll, q)
        e_sa, e_sb = est.estimate(a_lo, a_hi, b_lo, b_hi)
        adv[b_i, a_i] = advisor.choose(e_sa, e_sb)
        done += 1
        if done % 250 == 0:
            print("  {}/{} cells ({:.0f} s)".format(done, len(cells), time.time() - t_start))

    # unreachable cells: copy a neighbour so the metric code can run, but count them separately
    reach = np.zeros((g, g), dtype=bool)
    for k in cells:
        reach[k] = True

    def metrics(choice):
        correct, impacts = 0, []
        for (b_i, a_i) in cells:
            opts = [(times[b_i, a_i, p - 1], p) for p in plans]
            w_t, w_p = min(opts)
            c_t = times[b_i, a_i, choice[b_i, a_i] - 1]
            impacts.append(c_t / w_t if w_t != 0 else 1.0)
            correct += int(choice[b_i, a_i] == w_p)
        return {"accuracy": round(100 * correct / len(cells), 2),
                "impact": round(float(np.mean(impacts)), 4),
                "max_impact": round(float(np.max(impacts)), 4),
                "p95_impact": round(float(np.percentile(impacts, 95)), 4),
                "collscan_chosen": int(sum(choice[k] == PLAN_COLL for k in cells))}

    winners = {k: min((times[k][p - 1], p) for p in plans)[1] for k in cells}
    summary = {
        "dist": args.dist, "size": args.size, "grid": g, "setup": args.setup,
        "cells_measured": len(cells), "cells_total": g * g,
        "collscan_optimal": int(sum(v == PLAN_COLL for v in winners.values())),
        "mongo": metrics(mongo), "advisor": metrics(adv),
        "cost_model": model.describe(), "minutes": round((time.time() - t_start) / 60, 1),
        "server_version": client.server_info()["version"],
    }
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    np.save(os.path.join(out, "times.npy"), times)
    np.savetxt(os.path.join(out, "mongo_plan_grid.txt"), mongo, fmt="%d", delimiter=",")
    np.savetxt(os.path.join(out, "advisor_plan_grid.txt"), adv, fmt="%d", delimiter=",")

    # charts (unreachable cells shown with the chosen plan 0 -> left blank)
    if reach.all():
        for label, grid in (("mongo", mongo), ("advisor", adv)):
            m = comprehensive_metrics([times], [grid], set(plans))
            save_charts(m, out, label, args.setup)

    print("\nMongoDB : accuracy {accuracy}%  impact {impact}  (max {max_impact})".format(**summary["mongo"]))
    print("Advisor : accuracy {accuracy}%  impact {impact}  (max {max_impact})".format(**summary["advisor"]))
    print("Collection scan optimal in {} cells; MongoDB chose it {} times, advisor {} times".format(
        summary["collscan_optimal"], summary["mongo"]["collscan_chosen"], summary["advisor"]["collscan_chosen"]))
    print("Saved to", out, " ({} min)".format(summary["minutes"]))


if __name__ == "__main__":
    main()
