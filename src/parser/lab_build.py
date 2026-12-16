"""Build bounded, atomic Lab packages from an explicit plan."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from .lab_dataset import encode, inspect_batch, manifest, plan_at, require, sha, verify


def build(plan_path, modern, registry, root, stop_after=None):
    plan = plan_at(plan_path)
    fingerprint = sha(plan_path)
    for name, digest in plan["files"].items():
        require(sha(modern / name) == digest, "binary or data mismatch: " + name)
    require(sha(registry) == plan["registry"], "registry mismatch")
    dll = modern / "core-extensions/SabberStoneCoreConsole/bin/Release/net8.0/SabberStoneCoreConsole.dll"
    if not root.exists():
        root.mkdir(parents=True)
        shutil.copyfile(plan_path, root / "plan.json")
    _, start = verify(root, plan_path, partial=True)
    for i, job in enumerate(plan["jobs"][start:], start):
        if stop_after is not None and i >= stop_after:
            return
        with tempfile.TemporaryDirectory(dir=root.parent, prefix=root.name + "-") as tmp:
            work = Path(tmp)
            config = work / "config.json"
            config.write_text(encode(job["config"]), encoding="utf-8")
            packet = work / "batch"
            packet.mkdir()
            cmd = ["dotnet", dll, "--lab", config, "--registry", registry, "--samples"]
            with (work / "raw").open("wb") as out:
                proc = subprocess.run(
                    cmd,
                    stdout=out,
                    check=False,
                    creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0,
                )
            try:
                publish(work / "raw", packet, root, i, job, fingerprint, proc.returncode)
            except Exception:
                shutil.copyfile(work / "raw", root.parent / (root.name + f"-{i:05}-rejected.jsonl"))
                raise
    verify(root, plan_path)


def publish(raw, packet, root, i, job, fingerprint, code):
    with (
        raw.open(encoding="utf-8-sig") as src,
        (packet / "games.jsonl").open("w", encoding="utf-8") as games,
        (packet / "trajectories.jsonl").open("w", encoding="utf-8") as rows,
    ):
        for line in src:
            record = json.loads(line)
            game = record["Match"]
            decisions = game.pop("Decisions")
            if game["Status"] == "completed":
                for row in decisions:
                    print(encode(dict(row, Game=game["Index"])), file=rows)
            print(encode(record), file=games)
    if code not in (0, 3):
        failure = root.parent / (root.name + f"-{i:05}-failed.jsonl")
        shutil.copyfile(packet / "games.jsonl", failure)
        raise RuntimeError(f"Lab stopped ({code}), see {failure}")
    metrics = inspect_batch(packet, job, {}, {})
    (packet / "metrics.json").write_text(encode(metrics), encoding="utf-8")
    (packet / "manifest.json").write_text(encode(manifest(packet, fingerprint, i)), encoding="utf-8")
    packet.rename(root / f"{i:05}")
    print(i, metrics, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "modern", "registry", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--stop-after", type=int)
    args = parser.parse_args()
    build(
        args.plan.resolve(),
        args.modern.resolve(),
        args.registry.resolve(),
        args.output.resolve(),
        args.stop_after,
    )
