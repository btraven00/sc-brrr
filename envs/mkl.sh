#!/bin/bash
# envs/NAME-mkl.linux-64.lock.yml from envs/NAME.linux-64.lock.yml: the same pins with the BLAS/LAPACK
# provider switched from OpenBLAS to Intel MKL, and whatever MKL pulls in. Everything else, the pip
# section included, is the original's, so the two envs differ in the linear algebra library only.
#   envs/mkl.sh NAME MICROMAMBA SCRATCH_PREFIX     # e.g. envs/mkl.sh scanpy ~/w/bin/micromamba /tmp/scanpy-mkl
# It solves and installs the env once at SCRATCH_PREFIX (the solve is what picks MKL's builds).
set -euo pipefail
n=$1 mm=$2 p=$3
src=envs/$n.linux-64.lock.yml
# conda-forge's MKL needs LLVM's OpenMP runtime (_openmp_mutex *_llvm), so that pin is freed as well:
# the MKL env also runs OpenMP code (numba, scikit-learn) on libomp instead of libgomp.
sed -E '/::libopenblas=/d; s/(::lib(blas|cblas|lapack)=[^=]+)=.*_openblas$/\1=*mkl/; s/(::_openmp_mutex=[^=]+)=.*/\1=*_llvm/' "$src" >"$p.yml"
"$mm" create -y -q -r "$p.root" -p "$p" -f "$p.yml" >&2
{
  echo "# $src with the BLAS/LAPACK provider switched to Intel MKL (envs/mkl.sh, solved $(date +%F), linux-64):"
  echo "# every other pin and the pip section are that file's. Do not edit by hand."
  sed -n '/^name:/,/^dependencies:/p' "$src" | sed "s/^name: .*/name: $n-mkl/"
  "$mm" list -p "$p" --json | python3 -c '
import json, sys
d = json.load(sys.stdin)
for q in sorted(d["packages"] if isinstance(d, dict) else d, key=lambda q: q["name"]):   # micromamba 2 wraps the list
    if q["channel"] == "pypi": continue
    u = q["base_url"].rstrip("/")
    # conda reads a URL prefix of another host as a channel name on anaconda.org: bare spec there
    print("- " + (u + "::" if "conda.anaconda.org" in u else "") + "{name}={version}={build_string}".format(**q))'
  sed -n '/^- pip:/,$p' "$src"
} >"envs/$n-mkl.linux-64.lock.yml"
diff <(grep -c . "$src") <(grep -c . "envs/$n-mkl.linux-64.lock.yml") >&2 || true
