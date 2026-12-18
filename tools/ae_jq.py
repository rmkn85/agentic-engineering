#!/usr/bin/env python3
"""Drop-in agent-friendly jq wrapper: auto-TSV, smart float rounding, and bounded spill logs."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("ae_jq.py requires Python 3.12+")

TOOLS_DIR = Path(__file__).resolve().parent
MAX_TABLE_COLS = 40
_MISSING = object()
_JQ_TWO_ARG_FLAGS = frozenset({"--arg", "--argjson", "--rawfile", "--slurpfile"})
_JQ_ONE_ARG_FLAGS = frozenset({"-f", "--from-file", "-L", "--library-path", "--indent"})
_SCALAR_TYPES = (type(None), bool, int, float, str)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_round(raw: str) -> int | None:
    low = raw.strip().lower()
    if low in ("none", "off", "-1"):
        return None
    val = int(low)
    if val < 0:
        raise ValueError(f"--round must be >= 0 or 'none', got {raw!r}")
    return val


def _consume_wrapper_flag(argv: list[str], idx: int, opts: dict[str, Any]) -> int | None:
    tok = argv[idx]
    if tok == "--json":
        opts["force_json"] = True
        return idx + 1
    if tok == "--raw":
        opts["raw"] = True
        return idx + 1
    for flag, key, conv in (
        ("--round", "round_digits", _parse_round),
        ("--max-lines", "max_lines", int),
        ("--max-bytes", "max_bytes", int),
        ("--timeout", "timeout_s", float),
        ("--log-dir", "log_dir", Path),
    ):
        if tok == flag and idx + 1 < len(argv):
            opts[key] = conv(argv[idx + 1])
            return idx + 2
        if tok.startswith(flag + "="):
            opts[key] = conv(tok.split("=", 1)[1])
            return idx + 1
    return None


def _split_args(argv: list[str]) -> tuple[dict[str, Any], list[str]]:
    raw_round = os.environ.get("AE_JQ_ROUND", "4")
    opts: dict[str, Any] = {
        "round_digits": _parse_round(raw_round),
        "max_lines": _env_int("AE_JQ_MAX_LINES", 50),
        "max_bytes": _env_int("AE_JQ_MAX_BYTES", 6144),
        "timeout_s": float(os.environ.get("AE_JQ_TIMEOUT", "60")),
        "log_dir": Path(os.environ.get("AE_JQ_LOG_DIR", ".agent-cache/logs")),
        "force_json": False,
        "raw": False,
    }
    jq_args: list[str] = []
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("--", "--args", "--jsonargs"):
            jq_args.extend(argv[idx:])
            break
        if tok in _JQ_TWO_ARG_FLAGS:
            jq_args.extend(argv[idx : idx + 3])
            idx += 3
            continue
        if tok in _JQ_ONE_ARG_FLAGS:
            jq_args.extend(argv[idx : idx + 2])
            idx += 2
            continue
        consumed = _consume_wrapper_flag(argv, idx, opts)
        if consumed is not None:
            idx = consumed
            continue
        jq_args.append(tok)
        idx += 1
    if opts["max_lines"] <= 0 or opts["max_bytes"] <= 0 or opts["timeout_s"] <= 0:
        raise ValueError("--max-lines, --max-bytes, and --timeout must be positive")
    return opts, jq_args


def _jq_flag_modes(tok: str) -> tuple[bool, bool, bool]:
    if tok in ("--raw-output", "--raw-output0", "--join-output"):
        return True, False, False
    if tok == "--compact-output":
        return False, True, False
    if tok in ("--version", "-V", "--help", "-h"):
        return False, False, True
    if tok.startswith("-") and not tok.startswith("--"):
        return ("r" in tok[1:] or "j" in tok[1:]), ("c" in tok[1:]), False
    return False, False, False


def _scan_jq_flags(jq_args: list[str]) -> tuple[bool, bool, bool]:
    raw_mode = compact_mode = info_mode = False
    idx = 0
    while idx < len(jq_args):
        tok = jq_args[idx]
        if tok in ("--", "--args", "--jsonargs"):
            break
        if tok in _JQ_TWO_ARG_FLAGS:
            idx += 3
            continue
        if tok in _JQ_ONE_ARG_FLAGS:
            idx += 2
            continue
        if not (tok.startswith(("-L", "-f")) and len(tok) > 2):
            r, c, info = _jq_flag_modes(tok)
            raw_mode, compact_mode, info_mode = raw_mode or r, compact_mode or c, info_mode or info
        idx += 1
    return raw_mode, compact_mode, info_mode


def _resolve_jq_bin() -> str:
    env_bin = os.environ.get("AE_JQ_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    exe = "jq.exe" if os.name == "nt" else "jq"
    sibling_bin = Path(__file__).resolve().parents[1] / "bin" / exe
    if sibling_bin.is_file():
        return str(sibling_bin)
    try:
        if str(TOOLS_DIR) not in sys.path:
            sys.path.insert(0, str(TOOLS_DIR))
        import toolchain
        info = toolchain.doctor()
        if info.get("ready") and (Path(info["bin_dir"]) / exe).is_file():
            return str(Path(info["bin_dir"]) / exe)
    except (ImportError, OSError, ValueError) as exc:
        print(f"ae-jq: toolchain lookup skipped ({exc})", file=sys.stderr)
    found = shutil.which("jq")
    if found and not Path(found).name.startswith("ae-jq"):
        return found
    raise FileNotFoundError("jq binary not found (run toolchain.py prepare or set AE_JQ_BIN)")


def _fmt_float_str(val: float, round_digits: int | None) -> str:
    if math.isnan(val) or math.isinf(val) or round_digits is None:
        return str(val)
    if val == 0.0:
        return "0"
    if abs(val) < 10.0 ** (-round_digits):
        return f"{val:.3g}"
    if abs(val) >= 1e15:
        return f"{val:.6g}"
    rounded = round(val, round_digits)
    if rounded.is_integer():
        return str(int(rounded))
    text = f"{rounded:.{round_digits}f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _round_json(obj: Any, round_digits: int | None) -> Any:
    if round_digits is None or isinstance(obj, (bool, int, str, type(None))):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return obj
        if obj == 0.0:
            return 0
        if abs(obj) < 10.0 ** (-round_digits):
            return float(f"{obj:.3g}")
        if abs(obj) >= 1e15:
            return obj
        rounded = round(obj, round_digits)
        return int(rounded) if rounded.is_integer() else rounded
    if isinstance(obj, list):
        return [_round_json(item, round_digits) for item in obj]
    if isinstance(obj, dict):
        return {k: _round_json(v, round_digits) for k, v in obj.items()}
    return obj


def _compact_json(obj: Any, round_digits: int | None) -> str:
    return json.dumps(_round_json(obj, round_digits), separators=(",", ":"), ensure_ascii=False)


def _fmt_cell(val: Any, round_digits: int | None) -> str:
    if val is _MISSING:
        return ""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return _fmt_float_str(val, round_digits)
    if isinstance(val, str):
        return val.replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
    return _compact_json(val, round_digits)


def _tabular_cols(rows: list[Any]) -> list[str]:
    if len(rows) < 2 or not all(isinstance(r, dict) and r for r in rows):
        return []
    cols: list[str] = []
    seen: set[str] = set()
    scalar_cells = 0
    total_cells = 0
    for row in rows:
        for k, v in row.items():
            if k not in seen:
                seen.add(k)
                cols.append(k)
            total_cells += 1
            if isinstance(v, _SCALAR_TYPES):
                scalar_cells += 1
    if not cols or len(cols) > MAX_TABLE_COLS or scalar_cells * 2 < total_cells:
        return []
    return cols


def _render_tsv(cols: list[str], rows: list[dict[str, Any]], keys: list[str] | None, round_digits: int | None) -> str:
    escaped_cols = [_fmt_cell(col, round_digits) for col in cols]
    if keys is not None:
        key_label = next((c for c in ("key", "_key", "_row_key", "_id") if c not in cols), "_key")
        header = [key_label] + escaped_cols
    else:
        header = escaped_cols
    lines = ["\t".join(header)]
    for idx, row in enumerate(rows):
        cells = [_fmt_cell(row.get(col, _MISSING), round_digits) for col in cols]
        if keys is not None:
            cells.insert(0, _fmt_cell(keys[idx], round_digits))
        lines.append("\t".join(cells))
    return "\n".join(lines) + "\n"


def _is_simple_scalar(val: Any) -> bool:
    if not isinstance(val, _SCALAR_TYPES):
        return False
    return not (isinstance(val, str) and any(ch in val for ch in (" ", "\t", "\n", "\r")))


def _format_flat_dict(obj: dict[str, Any], key_prefix: str, round_digits: int | None) -> str:
    if not obj or len(obj) > MAX_TABLE_COLS:
        return _compact_json({key_prefix[:-2]: obj} if key_prefix else obj, round_digits) + "\n"
    if all(_is_simple_scalar(v) for v in obj.values()):
        pairs = " ".join(f"{k}={_fmt_cell(v, round_digits)}" for k, v in obj.items())
        return f"{key_prefix}{pairs}\n"
    if key_prefix and all(isinstance(v, _SCALAR_TYPES) for v in obj.values()):
        return _render_tsv(list(obj.keys()), [obj], [key_prefix[:-2]], round_digits)
    return _compact_json({key_prefix[:-2]: obj} if key_prefix else obj, round_digits) + "\n"


def _format_single_dict(obj: dict[str, Any], round_digits: int | None) -> str:
    if len(obj) >= 2 and all(isinstance(v, dict) for v in obj.values()):
        keys = list(obj.keys())
        rows = list(obj.values())
        if cols := _tabular_cols(rows):
            return _render_tsv(cols, rows, keys, round_digits)
    if len(obj) == 1:
        k, v = next(iter(obj.items()))
        if isinstance(v, dict):
            return _format_flat_dict(v, f"{k}: ", round_digits)
    return _format_flat_dict(obj, "", round_digits)


def _format_values(values: list[Any], round_digits: int | None, force_json: bool) -> str:
    if force_json:
        return "".join(_compact_json(v, round_digits) + "\n" for v in values)
    if len(values) == 1:
        val = values[0]
        if isinstance(val, dict):
            return _format_single_dict(val, round_digits)
        if isinstance(val, list):
            if cols := _tabular_cols(val):
                return _render_tsv(cols, val, None, round_digits)
            return _compact_json(val, round_digits) + "\n"
        if isinstance(val, _SCALAR_TYPES):
            return _fmt_cell(val, round_digits) + "\n"
    if len(values) >= 2 and (cols := _tabular_cols(values)):
        return _render_tsv(cols, values, None, round_digits)
    return "".join(_compact_json(v, round_digits) + "\n" for v in values)


def _spill_and_truncate(text: str, opts: dict[str, Any], elapsed_ms: int, exit_code: int = 0) -> str:
    raw_bytes = text.encode("utf-8")
    all_lines = text.splitlines()
    max_lines = opts["max_lines"]
    max_bytes = opts["max_bytes"]
    if len(all_lines) <= max_lines and len(raw_bytes) <= max_bytes:
        return text

    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    bundle = opts["log_dir"] / f"{stamp}-ae-jq-{os.getpid()}-{os.urandom(3).hex()}"
    bundle.mkdir(parents=True, exist_ok=True)
    full_log = bundle / "full.log"
    manifest_path = bundle / "manifest.json"
    full_log.write_bytes(raw_bytes)
    digest = hashlib.sha256(raw_bytes).hexdigest()
    manifest = {
        "schema": "quiet-run-diagnostic-v2",
        "bundle_id": bundle.name,
        "status": "PASS" if exit_code == 0 else "FAIL",
        "status_scope": "process-exit",
        "substantive_verdict": "unassessed",
        "command": "ae-jq",
        "exit_code": exit_code,
        "elapsed_ms": elapsed_ms,
        "evidence": [{
            "id": "full-log",
            "kind": "log",
            "ref": "full.log",
            "sha256": digest,
            "bytes": len(raw_bytes),
            "lines": len(all_lines),
            "priority": 1,
            "use_when": "truncated ae-jq output needs full rows or fields",
        }],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    footer_tpl = f"... +{len(all_lines)} more lines (total_lines={len(all_lines)} total_bytes={len(raw_bytes)} log={full_log} manifest={manifest_path})\n"
    body_budget = max(0, max_bytes - len(footer_tpl.encode("utf-8")))
    kept: list[str] = []
    used_bytes = 0
    for line in all_lines[:max_lines]:
        line_bytes = len((line + "\n").encode("utf-8"))
        if used_bytes + line_bytes > body_budget:
            if not kept and body_budget > 1:
                clipped = line.encode("utf-8")[: body_budget - 1].decode("utf-8", errors="ignore")
                if clipped:
                    kept.append(clipped)
            break
        kept.append(line)
        used_bytes += line_bytes
    omitted = max(0, len(all_lines) - len(kept))
    footer = f"... +{omitted} more lines (total_lines={len(all_lines)} total_bytes={len(raw_bytes)} log={full_log} manifest={manifest_path})\n"
    return ("\n".join(kept) + "\n" if kept else "") + footer


def _parse_json_lines(stdout: str) -> list[Any] | None:
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        return []
    parsed: list[Any] = []
    for line in lines:
        try:
            parsed.append(json.loads(line))
        except ValueError:
            return None
    return parsed


def _run_jq_bounded(cmd: list[str], timeout_s: float) -> tuple[int, str, str] | None:
    proc = subprocess.Popen(
        cmd,
        stdin=sys.stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=(os.name != "nt"),
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        proc.communicate()
        return None


def main(argv: list[str] | None = None) -> int:
    try:
        opts, jq_args = _split_args(list(sys.argv[1:] if argv is None else argv))
        jq_bin = _resolve_jq_bin()
    except (ValueError, FileNotFoundError) as exc:
        print(f"ae-jq: {exc}", file=sys.stderr)
        return 2

    raw_flag, compact_flag, info_mode = _scan_jq_flags(jq_args)
    raw_mode = opts["raw"] or raw_flag
    cmd = [jq_bin]
    if not info_mode:
        if opts["raw"] and not raw_flag:
            cmd.append("-r")
        if not compact_flag:
            cmd.append("-c")
    cmd.extend(jq_args)

    t0 = time.monotonic()
    res = _run_jq_bounded(cmd, opts["timeout_s"])
    if res is None:
        print(f"ae-jq: TIMEOUT after {opts['timeout_s']}s", file=sys.stderr)
        return 124
    rc, stdout, stderr = res
    elapsed_ms = round((time.monotonic() - t0) * 1000)

    if stderr:
        sys.stderr.write(stderr)
    if info_mode or not stdout:
        sys.stdout.write(stdout)
        return rc
    if raw_mode or (compact_flag and not opts["force_json"]):
        sys.stdout.write(_spill_and_truncate(stdout, opts, elapsed_ms, rc))
        return rc

    values = _parse_json_lines(stdout)
    formatted = stdout if values is None else _format_values(values, opts["round_digits"], opts["force_json"])
    sys.stdout.write(_spill_and_truncate(formatted, opts, elapsed_ms, rc))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
