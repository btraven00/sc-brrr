#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""Score one submission by hand: the reference + the entry through the podman runner, the
results committed to a checkout of the results repo (pushing is up to you).

    ./score.py submissions/<account>/<name>-<X.Y.Z>.yaml [--size 10k] [--results ../sc-brrr-results]
    ./score.py --check submissions/<account>/<name>-<X.Y.Z>.yaml   # static checks only (PR CI)

A submission is submissions/<account>/<name>-<X.Y.Z>.yaml (one module block, docs/challenge/rules.md)
and its locked conda env next to it, <name>-<X.Y.Z>.env.yml. The organisers' protocol values are
added here; the entry sets only its own options. Results land in
<results>/<account>/<name>/<X.Y.Z>/<plan>/<host>/<size>/, <plan> the first 8 hex of ob's summary_hash()
of the plan (execution-relevant fields), <host> the runner's host id (hostname, CPU model, kernel):
the submission, its env, and runs/<id>/results/ (manifest with output hashes, metrics.parquet,
events, traces, ob's metadata).

A version is scored once per plan and host: if its results exist, bump the version. A changed plan (new
baselines, metrics, data) has a new hash, so every version can be re-scored against it. A
version never changes its commit.

Queue (docs/design.typ, Scoring service): merged entries wait in incoming/<account>/, scored
ones (a result exists, its jobs ok or not) move to submissions/, unscored ones (rejected, setup
failed) to failed/. A version exists once across the three.

Contract for the scoring service: the last stdout line is `OUTCOME {json}` (outcome, reason, and
for a run: result dir, plan, host, run id), and the exit code says the same: 0 scored ok, 10 scored
with failed jobs, 20 rejected, 30 setup failed (nothing ran to completion). Anything else, or no
OUTCOME line, is an error of the scorer itself. --no-commit leaves git to the caller.

--check runs none of the submitted code: the submission's fields and env pins, the module repo
at the pinned commit (`ob validate module --strict`, the entrypoint declared and its script present), the
plan with the entry in it (`ob validate plan`), and the version gate if the results repo is there.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

from runner import host_info

REPO = Path(__file__).resolve().parent
ID = re.compile(r"[a-z][a-z0-9_-]*")
NAME_VER = re.compile(r"([a-z][a-z0-9_-]*)-(\d+\.\d+\.\d+)")
# ponytail: the protocol's values live here and in benchmark.yaml's baselines; one place once a scaffold plan exists
PROTOCOL = {"n_components": 50, "n_neighbors": 15, "resolution": 1.0, "warmup_cells": 10000000}   # the whole input: N cells, N > any size
ARMS = [{"random_seed": 0, "replicates": 6, "seed_stride": 0},   # same seed: nondeterminism, the timed runs
        {"random_seed": 1, "replicates": 5, "seed_stride": 1}]   # 5 seeds: seed sensitivity
FIXED = set(PROTOCOL) | set(ARMS[0]) | {"replicate"}
QUEUES = ("incoming", "submissions", "failed")
CODES = {"ok": 0, "jobs_failed": 10, "rejected": 20, "setup_failed": 30}
KEYS = {"name", "tool", "runtime", "integration", "repository", "requires_capabilities", "parameters"}
INTEGRATION = {"none", "harmony"}   # the steps' chains: each is compared with the reference of its own
RUNTIMES = {"python", "r", "julia", "rust", "cpp", "c", "java", "go", "other"}   # the language the method runs in
# exact pins: conda `[channel::]name=version[=build]` (or ==), pip `name==version` or a URL at a full commit sha
CONDA_PIN = re.compile(r"(?:\S+::)?[A-Za-z0-9_.-]+(?:\[[^\]]*\])?\s*==?\s*[0-9][^\s,<>|*!~=]*(?:=[^\s,<>|*]+)?")
PIP_PIN = re.compile(r"[A-Za-z0-9_.-]+(?:\[[^\]]*\])?\s*==\s*[0-9][^\s,<>|*;]*")


def check(sub, path, plan):
    """The submission's own fields; returns the problems found."""
    acct, errs = path.parent.name, []
    if not ID.fullmatch(acct) or acct == "baselines":
        errs.append(f"account must match {ID.pattern} and not be 'baselines' (reserved): {acct}")
    if not (m := NAME_VER.fullmatch(path.stem)):
        return errs + [f"file name must be <name>-<X.Y.Z>.yaml, <name> matching {ID.pattern}: {path.name}"]
    if not isinstance(sub, dict):
        return errs + ["the submission must be a YAML mapping"]
    if extra := set(sub) - KEYS:
        errs.append(f"unknown keys: {sorted(extra)}")
    if not ID.fullmatch(str(sub.get("tool", ""))):
        errs.append(f"tool (the main library: scanpy, rapids-singlecell, ...) must match {ID.pattern}")
    if sub.get("runtime") not in RUNTIMES:
        errs.append(f"runtime must be one of {sorted(RUNTIMES)}")
    if sub.get("integration", "none") not in INTEGRATION:
        errs.append(f"integration must be one of {sorted(INTEGRATION)} (none, the default: the graph is built on the PCA)")
    taken = {m["id"] for st in plan["stages"] for m in st.get("modules", [])}
    if m[1] in taken:
        errs.append(f"name {m[1]} is already a module of the plan")
    r = sub.get("repository") or {}
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", str(r.get("url", "")).removesuffix(".git")):
        errs.append("repository.url must be https://github.com/<org>/<repo>")
    if not re.fullmatch(r"[0-9a-f]{40}", str(r.get("commit", ""))):
        errs.append("repository.commit must be a full 40-char sha")
    if extra := set(sub.get("requires_capabilities") or []) - {"cuda", "metal"}:
        errs.append(f"unknown capabilities: {sorted(extra)}")
    for o in sub.get("parameters") or [{}]:
        if clash := set(o) & FIXED:
            errs.append(f"parameters set protocol values: {sorted(clash)}")
    for q in QUEUES:   # a version exists once: waiting, scored or failed
        if (other := REPO / q / acct / path.name).exists() and other.resolve() != path:
            errs.append(f"{acct}/{path.stem} already exists in {q}/: bump the version")
    env = path.with_suffix(".env.yml")
    return errs + (pins(env) if env.is_file() else [f"missing {env.name}"])


def pins(env):
    """Every dependency of the env file at an exact version."""
    try:
        deps = (yaml.safe_load(env.read_text()) or {}).get("dependencies") or []
    except yaml.YAMLError as e:
        return [f"{env.name}: not valid YAML ({e})"]
    if not deps:
        return [f"{env.name}: no dependencies (an empty env file would score whatever the image has)"]
    bad = []
    for d in deps:
        if isinstance(d, dict):
            bad += [p for p in d.get("pip") or [] if not (PIP_PIN.fullmatch(p) or re.search(r"@[0-9a-f]{40}\b", p))]
        elif d != "pip" and not CONDA_PIN.fullmatch(str(d)):   # pip itself may float: it only installs the pins
            bad.append(str(d))
    return [f"{env.name}: not pinned to an exact version: {', '.join(bad[:10])}{' ...' if len(bad) > 10 else ''}"] if bad else []


def ob(*args, **kw):
    return subprocess.run(["pixi", "run", "-e", "ob", *args], cwd=REPO, capture_output=True, text=True, **kw)


def plan_hash(plan_f):
    """ob's hash of the plan's execution-relevant fields, short form."""
    r = ob("python", "-c", "import sys; from pathlib import Path; from omnibenchmark.model.benchmark import Benchmark; "
                           "print(Benchmark.from_yaml(Path(sys.argv[1])).summary_hash())", str(plan_f), check=True)
    return r.stdout.strip().splitlines()[-1][:8]


def with_entry(plan, sub, name, path, size):
    """The plan plus the entry in the pipeline stage, under the protocol's values."""
    env = f"sub_{name}"
    plan["software_environments"][env] = {"conda": str(path.with_suffix(".env.yml").relative_to(REPO))}
    pipe = next(st for st in plan["stages"] if st["id"] == "pipeline")
    mod = {k: v for k, v in sub.items() if k not in ("tool", "runtime", "integration")}   # labels for the scoreboard, not ob's
    runtime = yaml.safe_load((REPO / "limits.yaml").read_text())["entry_runtime"][size.split("_")[0]]   # 50k_s2: 50k
    pipe["modules"].append({"id": name, **mod, "software_environment": env,
                            "resources": {**pipe["resources"], "runtime": runtime},
                            "repository": {"entrypoint": "default", **sub["repository"]},
                            "parameters": [{**o, **PROTOCOL, **arm} for o in sub.get("parameters") or [{}] for arm in ARMS]})
    return plan


# ponytail: keyed by the size label; key on <data id>-<input sha256[:8]> once there is a second input
# or format (docs/design.typ, Caveats for future changes)
def gate(results, acct, name, ver, phash, hid, size, path):
    """None if this version may be scored on this plan, host and size, else why not.
    A scored version is frozen: its submission and env file, byte for byte, on every host.
    hid None (CI: not the scoring host) checks only the freeze."""
    vdir = results / acct / name / ver
    for prev in vdir.glob("*/*/*/submission.yaml"):
        if prev.read_bytes() != path.read_bytes() or \
                (prev.parent / "env.yml").read_bytes() != path.with_suffix(".env.yml").read_bytes():
            return (f"{acct}/{name} {ver} was scored ({prev.parent.relative_to(vdir)}) with a different "
                    f"submission or env file: a change needs a new version")
    if hid and (vdir / phash / hid / size).exists():
        return f"{acct}/{name} {ver} is already scored on plan {phash}, host {hid} ({size}): bump the version to score it again"


def module(sub):
    """The module repo at the pinned commit: ob validate module, and the entrypoint it binds. Nothing runs."""
    r, errs = sub["repository"], []
    with tempfile.TemporaryDirectory() as d:
        for cmd in (["git", "init", "-q", d], ["git", "-C", d, "fetch", "-q", "--depth", "1", r["url"], r["commit"]],
                    ["git", "-C", d, "checkout", "-q", "FETCH_HEAD"]):
            if (p := subprocess.run(cmd, capture_output=True, text=True)).returncode:
                return [f"can't fetch {r['url']} at {r['commit'][:7]}: {p.stderr.strip()}"]
        cfg = Path(d) / "omnibenchmark.yaml"
        if cfg.is_file():
            eps = (yaml.safe_load(cfg.read_text()) or {}).get("entrypoints") or {}
            ep = r.get("entrypoint", "default")
            if ep not in eps:
                errs.append(f"entrypoint {ep!r} is not in the module's omnibenchmark.yaml ({sorted(eps)})")
            elif not (Path(d) / str(eps[ep])).is_file():
                errs.append(f"entrypoint {ep!r} -> {eps[ep]}: no such file at {r['commit'][:7]}")
        v = ob("ob", "validate", "module", d, "--strict")   # strict: plain mode reports a missing CITATION.cff and exits 0
        print(v.stdout + v.stderr, end="")
        if v.returncode:
            errs.append("ob validate module failed (output above)")
    return errs


def done(outcome, reason, **kw):
    """Report and exit: a human line, then the OUTCOME line the scoring service parses."""
    print(reason)
    print("OUTCOME " + json.dumps({"outcome": outcome, "reason": reason, **kw}), flush=True)
    sys.exit(CODES[outcome])


# The plan's baselines as results of their own (score.py --baseline ID): fused omni-scrna modules, so
# their labels can't come from a submission file. Device is the module's requires_capabilities.
BASELINES = {"rsc": {"tool": "rapids-singlecell", "runtime": "python"},
             "scanpy": {"tool": "scanpy", "runtime": "python"},
             "rsc_harmony": {"tool": "rapids-singlecell", "runtime": "python", "integration": "harmony"},
             "scanpy_harmony": {"tool": "scanpy", "runtime": "python", "integration": "harmony"},
             # approximate GPU kNN (cuVS); in a local plan for now, not in benchmark.yaml
             "rsc-cagra": {"tool": "rapids-singlecell", "runtime": "python"},
             "rsc-nn-descent": {"tool": "rapids-singlecell", "runtime": "python"}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("submission", type=Path, nargs="?")
    ap.add_argument("--baseline", choices=sorted(BASELINES), help="score the plan's own baseline instead of a submission")
    ap.add_argument("--size", default="10k")
    ap.add_argument("--plan", default=str(REPO / "benchmark.yaml"))
    ap.add_argument("--results", type=Path, default=REPO.parent / "sc-brrr-results")
    ap.add_argument("--check", action="store_true", help="static checks only; nothing submitted runs")
    ap.add_argument("--repo", type=Path, help="local run: the module from this checkout (at the pinned commit), not its url")
    ap.add_argument("--ref-max-age-h", type=float, default=24.0,
                    help="re-run the stored reference when its newest run is older than this (hours); 0: always")
    ap.add_argument("--no-commit", action="store_true", help="write the result, leave committing to the caller")
    a = ap.parse_args()
    if bool(a.submission) == bool(a.baseline):
        ap.error("give a submission file or --baseline, not both")
    plan = yaml.safe_load(Path(a.plan).read_text())
    phash = plan_hash(a.plan)   # before an entry goes in
    mem = yaml.safe_load((REPO / "limits.yaml").read_text())["pipeline_mem_mb"][a.size.split("_")[0]]   # 50k_s2: 50k
    pipe = next(st for st in plan["stages"] if st["id"] == "pipeline")
    for x in [pipe, *pipe["modules"]]:   # the entry copies the stage's
        x["resources"] = {**x.get("resources", pipe["resources"]), "mem_mb": mem}
    if not (a.results / ".git").is_dir() and not a.check:
        sys.exit(f"{a.results} is not a git checkout (git init it, or clone the results repo)")

    if a.baseline:   # a run of the plan as it is; every run is kept (the run time takes the version's place)
        mod = next(m for st in plan["stages"] if st["id"] == "pipeline" for m in st["modules"] if m["id"] == a.baseline)
        acct, name, ver = "baselines", a.baseline, time.strftime("%Y%m%dT%H%M")
        sub = {"name": mod.get("name"), **BASELINES[a.baseline], "baseline": True, "repository": mod["repository"],
               "requires_capabilities": mod.get("requires_capabilities", []), "parameters": mod.get("parameters")}
        env = REPO / plan["software_environments"][mod["software_environment"]]["conda"]
        return run_and_store(a, plan, phash, acct, name, ver, sub, env, submitted=None)

    path = a.submission.resolve()
    sub = yaml.safe_load(path.read_text())
    if errs := check(sub, path, plan):
        done("rejected", f"{path.relative_to(REPO)}: rejected: " + "; ".join(errs))
    acct, (name, ver) = path.parent.name, NAME_VER.fullmatch(path.stem).groups()
    hid = None if a.check else host_info()["id"]
    have_results = (a.results / ".git").is_dir()
    if have_results and (why := gate(a.results, acct, name, ver, phash, hid, a.size, path)):
        done("rejected", why)
    if a.repo:   # after check(): the submission keeps its url, only this run reads the checkout
        sub["repository"]["url"] = str(a.repo.resolve())
    plan = with_entry(plan, sub, name, path, a.size)

    if a.check:
        errs = module(sub)
        # next to benchmark.yaml, so the plan's relative env paths resolve as they do in the runner
        f = REPO / f".check-{acct}-{name}-{ver}.yaml"
        try:
            f.write_text(yaml.safe_dump(plan, sort_keys=False))
            v = ob("ob", "validate", "plan", str(f))
        finally:
            f.unlink(missing_ok=True)
        print(v.stdout + v.stderr, end="")
        if v.returncode:
            errs.append("ob validate plan failed with the entry in it (output above)")
        if not have_results:
            print(f"warning: no results checkout at {a.results}; version gate not checked")
        if errs:
            done("rejected", f"{acct}/{name} {ver}: rejected: " + "; ".join(errs))
        done("ok", f"{acct}/{name} {ver}: checks passed (plan {phash}); not run, not scored", plan=phash)

    # when the submission first entered this repo's history (the PR's commit; its date is the committer's)
    added = subprocess.run(["git", "-C", str(REPO), "log", "--diff-filter=A", "--format=%H %cI", "--", str(path)],
                           capture_output=True, text=True).stdout.split("\n")[0].split()
    run_and_store(a, plan, phash, acct, name, ver, sub, path.with_suffix(".env.yml"), src=path,
                  submitted=added[1] if added else None, submission_commit=added[0] if added else None)


def run_and_store(a, plan, phash, acct, name, ver, sub, env, src=None, **score):
    """Run the reference and `name` through the runner, collect, and store the result in the results checkout."""
    hid = host_info()["id"]
    ref = "reference" if sub.get("integration", "none") == "none" else f"reference_{sub['integration']}"
    picks = {"picks": {"data": {f"hao2021_{a.size}": "all"}, "pipeline": {ref: "all", name: "all"},
                       "metrics": {m: "all" for m in ("n_clusters", "contract", "ari", "primary", "secondary")}}}
    run_id = f"{acct}-{name}-{ver}-{a.size}-{time.strftime('%Y%m%dT%H%M%S')}"
    tmp = REPO / "runs" / ".score"   # inside the repo: the runner records the plan's path relative to it
    tmp.mkdir(parents=True, exist_ok=True)
    plan_f, filter_f = tmp / f"{run_id}.yaml", tmp / f"{run_id}.filter.yaml"
    plan_f.write_text(yaml.safe_dump(plan, sort_keys=False))
    filter_f.write_text(yaml.safe_dump(picks, sort_keys=False))

    # the reference: one per plan, host and size in the results repo (keyed inside by env, code, image)
    ref_store = a.results / "reference" / phash / hid / a.size
    ok = subprocess.run(["pixi", "run", "-e", "ob", "python", "runner.py", str(plan_f), "--filter", str(filter_f),
                         "--id", run_id, "--ref-store", str(ref_store),
                         "--ref-max-age-h", str(a.ref_max_age_h)], cwd=REPO).returncode == 0
    res = REPO / "runs" / run_id / "results"
    if not (res / "manifest.json").exists():
        done("setup_failed", f"{acct}/{name} {ver}: no results, nothing ran to completion; see runs/{run_id}/runner.log",
             run=run_id, log=str(REPO / "runs" / run_id / "runner.log"))   # nothing to notarise
    subprocess.run([str(REPO / "collect.py"), str(REPO / "runs" / run_id)], check=True)

    dst = a.results / acct / name / ver / phash / hid / a.size
    # a baseline runs every few hours: its clusterings are kept once per plan, host and size
    if not src and any(dst.parents[3].glob(f"*/{phash}/{hid}/{a.size}/clusters.parquet")):
        (res / "clusters.parquet").unlink(missing_ok=True)
    shutil.copytree(res, dst)
    # a submission's own file, byte for byte (the freeze compares bytes); a baseline has none: its labels
    if src:
        shutil.copy(src, dst / "submission.yaml")
    else:
        (dst / "submission.yaml").write_text(yaml.safe_dump(sub, sort_keys=False))
    shutil.copy(env, dst / "env.yml")
    shutil.copy(plan_f, dst / "benchmark.yaml")
    (dst / "score.json").write_text(json.dumps({**score, "run": run_id}, indent=1))
    sha = str(sub["repository"].get("commit", ""))
    msg = f"{acct}/{name} {ver} ({sha[:7]}) plan {phash} host {hid} {a.size}: {'ok' if ok else 'failed jobs'} (run {run_id})"
    if not a.no_commit:
        git = ["git", "-C", str(a.results)]
        subprocess.run(git + ["add", str(dst.relative_to(a.results))], check=True)
        if ref_store.exists():
            subprocess.run(git + ["add", str(ref_store.relative_to(a.results))], check=True)
        subprocess.run(git + ["commit", "-q", "-m", msg], check=True)
    done("ok" if ok else "jobs_failed", msg, result=str(dst.relative_to(a.results)), plan=phash, host=hid, run=run_id,
         log=str(REPO / "runs" / run_id / "runner.log"))


if __name__ == "__main__":
    main()
