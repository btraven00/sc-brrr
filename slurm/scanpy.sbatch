#!/bin/bash
# The plan's CPU baseline (benchmark.yaml: scanpy; PCA arpack -> kNN pynndescent -> Leiden igraph),
# fused, with its two arms (6 same-seed replicates, 5 seeds). No GPU: runs on any node, e.g. the
# Intel one, to compare metric values across CPUs. See slurm/README.md.
#   sbatch slurm/scanpy.sbatch                                   # 10k 50k 100k
#   WORK=~/sc-brrr-work-intel SIZES="10k 50k" sbatch -p bigmem slurm/scanpy.sbatch
# A WORK per machine keeps its runs, its reference and its scores apart ($HOME is shared).
# Outputs: $WORK/out/scanpy/<size>/<same|seeds>/, scored by slurm/score.sbatch with the same WORK.
# ponytail: outside ob and the podman runner, like rsc-harmony.sbatch: no 6 GB cap, no manifest.
#SBATCH -J scanpy-baseline
#SBATCH -c 8
#SBATCH --mem=16G
#SBATCH -t 04:00:00
#SBATCH -o logs/%x-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:-.}"
. slurm/lib.sh
mkenv scanpy
export PATH="$W/envs/scanpy/bin:$PATH"
export OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8 MKL_NUM_THREADS=8
grep -m1 'model name' /proc/cpuinfo   # the CPU, not the hostname

for size in ${SIZES:-10k 50k 100k}; do
  fetch "$size"
  for arm in "same 0 6 0" "seeds 1 5 1"; do   # name, seed, replicates, seed stride (benchmark.yaml: scanpy)
    read -r name seed reps stride <<<"$arm"
    out=$W/out/scanpy/$size/$name
    brrr/fuse.sh --data_h5ad "$W/data/hao2021_$size.h5ad" --output_dir "$out" --name scanpy \
      --module https://github.com/omni-scrna/scanpy@9f2b818448a47a48dd7855d8fb4b77bc830ee9d4 \
      --stages pca=pca.py,knn=knn.py,cluster=cluster.py \
      --warmup_cells 10000000 \
      --pca_solver arpack --pca_n_components 50 --pca_dtype float64 --pca_dense False --pca_blas_threads 0 \
      --knn_n_neighbors 15 --knn_flavor umap \
      --cluster_resolution 1.0 --cluster_flavor igraph --cluster_partition_type RBConfiguration \
      --random_seed "$seed" --replicates "$reps" --seed_stride "$stride"
    echo "{\"pca_n_components\": 50, \"knn_n_neighbors\": 15, \"cluster_resolution\": 1.0, \"random_seed\": $seed, \"replicates\": $reps, \"seed_stride\": $stride}" >"$out/parameters.json"
  done
done
