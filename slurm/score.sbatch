#!/bin/bash
# Score pipeline runs made outside ob (slurm/rsc-harmony.sbatch, or anything that writes the same
# files): per size, the exact reference each run is judged against, then the plan's three metric
# modules (ari, primary, secondary) over every run of that size. CPU only. See slurm/README.md.
#   sbatch slurm/score.sbatch                    # 10k 50k 100k
#   SIZES="50k" sbatch slurm/score.sbatch
#
# In:   $WORK/out/<method>/<size>/<arm>/        a run: <method>_clusters.tsv, rep<r>/, parameters.json
# Out:  $WORK/score/data/hao2021_<size>/.h/pipeline/reference[_harmony]/.p/     the reference (kept, reused)
#       $WORK/score/metrics/hao2021_<size>/<ari|primary|secondary>/*_metrics.jsonl   records: specs/README.md
#
# The reference: baselines/reference.py with the plan's parameters (20 Leiden seeds, 100-119). Runs
# with a <method>_corrected.tsv are integrated and get the reference with Harmony (double precision,
# Harmony seed 0); the others get the plain one. Each is computed only if some run of the size needs it.
# $WORK/score/data mirrors an ob output tree with symlinks, because the metric scripts find a run's
# input and its group through that layout (data/<dataset>/.<hash>/pipeline/<module>/.<params>).
# ponytail: one Harmony seed for the integrated reference; its seed-to-seed floor needs more (the
# 10k pilot used five).
#SBATCH -J scbrr-score
#SBATCH -c 16
#SBATCH --mem=48G
#SBATCH -t 08:00:00
#SBATCH -o logs/%x-%j.log
set -euo pipefail
shopt -s nullglob
cd "${SLURM_SUBMIT_DIR:-.}"
. slurm/lib.sh
mkenv reference   # scanpy's env + Harmony's C++ core built in double
mkenv scanpy      # the metric modules' env in benchmark.yaml (scbrr-metrics)
export OMP_NUM_THREADS=${SLURM_CPUS_PER_TASK:-16}
export OPENBLAS_NUM_THREADS=$OMP_NUM_THREADS MKL_NUM_THREADS=$OMP_NUM_THREADS

for size in ${SIZES:-10k 50k 100k}; do
  fetch "$size"
  rel=data/hao2021_$size/.h/pipeline
  P=$W/score/$rel
  mkdir -p "$P"
  ln -sfn "$W/data/hao2021_$size.h5ad" "$W/score/data/hao2021_$size/.h/hao2021_$size.h5ad"

  # the runs of this size, linked in as pipeline/<method>/.<arm>
  members=() files=() need=()
  for d in "$W"/out/*/"$size"/*/; do
    arm=$(basename "$d") method=$(basename "$(dirname "$(dirname "$d")")")
    [ -f "$d/${method}_clusters.tsv" ] || { echo "skip $d: no ${method}_clusters.tsv" >&2; continue; }
    [ -f "$d/parameters.json" ] || { echo "$d: no parameters.json (the run's parameters, as ob writes them)" >&2; exit 1; }
    mkdir -p "$P/$method"; ln -sfn "${d%/}" "$P/$method/.$arm"
    members+=("{\"dir\": \"$rel/$method/.$arm\", \"module\": \"$method\"}")
    files+=("$P/$method/.$arm/${method}_clusters.tsv")
    [ -f "$d/${method}_corrected.tsv" ] && need+=(reference_harmony) || need+=(reference)
  done
  [ ${#files[@]} -gt 0 ] || { echo "no runs of size $size under $W/out" >&2; continue; }

  # the references those runs need
  for ref in $(printf '%s\n' "${need[@]}" | sort -u); do
    R=$P/$ref/.p
    if [ ! -f "$R/reference_clusters.tsv" ]; then
      integrate=(); [ "$ref" = reference_harmony ] && integrate=(--integrate harmony --harmony_seed 0)
      PATH="$W/envs/reference/bin:$PATH" baselines/reference.sh --data_h5ad "$W/data/hao2021_$size.h5ad" \
        --output_dir "$R" --name reference --random_seed 100 --n_components 50 --n_neighbors 15 \
        --resolution 1.0 --replicates 20 --seed_stride 1 "${integrate[@]}"
      echo '{"random_seed": 100, "n_components": 50, "n_neighbors": 15, "resolution": 1.0, "replicates": 20, "seed_stride": 1}' >"$R/parameters.json"
    fi
    members+=("{\"dir\": \"$rel/$ref/.p\", \"module\": \"$ref\"}")
    files+=("$R/reference_clusters.tsv")
  done

  # the plan's metric modules over the group
  for m in ari primary secondary; do
    M=$W/score/metrics/hao2021_$size/$m
    mkdir -p "$M"
    (IFS=,; echo "{\"members\": [${members[*]}]}") >"$M/lineage.json"
    case $m in ari) cmd=(metrics/ari.py) ;; *) cmd=(metrics/scbrr.py --tier "$m") ;; esac
    echo "== $size $m: ${#files[@]} members" >&2
    "$W/envs/scanpy/bin/python" "${cmd[@]}" --output_dir "$M" --name "$m" --clusters_tsv "${files[@]}"
  done
done
