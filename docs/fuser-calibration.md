# Fuser calibration: fused stages against one plain script

Does running a module's stage scripts through the fuser cost time, compared with calling the library
directly? `slurm/e2e.py` makes the same library calls with the same parameters and seeds as the fused
module, as one script on one AnnData, and is timed over the same span (reading the matrix to labels).

```bash
python slurm/e2e.py scanpy INPUT.h5ad OUT_E2E 3                 # seeds 0, 1, 2 after one untimed warm-up
brrr/fuse.sh ... --output_dir OUT_FUSED --name scanpy \
    --warmup_cells 10000000 --random_seed 0 --replicates 3 --seed_stride 1
python slurm/e2e.py compare OUT_E2E OUT_FUSED scanpy            # seconds per step, labels equal?
```

Both need the module's environment, `PYTHONPATH=brrr` for the first, and the same thread count and
cores. Run them one after the other, not side by side.

## scanpy, 10k cells

Intel Xeon Gold 6130, 8 threads, OpenBLAS; 2026-12-25, two alternating rounds,
3 replicates each; medians in seconds.

| step | plain, round 1 / 2 | fused, round 1 / 2 | difference |
|---|---|---|---|
| PCA (with load) | 4.04 / 4.04 | 4.19 / 4.19 | +0.15 / +0.15 |
| kNN | 1.54 / 1.54 | 1.61 / 1.57 | +0.07 / +0.03 |
| Leiden | 0.25 / 0.25 | 0.29 / 0.28 | +0.04 / +0.03 |
| replicate | 5.82 / 5.82 | 6.16 / 6.04 | +0.34 / +0.22 (4 to 6 %) |

Labels are identical in all six replicates.

The difference is the fuser plus what the module's scripts do besides the library calls (argument
parsing, wrapping and converting objects between stages); this comparison does not separate the two.
The fused run is also sampled by denet, the plain one is not. Another job was running on other cores
of the node. Not measured: other sizes, so whether the difference grows with the number of cells.

## rapids-singlecell

Not run yet (`slurm/e2e.py rapids`, untested). A larger difference is expected there: the fused stages
move their objects to the host and back at each boundary, the plain script keeps them on the GPU.
