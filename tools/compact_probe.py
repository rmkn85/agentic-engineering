#!/usr/bin/env python3
"""Compact directory, media, and command probes with receipt-backed log retention."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("compact_probe.py requires Python 3.12+")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1_048_576:
        return f"{num_bytes / 1_048_576:.1f}MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f}KB"
    return f"{num_bytes}B"


def cmd_dir(args: argparse.Namespace) -> int:
    root = Path(args.path)
    if not root.is_dir():
        print(f"compact_probe: not a directory: {args.path}", file=sys.stderr)
        return 1
    matches = sorted(root.glob(args.glob), key=lambda p: p.relative_to(root).as_posix())
    limit = max(1, args.max)
    for item in matches[:limit]:
        rel = item.relative_to(root).as_posix()
        if item.is_dir():
            print(f"{rel}/\t0")
        else:
            try:
                sz = item.lstat().st_size if item.is_symlink() else item.stat().st_size
            except OSError:
                sz = 0
            print(f"{rel}\t{sz}")
    if len(matches) > limit:
        print(f"+{len(matches) - limit} more")
    return 0


def _probe_media_one(path: Path, expect_codec: str | None, min_duration: float | None, expect_size: str | None) -> tuple[bool, str]:
    name = path.name
    if not path.is_file():
        return False, f"FAIL {name} reason=missing_file"
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,duration", "-of", "csv=p=0", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False, f"FAIL {name} reason=ffprobe_not_found"

    if proc.returncode != 0:
        err = (proc.stderr or "ffprobe_failed").strip().splitlines()[0][:80]
        return False, f"FAIL {name} reason={err}"

    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return False, f"FAIL {name} reason=no_video_stream"
    parts = [p.strip() for p in lines[0].split(",")]
    if len(parts) < 3 or not parts[0]:
        return False, f"FAIL {name} reason=unparsed_probe"

    codec = parts[0]
    try:
        width = int(parts[1])
        height = int(parts[2])
    except ValueError:
        return False, f"FAIL {name} reason=invalid_dimensions"

    duration: float | None = None
    if len(parts) >= 4 and parts[3] and parts[3].upper() != "N/A":
        try:
            duration = float(parts[3])
        except ValueError:
            duration = None

    if duration is None:
        dur_proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=False,
        )
        raw_dur = dur_proc.stdout.strip().splitlines()[0].strip(",") if dur_proc.stdout.strip() else ""
        if raw_dur and raw_dur.upper() != "N/A":
            try:
                duration = float(raw_dur)
            except ValueError:
                duration = None

    size_str = f"{width}x{height}"
    if expect_codec and codec != expect_codec:
        return False, f"FAIL {name} reason=codec:{codec}!={expect_codec}"
    if expect_size and size_str != expect_size:
        return False, f"FAIL {name} reason=size:{size_str}!={expect_size}"
    if min_duration is not None and (duration is None or duration < min_duration):
        dur_disp = f"{duration:.1f}s" if duration is not None else "unknown"
        return False, f"FAIL {name} reason=duration:{dur_disp}<{min_duration}"

    dur_label = f"{duration:.1f}s" if duration is not None else "0.0s"
    byte_label = _format_size(path.stat().st_size)
    return True, f"OK {name} {size_str} {codec} {dur_label} {byte_label}"


def cmd_media(args: argparse.Namespace) -> int:
    any_fail = False
    for raw in args.files:
        ok, line = _probe_media_one(Path(raw), args.expect_codec, args.min_duration, args.expect_size)
        print(line)
        if not ok:
            any_fail = True
    return 1 if any_fail else 0


def _create_bundle_dir(log_dir: Path, cmd_name: str) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(cmd_name).name).strip("_") or "cmd"
    pid = os.getpid()
    seq = 0
    while True:
        suffix = f"-{seq}" if seq else ""
        candidate = log_dir / f"{stamp}-{safe}-{pid}{suffix}"
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            seq += 1


def _build_excerpt(text: str, strip_patterns: list[re.Pattern[str]], tail_lines: int = 80) -> bytes:
    kept = []
    for line in text.splitlines(keepends=True):
        plain = line.rstrip("\r\n")
        if any(pat.search(plain) for pat in strip_patterns):
            continue
        kept.append(line)
    return "".join(kept[-tail_lines:]).encode("utf-8")


def cmd_run(args: argparse.Namespace) -> int:
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("usage: compact_probe.py run [options] -- command [args...]", file=sys.stderr)
        return 64

    try:
        expect_res = [re.compile(p, re.MULTILINE) for p in args.expect_match]
        forbid_res = [re.compile(p, re.MULTILINE) for p in args.forbid_match]
        strip_res = [re.compile(p) for p in args.strip_regex]
    except re.error as exc:
        print(f"compact_probe: invalid regex: {exc}", file=sys.stderr)
        return 2

    timeout_s = float(args.timeout)
    if timeout_s <= 0:
        print("compact_probe: --timeout must be > 0", file=sys.stderr)
        return 64

    bundle = _create_bundle_dir(Path(args.log_dir), cmd[0])
    full_log = bundle / "full.log"
    excerpt_log = bundle / "failure-excerpt.log"
    manifest_path = bundle / "manifest.json"

    timed_out = False
    t0 = time.monotonic()
    with full_log.open("wb") as sink:
        try:
            proc = subprocess.run(cmd, stdout=sink, stderr=subprocess.STDOUT, timeout=timeout_s, check=False)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = 124
            sink.write(f"\ncompact_probe TIMEOUT after {timeout_s}s\n".encode("utf-8"))
    ms = int(round((time.monotonic() - t0) * 1000))

    raw_bytes = full_log.read_bytes()
    log_text = raw_bytes.decode("utf-8", errors="replace")
    log_sha = _sha256_bytes(raw_bytes)
    log_lines = raw_bytes.count(b"\n") + (1 if raw_bytes and not raw_bytes.endswith(b"\n") else 0)

    failed_checks: list[str] = []
    if timed_out:
        failed_checks.append(f"timeout:{timeout_s}s")
    for pat in expect_res:
        if not pat.search(log_text):
            failed_checks.append(f"missing:{pat.pattern}")
    for pat in forbid_res:
        if pat.search(log_text):
            failed_checks.append(f"forbidden:{pat.pattern}")

    checks_ok = not failed_checks
    passed = rc == 0 and checks_ok
    status = "PASS" if passed else "FAIL"

    evidence: list[dict] = []
    if not passed:
        excerpt_bytes = _build_excerpt(log_text, strip_res)
        excerpt_log.write_bytes(excerpt_bytes)
        excerpt_lines = excerpt_bytes.count(b"\n") + (1 if excerpt_bytes and not excerpt_bytes.endswith(b"\n") else 0)
        evidence.append({
            "id": "failure-excerpt",
            "kind": "log-slice",
            "ref": "failure-excerpt.log",
            "sha256": _sha256_bytes(excerpt_bytes),
            "bytes": len(excerpt_bytes),
            "lines": excerpt_lines,
            "priority": 1,
            "use_when": "the compact status is insufficient to classify the failure",
        })

    evidence.append({
        "id": "full-log",
        "kind": "log",
        "ref": "full.log",
        "sha256": log_sha,
        "bytes": len(raw_bytes),
        "lines": log_lines,
        "priority": 9,
        "use_when": "detailed command output is explicitly needed",
    })

    manifest = {
        "schema": "quiet-run-diagnostic-v2",
        "bundle_id": bundle.name,
        "status": status,
        "status_scope": "process-exit",
        "substantive_verdict": "unassessed",
        "command": Path(cmd[0]).name,
        "exit_code": rc,
        "timeout_s": timeout_s,
        "elapsed_ms": ms,
        "checks": {
            "ok": checks_ok,
            "failed": failed_checks,
        },
        "evidence": evidence,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    check_tag = "ok" if checks_ok else "fail"
    t_tag = f" timeout_s={timeout_s}" if timed_out else ""
    print(f"{status} code={rc}{t_tag} ms={ms} bytes={len(raw_bytes)} checks={check_tag} log={full_log}")
    return rc if rc != 0 else (0 if checks_ok else 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_dir = sub.add_parser("dir", help="Print compact name/bytes TSV of directory entries")
    p_dir.add_argument("path")
    p_dir.add_argument("--glob", default="*")
    p_dir.add_argument("--max", type=int, default=30)
    p_dir.set_defaults(func=cmd_dir)

    p_med = sub.add_parser("media", help="Probe media stream invariants with ffprobe")
    p_med.add_argument("files", nargs="+")
    p_med.add_argument("--expect-codec", default=None)
    p_med.add_argument("--min-duration", type=float, default=None)
    p_med.add_argument("--expect-size", default=None)
    p_med.set_defaults(func=cmd_media)

    p_run = sub.add_parser("run", help="Execute command quietly with SHA-256 log and regex checks")
    p_run.add_argument("--log-dir", default=".agent-cache/logs")
    p_run.add_argument("--timeout", type=float, default=60.0)
    p_run.add_argument("--expect-match", action="append", default=[])
    p_run.add_argument("--forbid-match", action="append", default=[])
    p_run.add_argument("--strip-regex", action="append", default=[])
    p_run.add_argument("cmd", nargs=argparse.REMAINDER)
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
