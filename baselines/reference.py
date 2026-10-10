#!/usr/bin/env python3
"""The exact-kNN reference: the target of every relative fidelity metric. Untimed, never ranked.

scanpy PCA (arpack, float64) -> exact kNN (sklearn brute force) -> Leiden (igraph, run to
convergence). Written here, through the brrr driver, because omni-scrna's scanpy knn.py doesn't
expose the kNN transformer, and scanpy's default (pynndescent) is approximate above 4,096 cells.

Replicates differ in Leiden's seed only: PCA (at seed 0) and the exact graph are computed once
and reused, so the spread of the reference's replicates is Leiden's own seed noise (the floor).
Leiden runs to convergence (n_iterations=-1): scanpy's default of 2 stops it part way, which put
every method ~0.02-0.05 ARI below a yardstick that was itself unconverged.
"""

import anndata as ad
import numpy as np
import scanpy as sc

from brrr import Graph, Params, compose, run


# ponytail: keyed on the input's size, which assumes one input per process (the driver's case)
_memo: dict = {}


def pca(adata: ad.AnnData, p: Params) -> np.ndarray:
    key = ("pca", adata.n_obs, p.n_components)
    if key not in _memo:
        X = adata.X.astype(np.float64)  # centred, no scaling; the published input is float32
        _memo[key] = sc.pp.pca(X, n_comps=p.n_components, svd_solver="arpack", random_state=0)
    return _memo[key]


def knn(emb: np.ndarray, p: Params) -> Graph:
    key = ("knn", id(emb), p.n_neighbors)
    if key not in _memo:
        a = ad.AnnData(obsm={"X_pca": emb}, shape=(emb.shape[0], 0))
        sc.pp.neighbors(a, n_neighbors=p.n_neighbors, use_rep="X_pca", transformer="sklearn", random_state=0)
        _memo[key] = Graph(a.obsp["distances"], a.obsp["connectivities"])
    return _memo[key]


def cluster(g: Graph, p: Params) -> list:
    a = ad.AnnData(shape=(g.connectivities.shape[0], 0))
    a.obsp["connectivities"] = g.connectivities
    a.uns["neighbors"] = {"connectivities_key": "connectivities"}
    sc.tl.leiden(a, resolution=p.resolution, random_state=p.seed, flavor="igraph", n_iterations=-1, directed=False)
    return a.obs["leiden"].tolist()


if __name__ == "__main__":
    run(compose(pca, knn, cluster))
