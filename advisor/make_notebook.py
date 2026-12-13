"""Builds advisor/analysis.ipynb (run once; the notebook is committed)."""
import nbformat as nbf

nb = nbf.v4.new_notebook()
cells = []
md = lambda s: cells.append(nbf.v4.new_markdown_cell(s))
code = lambda s: cells.append(nbf.v4.new_code_cell(s))

md("""# SEG2102 Group 58 — MongoDB plan selection: reproduction, advisor and extensions

This notebook collects every result of the project from the files in `results/`.
It does not run any experiment itself; the scripts in `advisor/` do that
(see `advisor/README.md`). Run it top to bottom with **Run All**.

1. Baseline reproduction (MongoDB's own optimizer, cover / both / single)
2. The selectivity-aware plan advisor (offline, on the measured times)
3. Ablation
4. Live check against MongoDB 7.0
5. Extensions: normal and zipfian data, 1M documents
6. Plan cache and concurrent clients""")

code("""import os, json, glob
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import Image, display

ROOT = os.path.abspath('..') if os.path.basename(os.getcwd()) == 'advisor' else os.getcwd()
R = os.path.join(ROOT, 'results')
pd.set_option('display.max_colwidth', 80)

def show_if(path, width=420):
    if os.path.exists(path):
        display(Image(filename=path, width=width))
    else:
        print('Missing:', os.path.relpath(path, ROOT))

def load_json(path):
    if not os.path.exists(path):
        print('Not run yet:', os.path.relpath(path, ROOT)); return None
    return json.load(open(path))
print('Results folder:', R)""")

md("""## 1. Baseline reproduction

MongoDB's own choices, recomputed from the saved grids with the same method as
`processing/analyze_result.py` (average time per cell over the 5 query sets,
majority plan per cell).""")

code("""abl = pd.read_csv(os.path.join(R, 'advisor', 'ablation.csv'))
base = abl[abl.config == 'MongoDB optimizer (baseline)'][['setup', 'accuracy', 'impact', 'max_impact', 'collscan_optimal', 'collscan_chosen']].copy()
base = base.rename(columns={'accuracy': 'our_accuracy_%', 'impact': 'our_impact'})
base""")


md("""## 2. The advisor vs MongoDB (offline, measured times)

Default advisor: cost model calibrated on 50 queries from a *different* query set,
selectivity estimated from a random sample of 1,000 documents. Mean of 5 random seeds.""")

code("""main = abl[abl.config.isin(['MongoDB optimizer (baseline)', 'default: cost model, n=1000, 50 calibration cells'])]
t = main.pivot(index='setup', columns='config', values=['accuracy', 'impact', 'total_time_ms']).round(3)
t.columns = [f'{a} | {"MongoDB" if b.startswith("Mongo") else "Advisor"}' for a, b in t.columns]
t = t.loc[['cover', 'both', 'single']]
t['time saved %'] = (100 * (1 - t['total_time_ms | Advisor'] / t['total_time_ms | MongoDB'])).round(1)
t""")

code("""fig, ax = plt.subplots(1, 2, figsize=(11, 4))
setups = ['cover', 'both', 'single']
x = np.arange(3); w = 0.38
for i, (col, lab) in enumerate([('accuracy', 'Accuracy (%)'), ('impact', 'Mean impact factor')]):
    m = [main[(main.setup == s) & main.config.str.startswith('Mongo')][col].item() for s in setups]
    a = [main[(main.setup == s) & main.config.str.startswith('default')][col].item() for s in setups]
    ax[i].bar(x - w/2, m, w, label='MongoDB optimizer', color='#888')
    ax[i].bar(x + w/2, a, w, label='Advisor', color='#2a7')
    ax[i].set_xticks(x, setups); ax[i].set_title(lab)
ax[1].axhline(1, color='k', lw=0.8)
ax[0].legend(); plt.tight_layout()
os.makedirs(os.path.join(R, 'advisor'), exist_ok=True)
plt.savefig(os.path.join(R, 'advisor', 'advisor_vs_mongo.png'), dpi=150); plt.show()""")

code("""for s in ['cover', 'both', 'single']:
    print(s)
    show_if(os.path.join(R, s, 'processed-result', 'uniform', 'comprehensive_practical_winner.png'), 300)
    show_if(os.path.join(R, 'advisor', f'{s}_advisor_choice.png'), 300)""")

md("""## 3. Ablation

Each row changes one part of the default advisor.""")

code("""cols = ['setup', 'config', 'accuracy', 'accuracy_sd', 'impact', 'max_impact', 'collscan_chosen', 'collscan_optimal', 'accuracy_per_query']
abl[cols].round(3)""")

code("""sw = abl[abl.config.str.startswith('threshold T=') | abl.config.str.startswith('rule: threshold')].copy()
sw['T'] = sw.config.str.extract(r'T=([0-9.]+)').astype(float)
d = abl[abl.config.str.startswith('default')].set_index('setup').accuracy
fig, ax = plt.subplots(figsize=(6, 4))
for s in ['cover', 'both', 'single']:
    q = sw[sw.setup == s].sort_values('T')
    ax.plot(q['T'], q.accuracy, marker='o', label=f'threshold rule, {s}')
    ax.axhline(d[s], ls='--', lw=0.8)
ax.set_xlabel('Threshold T'); ax.set_ylabel('Accuracy (%)'); ax.set_title('Threshold rule vs cost model (dashed)')
ax.legend(); plt.tight_layout(); plt.savefig(os.path.join(R, 'advisor', 'threshold_sweep.png'), dpi=150); plt.show()""")

code("""n = abl[abl.config.str.startswith('sample size') | abl.config.str.startswith('default')].copy()
n['n'] = n.config.str.extract(r'n=(\\w+)')
n.pivot(index='n', columns='setup', values='accuracy').reindex(['100', '300', '1000', '3000', 'exact'])""")

md("## 4. Live check against MongoDB 7.0 (advisor_dev database)")

code("""live = load_json(os.path.join(R, 'advisor_live', 'live_summary.json'))
if live:
    print('Server version:', live['server_version'])
    display(pd.DataFrame(live['setups']).T.drop(columns=['cost_model']))""")

code("""for s in ['cover', 'both', 'single']:
    p = os.path.join(R, 'advisor_live', f'{s}_live.csv')
    if os.path.exists(p):
        d = pd.read_csv(p)
        print(s, ': plan chosen (MongoDB vs advisor)')
        display(pd.crosstab(d.mongo_plan, d.advisor_plan, margins=True))""")

md("## 5. Extensions: other distributions and a larger dataset")

code("""rows = []
for p in sorted(glob.glob(os.path.join(R, 'extensions', '*', 'summary.json'))):
    s = json.load(open(p))
    rows.append({'data': s['dist'], 'docs': s['size'], 'grid': f"{s['grid']}x{s['grid']}", 'setup': s['setup'],
                 'cells': s['cells_measured'], 'collscan optimal': s['collscan_optimal'],
                 'MongoDB acc %': s['mongo']['accuracy'], 'Advisor acc %': s['advisor']['accuracy'],
                 'MongoDB impact': s['mongo']['impact'], 'Advisor impact': s['advisor']['impact'],
                 'MongoDB p95 impact': s['mongo']['p95_impact'], 'Advisor p95 impact': s['advisor']['p95_impact'],
                 'minutes': s['minutes']})
ext = pd.DataFrame(rows)
ext if len(ext) else print('No extension runs yet')""")

code("""for d in sorted(glob.glob(os.path.join(R, 'extensions', '*_*_*'))):
    if os.path.isdir(d) and not d.endswith('datasets'):
        print(os.path.basename(d))
        show_if(os.path.join(d, 'mongo_impact.png'), 300)
        show_if(os.path.join(d, 'advisor_impact.png'), 300)""")

md("## 6. Plan cache and concurrent clients")

code("""cc = load_json(os.path.join(R, 'cache_concurrency', 'results_both.json'))
if cc:
    a = pd.DataFrame({k: v for k, v in cc['part_a'].items() if isinstance(v, dict)}).T
    display(a)
    print('Plan cache entries after the cache-on run:', cc['part_a'].get('cache_entries'))
    b = pd.DataFrame(cc['part_b']).T
    b['mode'] = [i.split('_')[0] for i in b.index]
    b['threads'] = [int(i.split('_')[1][:-1]) for i in b.index]
    display(b)
    fig, ax = plt.subplots(1, 2, figsize=(11, 4))
    for m, c in [('default', '#888'), ('advisor', '#2a7')]:
        q = b[b['mode'] == m].sort_values('threads')
        ax[0].plot(q.threads, q.throughput_qps, marker='o', color=c, label=m)
        ax[1].plot(q.threads, q.p95_ms, marker='o', color=c, label=m)
    ax[0].set_title('Throughput (queries/s)'); ax[1].set_title('p95 latency (ms)')
    for x_ in ax: x_.set_xlabel('Concurrent clients'); x_.legend()
    plt.tight_layout(); plt.savefig(os.path.join(R, 'cache_concurrency', 'concurrency.png'), dpi=150); plt.show()""")

nb["cells"] = cells
nb["metadata"]["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
nbf.write(nb, "advisor/analysis.ipynb")
print("wrote advisor/analysis.ipynb")
