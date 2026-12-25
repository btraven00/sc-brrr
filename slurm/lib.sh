# Sourced by the slurm/*.sbatch jobs: the work dir, the plan's conda envs and the published dataset.
# Everything is created once under $W and reused by later jobs.
W=${WORK:-$HOME/sc-brrr-work}
REV=786bc6aa71139c7a24edbe01b0c3cf5b4be67202   # benchmark.yaml's dataset revision
HF=https://huggingface.co/datasets/btraven/sc-brrr-hao2021/resolve/$REV
mkdir -p "$W"/{bin,data,out,envs}

# mkenv NAME: $W/envs/NAME from envs/NAME.linux-64.lock.yml (the plan's lock), on first use
# ENVSUFFIX=-mkl takes envs/NAME-mkl.linux-64.lock.yml instead (envs/mkl.sh): use it with a WORK of its own.
mkenv() {
  [ -x "$W/bin/micromamba" ] || { curl -fsSL -o "$W/bin/micromamba" https://github.com/mamba-org/micromamba-releases/releases/latest/download/micromamba-linux-64 && chmod +x "$W/bin/micromamba"; }   # the plain binary: the .tar.bz2 needs bzip2, which not every node has
  [ -x "$W/envs/$1/bin/python" ] || "$W/bin/micromamba" create -y -q -r "$W/mamba" -p "$W/envs/$1" -f "envs/$1${ENVSUFFIX:-}.linux-64.lock.yml"
}

# fetch SIZE: $W/data/hao2021_SIZE.h5ad, downloaded on first use, checked against the revision's SHA256SUMS.
# SIZE is the file's label: 10k, 50k, 100k, or a seeded one such as 15k_s1.
fetch() {
  [ -f "$W/data/SHA256SUMS.$REV" ] || curl -fsSL -o "$W/data/SHA256SUMS.$REV" "$HF/SHA256SUMS"
  [ -f "$W/data/hao2021_$1.h5ad" ] || curl -fsSL -o "$W/data/hao2021_$1.h5ad" "$HF/hao2021_$1.h5ad"
  (cd "$W/data" && grep "  hao2021_$1.h5ad\$" "SHA256SUMS.$REV" | sha256sum -c - >&2)
}
