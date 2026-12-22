#!/usr/bin/env python3
"""metrics gather: cluster agreement, against the reference and replicate to replicate.

Reads every clusters_tsv in the group (--clusters_tsv, one per member, rep<r>/ copies next to
it) and writes {name}_metrics.jsonl (specs/README.md):

- ari_ref: each replicate of each member against every reference seed (rep<r>/ of the
  reference), the mean over those seeds; not for the reference itself. The same statistic as
  the reference's rerun_ari_seeds (a mean over pairs), so the two compare like for like.
- cluster_count_error: each replicate's cluster count against the reference's declared output (its first seed).
- rerun_ari_same_seed / rerun_ari_seeds: mean ARI over all pairs of a member's replicates,
  by its parameters.json (seed_stride 0: same seed, else one seed per replicate; rep: null).
  On the reference, rerun_ari_seeds is the noise floor ari_ref is judged against: its kNN is
  exact, so only Leiden's seed moves.

The reference: --reference <its clusters_tsv> (omnibenchmark gather `expose`, api 0.8.0), else
the members whose module id starts with `reference` (lineage.json). There is one per chain: a
run with an integration step ({name}_corrected.tsv next to its clusters) is compared with the
reference that has one too, the others with the one that has none.

Every file is read once and coded as integers in the reference's cell order (the join on cell
id, done once per file); ARI is then a bincount contingency table, O(n) per pair.
`ari.py --selftest` checks it against sklearn.
"""

import argparse
import csv
import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np


def read(path):
    """(cell ids, cluster labels) of a clusters_tsv, in file order."""
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    return [r["cell_id"] for r in rows], [r["cluster"] for r in rows]


def coded(path, pos):
    """The file's clusters as int codes, row i = cell pos^-1(i): joined on cell id, never on row order."""
    ids, lab = read(path)
    if len(ids) != len(pos) or any(i not in pos for i in ids):
        raise ValueError(f"{path}: cell ids differ from the reference's ({len(ids)} vs {len(pos)} cells)")
    out = np.empty(len(ids), dtype=np.int64)
    out[[pos[i] for i in ids]] = np.unique(lab, return_inverse=True)[1]
    return out


def ari(a, b):
    """Adjusted Rand index of two int-coded labelings (Hubert & Arabie), via a bincount contingency table."""
    pairs = lambda x: float((x * (x - 1)).sum()) / 2
    s = pairs(np.bincount(a * (b.max() + 1) + b).astype(np.float64))
    sa, sb = pairs(np.bincount(a).astype(np.float64)), pairs(np.bincount(b).astype(np.float64))
    e = sa * sb / pairs(np.array([len(a)], dtype=np.float64))
    return 1.0 if (sa + sb) / 2 == e else (s - e) / ((sa + sb) / 2 - e)  # one cluster each: sklearn's 1.0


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
    integrated = lambda q: Path(str(q).removesuffix("_clusters.tsv") + "_corrected.tsv").is_file()
    ref_paths = [args.reference] if args.reference else [q for q, m in member.items() if m["module"].startswith("reference")]
    if not ref_paths:
        print("no reference in the group: ari_ref and cluster_count_error not computed", file=sys.stderr)
    # one cell order for every file: the first reference's; without a reference, the first file's
    pos = {c: i for i, c in enumerate(read((ref_paths or args.clusters_tsv)[0])[0])}
    refs = {}  # integrated? -> (seeds, cluster count of the declared output)
    for q in ref_paths:
        reps = {r: coded(x, pos) for r, x in replicates(q)}
        refs[integrated(q)] = ([v for r, v in reps.items() if r is not None] or [reps[None]], len(np.unique(reps[None])))

    with open(out / f"{args.name}_metrics.jsonl", "w") as f:
        def emit(metric, value, subject, rep, **attrs):
            f.write(json.dumps({"metric": metric, "value": value, "subject": subject, "rep": rep, "attrs": attrs}) + "\n")

        for path, m in member.items():
            reps = {r: coded(q, pos) for r, q in replicates(path)}
            if path not in ref_paths and (args.reference or integrated(path) in refs):
                ref_seeds, k_ref = refs[integrated(ref_paths[0]) if args.reference else integrated(path)]
                for r, lab in reps.items():
                    v = [ari(lab, s) for s in ref_seeds]
                    emit("ari_ref", sum(v) / len(v), m["dir"], r, n_ref_seeds=len(v), min=min(v), max=max(v))
                    emit("cluster_count_error", abs(len(np.unique(lab)) - k_ref), m["dir"], r, n_clusters_ref=k_ref)
            # pairs over rep<r>/ only: the declared output is a copy of rep0
            numbered = [lab for r, lab in reps.items() if r is not None]
            if len(numbered) > 1:
                params = json.loads((Path(path).parent / "parameters.json").read_text())
                metric = "rerun_ari_seeds" if params.get("seed_stride", 0) else "rerun_ari_same_seed"
                v = [ari(a, b) for a, b in combinations(numbered, 2)]
                emit(metric, sum(v) / len(v), m["dir"], None, n_pairs=len(v), min=min(v), max=max(v))


def selftest():
    from sklearn.metrics import adjusted_rand_score
    rng = np.random.default_rng(0)
    for n, ka, kb in [(1000, 5, 7), (50000, 20, 26), (10, 1, 1), (10, 1, 3), (100, 100, 100)]:
        a, b = rng.integers(0, ka, n), rng.integers(0, kb, n)
        b[: n // 2] = a[: n // 2]  # some agreement
        for x, y in [(a, b), (a, a)]:
            x, y = np.unique(x, return_inverse=True)[1], np.unique(y, return_inverse=True)[1]
            assert abs(ari(x, y) - adjusted_rand_score(x, y)) < 1e-10, (n, ka, kb)
    pos = {"c": 0, "a": 1, "b": 2}  # join on id: the same labeling in another row order is identical
    tmp = Path(__import__("tempfile").mkdtemp())
    (tmp / "x.tsv").write_text("cell_id\tcluster\na\t1\nb\t2\nc\t1\n")
    (tmp / "y.tsv").write_text("cell_id\tcluster\nc\tq\nb\tp\na\tq\n")
    assert ari(coded(tmp / "x.tsv", pos), coded(tmp / "y.tsv", pos)) == 1.0
    print("selftest ok")


if __name__ == "__main__":
    selftest() if sys.argv[1:] == ["--selftest"] else main()
