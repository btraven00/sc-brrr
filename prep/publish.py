#!/usr/bin/env python3
"""The prep plan's EXPORT outputs -> a new revision of the published input (Hugging Face dataset).

    python prep/publish.py --out prep/out --stage DIR [--upload]

Finds every EXPORT file under --out, names it by its requested size (10000 -> hao2021_10k.h5ad)
and checks it against the same file at --base, the revision the plan pins: same cells in the same
order, same X, genes, labels and uns. A new revision may only add obs columns; anything else stops
here, because every result so far was scored on the published X. --x-atol admits a rebuild on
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


def same_but_obs(new, old, x_atol=0.0):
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
    if json.dumps(dict(new.uns), sort_keys=True, default=str) != json.dumps(dict(old.uns), sort_keys=True, default=str):
        return "uns differs"
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True, help="the prep plan's output dir")
    p.add_argument("--stage", type=Path, required=True, help="where the revision's files are put together")
    p.add_argument("--base", default="a61cd45f32445b9a84b6e003d64e463712fbf5af", help="the published revision to compare with")
    p.add_argument("--card-note", action="append", default=[], help="a line for the card's Contents list, after obs[\"label_cl\"]")
    p.add_argument("--card-replace", action="append", default=[], help="OLD=NEW in the card (e.g. a module pin)")
    p.add_argument("--x-atol", type=float, default=0.0, help="largest admitted |X - published X| (default: identical)")
    p.add_argument("--upload", action="store_true")
    a = p.parse_args()

    a.stage.mkdir(parents=True, exist_ok=True)
    card = Path(hf_hub_download(REPO, "README.md", repo_type="dataset", revision=a.base)).read_text()
    sums = {}
    for f in sorted(a.out.glob("**/EXPORT/*/.*/*.h5ad")):
        n = json.loads((f.parent / "parameters.json").read_text())["n_cells"]
        if not int(n):
            continue  # the whole filtered dataset: built, never published
        name = f"hao2021_{int(n) // 1000}k.h5ad"
        old_path = hf_hub_download(REPO, name, repo_type="dataset", revision=a.base)
        new, old = ad.read_h5ad(f), ad.read_h5ad(old_path)
        if why := same_but_obs(new, old, a.x_atol):
            raise SystemExit(f"{name}: {why}: not publishing")
        added = sorted(set(new.obs.columns) - set(old.obs.columns))
        shutil.copy(f, a.stage / name)
        sums[name] = sha256(a.stage / name)
        card = card.replace(sha256(old_path), sums[name])
        print(f"{name}: {new.n_obs} cells, same as {a.base[:7]} plus obs {added}, max |dX| {float(abs(new.X - old.X).max()):g}, sha256 {sums[name]}")
    if len(sums) != 3:
        raise SystemExit(f"expected 3 sizes under {a.out}, found {sorted(sums)}")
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
                                     commit_message="obs: batch (donor_id) and label_l1 (celltype.l1); cells, X, labels and uns unchanged")
        print(f"revision {info.oid}")
        (a.stage / "REVISION").write_text(info.oid + "\n")


if __name__ == "__main__":
    main()
