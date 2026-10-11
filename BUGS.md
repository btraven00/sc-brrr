# Known bugs

## ⚠ BUG-1: the "converged" Leiden reference runs one iteration (igraph C core < 0.10.17)

**Status:** fixed in sc-brrr's reference on 2026-10-11: `baselines/reference.py` iterates igraph one iteration at a time to an explicit fixed point (on hao3k: 4 iterations, Q 0.805 → 0.814). Confirmed 2026-10-10 by the source, the upstream changelog and an experiment. Fixed upstream in igraph C 0.10.17. Results scored before this commit used a one-iteration reference.

**Upstream:**
- Issue: https://github.com/igraph/igraph/issues/2798, "Logical error in `igraph_community_leiden` loop for negative `n_iterations`" (opened 2025-07-18, closed 2025-07-19).
- Fix: https://github.com/igraph/igraph/pull/2799 (merged 2025-07-19), released in C core 0.10.17 (https://github.com/igraph/igraph/releases/tag/0.10.17, 2025-09-19) and 1.0.0.
- ⚠ Follow-up: https://github.com/igraph/igraph/issues/2934 (2026-09-28). With the fixed loop, `n_iterations < 0` **never terminates** on a small 11-vertex graph, because of a refinement bug that returns a disconnected cluster. It is fixed by https://github.com/igraph/igraph/pull/2935 (commit 20c3e6c, 2026-09-30), which is **not in any release yet** (the latest release is 1.0.1, 2025-12-26). Also open: https://github.com/igraph/igraph/issues/2938 (2026-10-04): a returned partition can be improved by a single vertex move on a graph with a self-loop.

**Affected versions:**

| package | affected | fixed | notes |
|---|---|---|---|
| igraph C core | 0.10.0 – 0.10.16 | 0.10.17, 1.0.x | the bug arrived with `n_iterations` itself (0.10.0, PR #2177); the 0.10.0 source has the same inverted loop |
| python-igraph | 0.10.0 – 0.11.9 (core 0.10.x) | **≥ 1.0.0** (2025-10-23, core 1.0.0) | no python-igraph release shipped core 0.10.17; versions ≤ 0.9 were not checked |
| R igraph | any build on core 0.10.0 – 0.10.16 | builds on core ≥ 0.10.17 | not checked version by version |
| scanpy | ≥ 1.10.0 with `flavor="igraph"` and `n_iterations < 0`, on python-igraph ≤ 0.11.9 | (depends on python-igraph) | see below |
| leidenalg | not affected | — | its own implementation |

**scanpy specifically:**
- `sc.tl.leiden` gained `flavor` in **1.10.0**; 1.9.x and earlier only use leidenalg.
- Its signature default is `n_iterations=-1` (1.10 through 1.12.1), and the default flavor is still leidenalg, with a FutureWarning recommending `flavor="igraph", n_iterations=2`.
- So the trap is **`sc.tl.leiden(adata, flavor="igraph")` without `n_iterations`**. It asks for "until convergence" and silently gets **one** iteration, fewer than the recommended 2.
- With `n_iterations=2` (the recommendation) and with the leidenalg flavor, scanpy is not affected.
- sc-brrr's environment: scanpy 1.12.1, python-igraph 0.11.9, core 0.10.16: affected.

**What:**
- `baselines/reference.py:46` calls `sc.tl.leiden(..., flavor="igraph", n_iterations=-1)` to run Leiden "to convergence". scanpy forwards `-1` to python-igraph 0.11.9, which is built on **C core 0.10.16** (`igraph._igraph.__igraph_version__`).
- In 0.10.16 the loop condition is inverted (`src/community/leiden.c:1034`):

  ```c
  igraph_bool_t changed = false;
  for (itr = 0; n_iterations >= 0 ? itr < n_iterations : !changed; itr++)
      igraph_i_community_leiden(..., &changed);
  ```

  It continues only while *nothing* changed. The first iteration always moves nodes, so **`n_iterations=-1` runs exactly one iteration**.
- 0.10.17 fixed it (`changed = true; ... n_iterations < 0 ? changed : itr < n_iterations`). Its CHANGELOG says: "`igraph_community_leiden()` did not iterate until the partition ceased to change when `n_iterations < 0`" (PR #2799).

**Evidence (three independent lines):**
1. **Source:** above. `leiden.c` at tags 0.10.16 and 0.10.17.
2. **Upstream:** the 0.10.17 changelog entry.
3. **Experiment:** on `hao2021_10k`, restart igraph with `n_iterations=1` and `initial_membership` = the `-1` result, and repeat until the labels stop changing:

   | seed | `-1` result | after the fixed point |
   |---|---|---|
   | 100 | Q = 0.86086, k = 20 | 4 more iterations: Q = 0.86396, k = 20 |
   | 101 | Q = 0.85571, k = 20 | 3 more iterations: Q = 0.86365, k = 20 |

   At 100k, the detleiden baselines track measured 9–22 iterations to the fixed point.

**Impact on sc-brrr:**
- The reference labels (seeds 100–119) are **one-iteration** Leiden, not converged. That is *less* converged than the `n_iterations=2` baselines.
- **The noise floor `rerun_ari_seeds` is a one-iteration floor:** 0.883 (10k), 0.862 (100k). Truly converged references (leidenalg `n_iterations=-1`, and igraph iterated to a fixed point) agree with each other at about 0.934 (10k) and 0.927–0.931 (100k), with Q about 0.005 higher. Source: `~/phd/worklog/leiden-bench.md` (detleiden phase 0). Re-check those numbers when the note is final.
- Every `ari_ref`, the non-inferiority margin δ and the scoreboard depend on the reference, so all of them move. Do not publish NI verdicts made against the current reference.
- It also explains the oddity in `~/phd/worklog/stability-stats.md`, where "converged" looked less stable than "2 iterations". That note needs a correction.

**Affected runs (audit 2026-10-10, `runs/`, plan history, sc-brrr-results):**

| reference code | Leiden call | runs | state |
|---|---|---|---|
| ≤ 5203cce (plan pins 6368021 … 5203cce, 10-08 to 10-10 16:xx) | `n_iterations=2` | the `reps=1` and `reps=5` runs (10-10 12:32 – 16:20), and everything published | **not hit by the bug**: unconverged by design (2 iterations), which is why c3e9497 was made |
| **c3e9497** (plan 430a82c, 10-10 18:21) | `n_iterations=-1` → **1 iteration** | the 20-seed runs from 10-10 18:25 on: baselines rsc / rsc-cagra / rsc-nn-descent / scanpy at 10k/50k/100k; brrr-gve 0.1.0 (10k/50k/100k) and 0.2.0 (10k/50k/100k) | **affected**: their reference, `rerun_ari_seeds`, every `ari_ref` and `cluster_count_error` |

- **Published scoreboard (sc-brrr-results):** the last publish is 10-09 19:33, with reference 5203cce (2 iterations). **Nothing affected by BUG-1 is published.**
- **The methods' own outputs are not affected.** rsc uses cuGraph, brrr-gve uses GVE, and the scanpy baseline uses igraph with the fork's default `n_iterations=2`. Their labels, timings and memory stand. Only what is scored *against the reference* moves.
- The runs with no reference stage (`baselines-10k-1`, `exact-ref-*`, `hf-test-*`) carry no reference.

**What has to be rerun:** only the reference stage plus the `ari` gather for the 20-seed runs, not the methods. The kNN graph is exact and PCA uses seed 0, so the stored `reference_neighbors.h5` is unchanged. Bumping the plan's reference pin reruns the reference (untimed, about 20 seeds × a few seconds to minutes per size) and the metrics.

**Proposed fix, tested (not applied: sc-brrr is the user's to change):** `~/phd/detleiden/bench/sc-brrr-bug1.patch` for `baselines/reference.py`. It applies cleanly at 2002816.
- An explicit fixed point: one igraph iteration at a time from the previous labels, with the RNG seeded once.
- Each iteration emits a `leiden_iter` obkit event (quality, cells whose label changed, k), plus a summary `leiden_converged` (iterations, Q first and last, igraph core).
- A cap of 1000 that raises an error instead of hanging (#2934).

Read-only test on the stored 10k reference (`runs/baselines-rsc-20261010T1825-10k-*`, rep0–rep4 = seeds 100–104):

| seed | iteration 1 = stored reference labels | iterations to the fixed point | Q, iteration 1 → fixed point | cells changed per iteration |
|---|---|---|---|---|
| 100 | **identical** | 5 | 0.85673 → 0.86223 | 9999, 2633, 25, 4, 0 |
| 101 | **identical** | 5 | 0.85633 → 0.86394 | 9999, 2462, 2104, 2, 0 |
| 102 | **identical** | 7 | 0.85712 → 0.86378 | 9999, 3683, 8, 10, 2, 2, 0 |
| 103 | **identical** | 5 | 0.85979 → 0.86360 | 9999, 3521, 27, 8, 0 |
| 104 | **identical** | 7 | 0.85930 → 0.86389 | 9999, 3622, 41, 58, 5, 1, 0 |

- **The stored reference is exactly one iteration.** That proves BUG-1 directly in our own runs.
- "Cells changed" compares labels renumbered by first occurrence, so it is an upper bound on the cells that moved.
- Q here is igraph's modularity on scanpy's graph, where each undirected edge appears twice. That doubles every weight, which leaves Q unchanged.

**Who else is affected:** anyone with igraph C core < 0.10.17 and `n_iterations < 0`: python-igraph `community_leiden(n_iterations=-1)`, scanpy `flavor="igraph", n_iterations=-1`, and R igraph `cluster_leiden(n_iterations = -1)` on an old core. **Not affected:** scanpy's recommended `n_iterations=2`, bixverse (it uses 2), and leidenalg (a separate implementation).

**Fix options (not applied):**
1. Upgrade to python-igraph ≥ 1.0.0 (core ≥ 0.10.17). Check `igraph._igraph.__igraph_version__`, not the Python package version. Caveat: issue #2934 means `-1` can hang on released 1.0.x. It was reported on a tiny graph with another objective and isn't known on kNN graphs, but cap the iterations or use option 3.
2. `flavor="leidenalg"` (scanpy 1.12's default; its `-1` really converges).
3. An explicit fixed-point loop: `n_iterations=1` with `initial_membership`, until the labels stop changing. It works on any version. **This is the proposed patch above**, recommended because it is independent of the igraph version and logs every iteration.

Whichever we pick, add the guard below.

**Guard (so this can't come back silently):** after clustering, the reference should *prove* convergence rather than trust the flag:
- `assert` that the C core is ≥ 0.10.17 (or that the explicit loop is used);
- run **one extra iteration** from the result (`n_iterations=1, initial_membership=labels`) and record `converged = (labels unchanged)` plus the modularity before and after, in the replicate's metadata;
- log each iteration of the loop: the iteration number, Q, the number of nodes that changed label, and k.

A non-converged replicate then fails the contract metric instead of becoming the yardstick.

```python
# sketch: an explicit, instrumented fixed point (any igraph version)
mem, log = None, []
for it in range(1000):
    part = g.community_leiden("modularity", weights="weight", resolution=r, n_iterations=1, initial_membership=mem)
    moved = len(part.membership) if mem is None else sum(a != b for a, b in zip(part.membership, mem))
    log.append((it, g.modularity(part.membership, weights="weight"), moved, len(set(part.membership))))
    if moved == 0: break
    mem = part.membership
```

The RNG is seeded once before the loop (`random.seed(seed); ig.set_random_number_generator(random)`), so the loop is deterministic per seed. It is not the same trajectory as an upgraded `-1`, which continues inside C with the same RNG stream. Pick one definition and record it in the protocol.
