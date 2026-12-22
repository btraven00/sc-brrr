#!/usr/bin/env python3
"""The exact-kNN reference: the target of every relative fidelity metric. Untimed, never ranked.

scanpy PCA (arpack, float64) -> exact kNN (sklearn brute force) -> Leiden (igraph, run to
convergence). Written here, through the brrr driver, because omni-scrna's scanpy knn.py doesn't
expose the kNN transformer, and scanpy's default (pynndescent) is approximate above 4,096 cells.

`--integrate harmony` puts Harmony between PCA and the graph (the integrated reference chain):
harmonypy 2.1's C++ core built in double precision (envs/reference.linux-64.lock.yml; the
released wheels compute in float), on obs["batch"], with its default parameters
and seed --harmony_seed (default 0). The corrected embedding is written too ({name}_corrected.tsv).

Replicates differ in Leiden's seed only: PCA (at seed 0) and the exact graph are computed once
and reused, so the spread of the reference's replicates is Leiden's own seed noise (the floor).
Leiden runs to convergence: scanpy's default of 2 iterations stops it part way, which put
every method ~0.02-0.05 ARI below a yardstick that was itself unconverged.

Convergence is an explicit fixed point, not n_iterations=-1: igraph C < 0.10.17 runs exactly
one iteration for -1 (BUGS.md BUG-1, igraph/igraph#2798). One igraph iteration at a time from the
previous labels, one RNG stream seeded once, until an iteration moves no node. Iteration 1 is
therefore the old `sc.tl.leiden(flavor="igraph", n_iterations=-1)` call on core 0.10.16. Every
iteration is logged (obkit event `leiden_iter`), with a summary `leiden_converged`; a replicate
that hits the cap fails rather than becoming the yardstick.
"""

import anndata as ad
import igraph as ig
import numpy as np
import scanpy as sc
from obkit.logger import emit
from scanpy._utils import get_igraph_from_adjacency
from scanpy._utils.random import set_igraph_random_state

from brrr import Graph, Params, compose, run

MAX_ITER = 1000  # igraph/igraph#2934: Leiden may never settle on some graphs; fail, don't hang


# ponytail: keyed on the input's size, which assumes one input per process (the driver's case)
_memo: dict = {}


def pca(adata: ad.AnnData, p: Params) -> np.ndarray:
    key = ("pca", adata.n_obs, p.n_components)
    if key not in _memo:
        X = adata.X.astype(np.float64)  # centred, no scaling; the published input is float32
        # dtype: scanpy casts the scores to float32 unless told otherwise
        _memo[key] = sc.pp.pca(X, n_comps=p.n_components, svd_solver="arpack", random_state=0, dtype="float64")
    return _memo[key]


def harmony(emb: np.ndarray, adata: ad.AnnData, p: Params):
    if p.options.get("integrate") != "harmony":
        return None
    hseed = int(p.options.get("harmony_seed", 0))
    key = ("harmony", id(emb), hseed)
    if key not in _memo:
        import harmonypy
        from harmonypy._harmony_cpp import SCALAR_BYTES  # absent in upstream's builds: they are float
        assert SCALAR_BYTES == 8, "harmonypy's core is not the double-precision build"
        # One Harmony seed per run (--harmony_seed, default 0), so a run's replicates differ in Leiden's
        # seed only; Harmony's own seed spread is measured across runs with different --harmony_seed.
        h = harmonypy.run_harmony(emb, adata.obs[["batch"]], "batch", random_state=hseed, verbose=False)
        _memo[key] = np.asarray(h.Z_corr)
        emit("harmony", "end", attrs=dict(seed=hseed, iterations=len(h.objective_harmony), clusters=int(h.K),
                                          batches=int(adata.obs["batch"].nunique()), version=harmonypy.__version__, scalar_bytes=SCALAR_BYTES))
    return _memo[key]


def knn(emb: np.ndarray, p: Params) -> Graph:
    key = ("knn", id(emb), p.n_neighbors)
    if key not in _memo:
        a = ad.AnnData(obsm={"X_pca": emb}, shape=(emb.shape[0], 0))
        sc.pp.neighbors(a, n_neighbors=p.n_neighbors, use_rep="X_pca", transformer="sklearn", random_state=0)
        _memo[key] = Graph(a.obsp["distances"], a.obsp["connectivities"])
    return _memo[key]


def _canon(m) -> np.ndarray:
    """Labels renumbered by first occurrence: equal partitions compare equal whatever the ids."""
    _, first, inv = np.unique(m, return_index=True, return_inverse=True)
    return np.argsort(np.argsort(first))[inv]


def cluster(g: Graph, p: Params) -> list:
    # the graph exactly as sc.tl.leiden(flavor="igraph") builds it
    ig_g = get_igraph_from_adjacency(g.connectivities, directed=False)
    mem, q_first = None, None
    with set_igraph_random_state(p.seed):  # one stream for the whole loop, like igraph's own -1
        for it in range(1, MAX_ITER + 1):
            part = ig_g.community_leiden(objective_function="modularity", weights="weight",
                                         resolution=p.resolution, n_iterations=1,
                                         initial_membership=None if mem is None else mem.tolist())
            new = _canon(part.membership)
            moved = len(new) if mem is None else int((new != mem).sum())
            q = ig_g.modularity(new.tolist(), weights="weight", resolution=p.resolution)
            q_first = q if q_first is None else q_first
            emit("leiden_iter", "end", attrs=dict(seed=p.seed, iteration=it, quality=q, moved=moved,
                                                   n_clusters=int(new.max()) + 1))
            if moved == 0:
                break
            mem = new
        else:
            raise RuntimeError(f"Leiden did not converge in {MAX_ITER} iterations (seed {p.seed})")
    emit("leiden_converged", "end", attrs=dict(seed=p.seed, iterations=it, quality_first=q_first,
                                               quality=q, igraph_core=ig._igraph.__igraph_version__))
    return [str(x) for x in new]


if __name__ == "__main__":
    run(compose(pca, knn, cluster, integrate=harmony))
