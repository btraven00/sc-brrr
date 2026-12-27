#!/usr/bin/env python3
"""metrics gather: the registered report's metrics (scbrr-metrics, §3.7) on every pipeline run.

    python metrics/scbrr.py --tier primary|secondary --output_dir D --name N --clusters_tsv <one per member>

Two tiers, one plan module each, so the primaries can be rerun or audited on their own:

  primary     pca_error, recall_at_15, ilisi + clisi, nvi_ref
  secondary   explained_variance_loss, subspace_distance, loading_correlation, top_gene_jaccard,
              pca_neighbourhood_agreement, recall_p05, graph_weighted_jaccard, pcr_batch,
              graph_connectivity, integration_neighbourhood_agreement, balanced_ari_ref, modularity,
              disconnected_communities, rerun_nvi_same_seed / rerun_nvi_seeds,
              ari_l2, balanced_ari_l2, ari_l1, balanced_ari_l1 (against the input's labels)

This file only reads sc-brrr's output files into scbrr-metrics' types, picks what each run is
compared with, and writes the records (specs/README.md); every definition is in scbrr-metrics.

What a run is compared with:
- PCA: the exact eigendecomposition of the gene covariance of the run's input (64-bit), computed
  here. Needs the run's loadings ({name}_loadings.tsv), which the fused modules write and the
  driver does not: runs without them get no PCA metrics.
- Neighbour search: exact search on the embedding the run's graph was built on (the corrected one
  if there is one), for a fixed sample of query cells (--queries, seed 0).
- Integration (inputs with obs["batch"]): iLISI, cLISI and PCR batch of the embedding the graph was built on,
  for every run: one without an integration step is integrated by a no-op, and its values are the starting point.
  The comparison with the reference's values is the collector's.
- Clustering, and the embedding and graph comparisons: the reference of the run's own chain, i.e.
  the member whose module id starts with `reference` and that is integrated iff the run is.

Per replicate (rep<r>/); a metric whose inputs are byte-identical to an earlier replicate's is
not recomputed (same-seed replicates, the reference's Leiden seeds on one graph). A metric that
cannot be computed for a run is written with value null and the reason in attrs.
"""

import argparse
import hashlib
import json
import sys
from itertools import combinations
from pathlib import Path

import anndata as ad
import h5py
import numpy as np
import pandas as pd
import scipy.sparse as sp
from scbrr_metrics import metrics as M
from sklearn.metrics import adjusted_rand_score

from scbrr_metrics.types import Batches, Embedding, GeneCovariance, KnnLists, Labels, Loadings, SimilarityGraph


class Run:
    """One replicate's files, read on demand and once."""

    def __init__(self, d, name, cells):
        self.d, self.name, self.cells, self._c = Path(d), name, cells, {}

    def file(self, kind):
        return self.d / f"{self.name}_{kind}"

    def digest(self, *kinds):
        """Identifies the content of these files: equal digests, equal metric values."""
        return tuple(self._get("sha:" + k, lambda k=k: hashlib.sha1(self.file(k).read_bytes()).hexdigest()) for k in kinds)

    def _get(self, key, make):
        if key not in self._c:
            self._c[key] = make()
        return self._c[key]

    def _table(self, kind):
        df = pd.read_csv(self.file(kind), sep="\t", index_col=0, dtype={0: str})
        df.index = df.index.astype(str)
        return df

    def _embedding(self, kind):
        df = self._table(kind)
        if list(df.index) != self.cells:
            raise ValueError(f"{self.file(kind).name}: cells differ from the input's (or their order does)")
        return Embedding(self.cells, df.to_numpy())

    @property
    def integrated(self):
        return self.file("corrected.tsv").is_file()

    @property
    def embedding(self):
        return self._get("emb", lambda: self._embedding("embedding.tsv"))

    @property
    def corrected(self):
        return self._get("corr", lambda: self._embedding("corrected.tsv"))

    @property
    def searched(self):
        """The embedding the graph was built on."""
        return self.corrected if self.integrated else self.embedding

    @property
    def searched_kind(self):
        return "corrected.tsv" if self.integrated else "embedding.tsv"

    @property
    def loadings(self):
        def make():
            df = self._table("loadings.tsv")
            return Loadings(df.index.to_numpy(), df.to_numpy())
        return self._get("load", make)

    @property
    def clusters(self):
        def make():
            df = pd.read_csv(self.file("clusters.tsv"), sep="\t", dtype=str).set_index("cell_id")
            return Labels(self.cells, df.loc[self.cells, "cluster"].to_numpy())  # joined on cell id
        return self._get("clu", make)

    def _csr(self, group):
        with h5py.File(self.file("neighbors.h5"), "r") as h5:
            ids = [x.decode() for x in h5["cell_ids"][:]]
            if ids != self.cells:
                raise ValueError("neighbors.h5: cells differ from the input's (or their order does)")
            g = h5[group]
            return sp.csr_matrix((g["data"][:], g["indices"][:], g["indptr"][:]), shape=(len(ids),) * 2)

    def knn(self, queries, k):
        """The k nearest stored neighbours of each query row, the cell itself excluded, nearest first (-1: none stored)."""
        d = self._get("dist", lambda: self._csr("/"))
        out = np.full((len(queries), k), -1, dtype=np.int64)
        for r, q in enumerate(queries):
            lo, hi = d.indptr[q], d.indptr[q + 1]
            other = d.indices[lo:hi] != q  # some writers store the cell itself, at distance 0 (scanpy's pynndescent path)
            nearest = d.indices[lo:hi][other][np.argsort(d.data[lo:hi][other], kind="stable")][:k]
            out[r, : len(nearest)] = nearest
        return KnnLists(queries, out)

    @property
    def graph(self):
        return self._get("graph", lambda: SimilarityGraph(self.cells, self._csr("connectivities")))


def replicates(path):
    """[(rep, dir)]: rep<r>/ in order; a run without them is its own single replicate (rep None)."""
    d = Path(path).parent
    reps = sorted((int(x.name[3:]), x) for x in d.glob("rep*") if x.name[3:].isdigit() and (x / Path(path).name).is_file())
    return reps or [(None, d)]


def mean(v):
    return float(np.mean(v))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output_dir", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--clusters_tsv", nargs="+", required=True)
    p.add_argument("--tier", required=True, choices=["primary", "secondary"])
    # ponytail: every query is one exact pass over all cells (scbrr-metrics), O(queries * n * d) per
    # metric and replicate. 10^4 is the report's sample; lower it in the plan if a size gets slow.
    p.add_argument("--queries", type=int, default=10_000, help="query cells for recall, LISI and neighbourhood agreement")
    a = p.parse_args()

    out = Path(a.output_dir)
    members = json.loads((out / "lineage.json").read_text())["members"]
    runs = {}  # member dir -> (module id, params, {rep: Run})
    for path in map(Path, a.clusters_tsv):
        m = next(m for m in members if str(path.parent).endswith(m["dir"]))
        data_dir = path.parent.parents[2]  # data/<size>/.<hash>/pipeline/<module>/.<params>
        data = data_dir / f"{data_dir.parent.name}.h5ad"
        name = path.name.removesuffix("_clusters.tsv")
        params = json.loads((path.parent / "parameters.json").read_text())
        runs[m["dir"]] = (m["module"], params, name, data, replicates(path))
    datas = {d for *_, d, _ in runs.values()}
    if len(datas) != 1:
        sys.exit(f"one input per group expected, got {sorted(map(str, datas))}")
    adata = ad.read_h5ad(datas.pop())
    cells = list(adata.obs_names.astype(str))
    labels = Labels(cells, adata.obs["label"].astype(str).to_numpy())
    # the cell-type labels by level: obs["label"] is the fine one (L2), obs["label_l1"] the coarse one
    levels = {"l2": labels} | ({"l1": Labels(cells, adata.obs["label_l1"].astype(str).to_numpy())} if "label_l1" in adata.obs else {})
    batches = Batches(cells, adata.obs["batch"].astype(str).to_numpy()) if "batch" in adata.obs else None
    queries = np.sort(np.random.default_rng(0).choice(len(cells), min(len(cells), a.queries), replace=False))
    runs = {s: (mod, params, {r: Run(d, name, cells) for r, d in reps}) for s, (mod, params, name, _, reps) in runs.items()}

    # the exact PCA: covariance of the input on the genes a run's loadings hold (the fuser drops all-zero genes)
    exact = {}

    def pca_reference(load):
        key = tuple(load.ids)
        if key not in exact:
            x = adata[:, list(load.ids)].X
            cov = GeneCovariance.of(load.ids, x)
            vals, vecs = np.linalg.eigh(cov.c)
            exact[key] = (cov, Loadings(load.ids, vecs[:, ::-1][:, : load.z.shape[1]]))
        return exact[key]

    def reference_of(subject):
        """The reference member of this run's chain: {rep: Run}, or None (also for a reference itself)."""
        mod, _, reps = runs[subject]
        if mod.startswith("reference"):
            return None
        mine = next(iter(reps.values())).integrated
        for s, (m, _, r) in runs.items():
            if m.startswith("reference") and next(iter(r.values())).integrated == mine:
                return r
        return None

    memo = {}
    with open(out / f"{a.name}_metrics.jsonl", "w") as f:
        def emit(metric, value, subject, rep, **attrs):
            f.write(json.dumps({"metric": metric, "value": value, "subject": subject, "rep": rep, "attrs": attrs}) + "\n")

        def record(metric, subject, rep, key, compute):
            """compute() -> value or (value, attrs); memoised on key (None: never); a failure is a null record."""
            try:
                if key is None or (metric, key) not in memo:
                    v = compute()
                    v = v if isinstance(v, tuple) else (v, {})
                    if key is None:
                        return emit(metric, v[0], subject, rep, **v[1])
                    memo[metric, key] = v
                emit(metric, memo[metric, key][0], subject, rep, **memo[metric, key][1])
            except Exception as e:  # reported, not raised: one run's defect must not cost the others their metrics
                emit(metric, None, subject, rep, error=f"{type(e).__name__}: {e}")

        for subject, (mod, params, reps) in runs.items():
            ref = reference_of(subject)
            ref_seeds = list(ref.values()) if ref else []
            ref0 = ref_seeds[0] if ref else None  # the reference's embedding and graph: one per chain
            k = next(int(v) for key, v in params.items() if key == "n_neighbors" or key.endswith("_n_neighbors")) - 1
            resolution = next((float(v) for key, v in params.items() if key == "resolution" or key.endswith("_resolution")), 1.0)

            for rep, run in reps.items():
                rec = lambda metric, key, compute: record(metric, subject, rep, key, compute)
                has_loadings = run.file("loadings.tsv").is_file()

                if a.tier == "primary":
                    if has_loadings:
                        def pca_error():
                            e = M.per_vector_error(run.loadings, pca_reference(run.loadings)[0])
                            return float(e.error), {"orthonormality": float(e.orthonormality)}
                        rec("pca_error", run.digest("loadings.tsv"), pca_error)
                    rec("recall_at_15", run.digest(run.searched_kind, "neighbors.h5"),
                        lambda: (mean(M.recall_at_k(run.searched, run.knn(queries, k), k)), {"k": k, "queries": len(queries)}))
                    if batches is not None:   # no integration step: the no-op, scored on the run's PCA
                        for metric, fn, part in (("ilisi", M.ilisi, batches), ("clisi", M.clisi, labels)):
                            rec(metric, run.digest(run.searched_kind, "embedding.tsv"), lambda fn=fn, part=part: (
                                float(np.median(v := fn(run.searched, part, queries))),
                                {"mean": float(np.mean(v)), "queries": len(queries), "integrated": run.integrated}
                                | ({"uncorrected": float(np.median(fn(run.embedding, part, queries)))} if run.integrated else {})))
                    if ref:
                        def nvi_ref():
                            v = [M.nvi(s.clusters, run.clusters) for s in ref_seeds]
                            return mean([x.nvi for x in v]), {"n_ref_seeds": len(v), "split": mean([x.split for x in v]),
                                                              "merge": mean([x.merge for x in v]), "min": min(x.nvi for x in v), "max": max(x.nvi for x in v)}
                        rec("nvi_ref", run.digest("clusters.tsv"), nvi_ref)
                    continue

                # --- secondary ---
                if has_loadings:
                    dl = run.digest("loadings.tsv")
                    rec("explained_variance_loss", dl, lambda: float(M.explained_variance_loss(run.loadings, pca_reference(run.loadings)[0])))
                    rec("subspace_distance", dl, lambda: float(M.subspace_distance(run.loadings, pca_reference(run.loadings)[1])))
                    for metric, fn in (("loading_correlation", M.loading_correlation), ("top_gene_jaccard", M.top_gene_jaccard)):
                        def per_component(fn=fn):
                            v = fn(run.loadings, pca_reference(run.loadings)[1])
                            return mean(v), {"min": float(v.min())}
                        rec(metric, dl, per_component)
                rec("recall_p05", run.digest(run.searched_kind, "neighbors.h5"),
                    lambda: (float(np.percentile(M.recall_at_k(run.searched, run.knn(queries, k), k), 5)), {"k": k, "queries": len(queries)}))
                rec("graph_connectivity", run.digest("neighbors.h5"), lambda: float(M.graph_connectivity(run.graph, labels).mean))
                dg = run.digest("neighbors.h5", "clusters.tsv")
                rec("modularity", dg, lambda: (float(M.modularity(run.graph, run.clusters, resolution)), {"resolution": resolution}))

                def disconnected():
                    v = M.disconnected_communities(run.graph, run.clusters)
                    return float(v.communities), {"cells": float(v.cells)}
                rec("disconnected_communities", dg, disconnected)
                for level, truth in levels.items():
                    rec(f"ari_{level}", run.digest("clusters.tsv"), lambda truth=truth: float(adjusted_rand_score(truth.values, run.clusters.values)))
                    rec(f"balanced_ari_{level}", run.digest("clusters.tsv"), lambda truth=truth: float(M.balanced_ari(truth, run.clusters, min_cells=50)))
                if batches is not None:
                    rec("pcr_batch", run.digest(run.searched_kind, "embedding.tsv"),
                        lambda: (float(M.pcr_batch(run.searched, batches)), {"integrated": run.integrated}
                                 | ({"uncorrected": float(M.pcr_batch(run.embedding, batches))} if run.integrated else {})))
                if ref:
                    rd = ref0.digest("embedding.tsv")
                    rec("pca_neighbourhood_agreement", run.digest("embedding.tsv") + rd,
                        lambda: mean(M.neighbourhood_agreement(run.embedding, ref0.embedding, queries, k)))
                    if run.integrated:
                        rec("integration_neighbourhood_agreement", run.digest("corrected.tsv") + ref0.digest("corrected.tsv"),
                            lambda: mean(M.neighbourhood_agreement(run.corrected, ref0.corrected, queries, k)))
                    rec("graph_weighted_jaccard", run.digest("neighbors.h5") + ref0.digest("neighbors.h5"),
                        lambda: float(M.weighted_jaccard(run.graph, ref0.graph)))

                    def bari():
                        v = [M.balanced_ari(s.clusters, run.clusters, min_cells=50) for s in ref_seeds]
                        return mean(v), {"n_ref_seeds": len(v), "min": float(min(v)), "max": float(max(v))}
                    rec("balanced_ari_ref", run.digest("clusters.tsv"), bari)

            if a.tier == "secondary" and len(reps) > 1:  # replicate pairs, as metrics/ari.py
                def rerun():
                    v = [M.nvi(x.clusters, y.clusters).nvi for x, y in combinations(reps.values(), 2)]
                    return mean(v), {"n_pairs": len(v), "min": float(min(v)), "max": float(max(v))}
                record("rerun_nvi_seeds" if int(params.get("seed_stride", 0)) else "rerun_nvi_same_seed", subject, None, None, rerun)


if __name__ == "__main__":
    main()
