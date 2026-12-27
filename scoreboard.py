#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["polars>=1.0", "pyyaml"]
# ///
"""The scoreboard's data: <results>/scoreboard.json from every <account>/<name>/<X.Y.Z>/<plan>/<host>/<size>/
that score.py committed, next to the static page that renders it (scoreboard/index.html).

    ./scoreboard.py ../sc-brrr-results

`entries`: one summary row per scored version; `reps`: per-replicate walltimes and step times,
for the charts. The entry's own records: the reference runs in every job and isn't ranked, only its
seed-to-seed agreement is kept, as the noise floor (`q`). The page shows the latest version of each entry.
results.parquet: every record of every result (reference included), long format as collect.py
writes it, with the result's identity (account, entry, version, plan, host, size, dataset, tool, runtime,
submitted). There `dataset` is the display name; collect.py's `dataset`, the data module's id, is `data_id`.
"""

import json
import shutil
import sys
import time
from pathlib import Path

import polars as pl
import yaml

PAGE = Path(__file__).resolve().parent / "scoreboard" / "index.html"
TIMES = ["walltime_s", "step_walltime_s", "warmup_step_walltime_s"]
QUALITY = ["ari_ref", "balanced_ari_ref", "nvi_ref", "ari_l1", "balanced_ari_l1", "ari_l2", "balanced_ari_l2",   # specs/metrics.yaml
           "ilisi", "clisi",
           "rerun_ari_seeds", "rerun_ari_same_seed", "rerun_nvi_seeds", "rerun_nvi_same_seed"]


DATASETS = {"hao2021": "hao2021-subsample"}   # data module id up to its first _ -> display name; default: itself


def dataset(d):
    """The display name of a result dir's dataset; its data module's id is <dataset>_<size>[_s<seed>]."""
    ids = pl.read_parquet(d / "metrics.parquet", columns=["dataset"])["dataset"].drop_nulls()
    return DATASETS.get(p := ids[0].split("_")[0], p) if len(ids) else None


def quality(df, method):
    """metric -> mean, lo, hi (and split, merge for NVI) of one method. Per-replicate metrics: over the
    different-seed replicates (the same-seed ones repeat one clustering); rerun_*: over replicate pairs."""
    attr = lambda k: pl.col("attrs").str.json_path_match(f"$.{k}").cast(pl.Float64)
    rerun = pl.col("metric").str.starts_with("rerun_")
    seeds = pl.col("rep").is_not_null() & (pl.col("params").str.json_path_match("$.seed_stride") != "0")
    q = (df.filter((pl.col("method") == method) & pl.col("metric").is_in(QUALITY) & pl.col("value").is_not_null() & (rerun | seeds))
           .group_by("metric").agg(
               mean=pl.col("value").mean(), lo=pl.when(rerun).then(attr("min")).otherwise("value").min(),
               hi=pl.when(rerun).then(attr("max")).otherwise("value").max(), split=attr("split").mean(), merge=attr("merge").mean()))
    return {r.pop("metric"): {k: round(x, 4) for k, x in r.items() if x is not None} for r in q.sort("metric").iter_rows(named=True)}


def vram_from_trace(d, name):
    """Peak VRAM (MB) of a result's pipeline jobs, from their published denet traces: for results
    stored before collect.py recorded vram_peak_mb. NVML memory in use, device-wide, as there."""
    peak = None
    for f in d.rglob("denet.jsonl"):
        if "pipeline" not in f.parts or name not in f.parts:
            continue
        for line in open(f):
            e = json.loads(line)
            if e.get("kind") == "tree":
                for g in ((e.get("parent") or {}).get("gpu") or {}).get("system_metrics") or []:
                    peak = max(peak or 0, (g.get("memory_used") or 0) / 2**20)
    return peak


def entry(ds, root):
    """One scoreboard row from one result dir, or from several runs of a baseline (pooled: every
    replicate of every run counts, so its spread is the spread over runs too)."""
    ds = sorted(ds)
    d = ds[-1]   # the latest run, for what doesn't pool (labels, host, env, commit)
    acct, name, ver, plan, hid, size = d.relative_to(root).parts
    hw = json.loads((d / "manifest.json").read_text()).get("host") or {}
    full = pl.concat([pl.read_parquet(x / "metrics.parquet").with_columns(run=pl.lit(x.parts[-4])) for x in ds], how="diagonal_relaxed")
    df = full.filter(pl.col("method") == name)
    src = {k: next(iter(full[k].drop_nulls()), None) if k in full.columns else None for k in ("data_repo", "data_repo_type", "data_revision")}
    v = lambda m: df.filter(pl.col("metric") == m)["value"]
    med = lambda m, r=3: None if (x := v(m).median()) is None else round(x, r)
    jobs = [json.loads(a) for a in df.filter(pl.col("metric") == "job_walltime_s")["attrs"]]
    bad = [a for a in jobs if a["exit"]] or ([{"exit": "no job records", "oom": False, "timeout": False}] if not jobs else [])
    t = (df.filter(pl.col("metric").is_in(TIMES))
         .with_columns(step=pl.col("attrs").str.json_path_match("$.step").fill_null("total")))
    steps = {f"{'warmup_' if m.startswith('warmup') else ''}{s}": round(x, 3) for m, s, x in
             t.filter(pl.col("step") != "total").group_by("metric", "step").agg(pl.col("value").median()).iter_rows()}
    w, sub = v("walltime_s"), yaml.safe_load((d / "submission.yaml").read_text())
    row = {"entry": f"{acct}/{name}", "version": ver if len(ds) == 1 else f"{len(ds)} runs",
           "baseline": bool(sub.get("baseline")), "runs": len(ds), "commit": str(sub["repository"]["commit"])[:7],
           "label": sub.get("name"), "tool": sub.get("tool"), "runtime": sub.get("runtime"),
           "device": "+".join(sub.get("requires_capabilities") or ["cpu"]), "size": size, "plan": plan,
           "dataset": dataset(d), **src, "q": quality(df, name), "q_ref": quality(full, "reference" if (integ := sub.get("integration", "none")) == "none" else f"reference_{integ}"), "integration": integ,
           "host": hid, "cpu_model": hw.get("cpu_model"), "gpu": ", ".join(g["name"] for g in hw.get("gpus") or []) or None,
           "status": "ok" if not bad else "failed: " + ", ".join(sorted({
               "OOM" if a["oom"] else "timeout" if a["timeout"] else f"exit {a['exit']}" for a in bad})),
           "walltime": med("walltime_s"),
           "walltime_mean": round(w.mean(), 3) if len(w) else None,
           "walltime_sd": round(w.std(), 3) if len(w) > 1 else None, "n": len(w),
           **{("integration_s" if k == "integration" else k): x for k, x in steps.items()}, "warmup": med("warmup_walltime_s", 2),
           "peak_ram_mb": v("mem_peak_mb").max(), "rss_peak_mb": v("rss_peak_mb").max(),
           # GPU jobs only (device-wide NVML); results from before the metric: from their traces
           "vram_mb": (v("vram_peak_mb").max() if len(v("vram_peak_mb")) else
                       max((x for x in (vram_from_trace(d_, name) for d_ in ds) if x is not None), default=None))
                      if "cuda" in (sub.get("requires_capabilities") or []) else None,
           "growth_mb": med("memory_growth_mb", 1), "env_mb": v("env_size_mb").max(), "packages": v("env_packages").max(),
           "contract_failed": int((v("contract_ok") == 0).sum()) if len(v("contract_ok")) else None,
           # every replicate's count where the metric has them (rep set), else the declared outputs':
           # the mode, and how far the counts reach above and below it (counts are whole numbers)
           **(lambda c: {} if not c else {"n_clusters": (m := max(sorted(set(c)), key=c.count)),
                                          "n_clusters_up": max(c) - m, "n_clusters_down": m - min(c), "n_clusters_n": len(c)})(
               (lambda k: k.filter(pl.col("rep").is_not_null()) if k["rep"].is_not_null().any() else k)(
                   df.filter(pl.col("metric") == "n_clusters"))["value"].cast(pl.Int64).to_list()),
           "time_to_result": med("time_to_result_s", 1),
           # cores busy on average: the cgroup's CPU seconds over the job's wall time, per pipeline job
           # (whole job: load and warm-up included), median over the entry's jobs
           "cores": (lambda j: None if j.is_empty() else round(j["c"].median(), 1))(
               df.filter(pl.col("metric").is_in(["cpu_s", "job_walltime_s"]))
                 .pivot(on="metric", index=["subject", "run"], values="value", aggregate_function="first")
                 .filter(pl.col("cpu_s").is_not_null() & (pl.col("job_walltime_s") > 0))
                 .select(c=pl.col("cpu_s") / pl.col("job_walltime_s")) if {"cpu_s", "job_walltime_s"} <= set(df["metric"]) else pl.DataFrame()), "path": str(d.relative_to(root) if len(ds) == 1 else d.parents[3].relative_to(root)),   # a baseline: baselines/<id>
           "ipc": med("ipc", 2), "ipc_min": None if (x := v("ipc").min()) is None else round(x, 2), "cache_mpki": med("cache_mpki", 2),
           "submitted": (json.loads(f.read_text()) if (f := d / "score.json").exists() else {}).get("submitted"),
           "scored": json.loads((d / "manifest.json").read_text()).get("ended")}
    reps = [{"entry": row["entry"], "version": row["version"], "run": r["run"], "size": size, "dataset": row["dataset"], "plan": plan, "host": hid, "rep": r["rep"], "seed": r["seed"],
             "step": r["step"], "value": r["value"]}
            for r in t.filter(pl.col("metric") != "warmup_step_walltime_s").iter_rows(named=True)]
    return row, reps


def main(root):
    entries, reps, frames = [], [], []
    groups = {}   # a submission's result stands alone; a baseline's runs pool per (plan, host, size, dataset)
    for f in sorted(root.glob("*/*/*/*/*/*/metrics.parquet")):
        acct, name, ver, plan, hid, size = f.parent.relative_to(root).parts
        groups.setdefault((acct, name, plan, hid, size, dataset(f.parent)) if acct == "baselines" else f.parent, []).append(f.parent)
    row_of = {}   # result dir -> its row
    for ds in groups.values():
        e, r = entry(ds, root)
        row_of |= dict.fromkeys(ds, e)
        entries.append(e)
        reps += r
    for f in sorted(root.glob("*/*/*/*/*/*/metrics.parquet")):
        acct, name, ver, plan, hid, size = f.parent.relative_to(root).parts
        e = row_of[f.parent]
        ident = {**{k: e[k] for k in ("entry", "dataset", "plan", "host", "size", "tool", "runtime", "device", "submitted", "baseline")}, "version": ver}
        frames.append(pl.read_parquet(f).rename({"dataset": "data_id"}).with_columns(
            account=pl.lit(e["entry"].split("/")[0]), **{f"entry_{k}" if k in ("version", "size") else k: pl.lit(v)
                                                        for k, v in ident.items()}))
    if frames:   # results from different collect.py versions can differ in columns
        pl.concat(frames, how="diagonal_relaxed").write_parquet(root / "results.parquet")
    (root / "scoreboard.json").write_text(json.dumps(
        {"generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "entries": entries, "reps": reps}, indent=1))
    shutil.copy(PAGE, root / "index.html")
    (root / ".nojekyll").touch()   # Pages serves the files as they are
    print(f"{len(entries)} entries -> {root / 'scoreboard.json'}, {root / 'results.parquet'}, {root / 'index.html'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
