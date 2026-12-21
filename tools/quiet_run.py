#!/usr/bin/env python3
"""Cross-platform quiet command runner preserving full logs and emitting one receipt line."""
from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("quiet_run.py requires Python 3.12+")

USAGE = """usage: quiet-run -- command [args...]
Runs the command, keeps its full output in $QUIET_RUN_LOG_DIR (default .agent-cache/logs),
prints one PASS/FAIL line with log paths, and exits with the command's code.
--passthrough (or QUIET_RUN_PASSTHROUGH=1) prints stdout directly on exit 0 when <=20 lines and <=1536 bytes.
--timeout SECS (or QUIET_RUN_TIMEOUT=SECS, default 120) enforces a bounded wall timeout (exit 124 on timeout).
QUIET_RUN_INLINE_FAILURE=1 also prints the last $QUIET_RUN_TAIL_LINES (default 80) lines on failure."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_args(argv: list[str]) -> tuple[bool, str, list[str]] | int:
    passthrough = os.environ.get("QUIET_RUN_PASSTHROUGH", "0") == "1"
    timeout_raw = os.environ.get("QUIET_RUN_TIMEOUT", "120")
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("-h", "--help"):
            print(USAGE)
            return 0
        if tok == "--passthrough":
            passthrough = True
            idx += 1
        elif tok == "--timeout":
            if idx + 1 >= len(argv):
                print(USAGE, file=sys.stderr)
                return 64
            timeout_raw = argv[idx + 1]
            idx += 2
        elif tok.startswith("--timeout="):
            timeout_raw = tok.split("=", 1)[1]
            idx += 1
        elif tok == "--":
            idx += 1
            break
        else:
            break
    if not re.fullmatch(r"[1-9][0-9]*", timeout_raw):
        print(f"quiet-run: --timeout must be a positive integer (got '{timeout_raw}')", file=sys.stderr)
        return 64
    cmd = argv[idx:]
    if not cmd:
        print(USAGE, file=sys.stderr)
        return 64
    return passthrough, timeout_raw, cmd


def _tail_bytes(data: bytes, max_lines: int) -> bytes:
    if max_lines <= 0 or not data:
        return b""
    return b"".join(data.splitlines(keepends=True)[-max_lines:])


def _run_subprocess(cmd: list[str], log_path: Path, timeout_s: int) -> int:
    with log_path.open("wb") as sink:
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=sink,
                stderr=subprocess.STDOUT,
                start_new_session=(os.name == "posix"),
            )
        except FileNotFoundError as exc:
            sink.write(f"{exc}\n".encode())
            return 127
        except OSError as exc:
            sink.write(f"{exc}\n".encode())
            return 127 if exc.errno in (errno.ENOENT, errno.ENAMETOOLONG, errno.ENOTDIR) else 126
        try:
            return proc.wait(timeout=float(timeout_s))
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait()
            return 124


def _check_excerpt_invariant(
    code: int,
    log_bytes: int,
    excerpt: Path,
    log_path: Path,
    root: Path | None = None,
) -> bool:
    if code == 0 or log_bytes <= 0:
        return True
    if excerpt.is_file() and excerpt.stat().st_size > 0:
        return True
    msg = f"non-empty failure log ({log_bytes}B) produced empty excerpt: {log_path}"
    print(f"TOOL_DEFECT quiet-run: {msg}", file=sys.stderr)
    try:
        tools_dir = str(Path(__file__).resolve().parent)
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from tool_feedback import record_tool_defect

        record_tool_defect(root or Path.cwd(), "quiet-run", "missing-output", msg)
    except (ImportError, OSError, ValueError):
        pass
    return False


def _display_path(path: Path) -> str:
    text = str(path)
    return text.replace("\\", "/") if not path.is_absolute() else text


def _build_manifest(
    bundle_id: str,
    status: str,
    base: str,
    code: int,
    timeout_s: int,
    elapsed_ms: int,
    digest: str,
    log_bytes: int,
    log_lines: int,
    excerpt_info: tuple[str, int, int] | None,
) -> dict:
    evidence: list[dict] = []
    if excerpt_info is not None:
        ex_digest, ex_bytes, ex_lines = excerpt_info
        evidence.append({
            "id": "failure-excerpt",
            "kind": "log-slice",
            "ref": "failure-excerpt.log",
            "sha256": ex_digest,
            "bytes": ex_bytes,
            "lines": ex_lines,
            "priority": 1,
            "use_when": "the compact status is insufficient to classify the command failure",
        })
    evidence.append({
        "id": "full-log",
        "kind": "log",
        "ref": "full.log",
        "sha256": digest,
        "bytes": log_bytes,
        "lines": log_lines,
        "priority": 9,
        "use_when": "detailed command output is explicitly needed" if status == "PASS" else "the failure excerpt or targeted filtering is insufficient",
    })
    return {
        "schema": "quiet-run-diagnostic-v2",
        "bundle_id": bundle_id,
        "status": status,
        "status_scope": "process-exit",
        "substantive_verdict": "unassessed",
        "command": base,
        "exit_code": code,
        "timeout_s": timeout_s,
        "elapsed_ms": elapsed_ms,
        "evidence": evidence,
    }


def _log_quiet_telemetry(
    log_dir: Path,
    base: str,
    code: int,
    elapsed_ms: int,
    log_bytes: int,
    emitted_bytes: int,
    log_lines: int,
    used_passthrough: bool,
) -> None:
    try:
        tools_dir = str(Path(__file__).resolve().parent)
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import telemetry_log

        cache_dir = log_dir.parent if log_dir.name == "logs" else log_dir
        repo_hint = cache_dir.parent if cache_dir.name == ".agent-cache" else cache_dir
        telemetry_log.record_event(
            repo_hint,
            "quiet_run",
            "exec",
            {
                "cmd_head": base,
                "exit_code": code,
                "elapsed_ms": elapsed_ms,
                "log_bytes": log_bytes,
                "emitted_bytes": emitted_bytes,
                "saved_bytes": max(0, log_bytes - emitted_bytes),
                "log_lines": log_lines,
                "passthrough": used_passthrough,
            },
            cache_dir=cache_dir,
        )
    except (ImportError, OSError, ValueError):
        pass


def _emit_result(
    code: int,
    timeout_s: int,
    elapsed_ms: int,
    raw: bytes,
    log_lines: int,
    digest: str,
    manifest: Path,
    excerpt: Path,
    log_path: Path,
    passthrough: bool,
) -> tuple[int, bool]:
    log_bytes = len(raw)
    max_lines = int(os.environ.get("QUIET_RUN_MAX_INLINE_LINES", "20"))
    max_bytes = int(os.environ.get("QUIET_RUN_MAX_INLINE_BYTES", "1536"))
    if code == 0:
        if passthrough and log_lines <= max_lines and log_bytes <= max_bytes:
            sys.stdout.buffer.write(raw)
            sys.stdout.buffer.flush()
            return log_bytes, True
        line = (
            f"PASS code=0 elapsed_ms={elapsed_ms} log_bytes={log_bytes} log_lines={log_lines} "
            f"scope=process-exit substantive_verdict=unassessed obs=sha256:{digest} "
            f"manifest={_display_path(manifest)} log={_display_path(log_path)}"
        )
        print(line)
        return len(line.encode("utf-8")) + 1, False
    extra = f" timeout_s={timeout_s}" if code == 124 else ""
    line = (
        f"FAIL code={code}{extra} elapsed_ms={elapsed_ms} log_bytes={log_bytes} log_lines={log_lines} "
        f"scope=process-exit substantive_verdict=unassessed obs=sha256:{digest} "
        f"manifest={_display_path(manifest)} excerpt={_display_path(excerpt)} log={_display_path(log_path)}"
    )
    print(line)
    emitted = len(line.encode("utf-8")) + 1
    if os.environ.get("QUIET_RUN_INLINE_FAILURE", "0") == "1" and excerpt.is_file():
        tail_lines = int(os.environ.get("QUIET_RUN_TAIL_LINES", "80"))
        header = f"--- requested failure excerpt: last {tail_lines} lines ---"
        ex_bytes = excerpt.read_bytes()
        print(header)
        sys.stdout.buffer.write(ex_bytes)
        sys.stdout.buffer.flush()
        emitted += len(header.encode("utf-8")) + 1 + len(ex_bytes)
    return emitted, False


def main(argv: list[str] | None = None) -> int:
    parsed = _parse_args(sys.argv[1:] if argv is None else argv)
    if isinstance(parsed, int):
        return parsed
    passthrough, timeout_raw, cmd = parsed
    timeout_s = int(timeout_raw)
    tail_lines = int(os.environ.get("QUIET_RUN_TAIL_LINES", "80"))
    log_dir = Path(os.environ.get("QUIET_RUN_LOG_DIR", ".agent-cache/logs"))
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(cmd[0]).name)[:60]
    bundle_id = f"{stamp}-{base}-{os.getpid()}"
    bundle = log_dir / bundle_id
    try:
        bundle.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
            raise
        log_dir = Path(tempfile.gettempdir()) / "quiet-run-logs"
        bundle = log_dir / bundle_id
        bundle.mkdir(parents=True, exist_ok=True)
    log_path = bundle / "full.log"
    excerpt = bundle / "failure-excerpt.log"
    manifest = bundle / "manifest.json"

    start_ns = time.monotonic_ns()
    code = _run_subprocess(cmd, log_path, timeout_s)
    if code == 124:
        with log_path.open("ab") as sink:
            sink.write(f"\nquiet-run TIMEOUT after {timeout_s}s\n".encode())
    elapsed_ms = (time.monotonic_ns() - start_ns) // 1_000_000

    raw = log_path.read_bytes()
    log_lines = raw.count(b"\n")
    digest = _sha256_file(log_path)
    excerpt_info: tuple[str, int, int] | None = None
    if code != 0:
        ex_raw = _tail_bytes(raw, tail_lines)
        excerpt.write_bytes(ex_raw)
        _check_excerpt_invariant(code, len(raw), excerpt, log_path)
        excerpt_info = (_sha256_file(excerpt), len(ex_raw), ex_raw.count(b"\n"))

    payload = _build_manifest(
        bundle_id, "PASS" if code == 0 else "FAIL", base, code,
        timeout_s, elapsed_ms, digest, len(raw), log_lines, excerpt_info,
    )
    manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    emitted_bytes, used_passthrough = _emit_result(
        code, timeout_s, elapsed_ms, raw, log_lines, digest, manifest, excerpt, log_path, passthrough
    )
    _log_quiet_telemetry(log_dir, base, code, elapsed_ms, len(raw), emitted_bytes, log_lines, used_passthrough)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
