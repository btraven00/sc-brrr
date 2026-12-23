#!/bin/bash
# rapids-singlecell with Harmony between PCA and kNN (baselines/harmony.py --flavor rapids), fused:
# the plan's two rsc arms (6 same-seed replicates, 5 seeds) plus the Harmony stage. See slurm/README.md.
#   sbatch slurm/rsc-harmony.sbatch                       # 10k 50k 100k
#   SIZES="15k_s0 15k_s1" sbatch slurm/rsc-harmony.sbatch
# Outputs: $WORK/out/rsc_harmony/<size>/<same|seeds>/ (rep<r>/, obkit-events.jsonl, denet.jsonl).
# ponytail: outside ob and the podman runner, so no 6 GB cgroup cap and no manifest. Move into
# benchmark.yaml once the plan has the integrated reference.
#SBATCH -J rsc-harmony
#SBATCH --gres=gpu:1
#SBATCH -c 8
#SBATCH --mem=16G
#SBATCH -t 02:00:00
#SBATCH -o logs/%x-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:-.}"
. slurm/lib.sh
mkenv rapids
export PATH="$W/envs/rapids/bin:$PATH"
export OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8 MKL_NUM_THREADS=8
nvidia-smi --query-gpu=name,memory.used,memory.total,driver_version --format=csv,noheader || echo "nvidia-smi failed (going on: the run itself will tell)"

for size in ${SIZES:-10k 50k 100k}; do
  fetch "$size"
  for arm in "same 0 6 0" "seeds 1 5 1"; do   # name, seed, replicates, seed stride (benchmark.yaml: rsc)
    read -r name seed reps stride <<<"$arm"
    out=$W/out/rsc_harmony/$size/$name
    brrr/fuse.sh --data_h5ad "$W/data/hao2021_$size.h5ad" --output_dir "$out" --name rsc_harmony \
      --module https://github.com/omni-scrna/rapids-singlecell@ee6c825c30158968dc255b34f9723e6ac081823f \
      --stages pca=pca.py,harmony=harmony.py,knn=knn.py,cluster=cluster_graph.py \
      --warmup_cells 10000000 --unseeded pca \
      --pca_solver covariance-eigh --pca_n_components 50 --pca_dtype float64 \
      --harmony_flavor rapids \
      --knn_n_neighbors 15 --knn_flavor rapids \
      --cluster_flavor leiden --cluster_resolution 1.0 \
      --random_seed "$seed" --replicates "$reps" --seed_stride "$stride"
    # what ob writes next to a run's outputs; slurm/score.sbatch and the metrics read it
    echo "{\"pca_n_components\": 50, \"knn_n_neighbors\": 15, \"cluster_resolution\": 1.0, \"random_seed\": $seed, \"replicates\": $reps, \"seed_stride\": $stride}" >"$out/parameters.json"
  done
done
