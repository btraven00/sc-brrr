#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["polars>=1.0", "pyyaml"]
# ///
"""Gather every metric record of one run into one long table, with its provenance.

    ./collect.py runs/<id>     # a runner run  -> runs/<id>/results/metrics.parquet
                               #    and .../clusters.parquet, every replicate's clustering
    ./collect.py de/out        # a plain `ob run` output dir -> <dir>/metrics.parquet (no runner measurements)

Records (specs/README.md) come from three places, all turned into the same shape:
  - *_metrics.jsonl written by metrics modules, as they are;
  - manifest.json (the runner, host side): job wall time, cgroup memory and CPU, env size;
  - obkit-events.jsonl (the driver): walltime_s and step_walltime_s per replicate, and the
    warm-up's warmup_walltime_s and warmup_step_walltime_s (rep empty; the driver logs it as
    `warmup:<step>` phases, the fuser in .fuse/warmup/obkit-events.jsonl).
Each record then gets its subject's identity (dataset, stage, method, param hash, parameters,
seed, the module's repo and commit), its lineage as omni-scrna-analysis has it (`<STAGE>_module`
and `<STAGE>_<param>` for every stage above and including the subject), the module that computed
it (metric_module, metric_commit), the run's provenance and the catalog's columns (specs/metrics.yaml). Long format:
one row per value; pivot for a wide view.
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

import polars as pl
import yaml

REPO = Path(__file__).resolve().parent
CATALOG = {m["id"]: m for m in yaml.safe_load((REPO / "specs" / "metrics.yaml").read_text())["metrics"]}
# step phases: the driver's (pca, knn, cluster), the fuser's (stage:<name>), the old fuse.py's (nng, clust)
STEP = {"pca": "pca", "knn": "knn", "cluster": "cluster", "nng": "knn", "clust": "cluster",
        "stage:pca": "pca", "stage:knn": "knn", "stage:cluster": "cluster",
        "stage:harmony": "integration", "integrate": "integration"}


def rec(metric, value, subject, rep=None, **attrs):
    return {"metric": metric, "value": value, "subject": subject, "rep": rep, "attrs": attrs or None}


def ts(e):
    return datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()


def warmup_end(path):
    """Wall-clock end of the warm-up in an event log: the driver's last warmup:* phase, or the end of
    the fuser's `warmup` phase. Container and host share the clock."""
    end = None
    for line in path.read_text().splitlines():
        if line.strip() and (e := json.loads(line))["phase"] == "end" and \
                (e["event"] == "warmup" or e["event"].startswith("warmup:")):
            end = ts(e)
    return end


def from_manifest(m, out):
    """Runner measurements. Rule names are the subject dir with /, . and - flattened to _ (snakemake)."""
    dirs = {re.sub(r"[/.-]+", "_", str(p.parent.relative_to(out))).strip("_"): str(p.parent.relative_to(out))
            for p in out.rglob("parameters.json") if ".snakemake" not in p.parts}
    envs = m.get("envs") or {}
    for j in m["jobs"]:
        s = dirs.get(j["rule"], j["rule"])
        yield rec("job_walltime_s", j["wall_s"], s, exit=j["exit"], oom=j["oom_killed"], timeout=j["timed_out"])
        cg = j.get("cgroup") or {}
        yield rec("mem_peak_mb", cg.get("mem_peak_mb"), s)
        yield rec("cpu_s", cg.get("cpu_s"), s)
        if (hw := cg.get("counters") or {}).get("cycles") and hw.get("instructions"):   # 0: the helper counted nothing
            yield rec("ipc", round(hw["instructions"] / hw["cycles"], 3), s)
            yield rec("cache_mpki", round(1000 * hw["cache_misses"] / hw["instructions"], 3), s)
        if (dn := j.get("denet")) and dn.get("samples"):
            yield rec("rss_peak_mb", dn.get("rss_peak_mb"), s)
            if "cuda" in (j.get("capabilities") or []) and dn.get("vram_peak_mb") is not None:  # device-wide: GPU jobs only
                yield rec("vram_peak_mb", dn["vram_peak_mb"], s)
        if (c := j.get("creep")):
            yield rec("memory_growth_mb", c["mb_per_replicate"], s, sd=c["sd"], n=c["n"])
        # time to first result: the job's container starting (host) to the warm-up's end, a full
        # cold run on the whole input: container, env activation, imports, load, compile, one run.
        # Fused: from the warm-up's own log; the marker in the main log comes after its outputs are written
        logs = [out / s / d / "obkit-events.jsonl" for d in (".fuse/warmup", ".")]
        if j.get("started") and (ev := next((f for f in logs if f.is_file()), None)) and (we := warmup_end(ev)):
            yield rec("time_to_result_s", round(we - j["started"], 2), s)
        if (e := envs.get(j.get("env"))):
            yield rec("env_size_mb", e["size_mb"], s, env=j["env"])
            n = (e.get("conda_packages") or 0) + (e.get("pip_packages") or 0)
            yield rec("env_packages", n, s, env=j["env"], conda=e.get("conda_packages"), pip=e.get("pip_packages"))


def from_events(path, subject, warm=False):
    """Durations of `replicate` and the step phases inside it, and of the warm-up and its steps.
    `warm`: the whole log is a warm-up (the fuser's .fuse/warmup log)."""
    lines = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    staged = any(e["event"].startswith("stage:") for e in lines)  # fused run: only the fuser's phases are steps
    open_, rep, seeds, span, gc = {}, -1, {}, [], 0.0
    for e in lines:
        name, ph = e["event"], e["phase"]
        w = warm or name.startswith("warmup:")
        name = name.removeprefix("warmup:")
        if staged and name in STEP and not name.startswith("stage:"):
            continue  # a module's own `pca` phase inside stage:pca
        if name == "exit" or (name == "warmup" and not warm):
            continue  # the fuser's marker in the main log; the warm-up's own log has the phase
        if w:
            span.append(ts(e))
        if ph == "start":
            open_[name] = ts(e)
            if name == "replicate":
                rep, gc = rep + 1, 0.0
            continue
        if name not in open_:
            continue
        dt = round(ts(e) - open_.pop(name), 3)
        if name == "gc" and staged:
            gc += dt   # the fuser freeing an R stage's memory between stages: not the method's time
        elif name == "replicate":
            a = e.get("attrs") or {}
            s = a.get("seed", a.get("seeds"))
            seeds[rep] = s if not isinstance(s, dict) else (next(iter(set(s.values()))) if len(set(s.values())) == 1 else None)
            yield rec("walltime_s", round(dt - gc, 3), subject, rep)
        elif name in STEP and w:
            yield rec("warmup_step_walltime_s", dt, subject, step=STEP[name])
        elif name in STEP and "replicate" in open_:
            yield rec("step_walltime_s", dt, subject, rep, step=STEP[name])
    if span:
        yield rec("warmup_walltime_s", round(max(span) - min(span), 3), subject)
    yield seeds


def modules(meta):
    """{"stage/module": (repo, commit)} from ob's run metadata: the plan, and modules.txt's full SHAs where it has them."""
    mods = {}
    if (f := meta / "benchmark.yaml").exists():
        for st in yaml.safe_load(f.read_text()).get("stages") or []:
            for mo in st.get("modules") or []:
                r = mo.get("repository") or {}
                mods[f"{st['id']}/{mo['id']}"] = (r.get("url"), None if r.get("commit") is None else str(r["commit"]))
    if (f := meta / "modules.txt").exists():
        for key, repo, commit in re.findall(r"^(\S+):\n\s+Repository:\s*(\S+)\n\s+Commit:\s*(\S+)", f.read_text(), re.M):
            mods[key] = (repo, commit)
    return mods


def chain(rel):
    """node dir below out -> [(stage, module, hash, dir)], shallow to deep (dirs alternate stage/module/.hash)."""
    parts = Path(rel).parts
    if len(parts) < 3 or len(parts) % 3:
        return []
    return [(parts[i], parts[i + 1], parts[i + 2].lstrip("."), Path(*parts[:i + 3])) for i in range(0, len(parts), 3)]


def identity(subject, out, nodes, mods):
    """subject -> dataset, stage, method, param_hash, params, repo, commit and the lineage columns.
    A subject is a node dir, or module ids naming one (the DE track's `<dataset>/<fit>`): the
    node whose chain of modules ends with them, if there is exactly one."""
    c = chain(subject)
    if not c:
        want = Path(subject).parts
        hits = [n for n in nodes if tuple(x[1] for x in n[-len(want):]) == want]
        if len(hits) != 1:
            return {}
        c = hits[0]
    row = {}
    for stage, module, _, d in c:
        f = out / d / "parameters.json"
        row[f"{stage}_module"] = module
        row |= {f"{stage}_{k}": str(v) for k, v in (json.loads(f.read_text()) if f.exists() else {}).items()}
    stage, module, h, d = c[-1]
    f = out / d / "parameters.json"
    repo, commit = mods.get(f"{stage}/{module}", (None, None))
    return {"dataset": c[0][1], "stage": stage, "method": module, "param_hash": h,
            "params": f.read_text() if f.exists() else None, "repo": repo, "commit": commit, **row}


def clusters(out, seeds):
    """Every replicate's clustering, one column each (<param hash>_rep<r>_seed<s>), next to cell_id: what
    per-population metrics need after the run's outputs are deleted. Not the reference's: the results repo
    keeps its labels already (reference/). None if there are none; a file that doesn't read is left out."""
    df = None
    for f in sorted(out.glob("data/*/.*/pipeline/*/.*/rep*/*_clusters.tsv")):
        node, method, r = f.parent.parent, f.parent.parent.parent.name, int(f.parent.name.removeprefix("rep"))
        if method.startswith("reference"):
            continue
        col = f"{node.name.lstrip('.')}_rep{r}_seed{(seeds.get(str(node.relative_to(out))) or {}).get(r)}"
        try:
            x = pl.read_csv(f, separator="\t", infer_schema=False).select("cell_id", pl.col("cluster").cast(pl.Categorical).alias(col))
            df = x if df is None else df.join(x, on="cell_id", how="left", validate="1:1", maintain_order="left")
        except pl.exceptions.PolarsError as err:   # a broken output is the contract metric's to report, not a reason to lose the result
            print(f"WARNING {f.relative_to(out)}: clustering not kept ({err})")
    return df


def main(run):
    if (run / ".metadata" / "manifest.json").exists():   # a plain `ob run` output dir
        out, dest = run, run / "metrics.parquet"
        o = json.loads((run / ".metadata" / "manifest.json").read_text())
        m = {"id": o["run_id"], "repo_commit": None, "image_id": None, "ob_version": o.get("ob_version")}
        rows = []
    else:
        out, dest = run / "out", run / "results" / "metrics.parquet"
        m = json.loads((run / "results" / "manifest.json").read_text())
        rows = list(from_manifest(m, out))
    seeds, mods = {}, modules(out / ".metadata")
    nodes = [c for p in out.rglob("parameters.json") if ".snakemake" not in p.parts and (c := chain(p.parent.relative_to(out)))]
    for f in out.rglob("*_metrics.jsonl"):
        mod = f.parent.parent.name   # <stage>/[<group>/]<module>/.<hash>/<name>_metrics.jsonl
        by = {"metric_module": mod, "metric_commit": mods.get(f"{f.relative_to(out).parts[0]}/{mod}", (None, None))[1]}
        rows += [{**json.loads(line), **by} for line in f.read_text().splitlines() if line.strip()]
    for f in out.rglob("obkit-events.jsonl"):
        if ".snakemake" in f.parts:
            continue
        rel = f.parent.relative_to(out).parts
        warm = ".fuse" in rel  # the fuser's warm-up log belongs to the job dir above it
        subject = str(Path(*rel[:rel.index(".fuse")])) if warm else str(Path(*rel))
        *recs, s = from_events(f, subject, warm)
        seeds.setdefault(subject, {}).update(s)
        rows += recs
    df = pl.DataFrame([{**r, "attrs": json.dumps(r["attrs"]) if r.get("attrs") else None,
                        "value": None if r["value"] is None else float(r["value"]),
                        **identity(r["subject"], out, nodes, mods),
                        "seed": (seeds.get(r["subject"]) or {}).get(r["rep"]),
                        **{k: CATALOG.get(r["metric"], {}).get(k) for k in ("group", "primary", "higher_is_better")},
                        "run_id": m["id"], "repo_commit": m["repo_commit"], "image_id": m["image_id"],
                        "ob_version": m["ob_version"]} for r in rows], infer_schema_length=None)
    unknown = sorted(set(df["metric"]) - set(CATALOG))
    if unknown:
        print(f"WARNING metrics not in specs/metrics.yaml: {unknown}")
    df.write_parquet(dest)
    if (c := clusters(out, seeds)) is not None:
        c.write_parquet(dest.with_name("clusters.parquet"), compression_level=19)
    print(df.group_by("metric", "method").agg(pl.len().alias("n"), pl.col("value").median().alias("median"))
            .sort("metric", "method"))
    print(f"{df.height} records -> {dest}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
