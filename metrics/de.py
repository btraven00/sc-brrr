#!/usr/bin/env python3
"""DE track metrics (registered report §3.7.5; definitions in scbrr-metrics) for the fits of one dataset.

    python metrics/de.py --output_dir D --name N [--truth_tsv T] --de_tsv <method>_de.tsv ... \
        [--reference devil_gpu=devil ...]

A fit's name is its file's: {name}_de.tsv (gene_id, log2fc, pvalue, converged). Models are not
ranked against each other: a fit is compared with the reference of its own model, named with
--reference <fit>=<its reference> (the GPU fit against the CPU fit of the same model).

Per fit:        de_fraction_failed, de_seconds ({name}_de.json), and against the planted effects
                de_mcc and de_log2fc_truth_error (dataset with changed genes) or
                de_genomic_inflation (null dataset).
Per pair:       de_log2fc_error (primary), de_neglog10p_error, de_aucc_500, on the genes the
                reference has a fit for.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scbrr_metrics import metrics as M
from scbrr_metrics.types import Log2FoldChange, PValues, Truth


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output_dir", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--truth_tsv", help="default: the *_truth.tsv in the nearest directory above the first --de_tsv (a plan's output tree)")
    p.add_argument("--de_tsv", nargs="+", required=True)
    p.add_argument("--reference", nargs="*", default=[], metavar="FIT=REFERENCE")
    a = p.parse_args()

    if not a.truth_tsv:
        a.truth_tsv = next(str(t) for d in Path(a.de_tsv[0]).resolve().parents for t in d.glob("*_truth.tsv"))
    truth = pd.read_csv(a.truth_tsv, sep="\t", dtype={"gene_id": str}).set_index("gene_id")
    genes = truth.index.to_numpy()
    planted = truth["log2fc"].to_numpy()
    dataset = Path(a.truth_tsv).name.removesuffix("_truth.tsv")
    fits = {}  # subject <dataset>/<fit> -> its values
    for f in map(Path, a.de_tsv):
        t = pd.read_csv(f, sep="\t", dtype={"gene_id": str}).set_index("gene_id").loc[genes]  # joined on gene id
        t.loc[~t["converged"].astype(bool), ["log2fc", "pvalue"]] = np.nan  # a fit that did not converge is a failed fit
        fits[f"{dataset}/{f.name.removesuffix('_de.tsv')}"] = (Log2FoldChange(genes, t["log2fc"]), PValues(genes, t["pvalue"]), f)

    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / f"{a.name}_metrics.jsonl", "w") as fh:
        def emit(metric, value, subject, **attrs):
            fh.write(json.dumps({"metric": metric, "value": float(value), "subject": subject, "rep": None, "attrs": attrs}) + "\n")

        for name, (lfc, pv, f) in fits.items():
            emit("de_fraction_failed", M.fraction_failed(pv), name)
            meta = f.with_name(f.name.removesuffix(".tsv") + ".json")
            if meta.is_file():
                emit("de_seconds", json.loads(meta.read_text())["fit_seconds"], name)
            if planted.any():
                emit("de_mcc", M.mcc(pv, Truth(genes, planted != 0)), name, alpha=0.05)
                hit = planted != 0
                emit("de_log2fc_truth_error", M.log2fc_error(Log2FoldChange(genes[hit], lfc.values[hit]), Log2FoldChange(genes[hit], planted[hit])), name, genes=int(hit.sum()))
            else:
                emit("de_genomic_inflation", M.genomic_inflation(pv), name)
        for fit, ref in (x.split("=") for x in a.reference):
            fit, ref = f"{dataset}/{fit}", f"{dataset}/{ref}"
            (lfc, pv, _), (rlfc, rpv, _) = fits[fit], fits[ref]
            ok = np.isfinite(rlfc.values) & ~np.isnan(rpv.values)  # the genes the reference has a fit for
            g, n = genes[ok], int(ok.sum())
            emit("de_log2fc_error", M.log2fc_error(Log2FoldChange(g, lfc.values[ok]), Log2FoldChange(g, rlfc.values[ok])), fit, reference=ref, genes=n)
            emit("de_neglog10p_error", M.neglog10p_error(PValues(g, pv.values[ok]), PValues(g, rpv.values[ok])), fit, reference=ref, genes=n)
            emit("de_aucc_500", M.aucc(PValues(g, pv.values[ok]), PValues(g, rpv.values[ok])), fit, reference=ref, genes=n)


if __name__ == "__main__":
    main()
