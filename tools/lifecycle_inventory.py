#!/usr/bin/env python3
"""Read-only adoption inventory and cleanup review; never deletes files."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess


def git(root: Path, *args: str) -> bytes:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    return subprocess.check_output(["git", "-C", str(root), *args], env=env,
                                   stderr=subprocess.DEVNULL, timeout=30)


def relative(name: str) -> str:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or "\\" in name or any(
            part in ("", ".", "..", ".git") for part in name.split("/")):
        raise ValueError("paths must be repository-relative without traversal")
    return name


def overlaps(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def inventory(root: Path, candidates=(), active=(), pinned=(), consumers=(),
              consumer_paths=()) -> dict:
    root = Path(git(root, "rev-parse", "--show-toplevel").decode().strip())
    tracked = sorted(os.fsdecode(item) for item in git(root, "ls-files", "-z").split(b"\0") if item)
    dirty = sorted(set(os.fsdecode(item) for args in (
        ("diff", "--name-only", "-z", "--"),
        ("diff", "--cached", "--name-only", "-z", "--"))
        for item in git(root, *args).split(b"\0") if item))
    # Untracked files are owned work too. Ignored producer output needs explicit
    # active/pin declarations because Git cannot establish its owner or lifetime.
    dirty += [os.fsdecode(item) for item in git(
        root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if item]
    protected = {"tracked": tracked, "dirty": dirty,
                 "active": [relative(p) for p in active],
                 "pinned": [relative(p) for p in pinned]}
    rows = []
    for name in tracked:
        path = root / name
        # Do not follow tracked symlinks or symlink parents into external stores.
        linked = any(p.is_symlink() for p in [path, *path.parents] if p != root)
        rows.append({"path": name, "working_bytes": None if linked or not path.is_file()
                     else path.stat().st_size, "state": "symlink" if linked else
                     "present" if path.exists() else "missing"})
    consumer_evidence = []
    for consumer in consumer_paths:
        name = relative(consumer)
        path = root / name
        if name not in tracked or not path.is_file() or any(
                p.is_symlink() for p in [path, *path.parents] if p != root):
            raise ValueError("consumer evidence must be an existing tracked local file")
        consumer_evidence.append({"path": name,
                                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                  "scope": "tracked_evidence_available_not_executed"})
    preview = []
    for candidate in candidates:
        name = relative(candidate)
        reasons = [kind for kind, paths in protected.items()
                   if any(overlaps(name, p) for p in paths)]
        if any((root / Path(*PurePosixPath(name).parts[:i])).is_symlink()
               for i in range(1, len(PurePosixPath(name).parts) + 1)):
            reasons.append("symlink")
        preview.append({"path": name, "state": "protected" if reasons else "needs_owner_review",
                        "reasons": reasons})
    return {"schema": 1, "scope": "read_only_adoption_inventory", "tracked": rows,
            "tracked_working_bytes": sum(r["working_bytes"] or 0 for r in rows),
            "declared_consumers": list(consumers),
            "consumer_coverage": "evidence_available_not_executed" if consumer_evidence else
            "declared_not_verified" if consumers else "unknown",
            "consumer_evidence": consumer_evidence,
            "dirty": sorted(set(dirty)),
            "cleanup_preview": preview,
            "limits": ["consumers_are_owner_declarations_not_dependency_discovery",
                       "no_deletion_authority", "ignored_active_and_pinned_resources_must_be_declared",
                       "working_bytes_are_not_allocated_disk_or_git_history_bytes"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    for flag in ("candidate", "active", "pinned", "consumer", "consumer-path"):
        parser.add_argument("--" + flag, action="append", default=[])
    args = parser.parse_args(argv)
    try:
        result = inventory(Path(args.root).resolve(), args.candidate, args.active,
                           args.pinned, args.consumer, args.consumer_path)
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"schema": 1, "state": "blocked", "reason": "invalid_inventory_input_or_git_failure"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
