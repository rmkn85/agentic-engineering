#!/usr/bin/env python3
"""Report repository state that agents leave behind instead of cleaning up.

- merged branches that were never deleted (local branches fully merged into BASE)
- extra worktrees older than a day, or more of them than the cap (default 3);
  a younger worktree within the cap is active parallel work
- dated plan, review, handoff or status trees (one current handoff is enough;
  history lives in Git)
- tracked scratch, cache or log files

Read-only: it never deletes. With --strict, findings exit 1 so the check can
be a finish-gate item or CI step.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

MAX_WORKTREE_HOURS = 24  # land the branch and remove its worktree the same day
MAX_WORKTREES = 3        # DORA: three or fewer active branches
MAX_BLOB_BYTES = 1048576  # 1 MiB threshold for unbudgeted binary media blobs
PROFILE_FILENAME = ".worktree-profiles.json"

DATED = re.compile(r"(19|20)\d{2}[-._]?\d{2}[-._]?\d{2}")
PROCESS_WORD = r"(plans?|reviews?|handoffs?|status|retros?)"
SCRATCH = re.compile(r"(^|/)(\.tmp|tmp|scratch|\.cache|\.agent-cache|node_modules|__pycache__)/|\.(log|tmp)$")
KEEP_FILES = {".keep", ".gitkeep"}
RAW_VIDEO_EXTS = {".avi", ".y4m", ".mov"}
MEDIA_BLOB_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff",
    ".mp4", ".webm", ".mkv", ".wav", ".flac", ".ogg", ".mp3",
    ".zip", ".tar", ".gz", ".psd", ".exr", ".hdr",
}


DOCUMENT = re.compile(r"\.(md|markdown|txt|rst|adoc|org|json|ya?ml)$", re.I)


def process_record(path: str) -> bool:
    """A dated document in a plans/reviews/handoffs/status directory, or named as one."""
    *dirs, name = path.split("/")
    if not (DATED.search(path) and DOCUMENT.search(name)):
        return False
    stem_words = re.split(r"[-_.\s]+", name.rsplit(".", 1)[0])
    return any(re.fullmatch(PROCESS_WORD, part, re.I) for part in dirs + stem_words)


def scratch(path: str) -> bool:
    parts = path.split("/")
    if parts[-1] in KEEP_FILES or "fixtures" in parts:
        return False
    return bool(SCRATCH.search(path))


def default_base(root: Path) -> str | None:
    for ref in ("refs/remotes/origin/HEAD",):
        try:
            return git(root, "symbolic-ref", "--short", ref)[0]
        except subprocess.CalledProcessError:
            pass
    for name in ("main", "master", "trunk"):
        if exists(root, name):
            return name
    return None


def exists(root: Path, ref: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref + "^{commit}"], cwd=root,
                          capture_output=True).returncode == 0


def git(root: Path, *args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.strip()]


def worktree_age_hours(path: Path) -> float | None:
    """Hours since Git created the linked worktree (mtime of its admin 'commondir' file)."""
    try:
        admin = Path((path / ".git").read_text().split("gitdir:", 1)[1].strip())
        if not admin.is_absolute():
            admin = (path / admin).resolve()
        return (time.time() - (admin / "commondir").stat().st_mtime) / 3600
    except (OSError, IndexError):
        return None  # missing or unreadable worktree: git worktree prune reports it


def _config_get(path: Path, key: str) -> str | None:
    proc = subprocess.run(["git", "-C", str(path), "config", "--get", key], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _read_profile_list(root: Path, key: str) -> list[str]:
    profile_path = root / PROFILE_FILENAME
    if not profile_path.is_file():
        return []
    try:
        data = json.loads(profile_path.read_text(encoding="utf-8"))
        roots = data.get(key) or []
        return [r.strip("/") for r in roots if isinstance(r, str) and r.strip()]
    except (OSError, ValueError, TypeError):
        return []


def _admitted_roots(root: Path) -> list[str]:
    return _read_profile_list(root, "admittedBinaryRoots")


def _forbidden_prefixes(root: Path) -> list[str]:
    return _read_profile_list(root, "forbiddenTrackedPrefixes")


def _matches_admitted_root(path: str, roots: list[str]) -> bool:
    parts = path.strip("/").split("/")
    for root_pat in roots:
        pat_parts = root_pat.strip("/").split("/")
        if len(parts) < len(pat_parts):
            continue
        if all(fnmatchcase(p, pat) for p, pat in zip(parts, pat_parts)):
            return True
    return False


def _blob_size(root: Path, path: str, staged: bool) -> int | None:
    spec = f":{path}" if staged else f"HEAD:{path}"
    if staged or not (root / path).is_file():
        proc = subprocess.run(["git", "-C", str(root), "cat-file", "-s", spec], capture_output=True, text=True)
        if proc.returncode == 0:
            try:
                return int(proc.stdout.strip())
            except ValueError:
                pass
    fp = root / path
    try:
        return fp.stat().st_size if fp.is_file() else None
    except OSError:
        return None


def _blob_findings(root: Path, base: str | None, since: str | None, staged: bool,
                   max_blob_bytes: int, files: list[str] | None) -> list[str]:
    found: list[str] = []
    if files is not None:
        candidates = files
    elif staged:
        candidates = git(root, "diff", "--cached", "--name-only", "--diff-filter=AM")
    elif since:
        diff_base = base if since == "@BASE" else since
        if not diff_base or not exists(root, diff_base):
            return []
        candidates = git(root, "diff", "--name-only", "--diff-filter=AM", f"{diff_base}...HEAD")
    else:
        candidates = git(root, "ls-files")

    admitted = _admitted_roots(root)
    forbidden = _forbidden_prefixes(root)
    for path in candidates:
        suffix = os.path.splitext(path)[1].lower()
        if suffix in RAW_VIDEO_EXTS:
            found.append(f"raw video blob tracked: {path} (store video evidence outside the default branch)")
            continue
        if forbidden and _matches_admitted_root(path, forbidden):
            found.append(
                f"forbidden tracked prefix: {path} "
                "(declared in .worktree-profiles.json forbiddenTrackedPrefixes)"
            )
            continue
        if suffix in MEDIA_BLOB_EXTS and not _matches_admitted_root(path, admitted):
            size = _blob_size(root, path, staged)
            if size is not None and size > max_blob_bytes:
                found.append(
                    f"oversized binary blob ({size}B > {max_blob_bytes}B): {path} "
                    "(store outside trunk or declare its asset root in .worktree-profiles.json)"
                )
    return found


def findings(root: Path, base: str | None, max_hours: float = MAX_WORKTREE_HOURS,
             max_worktrees: int = MAX_WORKTREES, files: list[str] | None = None,
             check_blobs: bool = False, since: str | None = None, staged: bool = False,
             max_blob_bytes: int = MAX_BLOB_BYTES) -> list[str]:
    found = []
    base = base or default_base(root)
    if base and not exists(root, base):
        found.append(f"base {base} does not exist; branch check skipped (pass --base)")
        base = None
    if base:
        current = git(root, "rev-parse", "--abbrev-ref", "HEAD")[0]
        base_tip = git(root, "rev-parse", base)[0]
        for line in git(root, "branch", "--format=%(refname:short) %(objectname)", "--merged", base):
            branch, tip = line.rsplit(" ", 1)
            if branch in (base, current) or base.endswith("/" + branch):
                continue  # the trunk itself
            if tip == base_tip and len(git(root, "reflog", "show", "--format=%H", f"refs/heads/{branch}")) <= 1:
                continue  # created but never committed to: not a leftover
            found.append(f"merged branch not deleted: {branch} (git branch -d {branch})")
    worktrees = [line.split(" ", 1)[1] for line in git(root, "worktree", "list", "--porcelain")
                 if line.startswith("worktree ")]
    resolved_wts = [Path(w).resolve() for w in worktrees]
    for idx_a, wt_a in enumerate(resolved_wts):
        for idx_b, wt_b in enumerate(resolved_wts):
            if idx_a == idx_b:
                continue
            try:
                wt_a.relative_to(wt_b)
                found.append(f"nested worktree {worktrees[idx_a]} is inside {worktrees[idx_b]} "
                             "(move worktrees to a sibling .worktrees/<repo>/ directory)")
            except ValueError:
                pass
    extras = worktrees[1:]
    if len(extras) > max_worktrees:
        found.append(f"{len(extras)} extra worktrees exceed the cap of {max_worktrees}: "
                     + ", ".join(extras) + " (land or remove before starting more)")
    has_profiles = (root / PROFILE_FILENAME).is_file()
    for extra in extras:
        extra_path = Path(extra)
        hours = worktree_age_hours(extra_path)
        if hours is not None and hours > max_hours:
            found.append(f"extra worktree {extra} is {hours:.0f}h old, over {max_hours:g}h "
                         "(land it on the trunk the same day, harvest, then git worktree remove)")
        if has_profiles and extra_path.is_dir():
            sparse = (_config_get(extra_path, "core.sparseCheckout") or "").lower() == "true"
            profile = _config_get(extra_path, "worktree.profile")
            if not sparse and profile != "full":
                found.append(
                    f"full-checkout worktree {extra} on profiled repo "
                    "(run agent_worktree.py shrink --path "
                    f"{extra} or set worktree.profile=full)"
                )
    for path in files if files is not None else git(root, "ls-files"):
        if process_record(path):
            found.append(f"dated process record: {path} (keep one current handoff; history is in Git)")
        elif scratch(path):
            found.append(f"tracked scratch or cache: {path}")
    if check_blobs:
        found.extend(_blob_findings(root, base, since, staged, max_blob_bytes, files))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", help="trunk to compare branches with (default: origin HEAD, main, master)")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--max-worktree-hours", type=float, default=MAX_WORKTREE_HOURS)
    parser.add_argument("--max-worktrees", type=int, default=MAX_WORKTREES)
    parser.add_argument("--check-blobs", action="store_true",
                        help="fail on tracked raw video or unbudgeted binary media blobs")
    parser.add_argument("--since", help="compare added/modified blobs since REF (use @BASE for default trunk)")
    parser.add_argument("--staged", action="store_true", help="inspect staged blobs instead of tracked files")
    parser.add_argument("--max-blob-bytes", type=int, default=MAX_BLOB_BYTES)
    args = parser.parse_args(argv)
    found = findings(
        Path(args.root).resolve(),
        args.base,
        args.max_worktree_hours,
        args.max_worktrees,
        check_blobs=args.check_blobs,
        since=args.since,
        staged=args.staged,
        max_blob_bytes=args.max_blob_bytes,
    )
    for line in found:
        print(f"hygiene: {line}")
    if not found:
        print("hygiene: clean")
    return 1 if found and args.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
