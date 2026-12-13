"""
Offline evaluation and ablation of the plan advisor.

Uses only the files saved by the baseline runs in results/<setup>/:
  - assets/dataset/uniform_dist.txt   the 100,000 (a, b) documents
  - assets/query/uniform/query_<id>.txt   the 2,500 queries of each query set
  - intermediate-result/grid/uniform/time_grid_<id>.txt   measured time of every forced plan
  - intermediate-result/grid/uniform/plan_grid_<id>.txt   MongoDB's own choice

The advisor never sees the time of a query it is deciding on:
  - selectivity comes from a random sample of the data;
  - the cost model of query set k is fitted on a few calibration cells
    taken from a different query set (k+1).

Accuracy and impact factor are computed exactly as in
processing/analyze_result.py (average time per cell over the query sets,
majority plan per cell, ties broken by the lower plan number), so the
numbers are directly comparable with MongoDB's 75.36% / 59.88% / 37.52%.

Usage (from the repository root):
    python advisor/offline_eval.py                # all setups, full ablation
    python advisor/offline_eval.py --quick        # fewer seeds, for a fast check
Outputs go to results/advisor/.
"""

import argparse
import csv
import glob
import json
import os
import time
from collections import Counter

import numpy as np

from advisor import (PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL, CostModel,
                     PlanAdvisor, SampleEstimator)

SETUP_PLANS = {
    "cover": {PLAN_A, PLAN_B, PLAN_COVER, PLAN_COLL},
    "both": {PLAN_A, PLAN_B, PLAN_COLL},
    "single": {PLAN_B, PLAN_COLL},
}


# ---------------------------------------------------------------------------
# Loading the saved baseline data
# ---------------------------------------------------------------------------

def load_dataset(path):
    data = np.loadtxt(path, delimiter=",", dtype=np.int64)
    return data[:, 0], data[:, 1]


def load_queries(path):
    """Returns a list of (a_lo, a_hi, b_lo, b_hi, b_i, a_i)."""
    out = []
    for line in open(path):
        if line.strip():
            out.append(tuple(int(x) for x in line.strip().split(",")))
    return out


def load_time_grid(path):
    rows = [l.strip().split(",") for l in open(path) if l.strip()]
    g = len(rows)
    t = np.full((g, g, 4), np.nan)
    for j in range(g):
        for i in range(g):
            for k, v in enumerate(rows[j][i].split("|")):
                if v != "NULL":
                    t[j, i, k] = float(v)
    return t


def load_plan_grid(path):
    return np.array([[int(x) for x in l.strip().split(",")]
                     for l in open(path) if l.strip()])


def load_setup(results_dir, setup):
    base = os.path.join(results_dir, setup)
    a_all, b_all = load_dataset(os.path.join(base, "assets", "dataset", "uniform_dist.txt"))
    grid_dir = os.path.join(base, "intermediate-result", "grid", "uniform")
    sets = []
    for tp in sorted(glob.glob(os.path.join(grid_dir, "time_grid_*.txt"))):
        qid = os.path.basename(tp)[len("time_grid_"):-len(".txt")]
        sets.append({
            "id": qid,
            "times": load_time_grid(tp),
            "mongo": load_plan_grid(os.path.join(grid_dir, "plan_grid_{}.txt".format(qid))),
            "queries": load_queries(os.path.join(base, "assets", "query", "uniform",
                                                 "query_{}.txt".format(qid))),
        })
    return a_all, b_all, sets


# ---------------------------------------------------------------------------
# Metrics, as in processing/analyze_result.py
# ---------------------------------------------------------------------------

def majority_grid(plan_grids):
    g = plan_grids[0].shape[0]
    out = np.zeros((g, g), dtype=int)
    for r in range(g):
        for c in range(g):
            # first value to reach the highest count wins, as in find_major()
            counts = Counter()
            best, best_n = -1, 0
            for pg in plan_grids:
                v = int(pg[r, c])
                counts[v] += 1
            for pg in plan_grids:
                v = int(pg[r, c])
                if counts[v] > best_n:
                    best, best_n = v, counts[v]
            out[r, c] = best
    return out


def comprehensive_metrics(time_grids, plan_grids, plans):
    """Accuracy (%) and mean impact factor over the averaged grid."""
    # same summation order as analyze_result.py (t/n added one grid at a time),
    # so exact ties are broken the same way
    n = len(time_grids)
    avg = np.zeros_like(time_grids[0])
    for tg in time_grids:
        avg = avg + tg / n
    chosen = majority_grid(plan_grids)
    g = avg.shape[0]
    correct, impacts = 0, []
    winner_grid = np.zeros((g, g), dtype=int)
    impact_grid = np.ones((g, g))
    for r in range(g):
        for c in range(g):
            options = [(avg[r, c, p - 1], p) for p in sorted(plans)]
            w_t, w_p = min(options)
            winner_grid[r, c] = w_p
            ch_t = avg[r, c, chosen[r, c] - 1]
            f = ch_t / w_t if w_t != 0 else 1.0
            impact_grid[r, c] = f
            impacts.append(f)
            correct += int(chosen[r, c] == w_p)
    return {
        "accuracy": round(correct * 100 / g ** 2, 2),
        "impact": float(np.mean(impacts)),
        "max_impact": float(np.max(impacts)),
        "collscan_chosen": int(np.sum(chosen == PLAN_COLL)),
        "collscan_optimal": int(np.sum(winner_grid == PLAN_COLL)),
        "chosen_grid": chosen,
        "winner_grid": winner_grid,
        "impact_grid": impact_grid,
    }


def per_query_metrics(sets, plan_grids, plans):
    """Same metrics without averaging: every query of every set counted once."""
    correct, impacts, total_chosen, total_best = 0, [], 0.0, 0.0
    n = 0
    for s, pg in zip(sets, plan_grids):
        t = s["times"]
        g = t.shape[0]
        for r in range(g):
            for c in range(g):
                options = [(t[r, c, p - 1], p) for p in sorted(plans)]
                w_t, w_p = min(options)
                ch_t = t[r, c, pg[r, c] - 1]
                impacts.append(ch_t / w_t if w_t != 0 else 1.0)
                correct += int(pg[r, c] == w_p)
                total_chosen += ch_t
                total_best += w_t
                n += 1
    return {
        "accuracy_per_query": round(correct * 100 / n, 2),
        "impact_per_query": float(np.mean(impacts)),
        "total_time_ms": total_chosen,
        "total_best_ms": total_best,
    }


# ---------------------------------------------------------------------------
# Advisor decisions for one setup
# ---------------------------------------------------------------------------

def calibration_rows(s, plans, n_cells, rng):
    """Forced-plan times of n_cells random cells of one query set."""
    t = s["times"]
    g = t.shape[0]
    cells = rng.choice(g * g, size=min(n_cells, g * g), replace=False)
    by_cell = {(q[4], q[5]): q for q in s["queries"]}
    rows = []
    for idx in cells:
        r, c = divmod(int(idx), g)
        q = by_cell[(r, c)]
        # the calibration query's true selectivity is known when it is run
        rows.append((q, {p: t[r, c, p - 1] for p in plans}))
    return rows


def advisor_plan_grids(a_all, b_all, sets, plans, cfg, seed):
    rng = np.random.default_rng(seed)
    exact = SampleEstimator(a_all, b_all)
    grids = []
    for k, s in enumerate(sets):
        if cfg["sample"] == "exact":
            est = exact
        else:
            est = SampleEstimator.from_arrays(a_all, b_all, cfg["sample"], rng)

        model = None
        if cfg["rule"] == "cost":
            other = sets[(k + 1) % len(sets)]
            rows = []
            for q, times in calibration_rows(other, plans, cfg["calib"], rng):
                sa, sb = exact.estimate(q[0], q[1], q[2], q[3])
                rows.append((sa, sb, times))
            model = CostModel().fit(rows)

        adv = PlanAdvisor(plans, rule=cfg["rule"], threshold=cfg.get("threshold", 0.4),
                          cost_model=model, allow_collscan=cfg.get("collscan", True))
        g = s["times"].shape[0]
        pg = np.zeros((g, g), dtype=int)
        for (a_lo, a_hi, b_lo, b_hi, b_i, a_i) in s["queries"]:
            sa, sb = est.estimate(a_lo, a_hi, b_lo, b_hi)
            pg[b_i, a_i] = adv.choose(sa, sb)
        grids.append(pg)
    return grids


def evaluate(a_all, b_all, sets, plans, cfg, seeds):
    results = []
    for seed in seeds:
        grids = advisor_plan_grids(a_all, b_all, sets, plans, cfg, seed)
        m = comprehensive_metrics([s["times"] for s in sets], grids, plans)
        m.update(per_query_metrics(sets, grids, plans))
        results.append(m)
    keys = ["accuracy", "impact", "max_impact", "collscan_chosen", "collscan_optimal",
            "accuracy_per_query", "impact_per_query", "total_time_ms", "total_best_ms"]
    summary = {k: float(np.mean([r[k] for r in results])) for k in keys}
    summary.update({k + "_sd": float(np.std([r[k] for r in results])) for k in ("accuracy", "impact")})
    return summary, results[0]


# ---------------------------------------------------------------------------
# Charts in the same style as analyze_result.py
# ---------------------------------------------------------------------------

def save_charts(m, out_dir, prefix, setup):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import colors, pyplot as plt
    import matplotlib.patches as mpatches

    g = m["chosen_grid"].shape[0]
    ticks = list(range(0, g + 1, max(1, g // 10)))
    labels = ["{:.1f}".format(t / g) for t in ticks]

    def fmt():
        plt.xticks(ticks, labels, fontsize=14)
        plt.yticks(ticks, labels, fontsize=14)
        plt.xlabel("Selectivity for range predicate on field A", fontsize=18)
        plt.ylabel("Selectivity for range predicate on field B", fontsize=18)

    cmap = colors.ListedColormap(["orange", "green", "blue", "yellow"])
    names = {PLAN_A: ("orange", "A"), PLAN_B: ("green", "B"),
             PLAN_COVER: ("blue", "Cover"), PLAN_COLL: ("yellow", "Coll")}
    handles = [mpatches.Patch(color=names[p][0], label=names[p][1]) for p in sorted(SETUP_PLANS[setup])]

    plt.figure(figsize=(9, 9))
    plt.pcolor(m["chosen_grid"], cmap=cmap, edgecolors="k", linewidths=0.5, vmin=1, vmax=4)
    plt.legend(handles=handles, bbox_to_anchor=(1.0, 1.08), ncol=4, facecolor="lightgray", prop={"size": 13})
    fmt()
    plt.savefig(os.path.join(out_dir, "{}_choice.png".format(prefix)), bbox_inches="tight")
    plt.close()

    cmap_err = plt.get_cmap("Reds").copy()
    cmap_err.set_over("black")
    cmap_err.set_under("green")
    plt.figure(figsize=(11, 9))
    plt.pcolor(m["impact_grid"], cmap=cmap_err, edgecolors="k", linewidths=0.5, vmin=1)
    cb = plt.colorbar(extend="both")
    cb.set_label("Impact factor", fontsize=18)
    fmt()
    plt.savefig(os.path.join(out_dir, "{}_impact.png".format(prefix)), bbox_inches="tight")
    plt.close()


# ---------------------------------------------------------------------------
# Main: baseline check + default advisor + ablation
# ---------------------------------------------------------------------------

DEFAULT = {"rule": "cost", "sample": 1000, "calib": 50, "collscan": True}


def ablation_configs():
    cfgs = [("default: cost model, n=1000, 50 calibration cells", DEFAULT)]
    cfgs.append(("rule: threshold T=0.4 (no calibration)",
                 {"rule": "threshold", "threshold": 0.4, "sample": 1000}))
    for n in [100, 300, 3000, "exact"]:
        cfgs.append(("sample size n={}".format(n), dict(DEFAULT, sample=n)))
    for c in [10, 25, 100, 500]:
        cfgs.append(("calibration cells={}".format(c), dict(DEFAULT, calib=c)))
    cfgs.append(("no collection scan allowed", dict(DEFAULT, collscan=False)))
    for t in [0.2, 0.3, 0.5, 0.6, 0.8]:
        cfgs.append(("threshold T={}".format(t),
                     {"rule": "threshold", "threshold": t, "sample": 1000}))
    return cfgs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    ap.add_argument("--out", default=os.path.join("results", "advisor"))
    ap.add_argument("--setups", nargs="+", default=["cover", "both", "single"])
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    seeds = list(range(2 if args.quick else args.seeds))
    configs = ablation_configs()[:2] if args.quick else ablation_configs()

    rows = []
    for setup in args.setups:
        t0 = time.time()
        plans = SETUP_PLANS[setup]
        a_all, b_all, sets = load_setup(args.results, setup)
        print("\n== {}: {} query sets, {} documents".format(setup, len(sets), len(a_all)))

        mongo = comprehensive_metrics([s["times"] for s in sets], [s["mongo"] for s in sets], plans)
        mongo.update(per_query_metrics(sets, [s["mongo"] for s in sets], plans))
        print("MongoDB (re-computed): accuracy {:.2f}%  impact {:.4f}".format(mongo["accuracy"], mongo["impact"]))
        rows.append({"setup": setup, "config": "MongoDB optimizer (baseline)",
                     **{k: v for k, v in mongo.items() if not k.endswith("_grid")}})

        for name, cfg in configs:
            summ, first = evaluate(a_all, b_all, sets, plans, cfg, seeds)
            print("{:<52s} accuracy {:6.2f}% (sd {:.2f})  impact {:.4f}".format(
                name, summ["accuracy"], summ["accuracy_sd"], summ["impact"]))
            rows.append({"setup": setup, "config": name, **summ})
            if cfg is DEFAULT:
                save_charts(first, args.out, setup + "_advisor", setup)
                np.savetxt(os.path.join(args.out, "{}_advisor_plan_grid.txt".format(setup)),
                           first["chosen_grid"], fmt="%d", delimiter=",")
        print("({:.0f} s)".format(time.time() - t0))

    keys = ["setup", "config", "accuracy", "accuracy_sd", "impact", "impact_sd", "max_impact",
            "collscan_chosen", "collscan_optimal", "accuracy_per_query", "impact_per_query",
            "total_time_ms", "total_best_ms"]
    path = os.path.join(args.out, "ablation.csv")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(r[k], 4) if isinstance(r.get(k), float) else r.get(k, "")) for k in keys})
    with open(os.path.join(args.out, "default_config.json"), "w") as f:
        json.dump(DEFAULT, f, indent=2)
    print("\nSaved {}".format(path))


if __name__ == "__main__":
    main()
