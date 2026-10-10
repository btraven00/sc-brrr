#!/usr/bin/env python3
"""metrics gather: cluster agreement, against the reference and replicate to replicate.

Reads every clusters_tsv in the group (--clusters_tsv, one per member, rep<r>/ copies next to
it) and writes {name}_metrics.jsonl (specs/README.md):

- ari_ref, cluster_count_error: each replicate of each member against the reference's
  declared output (replicate 0); not for the reference itself.
- rerun_ari_same_seed / rerun_ari_seeds: mean ARI over all pairs of a member's replicates,
  by its parameters.json (seed_stride 0: same seed, else one seed per replicate; rep: null).
  On the reference, rerun_ari_seeds is the noise floor ari_ref is judged against: its kNN is
  exact, so only Leiden's seed moves.

The reference: --reference <its clusters_tsv> (omnibenchmark gather `expose`, api 0.8.0), else
the member whose module id is `reference` (lineage.json).
"""

import argparse
import csv
import json
import sys
from itertools import combinations
from pathlib import Path

from sklearn.metrics import adjusted_rand_score


def labels(path):
    with open(path, newline="") as f:
        return {r["cell_id"]: r["cluster"] for r in csv.DictReader(f, delimiter="\t")}


def ari(a, b):
    """ARI of two {cell_id: cluster} maps, joined on cell id (never on row order)."""
    if a.keys() != b.keys():
        raise ValueError(f"cell ids differ ({len(a)} vs {len(b)} cells, {len(a.keys() ^ b.keys())} not shared)")
    ids = list(a)
    return float(adjusted_rand_score([a[i] for i in ids], [b[i] for i in ids]))


def replicates(path):
    """[(rep, path)]: the declared output (rep None), then rep<r>/ copies in order."""
    path = Path(path)
    return [(None, path)] + sorted((int(d.name[3:]), d / path.name) for d in path.parent.glob("rep*")
                                   if d.name[3:].isdigit() and (d / path.name).is_file())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output_dir", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--clusters_tsv", nargs="+", required=True)
    p.add_argument("--reference", help="the reference's clusters_tsv (default: module id `reference`)")
    args = p.parse_args()

    out = Path(args.output_dir)
    members = json.loads((out / "lineage.json").read_text())["members"]
    # lineage dirs are relative to out/; inputs arrive absolute
    member = {path: next(m for m in members if str(Path(path).parent).endswith(m["dir"])) for path in args.clusters_tsv}
    ref_path = args.reference or next((q for q, m in member.items() if m["module"] == "reference"), None)
    if ref_path is None:
        print("no reference in the group: ari_ref and cluster_count_error not computed", file=sys.stderr)
    ref = labels(ref_path) if ref_path else None
    ref_dir = str(Path(ref_path).parent) if ref_path else None

    with open(out / f"{args.name}_metrics.jsonl", "w") as f:
        def emit(metric, value, subject, rep, **attrs):
            f.write(json.dumps({"metric": metric, "value": value, "subject": subject, "rep": rep, "attrs": attrs}) + "\n")

        for path, m in member.items():
            reps = [(r, labels(q)) for r, q in replicates(path)]
            if ref is not None and str(Path(path).parent) != ref_dir:
                k_ref = len(set(ref.values()))
                for r, lab in reps:
                    emit("ari_ref", ari(lab, ref), m["dir"], r)
                    emit("cluster_count_error", abs(len(set(lab.values())) - k_ref), m["dir"], r, n_clusters_ref=k_ref)
            # pairs over rep<r>/ only: the declared output is a copy of rep0
            numbered = [lab for r, lab in reps if r is not None]
            if len(numbered) > 1:
                params = json.loads((Path(path).parent / "parameters.json").read_text())
                metric = "rerun_ari_seeds" if params.get("seed_stride", 0) else "rerun_ari_same_seed"
                pairs = [ari(a, b) for a, b in combinations(numbered, 2)]
                emit(metric, sum(pairs) / len(pairs), m["dir"], None, n_pairs=len(pairs),
                     min=min(pairs), max=max(pairs))


if __name__ == "__main__":
    main()
