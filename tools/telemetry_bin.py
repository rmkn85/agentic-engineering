#!/usr/bin/env python3
"""Compact binary columnar float32 telemetry (ATB1) writer and analyzer."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import struct
import sys
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("telemetry_bin.py requires Python 3.12+")

MAGIC = b"ATB1"
VERSION = 1
HEADER_STRUCT = struct.Struct("<4sI")
FOOTER_SIZE = 32
ASSERT_RE = re.compile(r"^(.+?):(count|p50|p95|max|mean)(<=|>=|==|!=|<|>)(-?\d+(?:\.\d+)?)$")


class CorruptTelemetryError(ValueError):
    """Raised when an ATB1 file fails magic, schema, length, or SHA-256 verification."""


def _percentile(sorted_vals: list[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def compute_stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"count": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0, "mean": 0.0}
    ordered = sorted(vals)
    return {
        "count": float(len(ordered)),
        "p50": _percentile(ordered, 0.50),
        "p95": _percentile(ordered, 0.95),
        "max": float(ordered[-1]),
        "mean": float(sum(ordered) / len(ordered)),
    }


def _parse_input_payload(raw_text: str) -> tuple[dict, list[str], list[str], dict[str, dict[str, list[float]]]]:
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("empty telemetry input")

    meta: dict = {}
    phases: list[str] = []
    metrics: list[str] = []
    data: dict[str, dict[str, list[float]]] = {}

    def _add_sample(phase: str, metric: str, value: float) -> None:
        if phase not in data:
            phases.append(phase)
            data[phase] = {}
        if metric not in metrics:
            metrics.append(metric)
        data[phase].setdefault(metric, []).append(float(value))

    parsed_obj = None
    try:
        parsed_obj = json.loads(stripped)
    except json.JSONDecodeError:
        parsed_obj = None

    if isinstance(parsed_obj, dict) and "phases" in parsed_obj and isinstance(parsed_obj["phases"], list):
        if isinstance(parsed_obj.get("meta"), dict):
            meta = dict(parsed_obj["meta"])
        for entry in parsed_obj["phases"]:
            if not isinstance(entry, dict):
                raise ValueError("phase entry must be an object")
            label = str(entry.get("label") or entry.get("name") or "default")
            if label not in data:
                phases.append(label)
                data[label] = {}
            samples = entry.get("samples") or {}
            if not isinstance(samples, dict):
                raise ValueError("phase samples must be an object")
            for metric, arr in samples.items():
                if not isinstance(arr, list):
                    raise ValueError(f"samples for {metric} must be a list")
                for val in arr:
                    if isinstance(val, bool) or not isinstance(val, (int, float)):
                        raise ValueError(f"non-numeric sample in {label}.{metric}")
                    _add_sample(label, str(metric), float(val))
        return meta, phases, metrics, data

    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    for lineno, ln in enumerate(lines, 1):
        try:
            row = json.loads(ln)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON on line {lineno}: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"NDJSON line {lineno} must be an object")
        if isinstance(row.get("meta"), dict):
            meta.update(row["meta"])
        phase = str(row.get("phase") or "default")
        has_metric = False
        for key, val in row.items():
            if key in ("phase", "meta"):
                continue
            if not isinstance(val, bool) and isinstance(val, (int, float)):
                _add_sample(phase, str(key), float(val))
                has_metric = True
        if not has_metric and "phase" in row and phase not in data:
            phases.append(phase)
            data[phase] = {}

    return meta, phases, metrics, data


def encode_atb1(meta: dict, phases: list[str], metrics: list[str], data: dict[str, dict[str, list[float]]]) -> tuple[bytes, int]:
    counts: list[list[int]] = []
    flat: list[float] = []
    for phase in phases:
        row_counts: list[int] = []
        pmap = data.get(phase, {})
        for metric in metrics:
            arr = pmap.get(metric, [])
            row_counts.append(len(arr))
            flat.extend(arr)
        counts.append(row_counts)

    schema = {
        "version": VERSION,
        "meta": meta,
        "phases": phases,
        "metrics": metrics,
        "counts": counts,
    }
    header_bytes = json.dumps(schema, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    prefix = HEADER_STRUCT.pack(MAGIC, len(header_bytes)) + header_bytes
    float_bytes = struct.pack(f"<{len(flat)}f", *flat) if flat else b""
    body = prefix + float_bytes
    digest = hashlib.sha256(body).digest()
    return body + digest, len(flat)


def decode_atb1(path: Path) -> tuple[dict, list[str], list[str], dict[str, dict[str, list[float]]]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CorruptTelemetryError(f"cannot read {path}: {exc}") from exc

    if len(raw) < HEADER_STRUCT.size + FOOTER_SIZE:
        raise CorruptTelemetryError("file truncated before header/footer")
    magic, header_len = HEADER_STRUCT.unpack_from(raw, 0)
    if magic != MAGIC:
        raise CorruptTelemetryError("invalid ATB1 magic")

    payload = raw[:-FOOTER_SIZE]
    expected_digest = raw[-FOOTER_SIZE:]
    if hashlib.sha256(payload).digest() != expected_digest:
        raise CorruptTelemetryError("SHA-256 footer mismatch")

    header_end = HEADER_STRUCT.size + header_len
    if header_end > len(payload):
        raise CorruptTelemetryError("header length exceeds file size")
    try:
        schema = json.loads(payload[HEADER_STRUCT.size:header_end].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorruptTelemetryError(f"corrupt JSON header: {exc}") from exc

    if not isinstance(schema, dict) or schema.get("version") != VERSION:
        raise CorruptTelemetryError("unsupported ATB1 schema version")

    phases = schema.get("phases")
    metrics = schema.get("metrics")
    counts = schema.get("counts")
    meta = schema.get("meta")
    if not (isinstance(phases, list) and isinstance(metrics, list) and isinstance(counts, list) and isinstance(meta, dict)):
        raise CorruptTelemetryError("malformed ATB1 schema fields")
    if len(counts) != len(phases) or any(not isinstance(r, list) or len(r) != len(metrics) for r in counts):
        raise CorruptTelemetryError("counts matrix shape mismatch")

    total_floats = 0
    for row in counts:
        for cnt in row:
            if isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
                raise CorruptTelemetryError("invalid sample count")
            total_floats += cnt

    float_payload = payload[header_end:]
    if len(float_payload) != total_floats * 4:
        raise CorruptTelemetryError("float32 payload length mismatch")

    flat = struct.unpack(f"<{total_floats}f", float_payload) if total_floats else ()
    offset = 0
    data: dict[str, dict[str, list[float]]] = {}
    for p_idx, phase in enumerate(phases):
        pmap: dict[str, list[float]] = {}
        for m_idx, metric in enumerate(metrics):
            cnt = counts[p_idx][m_idx]
            if cnt:
                pmap[metric] = list(flat[offset : offset + cnt])
                offset += cnt
        data[phase] = pmap

    return meta, phases, metrics, data


def _eval_assert(spec: str, phases: list[str], stats_map: dict[tuple[str, str], dict[str, float]]) -> tuple[bool, str]:
    m = ASSERT_RE.match(spec.strip())
    if not m:
        raise ValueError(f"invalid assertion syntax: {spec}")
    target, stat, op, rhs_s = m.groups()
    rhs = float(rhs_s)

    phase_filter: str | None = None
    metric_name = target
    for sep in ("/", "."):
        if sep in target:
            cand_phase, cand_metric = target.split(sep, 1)
            if cand_phase in phases:
                phase_filter = cand_phase
                metric_name = cand_metric
                break

    matched = [
        (ph, st[stat])
        for (ph, met), st in stats_map.items()
        if met == metric_name and (phase_filter is None or ph == phase_filter)
    ]
    if not matched:
        return False, f"{target}:missing"

    ops = {
        "<=": lambda a, b: a <= b,
        ">=": lambda a, b: a >= b,
        "<": lambda a, b: a < b,
        ">": lambda a, b: a > b,
        "==": lambda a, b: a == b,
        "!=": lambda a, b: a != b,
    }
    fn = ops[op]
    for ph, val in matched:
        if not fn(val, rhs):
            return False, f"{ph}.{metric_name}:{stat}={val:.2f}!{op}{rhs_s}"
    return True, ""


def _fmt_num(val: float) -> str:
    return f"{float(f'{val:.6g}'):g}"


def cmd_write(args: argparse.Namespace) -> int:
    if args.input and args.input != "-":
        raw_text = Path(args.input).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()
    raw_bytes = raw_text.encode("utf-8")
    meta, phases, metrics, data = _parse_input_payload(raw_text)
    blob, sample_count = encode_atb1(meta, phases, metrics, data)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(blob)
    ratio = len(raw_bytes) / max(1, len(blob))
    print(f"ATB_OK path={out_path} bytes={len(blob)} samples={sample_count} ratio={ratio:.1f}x")
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    try:
        _, phases, metrics, data = decode_atb1(Path(args.file))
    except CorruptTelemetryError as exc:
        print(f"TELEMETRY_FAIL reason={exc}", file=sys.stderr)
        return 2

    stats_map: dict[tuple[str, str], dict[str, float]] = {}
    print("phase\tmetric\tcount\tp50\tp95\tmax\tmean")
    for phase in phases:
        pmap = data.get(phase, {})
        for metric in metrics:
            vals = pmap.get(metric)
            if not vals:
                continue
            st = compute_stats(vals)
            stats_map[(phase, metric)] = st
            print(
                f"{phase}\t{metric}\t{int(st['count'])}\t"
                f"{st['p50']:.2f}\t{st['p95']:.2f}\t{st['max']:.2f}\t{st['mean']:.2f}"
            )

    failures: list[str] = []
    for spec in args.assert_specs:
        try:
            ok, reason = _eval_assert(spec, phases, stats_map)
        except ValueError as exc:
            print(f"TELEMETRY_FAIL reason={exc}", file=sys.stderr)
            return 2
        if not ok:
            failures.append(reason)

    if failures:
        print(f"TELEMETRY_FAIL failed={','.join(failures)}")
        return 1
    print(f"TELEMETRY_PASS checks={len(args.assert_specs)}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    try:
        _, base_phases, base_metrics, base_data = decode_atb1(Path(args.base))
        _, cand_phases, cand_metrics, cand_data = decode_atb1(Path(args.cand))
    except CorruptTelemetryError as exc:
        print(f"DIFF_FAIL reason={exc}", file=sys.stderr)
        return 2

    all_phases = list(dict.fromkeys([*base_phases, *cand_phases]))
    all_metrics = list(dict.fromkeys([*base_metrics, *cand_metrics]))
    thresh = args.regression_pct
    regressions = 0

    print("phase\tmetric\tbase_p50\tcand_p50\tdelta_p50_pct\tbase_p95\tcand_p95\tdelta_p95_pct\tstatus")
    for phase in all_phases:
        for metric in all_metrics:
            bvals = base_data.get(phase, {}).get(metric)
            cvals = cand_data.get(phase, {}).get(metric)
            if not bvals and not cvals:
                continue
            if not bvals:
                cst = compute_stats(cvals)
                print(f"{phase}\t{metric}\t-\t{cst['p50']:.2f}\t-\t-\t{cst['p95']:.2f}\t-\tADDED")
                continue
            if not cvals:
                bst = compute_stats(bvals)
                print(f"{phase}\t{metric}\t{bst['p50']:.2f}\t-\t-\t{bst['p95']:.2f}\t-\tREMOVED")
                continue
            bst = compute_stats(bvals)
            cst = compute_stats(cvals)
            dp50 = ((cst["p50"] - bst["p50"]) / bst["p50"] * 100.0) if bst["p50"] else 0.0
            dp95 = ((cst["p95"] - bst["p95"]) / bst["p95"] * 100.0) if bst["p95"] else 0.0
            if dp95 >= thresh or dp50 >= thresh:
                status = "REGRESSION"
                regressions += 1
            elif dp95 <= -thresh or dp50 <= -thresh:
                status = "IMPROVED"
            else:
                status = "OK"
            print(
                f"{phase}\t{metric}\t{bst['p50']:.2f}\t{cst['p50']:.2f}\t{dp50:+.2f}%\t"
                f"{bst['p95']:.2f}\t{cst['p95']:.2f}\t{dp95:+.2f}%\t{status}"
            )
    print(f"DIFF_OK regressions={regressions}")
    return 0


def cmd_slice(args: argparse.Namespace) -> int:
    try:
        _, _, _, data = decode_atb1(Path(args.file))
    except CorruptTelemetryError as exc:
        print(f"SLICE_FAIL reason={exc}", file=sys.stderr)
        return 2

    if args.phase not in data or args.metric not in data[args.phase]:
        print(f"SLICE_FAIL missing phase={args.phase} metric={args.metric}", file=sys.stderr)
        return 1
    vals = data[args.phase][args.metric]
    hits = [(idx, val) for idx, val in enumerate(vals) if val > args.above]
    print("index\tvalue")
    limit = max(1, args.limit)
    for idx, val in hits[:limit]:
        print(f"{idx}\t{_fmt_num(val)}")
    if len(hits) > limit:
        print(f"+{len(hits) - limit} more")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_write = sub.add_parser("write", help="Encode JSON or NDJSON samples into ATB1 binary")
    p_write.add_argument("--out", required=True)
    p_write.add_argument("--input", default=None)
    p_write.set_defaults(func=cmd_write)

    p_sum = sub.add_parser("summarize", help="Compute stats and check threshold assertions")
    p_sum.add_argument("file")
    p_sum.add_argument("--assert", dest="assert_specs", action="append", default=[])
    p_sum.set_defaults(func=cmd_summarize)

    p_diff = sub.add_parser("diff", help="Compare baseline and candidate ATB1 files")
    p_diff.add_argument("base")
    p_diff.add_argument("cand")
    p_diff.add_argument("--regression-pct", type=float, default=10.0)
    p_diff.set_defaults(func=cmd_diff)

    p_slice = sub.add_parser("slice", help="Extract outlier sample indices and values")
    p_slice.add_argument("file")
    p_slice.add_argument("--phase", required=True)
    p_slice.add_argument("--metric", required=True)
    p_slice.add_argument("--above", type=float, required=True)
    p_slice.add_argument("--limit", type=int, default=20)
    p_slice.set_defaults(func=cmd_slice)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
