# Hardware calibration (notes)

How much do the metrics move when only the machine or the linear algebra library changes? The
benchmark will be scored on more than one host, so this is the noise floor a real difference has
to clear. Started 2026-12-25; a small experiment, not a result yet.

## Arms

Same code, same inputs (dataset revision `786bc6a`, 10k and 50k), same seeds; each arm computes
its own reference and is scored against it (`slurm/scanpy.sbatch`, then `slurm/score.sbatch`).

- **AMD, OpenBLAS**: EPYC 7763 (the runner's host; AVX2, no AVX-512). The plan's environments as
  they are.
- **Intel, OpenBLAS**: Xeon Gold 6130 (AVX-512). Same environments.
- **Intel, MKL**: same machine, the `-mkl` environments (`envs/*-mkl.linux-64.lock.yml`, made by
  `envs/mkl.sh`): every pin unchanged except the BLAS/LAPACK provider (OpenBLAS 0.3.34 -> MKL
  2026.1) and, because conda-forge's MKL requires it, the OpenMP runtime (libgomp -> libomp). A
  difference in this arm is therefore "MKL and its OpenMP runtime", not MKL alone.

Not run: MKL on AMD, which would separate the library from the CPU. Only the CPU baseline
(scanpy) and the reference are covered; the Intel machine has no GPU.

## Results so far

Intel, OpenBLAS, scanpy against its own reference (mean over replicates):

| | 10k | 50k |
|---|---|---|
| PCA error | 1e-13 | 1e-13 to 2e-13 |
| kNN recall at 15 | 0.994 | 0.984 |
| ARI vs reference, same seed / 5 seeds | 0.944 / 0.937 | 0.919 / 0.903 |
| reference, ARI between its own seeds | 0.934 | 0.925 |
| same-seed reruns identical | yes | yes |

Intel, MKL: environments built and checked (numpy reports MKL 2026.1); runs submitted, results
to be added here.

AMD, OpenBLAS: to be taken from the runner's scanpy baseline on the same plan.

## Reading it

Report per metric the largest difference between arms next to the metric's own seed-to-seed
spread. A metric whose cross-hardware difference is inside that spread needs no per-host
handling; one that is outside (PCA error is the candidate, being at machine precision) needs a
tolerance stated in the protocol.
