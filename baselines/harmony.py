#!/usr/bin/env python3
"""Harmony as a stage of an omni-scrna Python module, fusable: between its PCA and kNN scripts.

    --embedding_tsv E --data_h5ad X --output corrected_tsv=PATH --flavor harmonypy|rapids --random_seed S

Reads and writes the embedding with the module's own functions (src/writers.py), so the fuser
hands both over in memory (specs/types.yaml: corrected_tsv); it runs from the module's directory
with its src/ on the path, like the module's own scripts. The batch is obs["batch"] of the run's
input, for the cells of the embedding, in its order. Each library runs as people run it: its
defaults (harmonypy's released wheel and rapids-singlecell both compute in float32).
"""
import argparse
import sys
from pathlib import Path

import anndata as ad
import h5py
import numpy as np

sys.path.insert(0, str(Path.cwd() / "src"))  # the module's, when run outside the fuser
from writers import Embedding, read_embeddings, write_embeddings  # noqa: E402


def main():
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("--embedding_tsv", required=True)
    p.add_argument("--data_h5ad", required=True)
    p.add_argument("--output", action="append", required=True, help="corrected_tsv=PATH")
    p.add_argument("--flavor", required=True, choices=["harmonypy", "rapids"])
    p.add_argument("--random_seed", type=int, required=True)
    p.add_argument("--output_dir")  # ob < 0.10 passes both; unused
    p.add_argument("--name")
    a = p.parse_args()
    out = dict(o.split("=", 1) for o in a.output)["corrected_tsv"]

    emb = read_embeddings(a.embedding_tsv)
    with h5py.File(a.data_h5ad, "r") as f:
        obs = ad.io.read_elem(f["obs"])[["batch"]].loc[emb.row_ids]
    print(f"  harmony ({a.flavor}): {emb.matrix.shape}, {obs['batch'].nunique()} batches, seed {a.random_seed}")
    if a.flavor == "harmonypy":
        import harmonypy
        corr = np.asarray(harmonypy.run_harmony(emb.matrix, obs, "batch", random_state=a.random_seed, verbose=False).Z_corr)
    else:  # ponytail: written against rapids-singlecell 0.18.1's signature, not run (no GPU where this was written)
        import rapids_singlecell as rsc
        x = ad.AnnData(obs=obs, obsm={"X_pca": emb.matrix})
        rsc.pp.harmony_integrate(x, "batch", adjusted_basis="X_harmony", rng=a.random_seed)
        corr = np.asarray(x.obsm["X_harmony"])
    write_embeddings(Embedding(corr, emb.row_ids, [f"corrected_dim{i + 1}" for i in range(corr.shape[1])]), out)


if __name__ == "__main__":
    main()
