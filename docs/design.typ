// sc-brrr — design notes: the engineering behind docs/overview.typ, and analysis details (not part of the preregistration).
// Build: pixi run docs
#set document(title: "sc-brrr: Design notes", author: "Ben Carrillo")
#set page(paper: "a4", margin: 2.2cm, numbering: "1")
#set text(size: 10.5pt)
#set par(justify: true)
#set heading(numbering: "1.1")
#show table: set text(size: 9.5pt)
#set table(stroke: 0.5pt + luma(180), inset: 5pt)

#let tbd(body) = text(fill: rgb("#b00020"))[\[TBD: #body\]]

#align(center)[
  #text(size: 17pt, weight: "bold")[sc-brrr: Design notes] \
  #text(size: 10pt, style: "italic")[How the preregistered protocol (`protocol.typ`) is executed: the engineering behind `docs/overview.typ`, which is the short version. These notes may change at any time; changes that affect the protocol are logged there.]
]

= Methods in detail

#table(
  columns: (auto, 1fr, auto),
  table.header([*Module id*], [*Stack*], [*Capability*]),
  [`reference`], [scanpy, kNN with `transformer="sklearn"` (exact, see @refknn). Untimed, generous runtime, seed 0 only; the target of all relative metrics], [—],
  [`scanpy`], [CPU baseline. omni-scrna/scanpy's stage scripts, unchanged and fused (@isolation, Fused modules). scanpy defaults: kNN via pynndescent (approximate above 4,096 cells)], [—],
  [`rsc`], [GPU baseline. omni-scrna/rapids-singlecell's stage scripts, unchanged and fused (@isolation, Fused modules): sparse covariance-eigendecomposition PCA (no densification) → kNN (cuVS brute force) → Leiden. Each stage uploads its input and downloads its result, as the upstream scripts do], [`cuda`],
  [_submissions_], [everything else: other CPU stacks (e.g. BPCells), approximate GPU kNN, native C++/Rust (CUDA or wgpu), Metal/MLX, …], [any],
)

GPU methods declare `requires_capabilities: [cuda]` or `[metal]` and are pruned on hosts run without the matching `--with-capability`. The same plan runs unchanged on every profile and on CPU-only CI.

= Host profiles

#table(
  columns: (auto, 1fr, auto),
  table.header([*Profile*], [*Hardware*], [*Capabilities*]),
  [`x86-nvidia`], [AMD x86-64 CPU + NVIDIA L4 (24 GB, PCIe Gen4 x16), Linux. #tbd[CPU model, RAM]], [`cuda`],
  [`apple-silicon`], [Apple M-series, unified memory, macOS. #tbd[chip, RAM]], [`metal`],
)

- On `x86-nvidia` the memory budget is host RAM plus separate VRAM. On `apple-silicon` CPU and GPU share one pool, and the single cap covers both.
- Environments must solve on `linux-64` and `osx-arm64`. The BLAS vendor (OpenBLAS, MKL or Accelerate) is recorded per run.
- The scoreboard has one table per profile.
- #tbd[whether AMD GPUs (ROCm) become a third profile].

= Omnibenchmark plans

== Benchmark plan (`benchmark.yaml`, api 0.7.0) <plan>

#table(
  columns: (auto, auto, 1fr),
  table.header([*Stage*], [*Wiring*], [*Outputs*]),
  [`data`], [initial; `provides: [size]`], [`{name}.h5ad`, the published prep output, fetched by `omni-data` (hapiq) with a sha256 check. One module per size.],
  [`pipeline`], [`inputs: [data_h5ad]`], [omni-scrna formats: `{name}_embedding.tsv`, `{name}_neighbors.h5` (distance CSR plus `/connectivities`), `{name}_clusters.tsv`; also `obkit-events.jsonl` and `denet.jsonl`.],
  [`metrics`], [`gather`, `group_by: data`], [`{data}_metrics.jsonl`: metric records (`specs/README.md`), gathered per run by `collect.py`.],
  [`report`], [`gather`, global], [`scoreboard.tsv`, `scoreboard.md`, `report.html`.],
)

Fidelity against the reference is computed in a gather, because only there does every method sit next to `scanpy` at the same size. It also means no method scores its own output. `ob collect` and `ob dashboard` (bettr) give additional views, which are not used for ranking.

== Prep plan (`prep/benchmark.yaml`) <prep>

#table(
  columns: (auto, 1fr),
  table.header([*Stage*], [*Module*]),
  [FETCH], [`omni-data` + hapiq ≥ 0.1.1, VCP `6a52e2c83319362a04b3a02e` (= CELLxGENE `4078abd1`), sha256-checked],
  [DATA], [`cxg-adapt` (`prep/adapt.py`): CELLxGENE layout → omni-scrna DATA contract (counts from `raw.X`, symbols as var index, `celltype.l2` labels, `donor_id` batch, `Doublet` dropped)],
  [FILT, NORM, FEAT], [omni-scrna `split-stages-plan` \@ `dfc8ee9`, unchanged: `fi-scrapper` → `nr-scanpy` (`log1pCP10k`) → `fe-scanpy` (`pearson_residuals`, 2,000). Only the output templates change, from `{dataset}_*` to `{name}_*`, because api 0.7.0 passes the module id as `--name`.],
  [EXPORT], [`ladder` (`prep/export.py`): one h5ad per size and seed (8 sizes from 10k to 150k, seeds 0 to 2: `hao2021_<size>_s<seed>.h5ad`), nested stratified subsampling within a seed],
  [CONVERT], [#tbd[h5ad (native), AnnData zarr, other formats only if entries ask for them; directory formats archived per size]],
)

Every size, with its sha256, is published on Hugging Face (`btraven/sc-brrr-hao2021`, pinned to a dataset commit; the prep plan rebuilds it byte for byte, checked across three runs on 2026-10-09). The scoring plan's data stage is `omnibenchmark/omni-huggingface` with each file's sha256 as a parameter, so the plan hash covers the input's content. Jobs have no network: `runner.py` puts each picked file in the host's input cache first (HF cache layout; kept while its sha256 matches, else downloaded once and checked) and mounts the cache read-only, and the module reads it offline. `sc-brrr-runner` keeps that cache in its own `cache/`. Load time is reported separately from the PCA → Leiden span.

= Resource limits

== Budget and projections (Phase 0)

Phase 0 runs 10k, 50k and 100k cells with 8 pinned cores and 6 GB RAM per job, 16 GB at 100k while the cut is calibrated (`pipeline_mem_mb` in `limits.yaml`); candidate entries get 3–4x the scanpy baseline's job time (3, 8 and 12 min at 10k, 50k and 100k; `entry_runtime` in `limits.yaml`, measured per host); 20 min for the baselines and the untimed reference. Measured at 50k (2026-10-08): scanpy jobs 77–91 s (warm-up + 6 or 5 replicates of ~11 s), rsc 33–35 s. Projections from 10k and 50k (laptop, single runs, float64 PCA, rapids freeing the host copy). Memory is linear in cells; time is a per-step power law, with GPU exponents below 1 replaced by the expected large-n scaling (brute kNN quadratic):

#table(
  columns: (auto, auto, auto, auto, auto),
  table.header([*method*], [*RSS 0.5M*], [*RSS 2M*], [*time 0.5M*], [*time 2M*]),
  [reference (exact kNN)], [5.1 GB], [18.9 GB], [~10–13 min], [~2–2.5 h],
  [scanpy defaults], [5.8 GB], [21.3 GB], [~2 min], [~8 min],
  [rapids (GPU)], [4.6 GB (+7.6 GB VRAM)], [13.5 GB (+~30 GB VRAM)], [~45 s], [~10 min],
)

- 6 GB holds to about 0.5M cells. At 2M every method needs 13–21 GB of RAM, and rapids needs more VRAM than an L4 has (24 GB), mostly because of float64 PCA. #tbd[float32 PCA, chunked PCA (`chunked=True`, cuML IncrementalPCA) or Dask/zarr streaming PCA for Phase 1].
- These assume the Phase 0 density (~500 non-zeros per cell after HVG selection); a Phase 1 atlas scales with its own non-zero count.


`resources:` in a plan is only a scheduling hint: Snakemake's local executor does not kill a job that goes over it. The limits are enforced from outside `ob`. A job killed for memory or time counts as *failed*, and the cause is recorded.

== Timed runs on `x86-nvidia`: Slurm

The L4 host is shared, so timed runs go through Slurm. There is *one allocation per scoring run*: `sbatch --cpus-per-task=8 --mem=<cap> --gres=gpu:1 --time=<limit> --exclusive` starts `runner.py` (@isolation), which runs each job in its own podman container, one at a time. Snakemake's Slurm executor is not used, so there is no question of whether `ob` forwards executor flags.

- Timed jobs use `--exclusive` on #tbd[a dedicated partition or a reserved window]: owning the GPU is not enough, because caches, memory bandwidth, PCIe and disk are still shared.
- Every job records host load at its start and end (load average, `nvidia-smi` processes, GPU utilisation). Runs that overlap other activity are flagged and re-run.

== Cores and NUMA

Each job gets #tbd[4 or 8] cores on one NUMA node, with its memory bound to that node, and BLAS/OpenMP threads set to match.
- *Slurm:* `--cpus-per-task=N --cpu-bind=cores --mem-bind=local` (needs `TaskPlugin=task/affinity,task/cgroup`). GPU jobs use cores on the L4's NUMA node (`nvidia-smi topo -m`, `--gres-flags=enforce-binding`).
- *systemd:* `-p AllowedCPUs=… -p AllowedMemoryNodes=…`. This needs the cpuset controller delegated for `--user`; otherwise use a system scope or a `numactl` prefix.
- *podman:* `--cpuset-cpus … --cpuset-mems …`, with the same delegation caveat.
- The cores and node actually used are recorded per job (denet `--write-env`). #tbd[check which options work on the L4 host].

== `apple-silicon`

There are no cgroups, Slurm or NUMA, and containers cannot reach Metal, so methods run natively. Time limit: `timeout`. Memory limit: a watchdog that kills the job when its RSS, sampled by denet, goes over the budget (#tbd[denet itself or a wrapper]). Cores are capped through thread variables only, and the P/E core counts and power mode are recorded. There is no GPU trace (denet's GPU sampling uses NVML; #tbd[powermetrics needs root]).

== Local development: systemd scope (untimed)

```sh
systemd-run --user --scope -p MemoryMax=6G -p MemorySwapMax=0 \
  timeout 30m pixi run -e ob ob run benchmark.yaml --cores 4 -k
```

The scope limits the whole `ob run`. It acts as a per-job limit only when `--cores` equals each stage's `resources.cores`, so that one job runs at a time. These timings are never scored.

== Isolation: podman, one container per job <isolation>

`runner.py` runs a plan slice (`--filter`) under rootless podman with the base image (below). Host settings that the plan can't express live in `limits.yaml`: image, defaults for rules without limits, cpuset, conda cache, capabilities. On `x86-nvidia` the whole runner sits under Slurm: `sbatch` → `runner.py` → `podman run`. #tbd[verify rootless podman inside a Slurm cgroup (delegation)].

*Podman ≥ 5 is required.* Podman 4.9 (the Ubuntu 24.04 package) can't parse the CDI 0.7.0 specs that current `nvidia-ctk` writes ("unknown field additionalGids"), so `--device nvidia.com/gpu=all` fails. It also ignores `cdi_spec_dirs` and reads only `/etc/cdi` and `/var/run/cdi`. The recommended install is nix: it runs in user space, needs no sudo and doesn't touch the distro package. Rootless mode still needs the distro's `newuidmap` and `/etc/containers/policy.json`.

```sh
nix profile install nixpkgs#podman     # 5.8.8 at time of writing; ~/.nix-profile/bin must precede /usr/bin
podman system migrate
nvidia-ctk cdi generate | sudo tee /etc/cdi/nvidia.yaml   # regenerate after driver updates
podman run --rm --device nvidia.com/gpu=all <image> nvidia-smi -L
```

#tbd[podman version on the L4 host].

```sh
pixi run -e ob python runner.py benchmark.yaml --filter filters/scanpy-10k.yaml [--id ID]
```

+ *Render* (host, network on). Hugging Face inputs (`omni-huggingface` modules the filter picks) are put in the input cache: kept while their sha256 matches the plan's, else downloaded once and checked. The cache is mounted read-only at `/hf` with `HF_HUB_CACHE=/hf HF_HUB_OFFLINE=1`, so the data job reads it without network (@anatomy). Any remaining `file://` URI becomes `file:///data/<name>`, with the real file mounted there. Modules from this repo point at the read-only checkout (ob checks out the pinned commit from it), so no clone is needed. Fused modules are fetched (below).
+ *Setup* (network on, untimed): `ob run … --dry` clones, pins and writes `out/Snakefile`; `ob run … -- --conda-create-envs-only --conda-prefix /conda` builds the envs.
+ *Run* (`--network none`): every rule in the Snakefile runs in *its own container*, with that rule's `resources:` as the cap: `--cpus <cores> --memory <mem_mb> --memory-swap <mem_mb> --timeout <runtime>`, cpuset if set, `snakemake --allowed-rules <rule>`. Jobs run one at a time, in the Snakefile's order, which is topological. So the limits apply to a single run, not to the set of replicates, and a slow run cannot spend another's time. `term_grace_s` (10 s) before the hard limit, the runner sends SIGTERM from the host to every process in the job's cgroup, so a module can flush and exit; podman's `--timeout` then kills whatever is left. The job is recorded as timed out either way (`sigterm` in the manifest). `podman stop` and `--init` don't do this: they signal only PID 1, snakemake, which waits for its running job instead of passing the signal on (tested).
+ *Results* (host side): `runs/<id>/results/manifest.json` with versions (repo commit, image id, ob version), the limits, sha256 of the plan, data and every output, and the size of every conda env the plan uses (bloat, @metrics), and per job: its env, exit code, OOM kill, timeout, wall time, cgroup peaks and the denet summary. Also copied: the metrics tables and each run's `parameters.json`, `obkit-events.jsonl`, `denet.jsonl`. Nothing in `results/` is written by code inside a container.

*Fused modules (baselines).* The baselines are omni-scrna modules, run through sc-brrr's `fuse` entrypoint (`brrr/brrr/fuse.py`); challenge entries are instrumented pipelines instead (`docs/challenge/module.md`). The plan names the module as `module: <git url>@<commit>` and its stage scripts as `stages: pca=pca.py,knn=knn.py,cluster=…`. ob doesn't clone git submodules or anything a module doesn't name itself, so the runner fetches every such commit during render, on the host and with network, into `runs/.fuse-src/<repo>-<commit>`, mounted read-only at `/fuse-src` (`BRRR_MODULES`). In the job, the fuser runs the stage scripts unchanged with `runpy`, in one process, with the warm-up, the replicates, and a `stage:<name>` phase around each stage.

Stages hand over *in memory*. `specs/types.yaml` names, per output type, the module functions that write and read it (`handoff`: `write_embeddings`/`read_embeddings`, `write_graph`/`read_graph`, `write_labels`/`read_labels`). The fuser wraps them in the module's `src/` before any stage runs: a write keeps the object and queues the file; the next stage's read of that path gets the object back; the files are written in a `write` phase after the timed replicate. Nothing touches disk between stages, and a stage that reads or writes a handed-over type any other way fails the run, naming the stage. The input is the one file a replicate reads (the protocol times the load). The fuser drops genes with no counts from the input it writes (rsc's sparse PCA refuses them; #tbd[publish each size without them, in prep]).

- omni-scrna/rapids-singlecell `29b6614` fuses as it is. 10k, RTX 2000 Ada, 2026-10-08: replicates 0.78–0.86 s, flat (PCA 0.42, kNN 0.03, Leiden 0.29 s compute), the same as the forks' fused runner; the deferred writes take ~0.035 s after each.
- omni-scrna/scanpy `b98b70b` doesn't: its `knn.py` reads the embedding with polars and writes the graph itself, and `cluster.py` writes its labels itself. A patch routes them through `writers.py` read/write pairs (`read_embeddings`, `write_graph`/`read_graph`, `write_labels`/`read_labels`); split runs then write byte-identical files to upstream, and fused replicate 0 equals the split run byte for byte. The plan runs the patched fork (`btraven00/scanpy@97d8498`, "shared-io": upstream `b98b70b` plus the patch) #tbd[open the patch upstream, then go back to omni-scrna/scanpy]. Fused, 10k: replicates 2.84–2.93 s after the first.
- scanpy's replicate 0 takes 11–12 s, nearly all in `stage:knn` (9.7–10.6 s, then ~1.0 s): the 5,000-cell warm-up (its kNN 3.3 s, numba's disk cache warm) doesn't compile everything pynndescent runs at 10k. Resolved 2026-10-09 by warming up on the whole input (@jit): replicate 0 is then as fast as the rest.
- denet swallows the traced process's stdout and stderr, so `brrr/prof.sh` sends them to `module.log` next to the outputs and replays it into the job log after denet exits (denet passes the exit code through).

*Threads.* Every job's thread pools (`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMBA_NUM_THREADS`, …) are set to the rule's cores by the runner, so modules need no wrapper for it.

Mounts: the checkout read-only at `/bench`, with `runs/` and `prep/out/` hidden behind an empty read-only directory (other runs' outputs). Not `--tmpfs`: together with `--memory`, crun fails to start the container ("read from the init process"). Only `out/` is writable.

*GPU and other capabilities.* `limits.yaml` maps each host capability to podman arguments (`cuda: [--device, nvidia.com/gpu=all]` on `x86-nvidia`, matching the capability column of the methods table). Setup passes them to ob as `--with-capability`, and a job gets the arguments only if its module lists the capability in `requires_capabilities`. CPU jobs never hold the GPU. Another host type is another mapping. GPU passthrough verified on the laptop (RTX 2000 Ada, podman 5.8.8). #tbd[L4 host].

*Conda cache.* Envs are built once into `runs/.conda` (`conda_cache` in `limits.yaml`), mounted at `/conda`: writable during setup, read-only in jobs. Snakemake keys envs by a hash of the env file, so runs share them. `CONDA_PKGS_DIRS` points there too. A second run's setup drops from minutes to ~10 s. #tbd[one cache per entry once third-party setups run here: the setup step can write to every env in the shared cache].

Both steps set `XDG_CACHE_HOME=<out>/.cache`, so ob's git cache lives in the `out/` volume and survives from setup to run. ob 0.7.0 deletes that cache when a fetch fails, which is every fetch offline; the run step needs ob with omnibenchmark/omnibenchmark\#395, which falls back to the cached copy. (The job containers call snakemake directly and don't need it; setup does.)

Measured on the laptop, 10k, scanpy, 8 cores, 2026-10-08, *with one job per replicate* (the design before in-process replicates, @jit): the reference + 11 scanpy runs + metrics, 14/14 jobs. A scanpy run is ~24 s of container wall time: ~3 s timed (PCA + kNN + Leiden), ~16 s warm-up (mostly compiling pynndescent's code), ~5 s container, snakemake, conda and load. All 11 runs take 4.5 min, so the 5 min budget per method holds the full set of replicates and seeds at 10k, barely. `rsc` (GPU baseline, RTX 2000 Ada, same date) runs 13/13 jobs; a run is ~18 s of wall time: ~0.8 s timed (PCA 0.49, kNN 0.03, Leiden 0.32 s), ~12 s warm-up (CUDA/cuML initialisation, mostly in `warmup:pca` 6.5 s and `warmup:nng` 4.8 s). All 11 runs take 3.4 min. n_clusters 20 in 10/11 runs (19 once); scanpy gives 19–22 and the reference 20.

A scoring run (`score.py`) runs the reference and one entry, restricted with `--filter`; the baselines run in their own runner invocations. `apple-silicon` can't use this (podman runs in a VM there and can't reach Metal), so it keeps its native setup.

=== Base image

`Containerfile` at the repo root: `debian:bookworm-slim`, Miniforge (conda-forge, pinned by `ARG MINIFORGE`), and an `ob` conda env with denet (conda-forge) and omnibenchmark. Nothing else: methods bring their own conda envs, built in the setup step. The denet in the image is not yet the trusted one, because a module that calls `denet` gets the copy in its own env.

```sh
podman build -t sc-brrr-base:0.7.0 .              # ob release (ARG OB default)
podman build -t sc-brrr-base:ob-<ref> \
  --build-arg OB=git+https://github.com/omnibenchmark/omnibenchmark@<ref> .
```

`OB` is any pip requirement, so an unmerged ob branch or commit can be tested before it is released. Prefer a commit: a branch moves, and a rebuild reuses the cached layer unless `--no-cache` is given. `ob --version` and `pip show omnibenchmark` inside the image report the commit installed.

CI (`.github/workflows/image.yml`) pushes to `ghcr.io/btraven00/sc-brrr-base`:
- on a push to `main` that touches `Containerfile` or the workflow: `:<ob version>` and `:sha-<commit>`;
- manually, with an ob branch or commit: `gh workflow run image.yml -f ob_ref=<ref>` gives `:ob-<ref>`, always built without cache.

The repo is private, so the package is too: the scoring host pulls with a token that has `read:packages`.

The baseline and the candidate run in *separate* containers, each restricted to its own slice with `ob run --filter`. In one shared container, the candidate could rewrite the baseline's outputs or traces. `apple-silicon` can't use this (podman runs in a VM there and can't reach Metal), so it keeps its native setup.

= Anatomy of a scoring job <anatomy>

One job is one Snakefile rule in one container (@isolation). For a pipeline entry or a baseline it runs one parameter set: the warm-up and every replicate of one seed arm. As of 2026-10-09, from the code (`runner.py`, `brrr/brrr/__init__.py` (the driver), `brrr/brrr/fuse.py` (the fuser), `brrr/prof.sh`).

*Before the job* (host, `runner.py`): the plan is rendered and the inputs put in the cache; setup (network on) checks out the modules and builds the conda envs into `/conda`. The `data` job, itself a container, runs `omni-huggingface` offline and copies the input into `out/` as the pipeline's `data_h5ad`.

*The container* (`--network none`): the checkout read-only at `/bench`, `out/` writable, `/conda` and `/hf` read-only; `--cpus`, `--memory` = `--memory-swap` and `--timeout` from the rule's resources; the thread pools (`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMBA_NUM_THREADS`, …) set to the rule's cores; the GPU only if the module requires `cuda`. Inside: `snakemake --allowed-rules <rule>` activates the module's env and runs its entrypoint with `--data_h5ad <input> --output_dir <dir> --name <module id>` and the parameter set as `--<key> <value>`.

*The entrypoint.* The reference and the baselines go through `brrr/prof.sh`: the module runs under denet (`denet.jsonl`, sampled CPU, RSS, threads, I/O and NVML), its stdout and stderr go to `module.log` and are replayed after it exits. An entry's own entrypoint runs as it is; it gets no denet trace unless it wraps itself.

*Inside the module*, the driver (entries and the reference: `run(pipeline)`) and the fuser (baselines: `python -m brrr.fuse`) do the same things in the same order, with the differences marked:

+ *Event log.* `obkit-events.jsonl` in `--output_dir`. The fuser owns it: the stages' own `init_logger()` is ignored, so their phases land there too.
+ *SIGTERM handler*: it writes an `exit` event (`reason: sigterm`, the replicate running, the replicates done) and exits. Replicates already written stay.
+ *Load.* Driver: the input is read in a `load` phase. Fuser: the input is read once and rewritten as the first stage's input file (`.fuse/input.h5`, untimed, no phase).
+ *Warm-up* (`--warmup_cells N`; the plan passes 10,000,000, more than any input, so the warm-up is the whole input): the whole chain once on the first N cells, then discarded. With N covering the input, the driver warms up on the loaded data itself and the fuser on its input file, no copies. Driver: in the same log, its phases prefixed `warmup:` (`warmup:pca`, …). Fuser: in its own log, `.fuse/warmup/obkit-events.jsonl` (`stage:*` phases inside one `warmup` phase), with one `warmup` marker in the main log. Seed: `--random_seed`. `collect.py` turns it into `warmup_walltime_s` and `warmup_step_walltime_s` (the cold start).
+ *Replicates* `r = 0 … R-1` (`--replicates R`), with seed `random_seed + r × seed_stride`, passed to every step (driver: `Params.seed`; fuser: every stage's `--random_seed`). The plan runs two arms per method: seed 0 with stride 0 (6 same-seed replicates: nondeterminism, the timed runs) and seed 1 with stride 1 (5 replicates, seeds 1–5: seed sensitivity). Each replicate:
  - Driver: from `r = 1`, the input is dropped, `gc.collect()` runs and the input is read again in a `load` phase, *outside* the timed phase. Fuser: `gc.collect()`; the first stage reads `.fuse/input.h5` *inside* the timed phase.
  - The `replicate` phase (the ranked time, `walltime_s`), with `replicate`, `seed` and the RSS at its end (`rss_mb`). Inside it, one phase per step: driver `pca`, `knn`, `cluster` (each closed after the method's `sync`, e.g. a CUDA synchronise, when given); fuser `stage:pca`, `stage:knn`, `stage:cluster`, the stages handing over in memory. `collect.py` turns them into `step_walltime_s`.
  - A `write` phase, after the replicate phase closes: the three outputs to `rep<r>/` (and replicate 0's also to `--output_dir`, the declared outputs). The driver checks them first: the embedding is cells × `n_components` and finite, both graph matrices are cells × cells, one label per cell; anything else fails the job. Content (k neighbours per cell, ids in input order) is the `contract` metric's job.
+ *Exit event*: `reason: ok` at the end, or `error` with the exception (then the module fails the job).

*After the job* (host): the runner records the job's exit code, OOM kill, timeout or SIGTERM, wall time, and the container cgroup's `memory.peak` and CPU time, polled while it ran; at `runtime − term_grace_s` it had sent SIGTERM to every process in the cgroup, and podman's `--timeout` kills what is left. From the module's files it adds the denet summary, the exit event and the memory growth per replicate (mean ± sd of the replicate-to-replicate RSS change, and the GPU's). The `metrics` stage (`n_clusters`, `contract`: every output of every replicate against `specs/types.yaml`) runs as jobs of its own afterwards, and `collect.py` gathers every record into `metrics.parquet`.

*Known differences between the paths* #tbd[resolve before the freeze]: the fuser's timed replicate includes reading the input file; the driver's doesn't (it reloads before the phase). The fuser drops genes with no counts from its input file (@isolation). Entries get no denet trace unless they wrap themselves; their peak memory still comes from the cgroup.

= Scoring service

Built 2026-10-09. All state is in git; nothing of a submission runs on a PR trigger. The scoring service is `sc-brrr-runner` (Go, a separate repo): it drains the queue and does the git work; `score.py` stays the per-entry worker.

+ *Submission.* A PR to `sc-brrr` adds `incoming/<account>/<name>-<X.Y.Z>.yaml` (the module block: repo, commit, entrypoint, `tool`, `runtime`, options) and `<name>-<X.Y.Z>.env.yml` (its locked conda env). Rules: `docs/challenge/rules.md`.
+ *Pre-screen (PR CI, `.github/workflows/submission.yml`).* GitHub-hosted, read-only token. The PR may change only `incoming/<account>/` files; then `./score.py --check` per changed submission: the fields, exact pins in the env file, the module repo at the pinned commit (`ob validate module --strict`, the entrypoint declared and its script present), `ob validate plan` with the entry inserted, and the version freeze against the public results repo. Green means well-formed, not safe or correct.
+ *Review and merge.* An organiser reads the module at the pinned commit and merges. The merge is the approval to run it, and puts the entry in the queue (`incoming/`).
+ *Scoring (`sc-brrr-runner` on the scoring host, oldest entry first; by hand: `./score.py <entry>`).* Takes `main`'s code and plan, inserts the entry under the protocol's fixed values (two arms: 6 same-seed replicates, 5 seeds), runs the reference and the entry through `runner.py` (one podman container per job), collects the metrics, and commits the result to a checkout of `sc-brrr-results` under `<account>/<name>/<X.Y.Z>/<plan>/<host>/<size>/`. `<plan>`: first 8 hex of ob's `summary_hash()` of the plan before the entry goes in. `<host>`: first 8 hex of sha256(hostname, CPU model, kernel), computed by the runner on the host; the hostname is not published.
+ *Results repo* (public, `btraven00/sc-brrr-results`). One commit per scored version: the submission and its env, the exact plan, the runner's `manifest.json` (repo commit, image id, ob version, limits, host facts, data hashes, per-job exit / OOM / timeout / memory peaks, sha256 of every output), ob's `.metadata` (`ob-metadata/`), `metrics.parquet`, the obkit and denet traces, and `score.json` (when the submission entered the repo). About 350 KB per result; outputs are not stored, only their hashes.
+ *Scoreboard.* `./scoreboard.py <results>` writes `scoreboard.json`, `results.parquet` (every record of every result, one table) and the static page (`scoreboard/index.html`); GitHub Pages serves them. Fields from submissions are escaped on the page.
+ *Versions.* A version is scored once per (plan, host, size): a second run is refused, so a change needs a version bump. Once scored, a version is frozen everywhere: its submission and env file must stay byte-identical, which `--check` enforces in CI. A new plan hash allows re-scoring every version against it.

+ *Outcomes.* `score.py` ends with an `OUTCOME {json}` line and an exit code: 0 scored ok, 10 scored with failed jobs, 20 rejected, 30 setup failed; `--no-commit` leaves git to the runner. Scored entries (jobs ok or not) move to `submissions/`, the log of scored entries; unscored ones to `failed/` with `<name>-<X.Y.Z>.outcome.json` (reason, time, the end of the log). No OUTCOME line means the scorer broke: the entry stays in `incoming/` and the runner stops. Live page, credentials and roadmap (contributors' local runs with the dataset fetched, pulled GPU smoke runs on labelled PRs): the runner's README.

== Caveats for future changes <scoring-caveats>

- *Inputs are keyed by a size label in the results path* (`<size>`, `10k`). Since the inputs moved to Hugging Face with their sha256 in the plan (2026-10-09), a changed input changes the plan hash, so content is covered; the label only names it. With a second dataset or format at the same size, key the path on the data module id instead.
- *The plan hash doesn't cover environment contents:* `ob`'s `summary_hash()` hashes the plan's execution-relevant fields (canonical JSON, sha256), and environments enter by file path. A lock file edited in place, same path, keeps the hash. So far every env change came with a pin change; strictly, the hash should include each env file's sha256.
- *The host id changes with every kernel update* (by design: a kernel can change timings). The same laptop then shows up as a new host.
- *The submission time* is the committer date of the commit that added the file. With a merge commit that is the submitter's own commit, so it can be set freely; squash-merge makes it the organiser's merge. If order ever decides prizes, use the PR's opened time from the GitHub API.
- *Env pins:* `name=1.12` passes as exact, but conda reads it as 1.12.\*. Requiring a build string or `==` is stricter but rejects plain `conda env export --no-builds` output.
- *The env file lives in `sc-brrr`, not the module repo,* so it is not bound to the module's commit; a mismatch shows up in review or at run time.
- *The setup step has network* and builds the env, running package install scripts before any timed job. Review before merge is the only gate there.
- *No fidelity gate yet:* kNN purity, edge Jaccard and ARI against the reference are `planned`, so every entry is listed. Speed-up against the same-job baselines (rules.md) is not computed either: a scoring run includes the reference, not the baselines.
- *Timings are self-reported:* the ranked time is the entry's own `replicate` phase, so a module could fake it or carry results between replicates. Policy: good faith, code review before merge, everything published, community flagging (`docs/challenge/rules.md`). Not built, kept as options: cross-checks against the host-measured wall time, a different cell order per replicate (defeats a cache keyed on the input), a re-run of one replicate in a fresh process, or the harness timing each replicate from outside (the entry as a request loop).
- *No denet trace for external entries:* only this repo's entrypoints run under `brrr/prof.sh`. Peak memory still comes from the cgroup.
- *The protocol's values are duplicated* in `score.py` (`PROTOCOL`, `ARMS`) and in the baselines' parameters in `benchmark.yaml`.
- *CI runs the PR's copy of `score.py`.* The "only submission files changed" step keeps a PR from editing it, and the job has no secrets.
- *Pre-rewrite pins:* `exact-ref` 0.1.0 to 0.1.2 in the results repo pin `sc-brrr@76bf3c5`, which no longer exists after the 2026-10-09 history rewrite (now `bb6b203`, same code). Results are frozen, so they stay as scored.

== Live progress (low priority) <live>

#tbd[not built]. Submitters and maintainers should be able to follow a scoring run as it happens, without access to the scoring host.

- *Source:* `runner.py`, on the host. It already sees everything worth showing: job start and end, the cgroup memory and CPU it polls every 0.25 s, the module's obkit phase events, the end-of-run diagnostics and warnings, and each job's container log.
- *Transport:* the runner pushes events to a small Go service, one session per scoring run. A push is a webhook POST, signed with a per-session token minted when the session starts. Pushing happens off the job path (a background queue that drops on overflow), so a slow or dead service never delays a job or changes its timing.
- *Direction:* outbound only. The service never calls back into the runner or the scoring host. The scorer stays a pull model (@isolation, Scoring service).
- *Viewer:* the service holds each session's state in memory and serves a read-only page at an unguessable URL. Sessions are discarded a few hours after the run ends; the permanent record stays the results repo.
- *GitHub:* the service updates a check run on the submission PR with the session's link and status, using a bot token that can only write checks.
- *Untrusted text:* container logs and module events are written by candidate code. The service caps them per job, rate-limits them, and shows them as escaped plain text, never as HTML or markdown.

= Instrumentation

- Every timed run is wrapped in denet ≥ 0.10.3 (`brrr/prof.sh`: `denet --json --gpu --write-env run …`, used by the `fuse` and `reference` entrypoints), which records CPU, RSS, I/O, threads, NVML GPU memory and utilisation, and the host description.
- Methods mark their steps with obkit phases (`obkit-events.jsonl`: load, pca, knn, cluster, write).
- GPU methods must call `cuda.synchronize()` before closing a phase. Otherwise the phase measures how long the kernels took to launch, not to run.
- ob 0.7.0 runs an entrypoint value like `denet pca.py` as `python3 denet pca.py`, so denet has to be called from a wrapper script.
- *PCIe bytes per phase* (the forks' fused runner, retired with them; #tbd[back through denet, below]): it read NVML's cumulative PCIe byte counters (fields 197/198, TX = GPU→host, RX = host→GPU) at every phase boundary, after a device sync. Each obkit end event carries `pcie_rx_bytes` / `pcie_tx_bytes` (`src/pcie.py`, ctypes, no extra package). Validated: a 400 MB copy reads ~430 MB, so counts include ~8–10 % protocol overhead. The counters are per device, so the numbers need the exclusive GPU. Measured on 10k with the public rsc API: X uploads once (42 MB); the steps then move 3.6 / 4.6 / 21 MB host→GPU (pca / nng / clust). That is the embedding and graph round trips inside rsc calls, and the Leiden graph upload is half the size of X. Residency test: the upload scales with the density of X, the steps' traffic does not; an injected re-upload of X fails it.
- #tbd[*Delegate PCIe counting to denet:* sample NVML fields 197/198 in its existing NVML loop (time series + totals in the trace). Then `src/pcie.py` and the reads in `timed()` go away, and every GPU module gets the numbers without code.]
- Nsight Systems measures individual copies (count, size, API) on replicate 1 only, for finer attribution than the counters give.
- #tbd[denet on the host vs. in the container: inside it needs NVML through CDI and gets no eBPF; on the host it has to map PIDs across namespaces].
- *Cross-check against the container.* The runner reads the job container's cgroup from the host while the job runs: `memory.peak` (a running maximum kept by the kernel) and `cpu.stat`. It writes them per job into `manifest.json` next to a summary of the job's `denet.jsonl` (peak RSS, CPU time, peak threads, sample count). The cgroup numbers can't be faked from inside the container; denet's can, because it runs in the module's env. A large gap between the two flags the run: work outside the traced process tree, or a doctored trace. Measured at 10k (scanpy, 11 runs, 2026-10-08): denet's peak RSS is ~9 % *above* the cgroup's `memory.peak` (800 vs 733 MB), because denet sums RSS over the processes in the tree and counts shared pages more than once; the cgroup's CPU time is ~2.5 s above denet's (27 vs 24.5 s), which is snakemake, conda activation and the container itself. With a GPU the gap flips: for `rsc`, denet's peak RSS is ~35 % *above* the cgroup (1,718 vs 1,276 MB), probably because the CUDA driver's mappings count in RSS but not in the container's memory cgroup #tbd[confirm]. GPU jobs need their own tolerance, or the GPU memory read separately (NVML). #tbd[tolerance for the gap].

== Contended runs: hardware counters and discarding <contention>

A run slowed by its environment (other jobs on the host, oversubscription, thermal throttling) must be recognised and discarded, not ranked: in particular a contended *baseline* would flatter every entry scored against it.

*CPU usage can't show it.* Measured (CPU baseline, 100k, same steps and data, laptop): clean on 2026-10-10, contended on 2026-10-12 (another job outside the lock; CPU at 100 °C, 2.65 of 5.26 GHz). The job's wall time went 176 → 299 s, yet CPU time per wall second stayed 1.07 / 1.06 and the busy median stayed 100 %: the job always had its core, but needed 1.7× the CPU seconds for the same work. The loss is in work per CPU second: lower clock, cache and memory-bandwidth contention, a busy SMT sibling. Only hardware counters measure that.

*The metric: cycles per instruction (CPI), per job.* For a deterministic module the instruction count for the same input and parameters is essentially fixed, so CPI against that module's clean runs on the same host measures how much the environment slowed it down, whatever the cause. The cache-miss rate tells whether thrashing is the reason.
- *The daily reference re-runs are a natural canary:* their work is fixed (byte-identical labels are checked on every re-run), so their CPI tracks the host's condition from day to day.
- *Thresholds come from data:* collect clean runs, then deliberately contended ones (e.g. `stress-ng` on the other cores: `--cpu`, `--cache`, `--stream`), and set the cut-off between the two distributions, per host and per module. #tbd[thresholds; first calibration on the laptop and roland].
- A run over the threshold is discarded and re-run, not scored; a contended reference or baseline is re-run before any entry is scored against it.

*How it is recorded.*
- The runner counts every job's cycles, instructions, cache references and cache misses over the job's cgroup, from the host, with sc-brrr-runner's `cgperf` helper (scaled for counter multiplexing), into `manifest.json` (`counters` per job). Counting a cgroup is CPU-wide, so the helper holds `CAP_PERFMON` and nothing else: `go build -o cgperf/cgperf ./cgperf && sudo setcap cap_perfmon+ep cgperf/cgperf`.
- `limits.yaml` `counters:` sets the helper's path and `required` (default true). `runner.py` checks the helper before a run and stops with the fix if it can't count; `runner.py --check-host` is the same check, and sc-brrr-runner refuses to start unless it passes.
- Why not denet: inside the container `perf_event_open` is blocked by podman's default seccomp profile (rootless `--cap-add=PERFMON` doesn't help); the jobs now get that profile plus `perf_event_open`, so in-container denet records counters for the module's main process. Attached from the host, denet counts only the attached process, not its children, where a job's compute runs. #tbd[a cgroup mode in denet would replace the helper].
- Without privileges, the runner also records per job, from the host: the share of wall time the job's tasks waited for a CPU (cgroup `cpu.pressure`), quota throttling (`cpu.stat`), and the cores' mean and minimum clock. These catch run-queue waits and thermal throttling, not cache contention.

== JIT compilation and warm-up <jit>

#tbd[decide how one-off compile costs enter the timings]. What is known (10k cells, this laptop, Phase 0):
- Measured when each replicate was its own ob job, so a fresh process (before in-process replicates, below): a warm-up replicate warmed the page cache, not the JIT, and numba-compiled code (scanpy connectivities, pynndescent) was rebuilt in every process.
- The compile dominates small sizes. Exact kNN: about 3.4 s phase, of which about 0.09 s is the search. pynndescent: about 12.5 s phase, almost all compile.
- An on-disk numba cache (`NUMBA_CACHE_DIR`) barely helps: 14.4 s → 13.6 s with a warm cache. Most of these functions aren't cached to disk.
- GPU methods have the same kind of cost (CUDA context, cupy kernels), but cupy caches compiled kernels on disk across processes by default, so the two sides aren't symmetric.

*Approach (adopted for Phase 0, #tbd[confirm before the freeze]): in-process warm-up.* The runner flag `--warmup_cells N` runs the whole chain once on the first N cells of the loaded input, under `warmup:*` phases, and discards the result. Then it runs the timed chain. Compiled code is specialised by data type, not size (numba and cupy alike), so a small slice triggers almost all compilation.
- *Two numbers from one run:* the timed phases are steady state (what a notebook pays); the `warmup:*` phases, minus their small compute, are the cold-start cost (what a one-shot pipeline pays). The challenge ranks on steady state and shows cold start next to it.
- *N is the whole input* (since 2026-10-09). A 5,000-cell warm-up, above scanpy's 4,096-cell switch to pynndescent, still left ~13 s of compilation in replicate 0 at 10k (kNN 13.7–14.9 s, then 1.35 s; roland). With the whole input it is gone: replicate 0 2.9–3.2 s, kNN 1.1 s, warm-up 17–22 s (laptop). The earlier reasoning, kept for the record: *N must take the same code paths:* scanpy switches from exact to pynndescent kNN at 4,096 cells, so a smaller warm-up compiles the wrong path. The plan uses N = 5,000. #tbd[check cuVS/cuGraph for similar thresholds].
- *Same rule for every method:* it lives in the shared runner, not in each method.
- *Safe because the steps are pure:* re-running them can't leak state into the timed run. Tested: outputs are byte-identical with and without warm-up (scanpy module).
- *Measured* (10k, scanpy defaults, laptop): kNN phase 25.5 s cold → 3.2 s after a 5,000-cell warm-up, with the compile in `warmup:nng` (14.6 s).
- *Replicates in one process* (the brrr fuser and driver: `--replicates N --seed_stride S`). Warm up once, then run every replicate and seed in a loop, timing each; no fork. This saves ~12–16 s per replicate at 10k (the warm-up is most of a run's wall time, see @isolation). The cost is state carried between replicates, which becomes the method's hygiene, checked by the runner:
  - RSS and NVML GPU memory at each replicate boundary; a *warning* if the baseline or peak creeps from replicate 1 to n (#tbd[threshold]).
  - Between replicates the harness runs `gc.collect()` and the input is read again (where, and whether it is timed, differs between the driver and the fuser: @anatomy). The two measurements below are from the forks' runner (2026-10-08), before the fuser.
  - Hard limits stay hard: the container memory cap and the time limit (SIGTERM, then kill) cover the whole loop.
  - Spot check: one replicate re-run in a fresh process must give the same output and a similar time. This catches memoised results as well as leaks.
  - Exit reason: the module ends its event log with `exit` (`reason`: ok / sigterm / error, and the replicates done), copied to the manifest as `module`. It is reported by the module; the runner's own SIGTERM / OOM / exit records are authoritative.
  - *Measured* (10k, scanpy, laptop, 2026-10-08): 11 replicates in 2 jobs take 69 s of container time (37 + 32 s), down from 270 s in 11 jobs. One warm-up per job (`warmup:nng` 13–15 s); every replicate after it takes 2.6–3.1 s, flat from first to last, so the loop doesn't flatter later replicates. Clusters as before (reference 20, scanpy 20 / 22).
  - *Measured, rsc* (10k, RTX 2000 Ada, same date): 11 replicates in 2 jobs take 49 s, down from 201 s. Each replicate re-uploads X (`h2d`, 0.13 s) and takes 0.74–0.83 s timed (PCA 0.43, kNN 0.03, Leiden 0.30 s). Clusters identical to the per-job run (ARI 1.0 for every seed). No growth: host RSS flat after the first replicate (±3 MB), GPU memory in use flat at 204 MB. The runner checks GPU memory growth like RSS, against the device's total.
  - *scanpy itself creeps:* RSS 778 → 898 MB over 6 replicates (+70 MB at replicate 1, then ~10 MB per replicate), so a 10 % threshold flags it. Not glibc holding freed memory (the same after `malloc_trim`), and not Python objects (the traced Python heap stays at 98 MB): native memory, #tbd[numba/LLVM code, BLAS or igraph]. #tbd[threshold: per-replicate slope against the memory cap rather than a ratio].
- The protocol must call the timed number "steady state", not just "timed". The fixed term $c$ of the scaling fit then mostly moves into the cold-start column.

= Metric definitions <metrics>

Three comparison targets: *ref* (the `scanpy` output at the same size), *lab* (the labels), and *self* (exact kNN computed by the metrics module on the method's own PCs). *P* = primary.

#table(
  columns: (auto, auto, 1fr),
  table.header([*Metric*], [*vs*], [*Definition*]),
  [Edge Jaccard *P*], [ref], [Each kNN graph as an undirected edge set (union of directed edges, no self-loops). The score is $|E_a inter E_"ref"| \/ |E_a union E_"ref"|$ over the whole graph.],
  [Neighbour Jaccard], [ref], [Per-cell Jaccard of the neighbour sets, averaged over cells; shows where the graphs differ.],
  [Recall\@15 *P*], [self], [Fraction of the exact top-15 neighbours that the method's graph contains, on #tbd[10k] seeded query cells; isolates search error from PCA error.],
  [kNN purity *P*], [lab], [Mean fraction of neighbours that share the cell's label.],
  [Subspace distance *P*], [ref], [Grassmann distance $norm(theta)_2$ over the principal angles between the top-50 subspaces; ignores sign flips and rotations among near-equal PCs.],
  [Procrustes disparity], [ref], [Residual after an orthogonal alignment onto the reference PCs.],
  [ASW, cLISI], [lab], [Label silhouette (rescaled to [0, 1]) and cell-type LISI, via `scib-metrics`.],
  [ARI *P*, NMI], [ref, lab], [Leiden clusters against the reference and against the labels.],
  [Cluster count], [ref], [Difference in the number of clusters at resolution 1.0.],
  [Run-to-run ARI, edge Jaccard], [—], [Pairwise between replicates (10 pairs per set), for same-seed and different-seed sets.],
  [Cell set (sanity)], [ref], [Output cell ids equal the input ids, in the same order. A mismatch is a contract failure.],
  [Bloat], [—], [On-disk size of the method's conda environment as built in setup (apparent size, hardlinks counted once; `env_size_mb`) and its package count (conda + pip; `env_packages`). Measured by the runner on the host (`envs` in `manifest.json`), so not reported by the module. It is what installing the method costs, not what it adds to the scoring host, where envs share a hardlinked package cache. Reported, never ranked. At 10k (2026-10-08): `scanpy` 1.1 GB (149 conda, 1 pip), `rsc` 5.9 GB (29 conda, 137 pip; mostly CUDA libraries).],
)

== Reference kNN must be exact <refknn>

For more than 4,096 cells, scanpy's `pp.neighbors` defaults to pynndescent, which is approximate. The `reference` module therefore sets `transformer="sklearn"`; otherwise the "exact" reference would itself be approximate. The timed `scanpy` method keeps the default, because that is what users run.

== Metric versioning

- `metrics` only reads `pipeline` outputs, so fixing a metric re-runs `metrics` and `report` only.
- Each metric is one column with a stable id. Each scoreboard row records the commit of the metrics module that produced it.
- After the freeze: secondary metrics may be added. Fixes to primary metrics are logged in the protocol's deviations log, and the old and new values are both reported.

= Integration and the standard pipelines <integration>

Notes of 2026-12-22, for the pilot of the standard pipelines (manuscript, Figure 1b: PCA → integration → neighbour graph → clustering). Nothing here is in the main plan yet.

== Run kinds

- *End-to-end*: one job runs every stage, each reading the output of the one before. This is what the `pipeline` stage does today (driver or fuser), without integration.
- *Split*: a method runs one stage on a fixed input, the output of the reference's previous stage. sc-brrr has no split stages yet. What they need from this side is that the reference writes every intermediate (embedding, corrected embedding, graph, clusters), which it does.
- Integration is *optional*: a pipeline may go from PCA straight to the graph. A run is compared with the reference chain that matches it (integrated or not): at 10k the two reference chains agree with each other at ARI 0.54–0.58 only, so a mixed comparison measures Harmony, not the method.

== Input: batch and coarse labels

`prep/export.py` copies obs columns from the source file (`--obs new=source,…`): `batch` (`donor_id`, 8 donors) and `label_l1` (`celltype.l1`, 8 labels) next to `label` (`celltype.l2`, 30 labels). The cells and `X` of each size are unchanged; every L2 label lies in one L1 label. #tbd[re-export 50k and 100k, publish a new dataset revision, update `revision` and the sha256 values in the plan]. Hao's donors mix easily (below), so this dataset exercises the integration step but should not set its tolerances; the manuscript's integration dataset is the BMMC CITE-seq set (12 batches).

== Reference Harmony <refharmony>

`baselines/reference.py --integrate harmony`: reference PCA (arpack, float64) → Harmony on `obs["batch"]` → exact kNN on the corrected embedding → converged Leiden. The corrected embedding is written as `{name}_corrected.tsv` (columns `corrected_dim1…`, as omni-scrna's INTG8 stage).

*Implementation.* harmonypy 2.1.0's C++ core, built in double precision. The released wheels compute in float: float64 input and the same input rounded to float32 give bit-identical output. `btraven00/harmonypy` (commit `8af8458`) is 2.1.0 plus one commit that makes the core's float type a build option (`HARMONYPY_SCALAR`, default float, bit-identical to the release; harmonypy's 120 tests pass on both builds) and exports `SCALAR_BYTES`. The reference env (`envs/reference.linux-64.lock.yml`: the scanpy lock, every pin unchanged, plus a C++ toolchain) builds it with `--config-settings cmake.define.HARMONYPY_SCALAR=double`; the reference refuses to run on a float build. Not sent upstream. Alternatives not taken: R harmony (has an official double switch, `HARMONY_SCALAR_DOUBLE`, but needs R in a Python chain) and harmonypy 0.0.10 (numpy, the 2019 algorithm; precision not checked).

*Also fixed:* the reference's PCA scores were float32 (scanpy casts them unless `dtype="float64"`; relative difference 2.6e-8).

*Measured at 10k* (8 donors, harmonypy defaults, seeds 0–2; LISI: median over cells, harmonypy's `compute_lisi`):

#table(
  columns: (auto, auto, auto),
  table.header([Embedding], [iLISI], [cLISI]),
  [Reference PCA, not integrated], [2.066], [1.109],
  [Harmony, float (released wheel)], [4.168–4.176], [1.089–1.090],
  [Harmony, double], [4.165–4.171], [1.089–1.091],
  [Harmony, float, tolerances 1e-8, up to 100 iterations], [4.159–4.162], [1.088–1.089],
)

- Same seed: identical output, with 1 or 8 cores. 0.1 s per run with defaults.
- Seeds differ: 1 % of the embedding's norm (float), 3–4 % (double), and by up to 0.008 in median iLISI. Tight tolerances don't remove this (two of three seeds hit the iteration cap, spread up to 1.6 %). The reference is a distribution over seeds, not one converged answer, and "within the reference's seed spread" with 3 seeds is a tight, noisy bar. #tbd[20 Harmony seeds, as for Leiden, when the integration metric (iLISI and cLISI against the reference) is written]. Until then the reference chain uses Harmony seed 0, so its replicates differ in Leiden's seed only.
- Double and float runs of one seed differ as much as two seeds do (the random draws differ), so they can't be compared cell by cell.

#table(
  columns: (auto, auto, auto, auto, auto),
  table.header([Reference chain, 10k, 3 Leiden seeds], [Clusters], [ARI between seeds], [ARI vs L2 labels], [ARI vs donor]),
  [Not integrated], [20–21], [0.88–0.94], [0.413], [0.131],
  [With Harmony], [18], [0.94–0.96], [0.596], [0.021],
)

== Integration in the two paths

- *Driver* (reference, entries): `compose(pca, knn, cluster, integrate=f)`. `f(embedding, adata, params)` returns the corrected embedding, or `None` for an un-integrated run; phase `integrate`.
- *Fuser* (baselines): `--stages pca=pca.py,harmony=harmony.py,knn=knn.py,cluster=cluster.py --harmony_flavor harmonypy|rapids`. `specs/types.yaml` has a fourth type, `corrected_tsv`, optional, between the embedding and the graph; the chain includes it when `--stages` names four stages, and the kNN script gets it as its `--embedding_tsv`. The stage script is ours (`baselines/harmony.py`; the fuser takes a script the module doesn't have from there): upstream has no fusable one (omni-scrna/7-integrate is R, `harmony.R`, which reads and writes its files itself; 7-integrate-py has Scanorama only). It uses the module's own `read_embeddings`/`write_embeddings`, so both sides are handed over, and each library's defaults, in float32 as released: the baselines are the tools as people run them, the reference is the double build. The batch comes from the run's input (`--data_h5ad`, obs only), read inside the timed stage. The contract check skips an optional type whose file is absent.
- Fused, omni-scrna/scanpy `9f2b818`, 10k, laptop CPU, 3 same-seed replicates: with Harmony 2.8–3.3 s per replicate (`stage:harmony` 0.16 s), 18 clusters, replicates identical, ARI against the integrated reference 0.86–0.88 (0.50–0.55 against the un-integrated one); without, 2.4 s, 20 clusters, ARI 0.91–0.97 against the un-integrated reference (0.59 against the integrated one), and the same labels as before the change. #tbd[the `rapids` flavor is written against rapids-singlecell 0.18.1's signature and has not run; plan entries, once the dataset with `batch` is published]

== Fusing: what it keeps, and its limits

- *Intermediates are still written*, every one, for every replicate: the contract check and the quality checks read them. Fusing moves the write to after the timed replicate and removes the write-then-parse round trip and the per-stage process start. At 10k (scanpy): PCA's write inside the stage 0.00 s, the deferred write 0.04 s.
- *Memory.* A stage's input is alive while the stage runs anyway. What deferral adds is the embedding (and loadings) held through the clustering stage, and the graph between the end of clustering and the write. Estimates, not measured (50 float64 components; k = 15, two sparse matrices): embedding 40 MB and graph about 55 MB at 100k; 200 and 270 MB at 500k; 4 and 5.4 GB at 10M. Under the 6 GB cap this is about 3 % at 500k. The driver holds its result the same way. #tbd[at the million-cell sizes: write each intermediate once its consumer has read it, in its own `write` phase inside the replicate, then free it; the ranked time must then subtract those phases]
- *Precision.* The next stage gets the in-memory object, not the value after a round trip through text; a module that writes fewer digits than it computes gives its downstream stage slightly different input fused and split.
- *One runtime per fused chain* (decided 2026-12-22). The handoff is in-process, so a chain is all Python, or all R through a fuser written in R (source each script, fake its command line, wrap its reader and writer functions; the same rule applies: a script that reads or writes its files itself can't be handed over). No mixed runtimes (rpy2 and the like): two BLAS and OpenMP runtimes in one process, and one env holding both stacks. Languages mix in split runs only, through files. A compiled command-line tool can't be fused unless it ships as a library.
- *No transport server.* In a fused run nothing is left to save between stages. Between processes the cost is the text format, not the disk: a binary format (Arrow, `.npy`) on an in-memory filesystem keeps the "read a path, write a path" contract with no service to run. Any server would have to be a local socket (jobs have no network) inside the job's cgroup (otherwise its memory and CPU leave the accounting). #tbd[measure the TSV handoff at 100k and 1M before building anything]

= Exploratory analyses in detail

== Leiden resolution sensitivity

On #tbd[the 50k size], each method also runs at resolutions #tbd[0.25, 0.5, 1, 2, 4], untimed, reusing its own kNN graph. Reported: the cluster count as a function of resolution, and the best ARI over the grid next to the ARI at 1.0. The gap separates resolution calibration from graph quality. The resolution is not tuned for scoring, because tuning would measure how well a method's default is calibrated, and challenge entries could game it.

== Scaling slopes across profiles

Fit $log t = log a + b log n$ per (method, step, profile) and compare the slopes $b$, not the intercepts $a$, which carry the hardware. Expected slopes: exact kNN ≈ 2, approximate kNN ≈ 1 to 1.2, PCA and Leiden ≈ 1. If the same algorithm shows a different slope on different hardware, that points to a regime change (spill, paging, transfer-bound). GPU curves are fitted as $t = c + a n^b$ to absorb the fixed overhead. This needs ≥ 5 sizes over ≥ 2 decades of $n$, i.e. the Phase 1 atlas.

== Planned figures

+ Walltime against cell count (log-log), one line per method, with failures marked
+ Stacked per-step walltime at the largest common size, with transfer as its own segment
+ Fidelity against walltime, with the Pareto front highlighted
+ Peak RSS and VRAM against cell count, with the budget line drawn
