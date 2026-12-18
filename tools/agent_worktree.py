#!/usr/bin/env python3
"""Manage lean, sparse, sibling worktrees and low-write VCS tuning.

VCS-abstracted CLI (`open`, `shrink`, `close`, `prune-merged`, `audit`, `tune`)
for repository-owned `.worktree-profiles.json` layouts. Zero external dependencies:
Python 3.12+ standard library and the configured VCS executable only.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import time
from typing import Protocol


SCHEMA_VERSION = 1
PROFILE_FILENAME = ".worktree-profiles.json"
DEFAULT_MAX_WORKTREES = 3
DEFAULT_STALE_HOURS = 24.0
DEFAULT_WORKTREES_DIRNAME = ".worktrees"
IN_PROGRESS_MARKERS = (
    "MERGE_HEAD",
    "REBASE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "rebase-merge",
    "rebase-apply",
    "BISECT_LOG",
)
TUNE_SETTINGS: tuple[tuple[str, str], ...] = (
    ("extensions.worktreeConfig", "true"),
    ("feature.manyFiles", "true"),
    ("core.untrackedCache", "true"),
    ("fetch.writeCommitGraph", "true"),
    ("gc.writeCommitGraph", "true"),
    ("core.multiPackIndex", "true"),
    ("fetch.prune", "true"),
    ("maintenance.auto", "true"),
    ("maintenance.strategy", "incremental"),
)


class WorktreeError(Exception):
    """Structured failure with machine-readable code and metadata."""

    def __init__(self, code: str, message: str, exit_code: int = 2, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details


@dataclass
class WorkspaceInfo:
    path: Path
    head: str | None = None
    branch: str | None = None
    detached: bool = False
    bare: bool = False
    locked: bool = False
    prunable: bool = False
    is_primary: bool = False
    sparse: bool = False
    profile: str | None = None


@dataclass
class DirtyEntry:
    code: str
    path: str
    orig_path: str | None = None


@dataclass
class DirtyStatus:
    entries: list[DirtyEntry] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    in_progress: list[str] = field(default_factory=list)


class VcsBackend(Protocol):
    name: str

    def repo_root(self, path: Path) -> Path: ...
    def primary_root(self, root: Path) -> Path: ...
    def default_base(self, root: Path) -> str | None: ...
    def list_workspaces(self, root: Path) -> list[WorkspaceInfo]: ...
    def branch_exists(self, root: Path, branch: str) -> bool: ...
    def create_workspace_no_checkout(
        self, root: Path, dest: Path, branch: str | None, base: str | None, detach: bool
    ) -> None: ...
    def apply_sparse_profile(self, workspace: Path, profile_name: str, profile: dict) -> None: ...
    def checkout_head(self, workspace: Path) -> None: ...
    def configure_workspace(self, root: Path, workspace: Path, settings: dict[str, str]) -> None: ...
    def dirty_status(
        self, workspace: Path, include_ignored: bool = False, fast_untracked: bool = False
    ) -> DirtyStatus: ...
    def is_ancestor(self, root: Path, commit_ref: str, into_ref: str) -> bool: ...
    def rev_parse(self, root: Path, ref: str) -> str | None: ...
    def workspace_age_hours(self, workspace: Path) -> float | None: ...
    def remove_workspace(self, root: Path, workspace: Path, stop_daemons: bool = True) -> tuple[bool, str]: ...
    def delete_merged_branch(self, root: Path, branch: str) -> tuple[bool, str]: ...
    def prune(self, root: Path) -> None: ...
    def tune_repo(
        self, root: Path, settings: tuple[tuple[str, str], ...], dry_run: bool = False, enable_fsmonitor: bool = True
    ) -> dict: ...
    def repo_tune_status(
        self, root: Path, settings: tuple[tuple[str, str], ...], enable_fsmonitor: bool | None = True
    ) -> dict: ...


class GitBackend:
    name = "git"

    def _run(
        self,
        cwd: Path,
        *args: str,
        check: bool = True,
        read_only: bool = False,
        text: bool = True,
        timeout: int = 120,
    ) -> subprocess.CompletedProcess:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        if read_only:
            env["GIT_OPTIONAL_LOCKS"] = "0"
        cmd_args = list(args)
        if cmd_args and cmd_args[0] != "fsmonitor--daemon" and not any("core.fsmonitor=" in a for a in cmd_args):
            cmd_args = ["-c", "core.fsmonitor=false", *cmd_args]
        try:
            proc = subprocess.run(
                ["git", "-C", str(cwd), *cmd_args],
                capture_output=True,
                text=text,
                env=env,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise WorktreeError("git_unavailable", "git executable is not available", exit_code=1) from exc
        except subprocess.TimeoutExpired as exc:
            raise WorktreeError("git_timeout", f"git {' '.join(args[:2])} timed out", exit_code=1) from exc
        if check and proc.returncode != 0:
            err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace")
            raise WorktreeError(
                "git_" + args[0].replace("-", "_") + "_failed",
                err.strip() or f"git {args[0]} failed with exit code {proc.returncode}",
                exit_code=2,
            )
        return proc

    def repo_root(self, path: Path) -> Path:
        target = path.resolve()
        if not target.exists():
            raise WorktreeError("path_not_found", f"Path does not exist: {path}")
        if target.is_file():
            target = target.parent
        out = self._run(target, "rev-parse", "--show-toplevel", read_only=True).stdout.strip()
        return Path(out).resolve()

    def primary_root(self, root: Path) -> Path:
        workspaces = self.list_workspaces(root)
        if workspaces:
            return workspaces[0].path
        return self.repo_root(root)

    def default_base(self, root: Path) -> str | None:
        head_ref = self._run(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False, read_only=True)
        if head_ref.returncode == 0:
            candidate = head_ref.stdout.strip()
            if self.rev_parse(root, candidate + "^{commit}"):
                return candidate
        for candidate in ("main", "master", "trunk"):
            if self.rev_parse(root, "refs/heads/" + candidate + "^{commit}"):
                return candidate
        if self.rev_parse(root, "HEAD^{commit}"):
            return "HEAD"
        return None

    def rev_parse(self, root: Path, ref: str) -> str | None:
        proc = self._run(root, "rev-parse", "--verify", "--quiet", ref, check=False, read_only=True)
        return proc.stdout.strip() if proc.returncode == 0 else None

    def branch_exists(self, root: Path, branch: str) -> bool:
        return self._run(
            root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False, read_only=True
        ).returncode == 0

    def _config_get(self, cwd: Path, key: str, scope: str | None = None) -> str | None:
        args = ["config"]
        if scope:
            args.append(scope)
        args.extend(["--get", key])
        proc = self._run(cwd, *args, check=False, read_only=True)
        return proc.stdout.strip() if proc.returncode == 0 else None

    def _workspace_sparse_info(self, wt_path: Path) -> tuple[bool, str | None]:
        proc = self._run(
            wt_path,
            "config",
            "--get-regexp",
            r"^(core\.sparsecheckout|worktree\.profile)$",
            check=False,
            read_only=True,
        )
        sparse = False
        profile = None
        for line in proc.stdout.splitlines():
            key, _, val = line.partition(" ")
            low = key.lower()
            if low == "core.sparsecheckout":
                sparse = val.strip().lower() == "true"
            elif low == "worktree.profile":
                profile = val.strip() or None
        return sparse, profile

    def list_workspaces(self, root: Path) -> list[WorkspaceInfo]:
        out = self._run(root, "worktree", "list", "--porcelain", read_only=True).stdout
        items: list[WorkspaceInfo] = []
        current: dict[str, object] = {}
        for line in out.splitlines() + [""]:
            if not line.strip():
                if "worktree" in current:
                    wt_path = Path(str(current["worktree"])).resolve()
                    is_primary = len(items) == 0
                    branch_ref = current.get("branch")
                    branch = str(branch_ref).removeprefix("refs/heads/") if isinstance(branch_ref, str) else None
                    info = WorkspaceInfo(
                        path=wt_path,
                        head=str(current["HEAD"]) if "HEAD" in current else None,
                        branch=branch,
                        detached=bool(current.get("detached")),
                        bare=bool(current.get("bare")),
                        locked=bool(current.get("locked")),
                        prunable=bool(current.get("prunable")),
                        is_primary=is_primary,
                    )
                    if wt_path.is_dir() and not info.bare:
                        info.sparse, info.profile = self._workspace_sparse_info(wt_path)
                    items.append(info)
                current = {}
                continue
            key, _, val = line.partition(" ")
            current[key] = val if val else True
        return items

    def _ensure_worktree_config(self, root: Path) -> None:
        cur = self._config_get(root, "extensions.worktreeConfig", "--local")
        if (cur or "").lower() != "true":
            self._run(root, "config", "--local", "extensions.worktreeConfig", "true")

    def create_workspace_no_checkout(
        self, root: Path, dest: Path, branch: str | None, base: str | None, detach: bool
    ) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        args = ["worktree", "add", "--no-checkout", str(dest)]
        if detach:
            args.extend(["--detach", base or "HEAD"])
        elif branch:
            if self.branch_exists(root, branch):
                args.append(branch)
            else:
                args.extend(["-b", branch, base or self.default_base(root) or "HEAD"])
        self._run(root, *args)

    def configure_workspace(self, root: Path, workspace: Path, settings: dict[str, str]) -> None:
        if not settings:
            return
        self._ensure_worktree_config(root)
        for key, value in settings.items():
            self._run(workspace, "config", "--worktree", key, value)

    def apply_sparse_profile(self, workspace: Path, profile_name: str, profile: dict) -> None:
        root = self.primary_root(workspace)
        self._ensure_worktree_config(root)
        mode = profile["mode"]
        if mode == "full":
            if (self._config_get(workspace, "core.sparseCheckout") or "").lower() == "true":
                self._run(workspace, "sparse-checkout", "disable")
            self.configure_workspace(root, workspace, {"worktree.profile": profile_name})
            return
        if mode == "cone":
            self._run(workspace, "sparse-checkout", "init", "--cone", "--sparse-index")
            self._run(workspace, "sparse-checkout", "set", *profile["include"])
        elif mode == "no-cone":
            self._run(workspace, "sparse-checkout", "init", "--no-cone")
            self._run(workspace, "sparse-checkout", "set", "--no-cone", *profile["include"])
        self.configure_workspace(root, workspace, {"worktree.profile": profile_name})

    def checkout_head(self, workspace: Path) -> None:
        self._run(workspace, "checkout", "-q", "HEAD")

    def _resolve_git_dir(self, workspace: Path) -> Path | None:
        dot_git = workspace / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            try:
                line = dot_git.read_text(encoding="utf-8", errors="replace")
                if "gitdir:" in line:
                    admin = Path(line.split("gitdir:", 1)[1].strip())
                    return admin if admin.is_absolute() else (workspace / admin).resolve()
            except OSError:
                return None
        return None

    def dirty_status(
        self, workspace: Path, include_ignored: bool = False, fast_untracked: bool = False
    ) -> DirtyStatus:
        in_progress: list[str] = []
        git_dir = self._resolve_git_dir(workspace)
        if git_dir is not None:
            for marker in IN_PROGRESS_MARKERS:
                if (git_dir / marker).exists():
                    in_progress.append(marker)
        else:
            for marker in IN_PROGRESS_MARKERS:
                proc = self._run(workspace, "rev-parse", "--git-path", marker, check=False, read_only=True)
                if proc.returncode == 0 and proc.stdout.strip():
                    mp = Path(proc.stdout.strip())
                    resolved = mp if mp.is_absolute() else workspace / mp
                    if resolved.exists():
                        in_progress.append(marker)

        untracked_flag = "--untracked-files=normal" if fast_untracked else "--untracked-files=all"
        entries = _parse_porcelain_z(
            self._run(workspace, "status", "--porcelain=v1", untracked_flag, "-z", read_only=True, text=False).stdout
        )
        ignored: list[str] = []
        if include_ignored:
            ign_entries = _parse_porcelain_z(
                self._run(
                    workspace,
                    "status",
                    "--porcelain=v1",
                    "--ignored=matching",
                    "-z",
                    read_only=True,
                    text=False,
                ).stdout
            )
            ignored = [e.path for e in ign_entries if e.code == "!!"]
        return DirtyStatus(entries=entries, ignored=ignored, in_progress=in_progress)

    def is_ancestor(self, root: Path, commit_ref: str, into_ref: str) -> bool:
        return self._run(
            root, "merge-base", "--is-ancestor", commit_ref, into_ref, check=False, read_only=True
        ).returncode == 0

    def workspace_age_hours(self, workspace: Path) -> float | None:
        dot_git = workspace / ".git"
        if dot_git.is_file():
            try:
                line = dot_git.read_text(encoding="utf-8", errors="replace")
                if "gitdir:" in line:
                    admin = Path(line.split("gitdir:", 1)[1].strip())
                    if not admin.is_absolute():
                        admin = (workspace / admin).resolve()
                    target = admin / "commondir"
                    if target.exists():
                        return (time.time() - target.stat().st_mtime) / 3600.0
            except OSError:
                return None
        return None

    def stop_daemons(self, workspace: Path) -> None:
        if workspace.is_dir():
            self._run(workspace, "fsmonitor--daemon", "stop", check=False, timeout=10)

    def remove_workspace(self, root: Path, workspace: Path, stop_daemons: bool = True) -> tuple[bool, str]:
        if stop_daemons:
            self.stop_daemons(workspace)
        proc = self._run(root, "worktree", "remove", str(workspace), check=False)
        return proc.returncode == 0, (proc.stderr or proc.stdout).strip()

    def delete_merged_branch(self, root: Path, branch: str) -> tuple[bool, str]:
        proc = self._run(root, "branch", "-d", branch, check=False)
        return proc.returncode == 0, (proc.stderr or proc.stdout).strip()

    def prune(self, root: Path) -> None:
        self._run(root, "worktree", "prune")

    def repo_tune_status(
        self, root: Path, settings: tuple[tuple[str, str], ...], enable_fsmonitor: bool | None = True
    ) -> dict:
        current: dict[str, str | None] = {}
        missing: list[str] = []
        for key, expected in settings:
            val = self._config_get(root, key, "--local")
            current[key] = val
            if (val or "").lower() != expected.lower():
                missing.append(key)
        local_fsm = self._config_get(root, "core.fsmonitor", "--local")
        wt_fsm = self._config_get(root, "core.fsmonitor", "--worktree")
        current["local.core.fsmonitor"] = local_fsm
        current["worktree.core.fsmonitor"] = wt_fsm
        if local_fsm is not None:
            missing.append("unset:local.core.fsmonitor")
        if enable_fsmonitor is None:
            if (wt_fsm or "").lower() not in {"true", "false"}:
                missing.append("worktree.core.fsmonitor")
        else:
            expected_fsm = "true" if enable_fsmonitor else "false"
            if (wt_fsm or "").lower() != expected_fsm:
                missing.append("worktree.core.fsmonitor")
        return {"tuned": len(missing) == 0, "missing": missing, "current": current}

    def tune_repo(
        self,
        root: Path,
        settings: tuple[tuple[str, str], ...],
        dry_run: bool = False,
        enable_fsmonitor: bool = True,
    ) -> dict:
        expected_fsm = "true" if enable_fsmonitor else "false"
        changed: list[str] = []
        unchanged: list[str] = []
        for key, expected in settings:
            cur = self._config_get(root, key, "--local")
            if (cur or "").lower() == expected.lower():
                unchanged.append(key)
                continue
            if not dry_run:
                self._run(root, "config", "--local", key, expected)
            changed.append(key)

        local_fsm = self._config_get(root, "core.fsmonitor", "--local")
        if local_fsm is not None:
            if not dry_run:
                self._run(root, "config", "--local", "--unset-all", "core.fsmonitor")
            changed.append("unset:local.core.fsmonitor")

        wt_fsm = self._config_get(root, "core.fsmonitor", "--worktree")
        if (wt_fsm or "").lower() == expected_fsm:
            unchanged.append("worktree.core.fsmonitor")
        else:
            if not dry_run:
                self._ensure_worktree_config(root)
                self._run(root, "config", "--worktree", "core.fsmonitor", expected_fsm)
                if not enable_fsmonitor:
                    self.stop_daemons(root)
            changed.append("worktree.core.fsmonitor")
        return {"tuned": True, "dryRun": dry_run, "changed": changed, "unchanged": unchanged}


def get_backend(name: str = "git") -> VcsBackend:
    if name == "git":
        return GitBackend()
    raise WorktreeError("unsupported_backend", f"Unsupported VCS backend: {name}")


def _parse_porcelain_z(raw: bytes) -> list[DirtyEntry]:
    if not raw:
        return []
    tokens = [t.decode("utf-8", "surrogateescape") for t in raw.split(b"\0") if t]
    entries: list[DirtyEntry] = []
    idx = 0
    while idx < len(tokens):
        rec = tokens[idx]
        idx += 1
        if len(rec) < 4:
            continue
        code = rec[:2]
        path = rec[3:]
        orig_path = None
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            if idx < len(tokens):
                orig_path = tokens[idx]
                idx += 1
        entries.append(DirtyEntry(code=code, path=path, orig_path=orig_path))
    return entries


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def slugify_branch(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    if not slug or slug in (".", ".."):
        raise WorktreeError("invalid_slug", f"Cannot derive safe directory slug from: {name!r}")
    return slug


def _validate_rel_pattern(pattern: str, mode: str) -> str:
    if not isinstance(pattern, str) or not pattern.strip():
        raise WorktreeError("invalid_profile", f"Profile pattern must be a non-empty string: {pattern!r}")
    if "\\" in pattern:
        raise WorktreeError("invalid_profile", f"Profile pattern must use POSIX separators: {pattern!r}")
    raw = pattern.lstrip("/") if mode == "no-cone" and pattern.startswith("/") else pattern
    if pattern.startswith("/") and mode != "no-cone":
        raise WorktreeError("invalid_profile", f"Profile pattern must be relative: {pattern!r}")
    cleaned = raw.strip("/") if mode == "cone" else pattern
    parts = PurePosixPath(cleaned.lstrip("!")).parts
    if ".." in parts:
        raise WorktreeError("invalid_profile", f"Profile pattern cannot traverse parent dirs: {pattern!r}")
    if mode == "cone" and ("*" in cleaned or "?" in cleaned or cleaned.startswith("!")):
        raise WorktreeError("invalid_profile", f"Cone mode patterns must be plain directory prefixes: {pattern!r}")
    return cleaned


def load_profiles(primary_root: Path) -> dict:
    path = primary_root / PROFILE_FILENAME
    if not path.is_file():
        return {
            "schemaVersion": SCHEMA_VERSION,
            "hasConfigFile": False,
            "admittedBinaryRoots": [],
            "profiles": {
                "full": {"description": "Default full checkout", "mode": "full", "include": []}
            },
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorktreeError("invalid_profile_file", f"Failed to read {PROFILE_FILENAME}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise WorktreeError("invalid_profile_file", f"{PROFILE_FILENAME} requires schemaVersion == {SCHEMA_VERSION}")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise WorktreeError("invalid_profile_file", f"{PROFILE_FILENAME} requires a non-empty 'profiles' map")
    normalized: dict[str, dict] = {}
    for pname, spec in raw_profiles.items():
        if not isinstance(spec, dict):
            raise WorktreeError("invalid_profile", f"Profile {pname!r} must be an object")
        mode = spec.get("mode")
        if mode not in ("cone", "no-cone", "full"):
            raise WorktreeError("invalid_profile", f"Profile {pname!r} has unsupported mode {mode!r}")
        include = spec.get("include", [])
        if mode in ("cone", "no-cone"):
            if not isinstance(include, list) or not include:
                raise WorktreeError("invalid_profile", f"Profile {pname!r} ({mode}) requires non-empty 'include'")
            include = [_validate_rel_pattern(item, mode) for item in include]
        normalized[pname] = {
            "description": str(spec.get("description", "")),
            "mode": mode,
            "include": include,
        }
    admitted = [
        _validate_rel_pattern(item, "cone") if not any(c in item for c in "*?") else item.strip("/")
        for item in data.get("admittedBinaryRoots", [])
        if isinstance(item, str) and item.strip()
    ]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "hasConfigFile": True,
        "admittedBinaryRoots": admitted,
        "profiles": normalized,
    }


def select_profile(profiles_doc: dict, requested: str | None) -> tuple[str, dict]:
    profiles = profiles_doc["profiles"]
    if requested:
        if requested not in profiles:
            raise WorktreeError(
                "unknown_profile",
                f"Unknown profile {requested!r}; available: {', '.join(sorted(profiles))}",
                available=sorted(profiles),
            )
        return requested, profiles[requested]
    if "default" in profiles:
        return "default", profiles["default"]
    if "full" in profiles:
        return "full", profiles["full"]
    first = next(iter(profiles))
    return first, profiles[first]


def path_in_profile(rel_posix: str, profile: dict) -> bool:
    mode = profile["mode"]
    if mode == "full":
        return True
    cleaned = rel_posix.strip("/")
    if mode == "cone":
        if "/" not in cleaned:
            return True
        return any(cleaned == inc or cleaned.startswith(inc + "/") for inc in profile["include"])
    # For no-cone, check simple inclusive directory/glob semantics conservatively.
    matched = False
    for raw in profile["include"]:
        neg = raw.startswith("!")
        pat = raw[1:].lstrip("/") if neg else raw.lstrip("/")
        hit = cleaned == pat.rstrip("/") or cleaned.startswith(pat.rstrip("/") + "/") or fnmatch.fnmatch(cleaned, pat)
        if hit:
            matched = not neg
    return matched


def workspace_disk_stats(workspace: Path) -> tuple[int, int]:
    """Count regular/symlink files (excluding .git) and their logical byte size."""
    count = 0
    logical_bytes = 0
    for root, dirs, files in os.walk(workspace, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files:
            fp = Path(root) / name
            try:
                st = fp.lstat()
            except OSError:
                continue
            count += 1
            logical_bytes += st.st_size
    return count, logical_bytes


def find_nested_worktrees(workspaces: list[WorkspaceInfo]) -> list[dict[str, str]]:
    violations: list[dict[str, str]] = []
    for child in workspaces:
        for parent in workspaces:
            if child.path == parent.path:
                continue
            if is_within(child.path, parent.path):
                violations.append({"nested": str(child.path), "inside": str(parent.path)})
    return violations


def _self_and_ancestor_pids() -> set[int]:
    pids: set[int] = set()
    cur = os.getpid()
    while cur > 1 and cur not in pids:
        pids.add(cur)
        stat_path = Path(f"/proc/{cur}/stat")
        if not stat_path.is_file():
            break
        try:
            text = stat_path.read_text(encoding="utf-8", errors="replace")
            rparen = text.rfind(")")
            ppid = int(text[rparen + 2 :].split()[1])
            cur = ppid
        except (OSError, ValueError, IndexError):
            break
    pids.add(1)
    return pids


def _snapshot_processes() -> list[tuple[int, str, str]]:
    """Capture non-ancestor (pid, cwd, cmdline) tuples once per batch command."""
    ignore_pids = _self_and_ancestor_pids()
    rows: list[tuple[int, str, str]] = []
    proc_dir = Path("/proc")
    if proc_dir.is_dir():
        for entry in proc_dir.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid in ignore_pids:
                continue
            try:
                cwd = os.readlink(entry / "cwd")
            except OSError:
                cwd = ""
            try:
                cmd_raw = (entry / "cmdline").read_bytes()
                cmdline = cmd_raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
            except OSError:
                cmdline = ""
            if cwd or cmdline:
                rows.append((pid, cwd, cmdline))
        return rows

    try:
        ps_out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    for line in ps_out.splitlines()[1:]:
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid not in ignore_pids:
            rows.append((pid, "", parts[1]))
    return rows


def detect_active_processes(
    workspace: Path, snapshot: list[tuple[int, str, str]] | None = None
) -> list[dict[str, object]]:
    """Best-effort detection of unrelated processes with cwd or args inside workspace."""
    resolved = str(workspace.resolve())
    pattern = re.compile(rf"(?:^|[\s=\"':]){re.escape(resolved)}(?:$|[\s/\"':])")
    rows = snapshot if snapshot is not None else _snapshot_processes()
    hits: list[dict[str, object]] = []
    for pid, cwd, cmdline in rows:
        in_cwd = bool(cwd) and (cwd == resolved or cwd.startswith(resolved + os.sep))
        in_cmd = bool(cmdline and pattern.search(cmdline))
        if in_cwd or in_cmd:
            item: dict[str, object] = {"pid": pid, "cmd": cmdline[:160]}
            if cwd:
                item["cwd"] = cwd
            hits.append(item)
    return hits


def validate_destination_path(dest: Path, workspaces: list[WorkspaceInfo]) -> None:
    resolved = dest.resolve()
    for ws in workspaces:
        if resolved == ws.path:
            continue
        if is_within(resolved, ws.path):
            raise WorktreeError(
                "nested_worktree_forbidden",
                f"Worktree path {resolved} cannot live inside existing checkout {ws.path}",
                inside=str(ws.path),
            )
        if is_within(ws.path, resolved):
            raise WorktreeError(
                "enclosing_worktree_forbidden",
                f"Worktree path {resolved} would enclose existing checkout {ws.path}",
                child=str(ws.path),
            )


def _resolve_fsmonitor(args: argparse.Namespace) -> bool:
    if getattr(args, "no_fsmonitor", False):
        return False
    env_val = os.environ.get("AGENT_WORKTREE_FSMONITOR", "").strip().lower()
    if env_val in {"0", "false", "no", "off"}:
        return False
    return True


def cmd_open(args: argparse.Namespace, backend: VcsBackend) -> dict:
    started = time.monotonic()
    repo = backend.repo_root(Path(args.repo))
    primary = backend.primary_root(repo)
    profiles_doc = load_profiles(primary)
    profile_name, profile = select_profile(profiles_doc, args.profile)

    workspaces = backend.list_workspaces(primary)
    extras = [w for w in workspaces if not w.is_primary]

    slug = slugify_branch(args.slug or (args.branch or f"detached-{int(time.time())}"))
    worktrees_root = (
        Path(args.worktrees_root).resolve()
        if args.worktrees_root
        else (primary.parent / DEFAULT_WORKTREES_DIRNAME / primary.name).resolve()
    )
    dest = (worktrees_root / slug).resolve()
    validate_destination_path(dest, workspaces)

    existing_at_dest = next((w for w in workspaces if w.path == dest), None)
    if existing_at_dest:
        if not args.reuse:
            raise WorktreeError("worktree_exists", f"Worktree already exists at {dest}; pass --reuse to reuse it")
        if args.branch and existing_at_dest.branch != args.branch:
            raise WorktreeError(
                "worktree_branch_mismatch",
                f"Existing worktree at {dest} is on branch {existing_at_dest.branch!r}, not {args.branch!r}",
            )
        dirty = backend.dirty_status(dest)
        if dirty.in_progress:
            raise WorktreeError("git_operation_in_progress", f"Worktree at {dest} has {', '.join(dirty.in_progress)}")
        if dirty.entries and profile["mode"] != "full":
            bad = [e.path for e in dirty.entries if not path_in_profile(e.path, profile)]
            if bad:
                raise WorktreeError("dirty_outside_profile", "Dirty files outside profile", paths=bad)
        fsm_val = "true" if _resolve_fsmonitor(args) else "false"
        backend.apply_sparse_profile(dest, profile_name, profile)
        backend.configure_workspace(primary, dest, {"core.fsmonitor": fsm_val, "core.untrackedCache": "true"})
        file_count, logical_bytes = workspace_disk_stats(dest)
        return {
            "schemaVersion": SCHEMA_VERSION,
            "action": "open",
            "reused": True,
            "backend": backend.name,
            "repository": str(primary),
            "path": str(dest),
            "branch": existing_at_dest.branch,
            "head": existing_at_dest.head,
            "profile": profile_name,
            "mode": profile["mode"],
            "sparse": profile["mode"] != "full",
            "fileCount": file_count,
            "logicalBytes": logical_bytes,
            "elapsedMs": round((time.monotonic() - started) * 1000, 1),
        }

    if dest.exists() and any(dest.iterdir()):
        raise WorktreeError("destination_not_empty", f"Target path exists and is not empty: {dest}")

    if args.branch and backend.branch_exists(primary, args.branch):
        checked_out = next((w for w in workspaces if w.branch == args.branch), None)
        if checked_out:
            raise WorktreeError(
                "branch_already_checked_out",
                f"Branch {args.branch!r} is already checked out at {checked_out.path}",
                path=str(checked_out.path),
            )
        if args.base:
            raise WorktreeError(
                "branch_already_exists",
                f"Branch {args.branch!r} already exists; omit --base to check it out or choose a new branch name",
            )

    if len(extras) >= args.max_worktrees and not args.force_cap_reason:
        trunk = args.base or backend.default_base(primary)
        merged_candidates = [
            str(w.path) for w in extras if trunk and w.head and backend.is_ancestor(primary, w.head, trunk)
        ]
        raise WorktreeError(
            "worktree_cap_exceeded",
            (
                f"{len(extras)} extra worktrees meet/exceed cap of {args.max_worktrees}; "
                "close stale worktrees first or pass --force-cap-reason"
            ),
            activeCount=len(extras),
            maxWorktrees=args.max_worktrees,
            mergedCandidates=merged_candidates[:10],
        )

    base_ref = args.base or backend.default_base(primary) or "HEAD"
    fsm_val = "true" if _resolve_fsmonitor(args) else "false"
    backend.create_workspace_no_checkout(primary, dest, args.branch, base_ref, args.detach)
    try:
        backend.configure_workspace(primary, dest, {"core.fsmonitor": fsm_val, "core.untrackedCache": "true"})
        backend.apply_sparse_profile(dest, profile_name, profile)
        backend.checkout_head(dest)
    except Exception:
        # Leave explicit failure visible, prune only if dir is incomplete/clean empty stub.
        raise

    head_sha = backend.rev_parse(dest, "HEAD")
    file_count, logical_bytes = workspace_disk_stats(dest)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "action": "open",
        "reused": False,
        "backend": backend.name,
        "repository": str(primary),
        "path": str(dest),
        "branch": None if args.detach else args.branch,
        "base": base_ref,
        "head": head_sha,
        "profile": profile_name,
        "mode": profile["mode"],
        "sparse": profile["mode"] != "full",
        "fileCount": file_count,
        "logicalBytes": logical_bytes,
        "elapsedMs": round((time.monotonic() - started) * 1000, 1),
    }


def cmd_shrink(args: argparse.Namespace, backend: VcsBackend) -> dict:
    started = time.monotonic()
    ws = backend.repo_root(Path(args.path))
    primary = backend.primary_root(ws)
    if ws == primary and not args.allow_primary:
        raise WorktreeError(
            "primary_checkout_refused",
            f"Refusing to shrink primary checkout {primary} without --allow-primary",
        )
    profiles_doc = load_profiles(primary)
    profile_name, profile = select_profile(profiles_doc, args.profile)
    dirty = backend.dirty_status(ws)
    if dirty.in_progress:
        raise WorktreeError("git_operation_in_progress", f"Worktree has {', '.join(dirty.in_progress)}")

    if profile["mode"] != "full":
        outside: list[str] = []
        staged_outside: list[str] = []
        for entry in dirty.entries:
            paths = [entry.path] + ([entry.orig_path] if entry.orig_path else [])
            if any(not path_in_profile(p, profile) for p in paths):
                outside.append(entry.path)
            elif entry.code[0] not in (" ", "?"):
                staged_outside.append(entry.path)
        if outside:
            raise WorktreeError(
                "dirty_outside_profile",
                f"Cannot shrink {ws}: {len(outside)} modified/untracked file(s) live outside profile {profile_name!r}",
                paths=outside[:25],
            )
        if staged_outside and profile["mode"] == "no-cone":
            raise WorktreeError(
                "staged_changes_in_no_cone",
                "Commit or unstage changes before switching a worktree to a no-cone sparse profile",
                paths=staged_outside[:25],
            )

    before_files, before_bytes = workspace_disk_stats(ws)
    if args.dry_run:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "action": "shrink",
            "dryRun": True,
            "path": str(ws),
            "profile": profile_name,
            "mode": profile["mode"],
            "beforeFiles": before_files,
            "beforeBytes": before_bytes,
            "safe": True,
        }

    fsm_val = "true" if _resolve_fsmonitor(args) else "false"
    backend.configure_workspace(primary, ws, {"core.fsmonitor": fsm_val, "core.untrackedCache": "true"})
    backend.apply_sparse_profile(ws, profile_name, profile)
    after_files, after_bytes = workspace_disk_stats(ws)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "action": "shrink",
        "dryRun": False,
        "path": str(ws),
        "profile": profile_name,
        "mode": profile["mode"],
        "beforeFiles": before_files,
        "beforeBytes": before_bytes,
        "afterFiles": after_files,
        "afterBytes": after_bytes,
        "savedBytes": max(0, before_bytes - after_bytes),
        "elapsedMs": round((time.monotonic() - started) * 1000, 1),
    }


def _close_one(
    backend: VcsBackend,
    primary: Path,
    ws_info: WorkspaceInfo,
    into_ref: str,
    delete_branch: bool,
    clean_ignored: bool,
    dry_run: bool,
    measure_size: bool = True,
    process_snapshot: list[tuple[int, str, str]] | None = None,
) -> dict:
    ws = ws_info.path
    if ws_info.is_primary or ws == primary:
        raise WorktreeError("primary_checkout_refused", f"Refusing to close primary checkout {primary}")
    if ws_info.locked:
        raise WorktreeError("worktree_locked", f"Worktree is locked: {ws}")
    if not ws.exists():
        if dry_run:
            return {"path": str(ws), "status": "would_prune_missing", "branch": ws_info.branch}
        backend.prune(primary)
        return {"path": str(ws), "status": "pruned_missing", "branch": ws_info.branch}

    # Check cheap commit ancestry first so unmerged worktrees skip heavy status/proc walks.
    if not ws_info.head or not backend.is_ancestor(primary, ws_info.head, into_ref):
        raise WorktreeError(
            "unmerged_commits",
            f"Worktree HEAD {ws_info.head or '?'} is not an ancestor of {into_ref}",
            path=str(ws),
            head=ws_info.head,
            into=into_ref,
        )

    dirty = backend.dirty_status(ws, include_ignored=not dry_run or measure_size)
    if dirty.in_progress:
        raise WorktreeError("git_operation_in_progress", f"Worktree has {', '.join(dirty.in_progress)}", path=str(ws))
    if dirty.entries:
        raise WorktreeError(
            "dirty_worktree",
            f"Worktree has {len(dirty.entries)} modified or untracked path(s): {dirty.entries[0].path}",
            path=str(ws),
            dirtyCount=len(dirty.entries),
            dirtyPaths=[e.path for e in dirty.entries[:15]],
        )
    active = detect_active_processes(ws, snapshot=process_snapshot)
    if active:
        raise WorktreeError(
            "active_process",
            f"Active process detected inside {ws} (pid {active[0]['pid']})",
            path=str(ws),
            processes=active[:5],
        )

    logical_bytes: int | None = None
    if measure_size or not dry_run:
        _, logical_bytes = workspace_disk_stats(ws)
    if dry_run:
        out: dict[str, object] = {
            "path": str(ws),
            "status": "eligible",
            "branch": ws_info.branch,
            "detached": ws_info.detached,
            "head": ws_info.head,
            "into": into_ref,
        }
        if logical_bytes is not None:
            out["logicalBytes"] = logical_bytes
            out["ignoredCount"] = len(dirty.ignored)
        return out

    ok, msg = backend.remove_workspace(primary, ws)
    cleaned_ignored: list[str] = []
    if not ok:
        if dirty.ignored and clean_ignored:
            for rel in dirty.ignored:
                target = (ws / rel).resolve()
                if not is_within(target, ws) or target == ws:
                    continue
                if target.is_symlink() or target.is_file():
                    target.unlink(missing_ok=True)
                    cleaned_ignored.append(rel)
                elif target.is_dir():
                    shutil.rmtree(target)
                    cleaned_ignored.append(rel)
            ok, msg = backend.remove_workspace(primary, ws)
        if not ok:
            code = "contains_ignored_files" if dirty.ignored else "worktree_remove_failed"
            raise WorktreeError(
                code,
                msg or f"Could not remove clean merged worktree {ws}",
                path=str(ws),
                ignoredPaths=dirty.ignored[:20],
            )

    branch_deleted = False
    branch_note = None
    if delete_branch and ws_info.branch and ws_info.branch != into_ref.split("/")[-1]:
        b_ok, b_msg = backend.delete_merged_branch(primary, ws_info.branch)
        branch_deleted = b_ok
        if not b_ok:
            branch_note = b_msg
    backend.prune(primary)
    return {
        "path": str(ws),
        "status": "closed",
        "branch": ws_info.branch,
        "branchDeleted": branch_deleted,
        "branchNote": branch_note,
        "detached": ws_info.detached,
        "head": ws_info.head,
        "into": into_ref,
        "reclaimedLogicalBytes": logical_bytes,
        "cleanedIgnoredCount": len(cleaned_ignored),
    }


def cmd_close(args: argparse.Namespace, backend: VcsBackend) -> dict:
    ws_path = backend.repo_root(Path(args.path))
    primary = backend.primary_root(ws_path)
    workspaces = backend.list_workspaces(primary)
    ws_info = next((w for w in workspaces if w.path == ws_path), None)
    if not ws_info:
        raise WorktreeError("worktree_not_registered", f"Path is not a registered worktree: {ws_path}")
    into_ref = args.into or backend.default_base(primary)
    if not into_ref or not backend.rev_parse(primary, into_ref + "^{commit}"):
        raise WorktreeError("invalid_target_ref", f"Target ref does not resolve to a commit: {into_ref!r}")
    res = _close_one(backend, primary, ws_info, into_ref, args.delete_branch, args.clean_ignored, args.dry_run)
    return {"schemaVersion": SCHEMA_VERSION, "action": "close", "dryRun": args.dry_run, **res}


def cmd_prune_merged(args: argparse.Namespace, backend: VcsBackend) -> dict:
    repo = backend.repo_root(Path(args.repo))
    primary = backend.primary_root(repo)
    into_ref = args.into or backend.default_base(primary)
    if not into_ref or not backend.rev_parse(primary, into_ref + "^{commit}"):
        raise WorktreeError("invalid_target_ref", f"Target ref does not resolve to a commit: {into_ref!r}")

    workspaces = [w for w in backend.list_workspaces(primary) if not w.is_primary]
    process_snapshot = _snapshot_processes()
    measure_size = bool(args.apply or args.measure_size)
    eligible: list[dict] = []
    closed: list[dict] = []
    skipped: list[dict] = []

    for w in workspaces:
        if w.detached and not args.include_detached:
            skipped.append({"path": str(w.path), "reason": "detached_skipped_without_flag", "branch": None})
            continue
        if w.is_primary or w.path == primary:
            continue
        try:
            res = _close_one(
                backend,
                primary,
                w,
                into_ref,
                args.delete_branches,
                args.clean_ignored,
                dry_run=not args.apply,
                measure_size=measure_size,
                process_snapshot=process_snapshot,
            )
            if args.apply:
                closed.append(res)
            else:
                eligible.append(res)
        except WorktreeError as exc:
            skipped.append({"path": str(w.path), "branch": w.branch, "reason": exc.code, "message": exc.message})

    if args.apply:
        backend.prune(primary)
    items = closed if args.apply else eligible
    total_bytes: int | None = None
    if measure_size:
        total_bytes = sum(int(i.get("reclaimedLogicalBytes") or i.get("logicalBytes") or 0) for i in items)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "action": "prune-merged",
        "apply": args.apply,
        "repository": str(primary),
        "into": into_ref,
        "eligibleOrClosedCount": len(items),
        "skippedCount": len(skipped),
        "sizeMeasured": measure_size,
        "totalLogicalBytes": total_bytes,
        "items": items,
        "skipped": skipped,
    }


def _discover_repos(repo_args: list[str], workspace: str | None) -> list[Path]:
    paths: list[Path] = [Path(p) for p in repo_args]
    if workspace:
        ws_root = Path(workspace).resolve()
        if not ws_root.is_dir():
            raise WorktreeError("workspace_not_found", f"Workspace directory not found: {workspace}")
        for child in sorted(ws_root.iterdir()):
            if child.is_dir() and (child / ".git").exists():
                paths.append(child)
    if not paths:
        paths.append(Path.cwd())
    deduped: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            deduped.append(rp)
    return deduped


def _audit_one(
    repo_path: Path,
    backend: VcsBackend,
    base_override: str | None,
    max_hours: float,
    enable_fsmonitor: bool | None = True,
) -> dict:
    root = backend.repo_root(repo_path)
    primary = backend.primary_root(root)
    base_ref = base_override or backend.default_base(primary)
    profiles_doc = load_profiles(primary)
    workspaces = backend.list_workspaces(primary)
    nested = find_nested_worktrees(workspaces)
    tune_state = backend.repo_tune_status(primary, TUNE_SETTINGS, enable_fsmonitor=enable_fsmonitor)

    wt_reports: list[dict] = []
    sparse_count = 0
    full_count = 0
    merged_detached = 0
    merged_named = 0
    stale_count = 0
    dirty_count = 0

    for w in workspaces:
        if not w.is_primary:
            if w.sparse:
                sparse_count += 1
            else:
                full_count += 1
        merged = bool(base_ref and w.head and backend.is_ancestor(primary, w.head, base_ref))
        if not w.is_primary and merged:
            if w.detached:
                merged_detached += 1
            else:
                merged_named += 1
        age = None if w.is_primary else backend.workspace_age_hours(w.path)
        if age is not None and age > max_hours:
            stale_count += 1
        is_dirty = None
        if w.path.is_dir() and not w.bare:
            st = backend.dirty_status(w.path, fast_untracked=True)
            is_dirty = bool(st.entries or st.in_progress)
            if not w.is_primary and is_dirty:
                dirty_count += 1
        wt_reports.append(
            {
                "path": str(w.path),
                "isPrimary": w.is_primary,
                "branch": w.branch,
                "detached": w.detached,
                "head": w.head[:12] if w.head else None,
                "sparse": w.sparse,
                "profile": w.profile,
                "mergedIntoBase": merged,
                "dirty": is_dirty,
                "ageHours": round(age, 1) if age is not None else None,
            }
        )

    return {
        "repository": primary.name,
        "path": str(primary),
        "baseRef": base_ref,
        "hasProfiles": profiles_doc["hasConfigFile"],
        "profiles": sorted(profiles_doc["profiles"]),
        "tuned": tune_state["tuned"],
        "missingTuneKeys": tune_state["missing"],
        "extraWorktrees": max(0, len(workspaces) - 1),
        "sparseWorktrees": sparse_count,
        "fullWorktrees": full_count,
        "mergedDetachedWorktrees": merged_detached,
        "mergedNamedWorktrees": merged_named,
        "staleWorktrees": stale_count,
        "dirtyExtraWorktrees": dirty_count,
        "nestedViolations": nested,
        "worktrees": wt_reports,
    }


def cmd_audit(args: argparse.Namespace, backend: VcsBackend) -> dict:
    repos = _discover_repos(args.repo, args.workspace)
    seen_primary: set[Path] = set()
    reports: list[dict] = []
    skipped: list[dict] = []
    enable_fsmonitor: bool | None = False if not _resolve_fsmonitor(args) else None
    for rp in repos:
        try:
            root = backend.repo_root(rp)
            primary = backend.primary_root(root)
            if primary in seen_primary:
                continue
            seen_primary.add(primary)
            reports.append(_audit_one(primary, backend, args.base, args.max_worktree_hours, enable_fsmonitor=enable_fsmonitor))
        except WorktreeError as exc:
            skipped.append({"path": str(rp), "reason": exc.code, "message": exc.message})
    return {
        "schemaVersion": SCHEMA_VERSION,
        "action": "audit",
        "repositoryCount": len(reports),
        "repositories": reports,
        "skipped": skipped,
    }


def cmd_tune(args: argparse.Namespace, backend: VcsBackend) -> dict:
    repos = _discover_repos(args.repo, args.workspace)
    seen_primary: set[Path] = set()
    results: list[dict] = []
    enable_fsmonitor = _resolve_fsmonitor(args)
    for rp in repos:
        root = backend.repo_root(rp)
        primary = backend.primary_root(root)
        if primary in seen_primary:
            continue
        seen_primary.add(primary)
        res = backend.tune_repo(primary, TUNE_SETTINGS, dry_run=args.dry_run, enable_fsmonitor=enable_fsmonitor)
        results.append({"repository": primary.name, "path": str(primary), **res})
    return {
        "schemaVersion": SCHEMA_VERSION,
        "action": "tune",
        "dryRun": args.dry_run,
        "repositoryCount": len(results),
        "repositories": results,
    }


def _emit_human(payload: dict) -> None:
    action = payload.get("action")
    if action == "audit":
        for r in payload["repositories"]:
            print(
                f"{r['repository']}: extra_wt={r['extraWorktrees']} "
                f"(sparse={r['sparseWorktrees']}, full={r['fullWorktrees']}, "
                f"merged_detached={r['mergedDetachedWorktrees']}, dirty={r['dirtyExtraWorktrees']}, "
                f"stale={r['staleWorktrees']}, nested={len(r['nestedViolations'])}) "
                f"profiles={r['hasProfiles']} tuned={r['tuned']}"
            )
            for nv in r["nestedViolations"]:
                print(f"  NESTED VIOLATION: {nv['nested']} inside {nv['inside']}")
        return
    if action == "tune":
        for r in payload["repositories"]:
            print(f"{r['repository']}: tuned={r['tuned']} changed={len(r['changed'])} unchanged={len(r['unchanged'])}")
        return
    print(json.dumps(payload, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", default="git", help="VCS backend (default: git)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_open = sub.add_parser("open", help="Create a lean worktree using --no-checkout + cone sparse-checkout")
    p_open.add_argument("--repo", default=".", help="Repository path")
    target = p_open.add_mutually_exclusive_group(required=True)
    target.add_argument("--branch", help="Branch to create or check out")
    target.add_argument("--detach", action="store_true", help="Create a detached HEAD worktree")
    p_open.add_argument("--base", help="Base ref (default: repository trunk or HEAD)")
    p_open.add_argument("--profile", help=f"Profile from {PROFILE_FILENAME} (default: 'default' or 'full')")
    p_open.add_argument("--worktrees-root", help="Parent directory for sibling worktrees")
    p_open.add_argument("--slug", help="Worktree directory name under worktrees-root")
    p_open.add_argument("--reuse", action="store_true", help="Reuse an existing clean matching worktree")
    p_open.add_argument("--force-cap-reason", help="Documented reason when bypassing extra-worktree cap")
    p_open.add_argument("--max-worktrees", type=int, default=DEFAULT_MAX_WORKTREES)
    p_open.add_argument("--no-fsmonitor", action="store_true", help="Disable worktree core.fsmonitor (sandbox-safe)")
    p_open.add_argument("--json", action="store_true")

    p_shrink = sub.add_parser("shrink", help="Safely narrow an existing full or broad worktree in place")
    p_shrink.add_argument("--path", default=".", help="Worktree path")
    p_shrink.add_argument("--profile", default="default", help="Target profile name")
    p_shrink.add_argument("--allow-primary", action="store_true", help="Allow shrinking primary checkout")
    p_shrink.add_argument("--no-fsmonitor", action="store_true", help="Disable worktree core.fsmonitor (sandbox-safe)")
    p_shrink.add_argument("--dry-run", action="store_true")
    p_shrink.add_argument("--json", action="store_true")

    p_close = sub.add_parser("close", help="Verify clean & merged, then safely remove one linked worktree")
    p_close.add_argument("--path", required=True, help="Linked worktree path to close")
    p_close.add_argument("--into", help="Integration branch/ref HEAD must already be merged into")
    p_close.add_argument("--delete-branch", action="store_true", help="Also delete the merged local branch (git branch -d)")
    p_close.add_argument("--clean-ignored", action="store_true", help="Remove ignored artifacts if they block removal")
    p_close.add_argument("--dry-run", action="store_true")
    p_close.add_argument("--json", action="store_true")

    p_prune = sub.add_parser("prune-merged", help="Preview or clean merged linked worktrees safely")
    p_prune.add_argument("--repo", default=".", help="Repository path")
    p_prune.add_argument("--into", help="Target branch/ref HEAD must already be merged into (default: trunk)")
    p_prune.add_argument("--include-detached", action="store_true", help="Also consider merged detached HEAD worktrees")
    p_prune.add_argument("--delete-branches", action="store_true", help="Delete merged branches with -d on apply")
    p_prune.add_argument("--clean-ignored", action="store_true", help="Remove ignored artifacts blocking removal")
    p_prune.add_argument("--measure-size", action="store_true", help="Walk eligible dry-run trees to compute bytes")
    p_prune.add_argument("--apply", action="store_true", help="Apply removals (defaults to dry-run preview)")
    p_prune.add_argument("--json", action="store_true")

    p_audit = sub.add_parser("audit", help="Inspect worktree count, sparse state, nesting, and Git tuning")
    p_audit.add_argument("--repo", action="append", default=[], help="Repository path (repeatable)")
    p_audit.add_argument("--workspace", help="Directory containing multiple repositories")
    p_audit.add_argument("--base", help="Base ref for merged checks")
    p_audit.add_argument("--max-worktree-hours", type=float, default=DEFAULT_STALE_HOURS)
    p_audit.add_argument("--no-fsmonitor", action="store_true", help="Require worktree core.fsmonitor=false")
    p_audit.add_argument("--json", action="store_true")

    p_tune = sub.add_parser("tune", help="Apply low-write local Git settings (incremental maintenance, sparse index)")
    p_tune.add_argument("--repo", action="append", default=[], help="Repository path (repeatable)")
    p_tune.add_argument("--workspace", help="Directory containing multiple repositories")
    p_tune.add_argument("--no-fsmonitor", action="store_true", help="Disable worktree core.fsmonitor (sandbox-safe)")
    p_tune.add_argument("--dry-run", action="store_true")
    p_tune.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "open": cmd_open,
        "shrink": cmd_shrink,
        "close": cmd_close,
        "prune-merged": cmd_prune_merged,
        "audit": cmd_audit,
        "tune": cmd_tune,
    }
    try:
        backend = get_backend(args.backend)
        result = handlers[args.command](args, backend)
    except WorktreeError as exc:
        err_payload = {
            "schemaVersion": SCHEMA_VERSION,
            "action": args.command,
            "ok": False,
            "error": exc.code,
            "message": exc.message,
            **exc.details,
        }
        if getattr(args, "json", False):
            print(json.dumps(err_payload, sort_keys=True))
        else:
            print(f"agent_worktree: {exc.code}: {exc.message}", file=sys.stderr)
        return exc.exit_code
    if getattr(args, "json", False):
        print(json.dumps(result, sort_keys=True))
    else:
        _emit_human(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
