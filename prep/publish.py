#!/usr/bin/env python3
"""The prep plan's EXPORT outputs -> a new revision of the published input (Hugging Face dataset).

    python prep/publish.py --out prep/out --stage DIR [--upload]

Finds every EXPORT file under --out, names it by its requested size and seed (10000, 0 ->
hao2021_10k_s0.h5ad) and checks it against the same file at --base, the revision the plan pins: same
cells in the same order, same X, genes, labels and uns. A new revision may only add obs columns;
anything else stops here, because every result so far was scored on the published X. The first
revisions had seed 0 only, as hao2021_10k.h5ad: those names stay in the dataset, and the seed 0 file
of each must be that file. A file --base doesn't have is checked against the largest one it has
(--anchor) on the cells the two share, which must carry the published X, genes and obs; within
seed 0 the sizes are nested, so there the smaller file's cells must all be shared. --x-atol admits a rebuild on
other package versions: X may then differ by that much, on the same nonzero pattern. Writes the files, SHA256SUMS and
the dataset card (hashes, --card-note lines and --card-replace pins updated) to --stage; --upload commits that
directory to the dataset (token: HF_TOKEN or a login) and prints the new revision.
"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

import anndata as ad
from huggingface_hub import HfApi, hf_hub_download

REPO = "btraven/sc-brrr-hao2021"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def same_but_obs(new, old, x_atol=0.0, uns=True):
    """Why new is not old plus obs columns (X within x_atol), or None."""
    if list(new.obs_names) != list(old.obs_names):
        return "cells (or their order) differ"
    if list(new.var_names) != list(old.var_names):
        return "genes differ"
    if new.X.shape != old.X.shape or new.X.dtype != old.X.dtype or (new.X != 0).nnz != (old.X != 0).nnz or ((new.X != 0) != (old.X != 0)).nnz:
        return "X differs in shape, dtype or nonzero pattern"
    if (worst := float(abs(new.X - old.X).max())) > x_atol:
        return f"X differs by up to {worst:g} (--x-atol {x_atol:g})"
    if not set(old.obs.columns) <= set(new.obs.columns):
        return f"obs lost {set(old.obs.columns) - set(new.obs.columns)}"
    if not (new.obs[old.obs.columns].astype(str) == old.obs.astype(str)).all().all():
        return "obs values differ"
    if uns and json.dumps(dict(new.uns), sort_keys=True, default=str) != json.dumps(dict(old.uns), sort_keys=True, default=str):
        return "uns differs"
    return None


def shared_cells(new, anchor, x_atol=0.0, nested=True):
    """Why new and a published file disagree on the cells they share (nested: all of the smaller one's), or None."""
    shared = anchor.obs_names[anchor.obs_names.isin(new.obs_names)]
    if len(shared) < (min(new.n_obs, anchor.n_obs) if nested else 1):
        return "not nested with the published sizes" if nested else "no cell shared with the published file"
    return same_but_obs(new[shared], anchor[shared], x_atol, uns=False)  # uns holds the size and seed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True, help="the prep plan's output dir")
    p.add_argument("--stage", type=Path, required=True, help="where the revision's files are put together")
    p.add_argument("--base", default="786bc6aa71139c7a24edbe01b0c3cf5b4be67202", help="the published revision to compare with")
    p.add_argument("--card-note", action="append", default=[], help="a line for the card's Contents list, after obs[\"label_cl\"]")
    p.add_argument("--card-replace", action="append", default=[], help="OLD=NEW in the card (e.g. a module pin)")
    p.add_argument("--anchor", default="hao2021_100k.h5ad", help="the published size that new sizes are checked against")
    p.add_argument("--x-atol", type=float, default=0.0, help="largest admitted |X - published X| (default: identical)")
    p.add_argument("--message", default="sizes between 10k and 150k, seeds 0 to 2 (hao2021_<size>_s<seed>.h5ad); the first files are unchanged")
    p.add_argument("--upload", action="store_true")
    a = p.parse_args()

    a.stage.mkdir(parents=True, exist_ok=True)
    card = Path(hf_hub_download(REPO, "README.md", repo_type="dataset", revision=a.base)).read_text()
    sums, rows = {}, {}
    published = set(HfApi().list_repo_files(REPO, repo_type="dataset", revision=a.base))
    for f in sorted(a.out.glob("**/EXPORT/*/.*/*.h5ad")):
        n = json.loads((f.parent / "parameters.json").read_text())["n_cells"]
        if not int(n):
            continue  # the whole filtered dataset: built, never published
        seed = int(json.loads((f.parent / "parameters.json").read_text())["random_seed"])
        name, first = f"hao2021_{int(n) // 1000}k_s{seed}.h5ad", f"hao2021_{int(n) // 1000}k.h5ad"  # first: its name before seeds
        was = name if name in published else first if seed == 0 and first in published else None
        new = ad.read_h5ad(f)
        old_path = hf_hub_download(REPO, was or a.anchor, repo_type="dataset", revision=a.base)
        old = ad.read_h5ad(old_path)
        if why := same_but_obs(new, old, a.x_atol) if was else shared_cells(new, old, a.x_atol, nested=seed == 0):
            raise SystemExit(f"{name}: {why}: not publishing")
        shutil.copy(f, a.stage / name)
        sums[name] = sha256(a.stage / name)
        if was == first:
            sums[first] = sha256(old_path)  # stays in the dataset as it is: listed, not uploaded again
        rows[seed, int(n)] = f"| `{name}` | {new.n_obs:,} | {new.n_vars:,} | {new.uns['n_clusters_true']} | `{sums[name]}` |"
        print(f"{name}: {new.n_obs} cells, {'same as ' + was if was else 'new, checked on the cells shared with ' + a.anchor} at {a.base[:7]}, sha256 {sums[name]}")
    if missing := {f for f in published if f.endswith(".h5ad")} - set(sums):
        raise SystemExit(f"published files not under {a.out}: {sorted(missing)}")
    table = [line for line in card.splitlines() if line.startswith("| `hao2021_")]
    card = card.replace("\n".join(table), "\n".join(rows[k] for k in sorted(rows)))  # one row per file, by seed and size
    anchor = next(line for line in card.splitlines() if line.startswith('- `obs["label_cl"]`'))
    for old, new in (r.split("=", 1) for r in a.card_replace):
        if old not in card:
            raise SystemExit(f"--card-replace: {old!r} is not in the card")
        card = card.replace(old, new)
    if a.card_note:
        card = card.replace(anchor, "\n".join([anchor] + a.card_note))
    (a.stage / "README.md").write_text(card)
    (a.stage / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(sums.items())))

    if a.upload:
        info = HfApi().upload_folder(repo_id=REPO, repo_type="dataset", folder_path=a.stage, allow_patterns=[*sums, "README.md", "SHA256SUMS"],
                                     commit_message=a.message)
        print(f"revision {info.oid}")
        (a.stage / "REVISION").write_text(info.oid + "\n")


if __name__ == "__main__":
    main()
