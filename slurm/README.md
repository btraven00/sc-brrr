# Cluster jobs (SLURM)

Runs of the pipeline stage and their scoring on the lab cluster, outside `ob` and the podman runner.
They exist for paths the plan does not have yet (Harmony between PCA and kNN). The goal is to retire
them: see "Into the runner" below.

Submit from a checkout on the login node (`mkdir -p logs` once):

| Job | What it does | Needs |
| --- | --- | --- |
| `sbatch slurm/rsc-harmony.sbatch` | rapids-singlecell PCA -> Harmony -> kNN -> Leiden, fused; the plan's two arms (6 same-seed replicates, 5 seeds) | 1 GPU, 8 cores, 16 GB; ~2 min for 10k, 50k and 100k on an L4 once the env exists |
| `sbatch slurm/scanpy.sbatch` | the plan's CPU baseline (scanpy, fused), same two arms; for another machine, e.g. the Intel node: `WORK=~/sc-brrr-work-intel sbatch -p bigmem slurm/scanpy.sbatch`, then `score.sbatch` with the same `WORK` | 8 cores, 16 GB, no GPU |
| `ENVSUFFIX=-mkl WORK=~/sc-brrr-work-intel-mkl sbatch ...` | any job above with the MKL variant of its envs (`envs/*-mkl.linux-64.lock.yml`, made by `envs/mkl.sh`: same pins, BLAS provider and OpenMP runtime switched) | as the job |
| `sbatch slurm/score.sbatch` | the exact reference each run is judged against, then `ari`, `primary` and `secondary` over every run of a size | 16 cores, 48 GB, no GPU |

Both take `SIZES` (default `10k 50k 100k`; any file label of the dataset, e.g. `15k_s1`) and `WORK`
(default `~/sc-brrr-work`). Envs (the plan's locks, built with micromamba) and dataset files (checked
against the pinned revision's SHA256SUMS) are created on first use and reused: `slurm/lib.sh`.

## Layout under `$WORK`

```
data/hao2021_<size>.h5ad                      the published inputs
envs/<rapids|reference|scanpy>/               conda envs
out/<method>/<size>/<arm>/                    a run: <method>_{embedding,corrected,clusters}.tsv,
                                              <method>_neighbors.h5, rep<r>/, parameters.json, obkit-events.jsonl
score/data/hao2021_<size>/.h/pipeline/...     an ob-shaped view of the runs (symlinks) plus the references
score/metrics/hao2021_<size>/<module>/<module>_metrics.jsonl    the records (specs/README.md)
```

`score.sbatch` scores every `out/<method>/<size>/<arm>/` it finds, so a new method only has to write
that directory (with `parameters.json`: at least `seed_stride`, and `replicates`).

## What a run is compared with

- A run with `<method>_corrected.tsv` is integrated: its reference is `baselines/reference.py
  --integrate harmony` (Harmony's C++ core in double precision, Harmony seed 0). Other runs get the
  plain reference. Both use the plan's parameters: 20 Leiden seeds (100-119) on one exact graph.
- A reference is computed once per size and kept; delete its directory to recompute it.

## Limits

- No 6 GB memory cap, no cgroup measurements, no manifest: timings are not comparable with scored
  entries, and `collect.py` has no run metadata to attach.
- One Harmony seed for the integrated reference. Harmony's own seed-to-seed spread (NVI ~0.14 at 10k)
  is larger than Leiden's, so `nvi_ref` of an integrated run should be read against that, not zero.

## Into the runner

For the runner service to do this, the plan needs what these jobs hard-code:

1. `benchmark.yaml`: a `reference_harmony` module (entrypoint `reference`, `integrate: harmony`, env
   `envs/reference.linux-64.lock.yml`) and `rsc_harmony` / `scanpy_harmony` modules (entrypoint `fuse`
   with the four-stage `stages`), pinned to a pushed commit of this repo.
2. `score.py`: `BASELINES` entries for the two Harmony baselines, and the reference pick per chain
   (it picks `reference` only).
3. A runner host with podman and a GPU. The SLURM node is not one: jobs there run as batch steps,
   without the runner's containers and limits.
