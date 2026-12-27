#!/usr/bin/env python3
"""Raw counts for a published input: same cells, same genes, same order, obs and uns; only X differs.

    python prep/counts.py --cxg_h5ad SOURCE.h5ad --out DIR hao2021_10k.h5ad [...]

Writes DIR/<name>_counts.h5ad for each input. For methods that model counts (scVI). A file of its own, so
that the others don't load it. The counts are CELLxGENE's raw/X. Checked on every nonzero: the published X
is log1p(counts * s) with one s per cell, so cells or genes that don't line up stop here.
"""
import argparse
from pathlib import Path

import anndata as ad
import h5py
import numpy as np
import scipy.sparse as sp
from anndata.io import read_elem, sparse_dataset


def check(x, c):
    """The published X against the counts: same nonzeros, one scale per cell (float32 rounding aside)."""
    x, c = sp.csr_matrix(x), sp.csr_matrix(c)
    for m in (x, c):
        m.sort_indices()
        m.eliminate_zeros()
    assert np.array_equal(c.data, np.round(c.data)) and (c.data > 0).all(), "not counts"
    assert np.array_equal(x.indptr, c.indptr) and np.array_equal(x.indices, c.indices), "X and the counts have different nonzeros"
    scale = np.expm1(x.data.astype(np.float64)) / c.data
    row = np.repeat(np.arange(x.shape[0]), np.diff(x.indptr))
    mean = np.bincount(row, scale, x.shape[0]) / np.maximum(np.diff(x.indptr), 1)
    worst = np.abs(scale / mean[row] - 1).max()
    assert worst < 1e-4, f"X is not log1p(counts * one factor per cell): off by {worst:.2g}"
    return worst


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxg_h5ad", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("inputs", type=Path, nargs="+")
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    with h5py.File(a.cxg_h5ad, "r") as f:
        cells = read_elem(f["obs"]).index
        var = read_elem(f["raw/var"])
        names = ad.AnnData(var=var.set_index(var["feature_name"].astype(str))[[]])   # unique as prep/adapt.py makes them
        names.var_names_make_unique()
        raw = sparse_dataset(f["raw/X"])
        for path in a.inputs:
            x = ad.read_h5ad(path)
            rows, cols = cells.get_indexer(x.obs_names), names.var_names.get_indexer(x.var_names)
            assert (rows >= 0).all() and (cols >= 0).all(), f"{path.name}: cells or genes not in the source"
            order = np.argsort(rows)   # read forwards, in blocks: the whole matrix doesn't fit comfortably
            parts = [sp.csr_matrix(raw[rows[order[i:i + 5000]]])[:, cols] for i in range(0, len(rows), 5000)]
            c = sp.vstack(parts, format="csr")[np.argsort(order)].astype(np.float32)
            worst = check(x.X, c)
            out = a.out / f"{path.stem}_counts.h5ad"
            ad.AnnData(X=c, obs=x.obs, var=x.var, uns=dict(x.uns)).write_h5ad(out, compression="gzip")
            print(f"{out.name}: {c.shape[0]} x {c.shape[1]}, {c.nnz} nonzeros, X = log1p(counts * s) within {worst:.1e}, {out.stat().st_size / 1e6:.0f} MB", flush=True)


if __name__ == "__main__":
    main()
