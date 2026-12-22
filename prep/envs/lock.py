"""conda list --json of a built env -> env YAML with every package pinned to version and build."""
import json, sys
name, src = sys.argv[1], sys.argv[2]
pkgs = json.load(sys.stdin)
conda = sorted((p for p in pkgs if p["channel"] != "pypi"), key=lambda p: p["name"])
pypi = sorted((p for p in pkgs if p["channel"] == "pypi"), key=lambda p: p["name"])
url = lambda p: p["base_url"].rstrip("/")
channels = sorted({url(p) for p in conda}, key=lambda c: "conda-forge" not in c)
print(f"# {src}, as solved on 2026-12-22 (linux-64): every package pinned to version and build.")
print("# Regenerate: build the env from the unpinned file, then `conda list -p <env> --json | python prep/envs/lock.py <name> <src>`.")
print(f"name: {name}\nchannels:")
for c in channels:
    print(f"- {c}")
print("- nodefaults\ndependencies:")
for p in conda:
    print(f"- {url(p)}::{p['name']}={p['version']}={p['build_string']}")
if pypi:
    print("- pip:")
    for p in pypi:
        print(f"  - {p['name']}=={p['version']}")
