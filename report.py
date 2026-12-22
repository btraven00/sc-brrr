#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""The metrics report: every *_metrics.jsonl under a directory as two Markdown tables, the
catalog's primary metrics and the secondary ones (specs/metrics.yaml), one row per metric, one
column per run.

    ./report.py <out dir> [> REPORT.md]

A cell is the mean over the run's replicates, with [min, max] when they differ; ↑ / ↓ is the
better direction. Records with value null are counted under the tables, with their reasons.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import yaml

CATALOG = {m["id"]: m for m in yaml.safe_load((Path(__file__).resolve().parent / "specs" / "metrics.yaml").read_text())["metrics"]}


def cell(v):
    if not v:
        return "–"
    m = sum(v) / len(v)
    return f"{m:.3g}" if max(v) - min(v) < 1e-9 else f"{m:.3f} [{min(v):.3f}, {max(v):.3f}]"


def main(root):
    values, failed = defaultdict(list), defaultdict(set)  # (metric, run) -> values; metric -> reasons
    for f in sorted(Path(root).rglob("*_metrics.jsonl")):
        for r in map(json.loads, f.read_text().splitlines()):
            run = "/".join(Path(r["subject"]).parts[-2:])  # <module>/<params dir>
            if r["value"] is None:
                failed[r["metric"]].add(f"{run}: {(r.get('attrs') or {}).get('error', 'no reason given')}")
            else:
                values[r["metric"], run].append(r["value"])
    runs = sorted({run for _, run in values})
    print(f"# Metrics report: {root}\n\nMean over a run's replicates, [min, max] when they differ. ↑ higher is better, ↓ lower.")
    for title, primary in (("Primary", True), ("Secondary", False)):
        ids = [i for i, m in CATALOG.items() if m["primary"] == primary and any((i, run) in values for run in runs)]
        if not ids:
            continue
        print(f"\n## {title}\n\n| metric | | " + " | ".join(runs) + " |\n|---|---|" + "---|" * len(runs))
        for i in ids:
            arrow = {True: "↑", False: "↓", None: ""}[CATALOG[i]["higher_is_better"]]
            print(f"| `{i}` | {arrow} | " + " | ".join(cell(values.get((i, run))) for run in runs) + " |")
    unknown = sorted({m for m, _ in values} - set(CATALOG))
    if unknown:
        print("\nNot in the catalog, not shown: " + ", ".join(unknown))
    for m, why in sorted(failed.items()):
        print(f"\n`{m}` not computed: " + "; ".join(sorted(why)))


if __name__ == "__main__":
    main(sys.argv[1])
