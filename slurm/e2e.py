#!/usr/bin/env python3
"""What does the fuser cost? The same library calls as the fused scanpy / rapids-singlecell modules,
written as one plain script on one AnnData: no stage scripts, no handoff.

    python slurm/e2e.py scanpy|rapids INPUT.h5ad OUT_DIR [REPLICATES]     (seeds 0, 1, ...; run 0 twice, first untimed)
    python slurm/e2e.py compare OUT_DIR FUSED_DIR NAME                    (seconds per step, labels equal?)

Timed like the fuser's replicate: from reading the matrix (the module's input format) to labels on the host.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np


def load(path):
    import anndata as ad
    import h5py
    import scipy.sparse as sp
    with h5py.File(path) as h5:
        g = h5["matrix"]
        a = ad.AnnData(sp.csc_matrix((g["data"][:], g["indices"][:], g["indptr"][:]), shape=tuple(g["shape"][:])).T.tocsr())
        a.obs_names = g["barcodes"][:].astype(str)
    a.X = a.X.astype("float64")
    return a


def scanpy(path, seed, lap):
    import scanpy as sc
    a = load(path)
    sc.pp.pca(a, n_comps=50, zero_center=True, svd_solver="arpack", random_state=seed)
    lap("pca")   # with the load, as in the fused pca stage
    sc.pp.neighbors(a, n_neighbors=15, method="umap", use_rep="X_pca", random_state=seed)
    lap("knn")
    sc.tl.leiden(a, resolution=1.0, random_state=seed, flavor="igraph", n_iterations=2, directed=False)
    lap("cluster")
    return a.obs["leiden"]


def rapids(path, seed, lap):
    import cupy as cp
    import rapids_singlecell as rsc
    sync = cp.cuda.Device().synchronize
    a = load(path)
    rsc.get.anndata_to_GPU(a)   # up once and it stays there; the fused stages go to the host and back at each boundary
    rsc.pp.pca(a, n_comps=50, zero_center=True, svd_solver="covariance_eigh")
    sync(); lap("pca")
    rsc.pp.neighbors(a, n_neighbors=15, use_rep="X_pca", random_state=seed)
    sync(); lap("knn")
    rsc.tl.leiden(a, resolution=1.0, random_state=seed, key_added="leiden")
    lap("cluster")
    return a.obs["leiden"]


def main(tool, h5ad, out, reps="3"):
    import gc
    import anndata as ad
    from brrr.fuse import write_omni_h5
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    write_omni_h5(ad.read_h5ad(h5ad), out / "input.h5")
    if tool == "rapids":   # the module's allocator settings (its src/gpu.py)
        import cupy as cp
        import rmm
        from rmm.allocators.cupy import rmm_cupy_allocator
        rmm.reinitialize(managed_memory=False, pool_allocator=False)
        cp.cuda.set_allocator(rmm_cupy_allocator)
    rows = []
    for r in [-1, *range(int(reps))]:   # -1: the warm-up
        gc.collect()
        t, start = {}, time.perf_counter()
        labels = {"scanpy": scanpy, "rapids": rapids}[tool](
            out / "input.h5", max(r, 0), lambda k: t.__setitem__(k, time.perf_counter() - start - sum(t.values())))
        t["replicate"] = time.perf_counter() - start
        if r >= 0:
            rows.append(t)
            np.savetxt(out / f"labels{r}.txt", labels.astype(str), fmt="%s")
    (out / "times.json").write_text(json.dumps(rows))
    (out / "input.h5").unlink()


def compare(out, fused, name):
    from datetime import datetime
    e2e = json.loads((Path(out) / "times.json").read_text())
    f, start = [], {}
    for line in open(Path(fused) / "obkit-events.jsonl"):
        e = json.loads(line)
        if e["event"] != "replicate" and not e["event"].startswith("stage:"):
            continue
        ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00"))
        if e["phase"] == "start":
            start[e["event"]] = ts
            if e["event"] == "replicate":
                f.append({})
        else:
            f[-1][e["event"].removeprefix("stage:")] = (ts - start[e["event"]]).total_seconds()
    for k in ("pca", "knn", "cluster", "replicate"):
        a, b = [r[k] for r in e2e], [r[k] for r in f]
        print(f"{k:10} e2e {np.median(a):7.3f} s {np.round(a, 2)}   fused {np.median(b):7.3f} s {np.round(b, 2)}   fused - e2e {np.median(b) - np.median(a):+.3f} s")
    for r in range(min(len(e2e), len(f))):
        x = np.loadtxt(Path(out) / f"labels{r}.txt", dtype=str)
        y = np.array([l.rstrip("\n").split("\t")[1] for l in open(Path(fused) / f"rep{r}" / f"{name}_clusters.tsv")][1:])
        print(f"replicate {r}: labels {'identical' if np.array_equal(x, y) else 'DIFFER'} ({len(set(x))} / {len(set(y))} clusters)")


if __name__ == "__main__":
    compare(*sys.argv[2:]) if sys.argv[1] == "compare" else main(*sys.argv[1:])
