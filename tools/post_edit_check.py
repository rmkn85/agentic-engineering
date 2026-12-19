#!/usr/bin/env python3
"""Immediate single-file static checker for PostToolUse / PreInvocation hooks."""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("post_edit_check.py requires Python 3.12+")

AE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAX_LINES = 15


def log_incident(root: Path, kind: str, detail: str, file_path: str = "") -> None:
    cache = root / ".agent-cache"
    cache.mkdir(parents=True, exist_ok=True)
    row = {
        "schema": "hook-incident/v1",
        "kind": kind,
        "tool": "post_edit_check",
        "file": file_path,
        "detail": detail,
        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    with (cache / "hook-incidents.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _resolve_tool(root: Path, ae_root: Path, name: str) -> str | None:
    for rel in (f".venv/bin/{name}", f".venv/Scripts/{name}.exe", f"node_modules/.bin/{name}"):
        cand = root / rel
        if cand.is_file():
            return str(cand)
    tools_dir = ae_root / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    try:
        import toolchain
        info = toolchain.doctor(repo=root)
        if info.get("ready"):
            ext = ".exe" if os.name == "nt" else ""
            cand = Path(info["bin_dir"]) / f"{name}{ext}"
            if cand.is_file():
                return str(cand)
    except Exception:
        pass
    return shutil.which(name)


def _repo_custom_linter(root: Path, suffix: str, rel: str) -> list[str] | None:
    eff_path = root / ".agent" / "efficiency.json"
    if not eff_path.is_file():
        return None
    try:
        cfg = json.loads(eff_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    linters = cfg.get("post_edit_linters", {})
    cmd = linters.get(suffix) if isinstance(linters, dict) else None
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        return None
    return [rel if part == "{file}" else part for part in cmd]


def _run_linter(root: Path, cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=15, check=False)
    combined = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    lines = [ln.rstrip() for ln in combined.splitlines() if ln.strip()]
    return proc.returncode, "\n".join(lines)


def _check_python(root: Path, target: Path, rel: str, ae_root: Path) -> tuple[int, str]:
    ruff = _resolve_tool(root, ae_root, "ruff")
    if ruff:
        code, out = _run_linter(root, [ruff, "check", "--output-format=concise", "--no-fix", rel])
        if code == 2:
            return 2, out or "ruff execution error"
        return (1 if code != 0 else 0), out
    try:
        ast.parse(target.read_text(encoding="utf-8"), filename=rel)
        return 0, ""
    except SyntaxError as exc:
        return 1, f"{rel}:{exc.lineno or 1}:{exc.offset or 0}: SyntaxError {exc.msg}"


def _check_gd(root: Path, rel: str) -> tuple[int, str]:
    for cand in (root / ".verification/toolchains/gdtoolkit/bin/gdlint",):
        if cand.is_file():
            code, out = _run_linter(root, [str(cand), rel])
            return (1 if code != 0 else 0), out
    gdlint = shutil.which("gdlint")
    if gdlint:
        code, out = _run_linter(root, [gdlint, rel])
        return (1 if code != 0 else 0), out
    return 0, ""


def _check_js(root: Path, rel: str, ae_root: Path) -> tuple[int, str]:
    eslint = _resolve_tool(root, ae_root, "eslint")
    if eslint:
        code, out = _run_linter(root, [eslint, "-f", "compact", rel])
        return (1 if code != 0 else 0), out
    if Path(rel).suffix.lower() in (".js", ".mjs", ".cjs"):
        node = shutil.which("node")
        if node:
            code, out = _run_linter(root, [node, "--check", rel])
            return (1 if code != 0 else 0), out
    return 0, ""


def _check_json(target: Path, rel: str) -> tuple[int, str]:
    try:
        json.loads(target.read_text(encoding="utf-8"))
        return 0, ""
    except json.JSONDecodeError as exc:
        return 1, f"{rel}:{exc.lineno}:{exc.colno}: JSONDecodeError {exc.msg}"


def _check_toml(target: Path, rel: str) -> tuple[int, str]:
    try:
        tomllib.loads(target.read_text(encoding="utf-8"))
        return 0, ""
    except tomllib.TOMLDecodeError as exc:
        return 1, f"{rel}:1: TOMLDecodeError {exc}"


def _check_sh(root: Path, rel: str) -> tuple[int, str]:
    bash = shutil.which("bash")
    if not bash:
        return 0, ""
    code, out = _run_linter(root, [bash, "-n", rel])
    return (1 if code != 0 else 0), out


def _dispatch_linter(root: Path, target: Path, rel: str, ae_root: Path) -> tuple[int, str]:
    suffix = target.suffix.lower()
    if (custom := _repo_custom_linter(root, suffix, rel)) is not None:
        code, out = _run_linter(root, custom)
        return (1 if code != 0 else 0), out
    handlers = {
        ".py": lambda: _check_python(root, target, rel, ae_root),
        ".gd": lambda: _check_gd(root, rel),
        ".json": lambda: _check_json(target, rel),
        ".toml": lambda: _check_toml(target, rel),
        ".sh": lambda: _check_sh(root, rel),
    }
    for ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"):
        handlers[ext] = lambda: _check_js(root, rel, ae_root)
    handler = handlers.get(suffix)
    return handler() if handler else (0, "")


def _log_edit_telemetry(root: Path, ae_root: Path, ext: str, code: int, issues: int) -> None:
    try:
        tools_dir = str(ae_root / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import telemetry_log

        event = "clean" if code == 0 else ("lint_issues" if code == 1 else "error")
        telemetry_log.record_event(root, "post_edit_check", event, {"ext": ext, "issues": issues}, ae_root=ae_root)
    except (ImportError, OSError, ValueError):
        pass


def check_file(root: Path, file_path: Path, ae_root: Path = AE_ROOT, max_lines: int = DEFAULT_MAX_LINES) -> tuple[int, str]:
    """Run single-file static check; returns `(exit_code, compact_message)`."""
    resolved_root = root.resolve()
    target = (resolved_root / file_path).resolve() if not file_path.is_absolute() else file_path.resolve()
    if not target.is_relative_to(resolved_root) or not target.is_file():
        return 0, ""
    rel = target.relative_to(resolved_root).as_posix()
    ext = target.suffix.lower()
    try:
        code, out = _dispatch_linter(resolved_root, target, rel, ae_root)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        msg = f"HOOK_ERROR post_edit_check ({rel}): {exc}"
        log_incident(resolved_root, "hook_error", str(exc), rel)
        _log_edit_telemetry(resolved_root, ae_root, ext, 2, 1)
        return 2, msg
    if code == 2:
        msg = f"HOOK_ERROR post_edit_check ({rel}): {out}"
        log_incident(resolved_root, "hook_error", out, rel)
        _log_edit_telemetry(resolved_root, ae_root, ext, 2, 1)
        return 2, msg
    if code == 0 or not out.strip():
        _log_edit_telemetry(resolved_root, ae_root, ext, 0, 0)
        return 0, ""
    lines = [ln for ln in out.splitlines() if ln.strip()]
    shown = lines[:max_lines]
    extra = f"\n+{len(lines) - max_lines} more" if len(lines) > max_lines else ""
    _log_edit_telemetry(resolved_root, ae_root, ext, 1, len(lines))
    return 1, f"POST_EDIT_LINT {rel} issues={len(lines)}:\n" + "\n".join(shown) + extra


def _changed_files(root: Path) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for args in (("diff", "--name-only", "-z"), ("ls-files", "-o", "--exclude-standard", "-z")):
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
        if proc.returncode != 0:
            continue
        for raw in proc.stdout.split(b"\0"):
            rel = raw.decode("utf-8", errors="replace").strip()
            if not rel or rel in seen or rel.startswith((".agent-cache/", ".worktrees/")):
                continue
            seen.add(rel)
            out.append(Path(rel))
            if len(out) >= 20:
                return out
    return out


def check_changed(root: Path, ae_root: Path = AE_ROOT, max_lines: int = DEFAULT_MAX_LINES) -> tuple[int, str]:
    """Run single-file static checks across dirty and untracked files (capped at 20)."""
    worst = 0
    msgs: list[str] = []
    for rel in _changed_files(root.resolve()):
        code, msg = check_file(root, rel, ae_root, max_lines)
        worst = max(worst, code)
        if msg:
            msgs.append(msg)
    return worst, "\n".join(msgs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--file", default=None)
    ap.add_argument("--changed", action="store_true", help="Check modified and untracked files (max 20)")
    ap.add_argument("--ae", default=str(AE_ROOT))
    ap.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.file and not args.changed:
        print("post_edit_check: pass --file <path> or --changed", file=sys.stderr)
        return 2
    if args.changed:
        code, msg = check_changed(Path(args.root), Path(args.ae), max(1, args.max_lines))
    else:
        code, msg = check_file(Path(args.root), Path(args.file), Path(args.ae), max(1, args.max_lines))
    if args.json:
        print(json.dumps({"clean": code == 0, "exit_code": code, "output": msg}))
    elif msg:
        print(msg)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
