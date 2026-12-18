#!/usr/bin/env python3
"""Cross-platform, hash-pinned standard efficiency toolchain bootstrapper."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit(
        f"toolchain.py requires Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+, "
        f"got {sys.version_info[0]}.{sys.version_info[1]}"
    )

AE_ROOT = Path(__file__).resolve().parents[1]
LOCK_JSON = AE_ROOT / "configs" / "toolchain.lock.json"
UV_PROJECT_DIR = AE_ROOT / "configs" / "toolchain"
UV_LOCK = UV_PROJECT_DIR / "uv.lock"
READY_SCHEMA = "agent-toolchain-ready/v1"
VENV_TOOLS = ("ast-grep", "sg", "ruff")
ALLOWED_PTH = frozenset({"_virtualenv.pth"})
MAX_ARCHIVE_ENTRIES = 2048
MAX_ARCHIVE_EXTRACT_BYTES = 256 * 1024 * 1024


class ToolchainError(RuntimeError):
    """Fail-closed bootstrap or verification failure."""


def platform_key(system_name: str | None = None, machine_name: str | None = None) -> str:
    """Return canonical `<os>_<arch>` key matching configs/toolchain.lock.json."""
    sys_raw = (system_name or platform.system()).lower()
    mach_raw = (machine_name or platform.machine()).lower()
    os_map = {"linux": "linux", "darwin": "darwin", "windows": "windows"}
    arch_map = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}
    os_key = os_map.get(sys_raw)
    arch_key = arch_map.get(mach_raw)
    if os_key == "linux" and arch_key == "arm64":
        arch_key = "aarch64"
    elif os_key == "darwin" and arch_key == "aarch64":
        arch_key = "arm64"
    if not os_key or not arch_key:
        raise ToolchainError(f"Unsupported platform: {sys_raw}/{mach_raw}")
    return f"{os_key}_{arch_key}"


def default_cache_dir(repo: Path | None = None) -> Path:
    """Resolve toolchain cache directory without inventing external locations."""
    env_dir = os.environ.get("AE_TOOLCHAIN_CACHE")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if repo is not None:
        resolved = repo.resolve()
        for candidate in (
            resolved / ".agent-cache",
            resolved.parent / ".agent-cache",
            AE_ROOT.parent / ".agent-cache",
            AE_ROOT / ".agent-cache",
        ):
            if (candidate / "toolchain").is_dir():
                return candidate.resolve()
        if (resolved.parent / "tools" / "make").is_file():
            return (resolved.parent / ".agent-cache").resolve()
        return (resolved / ".agent-cache").resolve()
    if (AE_ROOT.parent / ".agent-cache").is_dir() or (AE_ROOT.parent / "tools" / "make").is_file():
        return (AE_ROOT.parent / ".agent-cache").resolve()
    return (AE_ROOT / ".agent-cache").resolve()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_lock(lock_path: Path = LOCK_JSON, uv_lock_path: Path = UV_LOCK) -> tuple[dict, str]:
    """Load and validate toolchain.lock.json and return `(data, combined_lock_sha256)`."""
    if not lock_path.is_file() or not uv_lock_path.is_file():
        raise ToolchainError("Missing toolchain lockfiles in configs/")
    raw_json = lock_path.read_bytes()
    raw_uv = uv_lock_path.read_bytes()
    data = json.loads(raw_json.decode("utf-8"))
    if data.get("schema") != "agent-toolchain-lock/v1" or not isinstance(data.get("tools"), dict):
        raise ToolchainError("Invalid configs/toolchain.lock.json schema")
    parts = [raw_json, raw_uv]
    if lock_path == LOCK_JSON and (ae_jq_src := AE_ROOT / "tools" / "ae_jq.py").is_file():
        parts.append(ae_jq_src.read_bytes())
    combined = _sha256_bytes(b"\n".join(parts))
    return data, combined


def toolchain_dir_for(cache_dir: Path, lock_sha: str, plat: str) -> Path:
    return cache_dir / "toolchain" / f"{lock_sha[:16]}-{plat}"


def _download_https(url: str, max_bytes: int) -> bytes:
    if not url.startswith("https://"):
        raise ToolchainError(f"Refusing non-HTTPS URL: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "ae-toolchain/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        chunks: list[bytes] = []
        total = 0
        while True:
            block = resp.read(65536)
            if not block:
                break
            total += len(block)
            if total > max_bytes:
                raise ToolchainError(f"Download exceeded max_bytes={max_bytes}: {url}")
            chunks.append(block)
    return b"".join(chunks)


def _safe_member_path(name: str) -> PurePosixPath:
    posix = PurePosixPath(name)
    if not name or posix.is_absolute() or ".." in posix.parts:
        raise ToolchainError(f"Unsafe archive member path: {name!r}")
    return posix


def _validate_tar_member(info: tarfile.TarInfo, seen: set[str], max_bytes: int, total_size: int) -> tuple[str, int]:
    norm = _safe_member_path(info.name).as_posix()
    if norm in seen:
        raise ToolchainError(f"Duplicate archive member: {norm}")
    seen.add(norm)
    if info.issym() or info.islnk():
        raise ToolchainError(f"Archive contains disallowed link: {norm}")
    if not (info.isfile() or info.isdir()):
        raise ToolchainError(f"Archive contains unsupported entry type: {norm}")
    new_total = total_size + max(0, info.size)
    if new_total > MAX_ARCHIVE_EXTRACT_BYTES or info.size > max_bytes:
        raise ToolchainError("Archive size exceeds allowed bounds")
    return norm, new_total


def _extract_from_tar_gz(archive_bytes: bytes, member_name: str, max_bytes: int) -> bytes:
    seen: set[str] = set()
    total_size = 0
    target_norm = _safe_member_path(member_name).as_posix()
    found_bytes: bytes | None = None
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        for count, info in enumerate(tf, 1):
            if count > MAX_ARCHIVE_ENTRIES:
                raise ToolchainError("Archive exceeds entry count limit")
            norm, total_size = _validate_tar_member(info, seen, max_bytes, total_size)
            if norm != target_norm:
                continue
            if not info.isfile():
                raise ToolchainError(f"Target member is not a regular file: {member_name}")
            if (fh := tf.extractfile(info)) is None:
                raise ToolchainError(f"Could not extract member: {member_name}")
            found_bytes = fh.read()
    if found_bytes is None:
        raise ToolchainError(f"Expected member missing from tar.gz: {member_name}")
    return found_bytes


def _extract_from_zip(archive_bytes: bytes, member_name: str, max_bytes: int) -> bytes:
    seen: dict[str, str] = {}
    total_size = 0
    target_norm = _safe_member_path(member_name).as_posix()
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
        for count, info in enumerate(zf.infolist(), 1):
            if count > MAX_ARCHIVE_ENTRIES:
                raise ToolchainError("Zip archive exceeds entry count limit")
            norm = _safe_member_path(info.filename).as_posix()
            if norm in seen:
                raise ToolchainError(f"Duplicate zip member: {norm}")
            seen[norm] = info.filename
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ToolchainError(f"Zip contains disallowed symlink: {norm}")
            total_size += max(0, info.file_size)
            if total_size > MAX_ARCHIVE_EXTRACT_BYTES or info.file_size > max_bytes:
                raise ToolchainError("Zip archive exceeds size limit")
        if target_norm not in seen:
            raise ToolchainError(f"Expected member missing from zip: {member_name}")
        return zf.read(seen[target_norm])


def extract_verified_binary(raw: bytes, spec: dict) -> bytes:
    """Verify archive SHA-256 and safely extract the single target binary."""
    max_bytes = int(spec["max_bytes"])
    if len(raw) > max_bytes:
        raise ToolchainError(f"Artifact exceeds max_bytes={max_bytes}")
    got = _sha256_bytes(raw)
    if got != spec["sha256"]:
        raise ToolchainError(f"SHA-256 mismatch for {spec['binary_name']}: {got} != {spec['sha256']}")
    kind = spec["archive_type"]
    if kind == "raw":
        return raw
    if kind == "tar.gz":
        return _extract_from_tar_gz(raw, spec["member"], max_bytes)
    if kind == "zip":
        return _extract_from_zip(raw, spec["member"], max_bytes)
    raise ToolchainError(f"Unsupported archive_type: {kind}")


def _write_executable(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".tmp-", delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    tmp_path.chmod(0o755)
    tmp_path.replace(dest)


def _verify_no_unexpected_pth(venv_dir: Path) -> None:
    for pattern in ("lib/python*/site-packages", "lib64/python*/site-packages", "Lib/site-packages"):
        for site in venv_dir.glob(pattern):
            for pth in site.glob("*.pth"):
                if pth.name not in ALLOWED_PTH:
                    raise ToolchainError(f"Unexpected .pth startup hook in toolchain venv: {pth.name}")


def _link_or_copy_venv_tool(venv_bin: Path, bin_dir: Path, name: str, is_win: bool) -> Path:
    exe = f"{name}.exe" if is_win else name
    src = venv_bin / exe
    if not src.is_file():
        raise ToolchainError(f"Missing expected venv tool binary: {src}")
    dst = bin_dir / exe
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    if is_win:
        shutil.copy2(src, dst)
    else:
        dst.symlink_to(src)
    return dst


def _default_uv_sync(uv_bin: Path, venv_dir: Path, uv_project: Path) -> None:
    env = {
        **os.environ,
        "UV_PROJECT_ENVIRONMENT": str(venv_dir),
        "UV_LINK_MODE": "copy",
    }
    cmd = [
        str(uv_bin), "sync", "--project", str(uv_project),
        "--python", "3.12", "--locked", "--no-dev", "--link-mode=copy",
    ]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=300)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[-800:]
        raise ToolchainError(f"uv sync failed: {detail}")


def _expected_bin_names(lock_data: dict, plat: str) -> list[str]:
    is_win = plat.startswith("windows_")
    ext = ".exe" if is_win else ""
    names = [spec["targets"][plat]["binary_name"] for spec in lock_data["tools"].values()]
    names.extend(f"{t}{ext}" for t in VENV_TOOLS)
    names.append("ae-python.cmd" if is_win else "ae-python")
    names.append("ae-jq.cmd" if is_win else "ae-jq")
    return names


def _install_ae_jq(tc_dir: Path, bin_dir: Path, is_win: bool) -> dict[str, str]:
    src = AE_ROOT / "tools" / "ae_jq.py"
    if not src.is_file():
        raise ToolchainError(f"Missing ae_jq.py source: {src}")
    lib_dir = tc_dir / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    lib_dst = lib_dir / "ae_jq.py"
    shutil.copy2(src, lib_dst)
    dst = bin_dir / ("ae-jq.cmd" if is_win else "ae-jq")
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    if is_win:
        wrapper = b'@echo off\r\nset "AE_JQ_BIN=%~dp0jq.exe"\r\n"%~dp0..\\venv\\Scripts\\python.exe" "%~dp0..\\lib\\ae_jq.py" %*\r\n'
    else:
        wrapper = b'#!/bin/sh\nDIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\nAE_JQ_BIN="$DIR/jq" exec "$DIR/ae-python" "$DIR/../lib/ae_jq.py" "$@"\n'
    _write_executable(dst, wrapper)
    return {"ae_jq.py": _sha256_file(lib_dst)}


def _check_ae_jq_lib(tc_dir: Path, receipt: dict) -> bool:
    lib_file = tc_dir / "lib" / "ae_jq.py"
    recorded = receipt.get("lib", {})
    if not isinstance(recorded, dict) or not lib_file.is_file():
        return False
    cur_sha = _sha256_file(lib_file)
    if cur_sha != recorded.get("ae_jq.py"):
        return False
    src = AE_ROOT / "tools" / "ae_jq.py"
    return not src.is_file() or cur_sha == _sha256_file(src)


def _check_ready_receipt(tc_dir: Path, lock_sha: str, lock_data: dict, plat: str) -> dict | None:
    receipt_path = tc_dir / "ready.json"
    if not receipt_path.is_file():
        return None
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if receipt.get("schema") != READY_SCHEMA or receipt.get("lock_sha256") != lock_sha:
        return None
    if receipt.get("platform") != plat or not _check_ae_jq_lib(tc_dir, receipt):
        return None
    venv_py = tc_dir / "venv" / ("Scripts/python.exe" if plat.startswith("windows_") else "bin/python")
    if not venv_py.is_file():
        return None
    bin_dir = tc_dir / "bin"
    recorded = receipt.get("binaries", {})
    for name in _expected_bin_names(lock_data, plat):
        candidate = bin_dir / name
        if not candidate.is_file() or _sha256_file(candidate) != recorded.get(name):
            return None
    return receipt


def prepare(
    cache_dir: Path | None = None,
    *,
    plat: str | None = None,
    fetcher: Callable[[str, int], bytes] | None = None,
    uv_syncer: Callable[[Path, Path, Path], None] | None = None,
    lock_path: Path = LOCK_JSON,
    uv_lock_path: Path = UV_LOCK,
    uv_project_dir: Path = UV_PROJECT_DIR,
) -> dict:
    """Materialize the pinned standard toolchain idempotently."""
    plat_key = plat or platform_key()
    lock_data, lock_sha = load_lock(lock_path, uv_lock_path)
    root_cache = (cache_dir or default_cache_dir()).resolve()
    tc_dir = toolchain_dir_for(root_cache, lock_sha, plat_key)
    existing = _check_ready_receipt(tc_dir, lock_sha, lock_data, plat_key)
    if existing is not None:
        return {"status": "ready", "cached": True, **existing}

    bin_dir = tc_dir / "bin"
    venv_dir = tc_dir / "venv"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fetch_fn = fetcher or _download_https

    for tool_name, meta in lock_data["tools"].items():
        targets = meta.get("targets", {})
        if plat_key not in targets:
            raise ToolchainError(f"Tool {tool_name} has no lock entry for {plat_key}")
        spec = targets[plat_key]
        raw = fetch_fn(spec["url"], int(spec["max_bytes"]))
        binary_bytes = extract_verified_binary(raw, spec)
        _write_executable(bin_dir / spec["binary_name"], binary_bytes)

    is_win = plat_key.startswith("windows_")
    uv_bin = bin_dir / ("uv.exe" if is_win else "uv")
    (uv_syncer or _default_uv_sync)(uv_bin, venv_dir, uv_project_dir)
    _verify_no_unexpected_pth(venv_dir)

    venv_bin = venv_dir / ("Scripts" if is_win else "bin")
    for tool_name in VENV_TOOLS:
        _link_or_copy_venv_tool(venv_bin, bin_dir, tool_name, is_win)
    py_src = venv_bin / ("python.exe" if is_win else "python")
    if not py_src.is_file():
        raise ToolchainError(f"Missing venv python interpreter: {py_src}")
    py_dst = bin_dir / ("ae-python.cmd" if is_win else "ae-python")
    if py_dst.exists() or py_dst.is_symlink():
        py_dst.unlink()
    if is_win:
        wrapper = b'@echo off\r\n"%~dp0..\\venv\\Scripts\\python.exe" %*\r\n'
    else:
        wrapper = b'#!/bin/sh\nDIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\nexec "$DIR/../venv/bin/python" "$@"\n'
    _write_executable(py_dst, wrapper)
    lib_hashes = _install_ae_jq(tc_dir, bin_dir, is_win)

    binaries = {name: _sha256_file(bin_dir / name) for name in _expected_bin_names(lock_data, plat_key)}
    receipt = {
        "schema": READY_SCHEMA,
        "lock_sha256": lock_sha,
        "platform": plat_key,
        "bin_dir": str(bin_dir),
        "venv_dir": str(venv_dir),
        "binaries": binaries,
        "lib": lib_hashes,
    }
    (tc_dir / "ready.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return {"status": "ready", "cached": False, **receipt}


def doctor(
    cache_dir: Path | None = None,
    *,
    repo: Path | None = None,
    plat: str | None = None,
    lock_path: Path = LOCK_JSON,
    uv_lock_path: Path = UV_LOCK,
) -> dict:
    """Verify prepared toolchain offline without downloading anything."""
    plat_key = plat or platform_key()
    lock_data, lock_sha = load_lock(lock_path, uv_lock_path)
    root_cache = (cache_dir or default_cache_dir(repo)).resolve()
    tc_dir = toolchain_dir_for(root_cache, lock_sha, plat_key)
    receipt = _check_ready_receipt(tc_dir, lock_sha, lock_data, plat_key)
    if receipt is not None:
        return {
            "ready": True,
            "bin_dir": receipt["bin_dir"],
            "ae_python": str(Path(receipt["bin_dir"]) / ("ae-python.cmd" if plat_key.startswith("windows_") else "ae-python")),
            "venv_python": str(Path(receipt["venv_dir"]) / ("Scripts/python.exe" if plat_key.startswith("windows_") else "bin/python")),
            "tools": sorted(receipt["binaries"].keys()),
            "missing": [],
        }
    bin_dir = tc_dir / "bin"
    expected = _expected_bin_names(lock_data, plat_key)
    missing = [name for name in expected if not (bin_dir / name).is_file()]
    return {
        "ready": False,
        "bin_dir": str(bin_dir),
        "ae_python": None,
        "tools": [],
        "missing": missing,
        "action": f"python3 {AE_ROOT / 'tools' / 'toolchain.py'} prepare --cache-dir {root_cache}",
    }


def _cmd_prepare(args: argparse.Namespace) -> int:
    cache = Path(args.cache_dir) if args.cache_dir else None
    result = prepare(cache, plat=args.platform)
    if args.json:
        print(json.dumps(result))
    else:
        print(f"TOOLCHAIN_READY cached={result['cached']} bin={result['bin_dir']} tools={len(result['binaries'])}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cache = Path(args.cache_dir) if args.cache_dir else None
    repo = Path(args.repo) if args.repo else None
    info = doctor(cache, repo=repo, plat=args.platform)
    if args.json:
        print(json.dumps(info))
    elif info["ready"]:
        print(f"TOOLCHAIN_OK bin={info['bin_dir']} tools={','.join(info['tools'])}")
    else:
        print(f"TOOLCHAIN_MISSING missing={','.join(info['missing'])} action=\"{info['action']}\"")
    return 0 if info["ready"] else 1


def _cmd_bin_dir(args: argparse.Namespace) -> int:
    cache = Path(args.cache_dir) if args.cache_dir else None
    repo = Path(args.repo) if args.repo else None
    info = doctor(cache, repo=repo, plat=args.platform)
    if not info["ready"]:
        print(f"TOOLCHAIN_MISSING action=\"{info['action']}\"", file=sys.stderr)
        return 1
    print(info["bin_dir"])
    return 0


def _cmd_env(args: argparse.Namespace) -> int:
    cache = Path(args.cache_dir) if args.cache_dir else None
    repo = Path(args.repo) if args.repo else None
    info = doctor(cache, repo=repo, plat=args.platform)
    if not info["ready"]:
        print(f"TOOLCHAIN_MISSING action=\"{info['action']}\"", file=sys.stderr)
        return 1
    sep = ";" if platform_key(None, None).startswith("windows_") else ":"
    print(f'export PATH="{info["bin_dir"]}{sep}$PATH"')
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn, help_txt in (
        ("prepare", _cmd_prepare, "Download, hash-verify, and sync the standard toolchain"),
        ("doctor", _cmd_doctor, "Verify toolchain readiness offline"),
        ("bin-dir", _cmd_bin_dir, "Print resolved toolchain bin directory"),
        ("env", _cmd_env, "Print shell PATH export for toolchain"),
    ):
        sp = sub.add_parser(name, help=help_txt)
        sp.add_argument("--cache-dir", default=None)
        sp.add_argument("--platform", default=None)
        if name != "prepare":
            sp.add_argument("--repo", default=None)
        if name in ("prepare", "doctor"):
            sp.add_argument("--json", action="store_true")
        sp.set_defaults(func=fn)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ToolchainError as exc:
        print(f"TOOLCHAIN_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
