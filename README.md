# SEG2102 Final Assessment: Reproducing and Improving MongoDB's "First Past the Post" Query Optimizer

**Course:** SEG2102 Database Management Systems, Sunway University (September 2026 semester)

**Group 58:** Kimberly Benstrong, Cahaya Nagib, Anna Kaleem

This repository is a fork of the code released by Tao et al. with their paper:

> D. Tao, E. Liu, S. Randeni Kadupitige, M. Cahill, A. Fekete and U. Röhm, "First Past the Post: Evaluating Query Optimization in MongoDB," in *Databases Theory and Applications (ADC 2024)*, LNCS vol. 15449, Springer, 2025. doi: 10.1007/978-981-96-1242-0_8
> Original code: https://github.com/michaelcahill/mongodb-fptp-paper (commit `87d99c5`)

All experiment code in `experiment/`, `processing/`, `dashboard/`, `overhead_experiments/` and `mongoversions/` was written by the original authors. Our additions are listed under [What we changed](#what-we-changed).

**Contents**

1. [What this project does](#what-this-project-does)
2. [Repository layout](#repository-layout)
3. [Our reproduction results](#our-reproduction-results)
4. [How to run it (Windows)](#how-to-run-it-windows)
5. [What we changed](#what-we-changed)
6. [Execution evidence](#execution-evidence)
7. [Original README (Tao et al.)](#original-readme-tao-et-al)

---

## What this project does

MongoDB chooses a query plan by racing the candidate plans for a short time ("first past the post", FPTP) instead of estimating their cost. Tao et al. showed that MongoDB 7.0.1 never chooses a collection scan when an index exists, even when the collection scan is faster.

Our project has two parts:

1. **Reproduction.** We re-ran the authors' experiment on our own machine to check their finding.
2. **Selectivity-aware plan advisor.** A small Python program outside MongoDB. It estimates how much data each range matches from a 1,000-document sample, predicts each plan's time with a cost model calibrated on 50 queries, and forces the cheapest plan with `hint()`, including a collection scan when that is fastest. No changes to MongoDB's source code. Details, scripts and run instructions: [`advisor/README.md`](advisor/README.md).

## Repository layout

| Folder | What it holds |
| --- | --- |
| `experiment/` | Authors' experiment code: builds the dataset, generates queries, forces and times every plan |
| `processing/` | Authors' analysis code: accuracy, impact factor and charts (two lines changed by us, see below) |
| `results/smoke/` | Our 10 × 10 pilot run used to test the setup |
| `results/cover/` | Our full run with indexes on A, B and a covering index on (A, B) |
| `results/both/` | Our full run with indexes on A and B only |
| `results/single/` | Our full run with an index on B only |
| `screenshots/` | Screenshots of each run, with outputs and charts |
| `advisor/` | Our plan advisor, its evaluation scripts and the analysis notebook |
| `results/advisor/` | Advisor vs MongoDB on the saved baseline grids, and the ablation |
| `results/advisor_live/` | Live check of the advisor against MongoDB 7.0.50 |
| `results/cache_concurrency/` | Plan cache on/off and 1–8 concurrent clients |
| `results/extensions/` | Normal and zipfian data, and a 1,000,000-document dataset |
| `results/advisor_run_transcript.txt` | Full console transcript of the advisor runs |

Inside each `results/<setup>/` folder:

| Path | Contents |
| --- | --- |
| `config.ini` | Exact settings used for that run |
| `assets/dataset/uniform_dist.txt` | The 100,000-document dataset that was loaded |
| `assets/query/uniform/` | The 5 generated query sets |
| `intermediate-result/grid/` | Raw plan choices and timings for each query set |
| `processed-result/uniform/` | Final grids and the three charts |
| `exp-log.txt` | The experiment log (renamed from `exp.log`, which `.gitignore` hides) |
| `run-transcript.txt` | Full terminal transcript (single run) |

## Advisor results (run on the Windows PC, 14 Dec 2026)

| Experiment | MongoDB accuracy | Advisor accuracy | MongoDB impact | Advisor impact |
| --- | --- | --- | --- | --- |
| Saved grids, cover | 75.36% | 97.89% | 1.145 | 1.001 |
| Saved grids, both | 59.88% | 98.10% | 1.161 | 1.001 |
| Saved grids, single | 37.52% | 98.38% | 1.438 | 1.000 |
| Live, cover (1,000 queries) | 79.2% | 96.9% | 1.107 | 1.001 |
| Live, both | 65.1% | 96.3% | 1.113 | 1.002 |
| Live, single | 39.5% | 96.6% | 1.378 | 1.003 |
| Normal data, both (50 × 50) | 65.36% | 96.56% | 1.114 | 1.001 |
| Zipfian data, both (50 × 50) | 65.16% | 94.76% | 1.114 | 1.003 |
| 1,000,000 documents, both (20 × 20) | 54.5% | 96.5% | 1.212 | 1.002 |

Saved-grid advisor figures are the mean of 5 random seeds. Advice costs about 0.06 ms per query. With the plan cache on, MongoDB's total time for 1,000 queries rose from 65.1 s to 80.2 s; the advisor took 54.2 s. With 1–8 concurrent clients the advisor gave 26–49% more throughput and a lower p95 latency. Full numbers: `advisor/analysis.ipynb`.

## Our reproduction results

Setup: one collection of 100,000 documents with integer fields A and B (uniform, distinct values); a 50 × 50 grid of selectivity combinations; 5 query sets per setup; every candidate plan forced with `hint()` and timed.

| Setup | Indexes | Accuracy (ours) | Accuracy (paper) | Impact factor (ours) | Impact factor (paper) | Cells where a collection scan was fastest | Times MongoDB chose a collection scan |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Cover | A, B, (A, B) | 75.4% | about 54% | 1.15 | 1.20 | 66 of 2,500 | 0 |
| Both | A, B | 59.9% | about 34% | 1.16 | 1.70 | 997 of 2,500 | 0 |
| Single | B only | 37.5% | 19% | 1.44 | 2.40 | 1,562 of 2,500 | 0 |

- **Accuracy:** share of queries where MongoDB chose the truly fastest plan.
- **Impact factor:** average of (time of MongoDB's plan ÷ time of the fastest plan). 1.15 means 15% slower on average.

**Main finding reproduced:** in all three setups MongoDB never chose a collection scan, even where it was the fastest plan. The ranking of the setups (cover best, single worst) also matches the paper. Our absolute numbers are better than the paper's, which we attribute to faster hardware (local SSD and a 6-core desktop CPU versus an AWS m6i.large).

Charts for each setup are in `results/<setup>/processed-result/uniform/`:

- `comprehensive_mongo_choice.png`: the plan MongoDB chose for each cell
- `comprehensive_practical_winner.png`: the truly fastest plan for each cell
- `comprehensive_summary_accuracy.png`: how much slower MongoDB's choice was (impact factor)

## How to run it (Windows)

Tested on Windows 10 with an AMD Ryzen 5 5600, 32 GB RAM and an SSD. Use **PowerShell**, not Command Prompt, and run one command at a time.

### 1. Install the tools

| Tool | Version we used | Where to get it |
| --- | --- | --- |
| Python | 3.13.2 | python.org/downloads (tick "Add python.exe to PATH") |
| Git | 2.56.1 | git-scm.com/download/win |
| MongoDB Community Server | **7.0.50** (use 7.0.x, not 8.0 or 9.0) | mongodb.com/try/download/community → Windows x64, msi, "Install MongoD as a Service" |
| MongoDB Shell (mongosh) | 2.x | mongodb.com/try/download/shell → Windows x64, msi |

Check MongoDB is running:

```powershell
mongosh --eval "db.version()"
```

It should print `7.0.x`.

### 2. Get the code and libraries

```powershell
cd $HOME
git clone https://github.com/benstrongkimberly03-a11y/seg2102-mongodb-plan-advisor.git mongodb-fptp-paper
cd mongodb-fptp-paper
py -m venv venv
.\venv\Scripts\pip install pymongo numpy pandas scipy matplotlib timeout-decorator
```

We install only these libraries instead of the full `requirements.txt`, which pins older packages that are not needed.

### 3. Run one setup

Each setup runs in its own folder. Replace `cover` with `both` or `single` as needed (see step 4).

```powershell
$P = "$HOME\mongodb-fptp-paper"
mkdir $HOME\fptp-results\cover -Force; cd $HOME\fptp-results\cover
Start-Transcript -Path run-transcript.txt
copy "$P\experiment\config.ini" .
(Get-Content config.ini) -replace '^dataset_size = .*','dataset_size = 100000' | Set-Content config.ini
& "$P\venv\Scripts\python.exe" "$P\experiment\experiment_core.py" uniform -b uniform
& "$P\venv\Scripts\python.exe" "$P\experiment\experiment_core.py" uniform -q 5
& "$P\venv\Scripts\python.exe" "$P\experiment\experiment_core.py" uniform -r
$env:PYTHONPATH = "$P\experiment"
& "$P\venv\Scripts\python.exe" "$P\processing\analyze_result.py" uniform cover
Stop-Transcript
```

| Step | What it does | Time on our PC |
| --- | --- | --- |
| `-b uniform` | Builds 100,000 documents and the indexes | about 1 s |
| `-q 5` | Generates 5 query sets on a 50 × 50 grid | about 20 min |
| `-r` | Forces and times every plan for every query | 65–90 min |
| `analyze_result.py` | Prints accuracy and impact factor, draws the charts | a few seconds |

For a quick test first, add `-replace '^granularity = .*','granularity = 10'` to the config line and use `-q 1`. That takes under a minute.

### 4. Removing indexes for the "both" and "single" setups

`-b` always creates all three indexes. For the other setups, drop indexes **after `-b` and before `-q`**:

```powershell
# both: indexes on A and B only
mongosh experiment0 --quiet --eval "db.uniform.dropIndex('coverIdx'); printjson(db.uniform.getIndexes().map(i=>i.name))"

# single: index on B only
mongosh experiment0 --quiet --eval "db.uniform.dropIndex('coverIdx'); db.uniform.dropIndex('aIdx'); printjson(db.uniform.getIndexes().map(i=>i.name))"
```

Then use `both` or `single` as the last word of the `analyze_result.py` command.

> **Windows note:** use single quotes around the index name inside the JavaScript, as shown. Windows PowerShell 5.1 strips double quotes passed to programs, so `dropIndex("coverIdx")` fails.

### 5. Re-printing our results without re-running

```powershell
$P = "$HOME\mongodb-fptp-paper"
cd $P\results\both
$env:PYTHONPATH = "$P\experiment"
& "$P\venv\Scripts\python.exe" "$P\processing\analyze_result.py" uniform both
```

This reads the saved grids and prints the same accuracy and impact factor as in the table above.

## What we changed

| # | Change | Why | Affects measurements? |
| --- | --- | --- | --- |
| 1 | `plt.cm.get_cmap(` → `plt.get_cmap(` in `processing/analyze_result.py` and `processing/visualize_ties.py` | Removed in newer matplotlib; the scripts crashed | No, charts only |
| 2 | `dataset_size = 100000` instead of the repo default of 1,000,000 | Matches the paper | Yes, matches the paper |
| 3 | Ran the unmodified MongoDB build only, not the paper's modified V1/V2 builds | Those need a 6–7 hour source build | No; limits scope to the baseline |
| 4 | Local Windows PC with MongoDB 7.0.50 instead of AWS with 7.0.1 | No cloud budget; latest 7.0 patch | Absolute times differ; we compare trends and the two summary metrics |
| 5 | Installed only the needed libraries | Old pinned packages not needed | No |
| 6 | Added `results/`, `screenshots/` and this README | Evidence and instructions | No |

Repetition: the paper describes running each plan 10 times. The code instead runs each forced plan once per query set and repeats through the query sets; we used 5 query sets, as the authors' scripts do.

## Execution evidence
Screenshots in screenshots/ were taken on 13–14 Dec 2026 by re-printing the saved results with analyze_result.py. The run timelines (04, 06, 09a) show the original run dates.

- `screenshots/`: screenshots of the setup, each run's output (accuracy, impact factor, run time) and the charts
- `results/<setup>/exp-log.txt`: the experiment log for each run
- `results/single/run-transcript.txt`: full terminal transcript of the single run

| Run | Date | Total time |
| --- | --- | --- |
| Smoke (10 × 10, 1 query set) | 10 Dec 2026 | `-r` step 47 s |
| Cover | 10 Dec 2026 | `-r` step 69 min |
| Both | 10 Dec 2026 | 87 min, including query generation |
| Single | 13 Dec 2026 | 109 min, including query generation |

---

## Original README (Tao et al.)

*Kept below unchanged for reference. Their instructions target Amazon Linux on AWS; for Windows, follow the steps above.*

Experimental evaluation of MongoDB's FPTP query planner
====

This code evaluates the effectiveness of MongoDB's query optimizer. We define query optimizer 
effectiveness as the capability of the query optimizer to consistently choose the best execution
plan among all alternatives. This tool is capable of:

* Populating a MongoDB database with customizable workload.
* Visualizing MongoDB's choices of query plan and their performance.
* Visualizing ties (i.e. query plans that has similar execution time)
* Visualizing the overhead of the FPTP query optimization.

Project Scope
----
This repository contains all code required to reproduce the results in our paper
"First Past the Post: Evaluating Query Optimization in MongoDB". That includes server configuration,
scripts to build multiple versions of MongoDB from source, experimental harnesses, applying
additional workloads to installations of MongoDB on cloud-hosted services, measuring query execution
time, visualizing ties of query plan choices, analysis overhead of the FPTP approach, storage of
code data and outcomes in appropriate stores, and producing reports and charts on the results.

[Code for all experiments and results](https://github.com/michaelcahill/mongodb-fptp-paper)

Instructions
---
1. Provision an AWS instance:
   - m6id.large (or larger) recommended
   - Attach at least 200GB storage
   - Use the Amazon Linux 2023 AMI
   - Make sure you have ssh access (keypair and ssh is permitted inbound from your client)

2. Log in and run:
   ```sh
   $ wget -c 'https://github.com/michaelcahill/mongodb-fptp-paper/archive/refs/heads/main.zip'
   $ unzip main.zip && rm main.zip

   $ sudo bash ./mongodb-fptp-paper-main/prep.sh
   $ ./mongodb-fptp-paper-main/build-all.sh
   $ ./mongodb-fptp-paper-main/run-all.sh
   ```

   Note that `build-all.sh` takes 6-7 hours on the minimum supported instance, and `run-all.sh` 
takes approximately 71 hours, or around 3 full days. The build will be faster on a larger instance,
but the experiment runs will not. The experiment runs will not speed up on a larger instance, but
can be parallelized across multiple instances by copying the binaries from the build step
and running the `run.sh` script with parameters to cover the values in `run-all.sh`.

3. Data and charts will be generated in the `results-cover`, `results-both` and `results-single`
directories, corresponding to different index choices.

4. The latex source for the paper is in [./vldb-submission-latex](./vldb-submission-latex/), and
images from the results directories are copied as follows:
   ```
   results-single/v7.0.1/processed-result/uniform/*.png -> images/results-single-index/v7.0.1
   results-cover/v7.0.1/processed-result/uniform/*.png -> images/results-with-covering-index/v7.0.1
   results-cover/v7.0.1-with-coll/processed-result/uniform/*.png -> images/results-with-covering-index/v7.0.1-with-coll
   results-cover/v7.0.1-with-coll-with-fix/processed-result/uniform/*.png -> images/results-with-covering-index/v7.0.1-with-coll-with-fix
   results-both/v7.0.1/processed-result/uniform/*.png -> images/results-without-covering-index/v7.0.1
   results-both/v7.0.1-with-coll/processed-result/uniform/*.png -> images/results-without-covering-index/v7.0.1-with-coll
   results-both/v7.0.1-with-coll-with-fix/processed-result/uniform/*.png -> images/results-without-covering-index/v7.0.1-with-coll-with-fix
   ```

Running the code manually
----

We also provide information about how to run the code without the scripts described above.  Here are
links for manual steps run the experiments. Please note that some steps cannot be skipped.  It is
**strongly recommended** to execute the code step by step according to the instructions. 
Otherwise, you may encounter errors. 

1. Build MongoDB from source
[> Instructions](./docs/building-monogdb-from-source.md)
2. Deploy different versions of MongoDB on AWS instances. (Includes links to modified MongoDB source code)\
[> Instructions](./docs/deploy-mongodb-on-aws.md)
3. Prerequisites and suggested settings.\
[> Instructions](./docs/prerequisites.md)
4. Run the experiments that visualize query plans and their performance.\
[> Instructions](./docs/run-experiment.md)
5. Visualize ties (i.e. query plans that has similar execution time).\
[> Instructions](./docs/visualize-ties.md)
6. Measure overhead and evaluate results.\
[> Instructions](./docs/visalize-overhead.md)

Contributions
----
* VLDB submission
    * [Overleaf Link](https://www.overleaf.com/project/639797b18d3baa4404d1c7c3)
    * [Latex code and .pdf file](./vldb-submission-latex)

The results and findings of this project have the following contributions towards
 understanding the nature of the MongoDB query optimizer:

* We proposed an innovative way to evaluate and visualize the impact on query performance
of an optimizer’s choices.  By using this approach, we identified places where the MongoDB 
query optimizer chooses sub-optimal query plans. Our approach could form the basis of an 
automated regression testing tool to verify that the query planner in MongoDB improves
 over time. 
* We identified causes of the preference bias of FPTP, in which index scans are systematically 
chosen even when a collection scan would run faster. We evaluate a fix for this problem.
Changes to the MongoDB source code [are included](./mongoversions)
* The query plan visualization tool can visualize ties (i.e. query plans with similar execution
time)

This work was originally based on Dawei Tao's honours thesis: 
[Overleaf Link](https://www.overleaf.com/9886178511bnfhsqfvvmfv)
