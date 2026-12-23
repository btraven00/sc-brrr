#!/bin/bash
# rapids-singlecell with Harmony between PCA and kNN (baselines/harmony.py --flavor rapids), fused,
# at 10k, 50k and 100k: the plan's two rsc arms (6 same-seed replicates, 5 seeds) plus the Harmony stage.
# Submit from the sc-brrr checkout on wimbledon:   mkdir -p logs && sbatch slurm/rsc-harmony.sbatch
# Outputs: $WORK/out/rsc_harmony/<size>/<same|seeds>/ (rep<r>/, obkit-events.jsonl, denet.jsonl).
# ponytail: outside ob and the podman runner, so no 6 GB cgroup cap and no manifest; the reference
# with Harmony and the metrics run elsewhere (CPU). Move into benchmark.yaml once this path has run.
#SBATCH -J rsc-harmony
#SBATCH --gres=gpu:1
#SBATCH -c 8
#SBATCH --mem=16G
#SBATCH -t 02:00:00
#SBATCH -o logs/%x-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:-.}"
W=${WORK:-$HOME/sc-brrr-work}
REV=786bc6aa71139c7a24edbe01b0c3cf5b4be67202   # benchmark.yaml's dataset revision and hashes
declare -A SHA=([10k]=b23a2137bf6bea928dfc8e6e25c3c9dd05ed849c78ad1ed7d2c717bc3ade9ed8
                [50k]=63860300ecca78e781113cc97e6e3f33f27ae56424759354b86cb43d0c6c76a2
                [100k]=cbaf7e100968657b08384beccbd6a5e7d5b6327181a85c09c32fc817334ed754)
mkdir -p "$W"/{bin,data,out}

# the plan's rapids env, from its lock (once)
[ -x "$W/bin/micromamba" ] || curl -fsSL https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C "$W" bin/micromamba
[ -x "$W/envs/rapids/bin/python" ] || "$W/bin/micromamba" create -y -q -r "$W/mamba" -p "$W/envs/rapids" -f envs/rapids.linux-64.lock.yml
export PATH="$W/envs/rapids/bin:$PATH"
export OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8 MKL_NUM_THREADS=8
nvidia-smi --query-gpu=name,memory.used,memory.total,driver_version --format=csv,noheader || echo "nvidia-smi failed (going on: the run itself will tell)"

for size in ${SIZES:-10k 50k 100k}; do
  f=$W/data/hao2021_$size.h5ad
  [ -f "$f" ] || curl -fsSL -o "$f" "https://huggingface.co/datasets/btraven/sc-brrr-hao2021/resolve/$REV/hao2021_$size.h5ad"
  echo "${SHA[$size]}  $f" | sha256sum -c -
  for arm in "same 0 6 0" "seeds 1 5 1"; do   # name, seed, replicates, seed stride (benchmark.yaml: rsc)
    read -r name seed reps stride <<<"$arm"
    brrr/fuse.sh --data_h5ad "$f" --output_dir "$W/out/rsc_harmony/$size/$name" --name rsc_harmony \
      --module https://github.com/omni-scrna/rapids-singlecell@ee6c825c30158968dc255b34f9723e6ac081823f \
      --stages pca=pca.py,harmony=harmony.py,knn=knn.py,cluster=cluster_graph.py \
      --warmup_cells 10000000 --unseeded pca \
      --pca_solver covariance-eigh --pca_n_components 50 --pca_dtype float64 \
      --harmony_flavor rapids \
      --knn_n_neighbors 15 --knn_flavor rapids \
      --cluster_flavor leiden --cluster_resolution 1.0 \
      --random_seed "$seed" --replicates "$reps" --seed_stride "$stride"
  done
done
