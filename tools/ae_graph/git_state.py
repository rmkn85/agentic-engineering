"""Lock-free Git scope resolution, live-disk hashing, sparse blob reading, and ownership maps."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Self

from .schema import ScopeInfo

SKIP_DIRS = frozenset({
    ".git", ".agent-cache", ".worktrees", "__pycache__", "node_modules", ".venv", "venv",
})


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _git_cmd(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args],
        capture_output=True, check=False, env=_git_env(),
    )


def _resolve_git_dirs(repo_root: Path) -> tuple[Path | None, Path | None]:
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        return dot_git, dot_git
    if dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None, None
        if raw.startswith("gitdir:"):
            target = Path(raw.split(":", 1)[1].strip())
            git_dir = target.resolve() if target.is_absolute() else (repo_root / target).resolve()
            common_file = git_dir / "commondir"
            if common_file.is_file():
                rel_common = common_file.read_text(encoding="utf-8", errors="replace").strip()
                cpath = Path(rel_common)
                common = cpath.resolve() if cpath.is_absolute() else (git_dir / cpath).resolve()
                return git_dir, common
            return git_dir, git_dir
    return None, None


def _lookup_packed_ref(common_dir: Path, ref_name: str) -> str:
    packed = common_dir / "packed-refs"
    if not packed.is_file():
        return ""
    try:
        for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line or line.startswith(("#", "^")):
                continue
            sha, sep, name = line.partition(" ")
            if sep and name.strip() == ref_name:
                return sha.strip()
    except OSError:
        return ""
    return ""


def read_head_fast(repo_root: Path) -> tuple[str, str]:
    """Read (branch, head_sha) directly from Git metadata without spawning subprocesses."""
    git_dir, common_dir = _resolve_git_dirs(repo_root)
    if git_dir is None or common_dir is None:
        return "nogit", "-"
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return "nogit", "-"
    try:
        content = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return "nogit", "-"
    if not content.startswith("ref:"):
        return "HEAD", content
    ref_name = content.split(":", 1)[1].strip()
    branch = ref_name.removeprefix("refs/heads/")
    ref_file = common_dir / ref_name
    if ref_file.is_file():
        try:
            return branch, ref_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return branch, ""
    return branch, _lookup_packed_ref(common_dir, ref_name)


def _is_multi_repo_parent(root: Path) -> bool:
    try:
        return any(
            child.is_dir() and not child.name.startswith(".") and (child / ".git").exists()
            for child in root.iterdir()
        )
    except OSError:
        return False


def _load_synced_from_packs(root: Path, out: dict[str, str]) -> None:
    lock = root / "axioms-packs.lock.json"
    if not lock.is_file():
        return
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    packs = data.get("packs") if isinstance(data, dict) else None
    if not isinstance(packs, dict):
        return
    source = str(data.get("source_repo") or data.get("source") or "upstream-pack")
    for pack_id, meta in packs.items():
        if not isinstance(meta, dict):
            continue
        files = meta.get("files")
        if isinstance(files, dict):
            for rel in files:
                out[Path(rel).as_posix()] = f"{source}:{pack_id}"
        dest = meta.get("target") or meta.get("dest")
        if isinstance(dest, str) and dest:
            out[Path(dest).as_posix().rstrip("/") + "/"] = f"{source}:{pack_id}"


def _load_synced_from_agent_cfg(root: Path, out: dict[str, str]) -> None:
    cfg = root / ".agent" / "synced-files.json"
    if not cfg.is_file():
        return
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for key, val in data.items():
        if isinstance(key, str) and isinstance(val, str):
            out[Path(key).as_posix()] = val


def load_synced_sources(root: Path) -> dict[str, str]:
    """Load declared upstream ownership map for synced/vendored files."""
    out: dict[str, str] = {}
    _load_synced_from_packs(root, out)
    _load_synced_from_agent_cfg(root, out)
    return out


def synced_label(rel: str, synced_sources: dict[str, str]) -> str:
    if rel in synced_sources:
        return synced_sources[rel]
    for prefix, src in synced_sources.items():
        if prefix.endswith("/") and rel.startswith(prefix):
            return src
    return ""


def _count_worktrees(common_dir: Path) -> int:
    wt_dir = common_dir / "worktrees"
    if not wt_dir.is_dir():
        return 1
    try:
        return 1 + sum(1 for item in wt_dir.iterdir() if item.is_dir())
    except OSError:
        return 1


def resolve_scope(repo_arg: Path) -> ScopeInfo:
    """Resolve exact checkout root, branch, HEAD, worktree state, and ownership map."""
    candidate = repo_arg.resolve()
    rev = _git_cmd(candidate, "rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir")
    if rev.returncode != 0:
        return ScopeInfo(
            repo_root=candidate, repo_name=candidate.name, is_git=False,
            git_dir=None, git_common_dir=None, branch="nogit", head_sha="-",
            is_worktree=False, worktree_count=0,
            is_multi_repo_parent=_is_multi_repo_parent(candidate),
            synced_sources=load_synced_sources(candidate),
        )
    lines = rev.stdout.decode("utf-8", errors="replace").splitlines()
    root = Path(lines[0]).resolve()
    git_dir_raw = Path(lines[1]) if len(lines) > 1 else root / ".git"
    common_raw = Path(lines[2]) if len(lines) > 2 else git_dir_raw
    git_dir = git_dir_raw.resolve() if git_dir_raw.is_absolute() else (candidate / git_dir_raw).resolve()
    common_dir = common_raw.resolve() if common_raw.is_absolute() else (candidate / common_raw).resolve()
    branch, head_sha = read_head_fast(root)
    return ScopeInfo(
        repo_root=root, repo_name=root.name, is_git=True,
        git_dir=git_dir, git_common_dir=common_dir,
        branch=branch, head_sha=head_sha,
        is_worktree=(git_dir != common_dir),
        worktree_count=_count_worktrees(common_dir),
        is_multi_repo_parent=False,
        synced_sources=load_synced_sources(root),
    )


def hash_file_blake2b(path: Path) -> str:
    digest = hashlib.blake2b(digest_size=16)
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"b2:{digest.hexdigest()}"


def _parse_ls_files_stage(raw: bytes) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    for rec in raw.split(b"\0"):
        if not rec or b"\t" not in rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        parts = meta.split(b" ")
        if len(parts) < 3 or parts[0] in (b"120000", b"160000"):
            continue
        rel = os.fsdecode(path_b)
        entries.setdefault(rel, {
            "blob_sha": parts[1].decode("ascii", errors="replace"),
            "dirty": 0,
            "untracked": 0,
            "content_hash": "",
        })
    return entries


def _walk_nongit_files(root: Path) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    for cur_root, dirs, names in os.walk(root):
        cur_path = Path(cur_root)
        kept: list[str] = []
        for d in sorted(dirs):
            if d in SKIP_DIRS or d.endswith("-Assets"):
                continue
            if (cur_path / d / ".git").exists():
                continue
            kept.append(d)
        dirs[:] = kept
        for name in sorted(names):
            fpath = cur_path / name
            if fpath.is_symlink() or not fpath.is_file():
                continue
            rel = fpath.relative_to(root).as_posix()
            try:
                chash = hash_file_blake2b(fpath)
            except OSError:
                continue
            entries[rel] = {"blob_sha": "", "dirty": 1, "untracked": 0, "content_hash": chash}
    return entries


def _mark_dirty(root: Path, entries: dict[str, dict], dirty_paths: set[str]) -> int:
    dirty_count = 0
    for rel in dirty_paths:
        if rel not in entries:
            continue
        entries[rel]["dirty"] = 1
        dirty_count += 1
        fpath = root / rel
        if fpath.is_file():
            try:
                entries[rel]["content_hash"] = hash_file_blake2b(fpath)
            except OSError:
                pass
    return dirty_count


def _add_untracked(root: Path, entries: dict[str, dict], untr_paths: set[str]) -> int:
    untr_count = 0
    for rel in untr_paths:
        if rel.startswith((".agent-cache/", ".worktrees/")):
            continue
        fpath = root / rel
        if not fpath.is_file() or fpath.is_symlink():
            continue
        try:
            chash = hash_file_blake2b(fpath)
        except OSError:
            continue
        entries[rel] = {"blob_sha": "", "dirty": 1, "untracked": 1, "content_hash": chash}
        untr_count += 1
    return untr_count


def enumerate_files(scope: ScopeInfo) -> tuple[dict[str, dict], int, int]:
    """Return (entries, dirty_count, untracked_count) honoring git excludes and live edits."""
    if not scope.is_git:
        if scope.is_multi_repo_parent:
            return {}, 0, 0
        entries = _walk_nongit_files(scope.repo_root)
        return entries, len(entries), 0

    ls_proc = _git_cmd(scope.repo_root, "ls-files", "-s", "-z")
    entries = _parse_ls_files_stage(ls_proc.stdout) if ls_proc.returncode == 0 else {}
    diff_proc = _git_cmd(scope.repo_root, "diff-files", "--name-only", "-z")
    dirty_paths = {os.fsdecode(p) for p in diff_proc.stdout.split(b"\0") if p} if diff_proc.returncode == 0 else set()
    untr_proc = _git_cmd(scope.repo_root, "ls-files", "-o", "--exclude-standard", "-z")
    untr_paths = {os.fsdecode(p) for p in untr_proc.stdout.split(b"\0") if p} if untr_proc.returncode == 0 else set()
    return entries, _mark_dirty(scope.repo_root, entries, dirty_paths), _add_untracked(scope.repo_root, entries, untr_paths)


class BatchBlobReader:
    """Persistent `git cat-file --batch` reader for unmaterialized sparse-worktree files."""

    def __init__(self, repo_root: Path):
        self.repo_root = repo_root
        self._proc: subprocess.Popen[bytes] | None = None

    def read_blob(self, blob_sha: str) -> bytes | None:
        if not blob_sha:
            return None
        if self._proc is None:
            self._proc = subprocess.Popen(
                ["git", "-c", "core.fsmonitor=false", "-C", str(self.repo_root), "cat-file", "--batch"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=_git_env(),
            )
        if self._proc.stdin is None or self._proc.stdout is None:
            return None
        try:
            self._proc.stdin.write(f"{blob_sha}\n".encode("ascii"))
            self._proc.stdin.flush()
            header = self._proc.stdout.readline().decode("ascii", errors="replace").strip()
            parts = header.split()
            if len(parts) < 3 or parts[1] != "blob":
                return None
            size = int(parts[2])
            data = self._proc.stdout.read(size)
            self._proc.stdout.read(1)
            return data if len(data) == size else None
        except (OSError, ValueError):
            return None

    def close(self) -> None:
        if self._proc is not None:
            if self._proc.stdin is not None:
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
