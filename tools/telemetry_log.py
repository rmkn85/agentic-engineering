#!/usr/bin/env python3
"""Privacy-safe local and cross-repo runtime telemetry logger and analyzer."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import os
import platform
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("telemetry_log.py requires Python 3.12+")

AE_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "ae-telemetry/v1"
LOCAL_REL = Path(".agent-cache") / "telemetry.jsonl"
ROLLUP_REL = Path(".agent-cache") / "telemetry-rollup.jsonl"
MAX_BYTES = 5 * 1024 * 1024
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_STR_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,48}$")
_ROLLUP_STR_KEYS = frozenset({"rule_id", "cmd_head", "subcommand", "ext"})


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _hash8(raw: str) -> str:
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:8]


def _platform_tag() -> str:
    return f"{platform.system().lower()}/{platform.machine().lower()}"


def sanitize_token(raw: str, max_len: int = 32) -> str:
    """Reduce a command or token string to a safe basename identifier."""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.split()[0]
    if "/" in text or "\\" in text:
        text = re.split(r"[/\\]", text.rstrip("/\\"))[-1]
    cleaned = _SAFE_TOKEN_RE.sub("_", text).strip("_")
    return cleaned[:max_len]


def _sanitize_str(raw: str, max_len: int = 48) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text.startswith("/") or "\\" in text or re.match(r"^[A-Za-z]:", text):
        return sanitize_token(text, max_len=max_len)
    if _SAFE_STR_RE.fullmatch(text):
        return text
    return sanitize_token(text, max_len=max_len)


def _sanitize_model_map(raw: dict[Any, Any]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for model_name, counts in list(raw.items())[:16]:
        if not isinstance(counts, dict):
            continue
        safe_name = _sanitize_str(str(model_name), max_len=48)
        if not safe_name:
            continue
        entry: dict[str, int] = {}
        for k, v in counts.items():
            if not isinstance(v, bool) and isinstance(v, (int, float)):
                entry[_sanitize_str(str(k), max_len=24)] = int(v)
        if entry:
            out[safe_name] = entry
    return out


def _sanitize_metrics(metrics: dict[str, Any] | None, *, for_rollup: bool) -> dict[str, Any]:
    if not metrics:
        return {}
    clean: dict[str, Any] = {}
    for key, val in metrics.items():
        safe_key = _sanitize_str(str(key), max_len=32)
        if not safe_key:
            continue
        if isinstance(val, (bool, int, float)):
            clean[safe_key] = val
        elif isinstance(val, str):
            if for_rollup:
                if safe_key in _ROLLUP_STR_KEYS:
                    clean[safe_key] = sanitize_token(val, max_len=48) if safe_key == "cmd_head" else _sanitize_str(val, max_len=48)
            else:
                clean[safe_key] = val[:64]
        elif isinstance(val, dict) and safe_key == "models":
            clean[safe_key] = _sanitize_model_map(val)
    return clean


def _should_write_rollup(repo: Path, ae_root: Path, rollup: bool) -> bool:
    if not rollup:
        return False
    if ae_root.resolve() == AE_ROOT.resolve() and os.environ.get("AE_TELEMETRY_ALLOW_TMP") != "1":
        if "unittest" in sys.modules:
            return False
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if repo.resolve().is_relative_to(tmp_root):
            return False
    return True


def _has_dedupe_key(path: Path, dedupe_key: str) -> bool:
    if not dedupe_key or not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
    except OSError:
        return False
    for line in lines:
        if dedupe_key not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("dedupe_key") == dedupe_key:
            return True
    return False


def _rotate_if_needed(path: Path) -> None:
    if path.is_file() and path.stat().st_size >= MAX_BYTES:
        backup = path.with_name(path.name + ".1")
        path.replace(backup)


def _append_jsonl(path: Path, entry: dict[str, Any], dedupe_key: str) -> None:
    if dedupe_key and _has_dedupe_key(path, dedupe_key):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_if_needed(path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")


def record_event(
    repo: Path,
    tool: str,
    event: str,
    metrics: dict[str, Any] | None = None,
    *,
    session: str = "",
    ae_root: Path = AE_ROOT,
    cache_dir: Path | None = None,
    rollup: bool = True,
    dedupe_key: str = "",
) -> None:
    """Append a local telemetry event and optional anonymized central rollup row."""
    if os.environ.get("AE_TELEMETRY") == "0":
        return
    try:
        now = _utc_now()
        iso = now.isoformat()
        day = now.strftime("%Y-%m-%d")
        plat = _platform_tag()
        safe_tool = sanitize_token(tool, max_len=32)
        safe_event = sanitize_token(event, max_len=32)
        local_path = (cache_dir / "telemetry.jsonl") if cache_dir is not None else (repo / LOCAL_REL)
        local_entry: dict[str, Any] = {
            "schema": SCHEMA,
            "time": iso,
            "date": day,
            "tool": safe_tool,
            "event": safe_event,
            "session": session[:64],
            "platform": plat,
            "m": _sanitize_metrics(metrics, for_rollup=False),
        }
        if dedupe_key:
            local_entry["dedupe_key"] = dedupe_key[:128]
        _append_jsonl(local_path, local_entry, dedupe_key)

        if _should_write_rollup(repo, ae_root, rollup):
            rollup_path = ae_root / ROLLUP_REL
            rollup_entry: dict[str, Any] = {
                "schema": SCHEMA,
                "time": iso,
                "date": day,
                "tool": safe_tool,
                "event": safe_event,
                "repo_hash": _hash8(str(repo.resolve())),
                "session_hash": _hash8(session),
                "platform": plat,
                "m": _sanitize_metrics(metrics, for_rollup=True),
            }
            if dedupe_key:
                rollup_entry["dedupe_key"] = _hash8(dedupe_key)
            _append_jsonl(rollup_path, rollup_entry, rollup_entry.get("dedupe_key", ""))
    except OSError:
        pass


def _event_date(row: dict[str, Any]) -> dt.date | None:
    raw_time = row.get("time")
    if isinstance(raw_time, str) and raw_time:
        try:
            return dt.datetime.fromisoformat(raw_time).date()
        except ValueError:
            pass
    raw_date = row.get("date")
    if isinstance(raw_date, str) and raw_date:
        try:
            return dt.date.fromisoformat(raw_date[:10])
        except ValueError:
            pass
    return None


def read_events(path: Path, *, since_days: int | None = None) -> list[dict[str, Any]]:
    """Read ae-telemetry/v1 rows from JSONL, skipping malformed lines."""
    if not path.is_file():
        return []
    cutoff = (_utc_now().date() - dt.timedelta(days=since_days)) if since_days is not None else None
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("schema") != SCHEMA:
            continue
        if cutoff is not None:
            day = _event_date(item)
            if day is None or day < cutoff:
                continue
        rows.append(item)
    return rows


def _percentile(values: list[int | float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 1)
    return round(ordered[lo] + (pos - lo) * (ordered[hi] - ordered[lo]), 1)


def _num(m: dict[str, Any], key: str) -> int:
    val = m.get(key, 0)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    return int(val)


def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 1) if whole > 0 else 0.0


def _summarize_guard(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(str(r.get("event") or "") for r in rows)
    by_rule: Counter[str] = Counter()
    denied_cmds: Counter[str] = Counter()
    for r in rows:
        ev = str(r.get("event") or "")
        if ev in ("deny", "loop_stop"):
            m = r.get("m") if isinstance(r.get("m"), dict) else {}
            if rule := str(m.get("rule_id") or ""):
                by_rule[rule] += 1
            if cmd := str(m.get("cmd_head") or ""):
                denied_cmds[cmd] += 1
    allow = counts["allow"]
    deny = counts["deny"]
    loop_stop = counts["loop_stop"]
    total = allow + deny + loop_stop
    return {
        "total": total,
        "allow": allow,
        "deny": deny,
        "loop_stop": loop_stop,
        "deny_pct": _pct(deny + loop_stop, total),
        "by_rule": dict(by_rule.most_common(10)),
        "top_denied_cmds": dict(denied_cmds.most_common(10)),
    }


def _summarize_quiet_run(rows: list[dict[str, Any]]) -> dict[str, Any]:
    runs = len(rows)
    passed = failed = timeouts = passthrough = 0
    log_bytes = emitted_bytes = saved_bytes = 0
    latencies: list[int] = []
    for r in rows:
        m = r.get("m") if isinstance(r.get("m"), dict) else {}
        code = _num(m, "exit_code")
        if code == 0:
            passed += 1
        elif code == 124:
            timeouts += 1
        else:
            failed += 1
        if m.get("passthrough"):
            passthrough += 1
        log_bytes += _num(m, "log_bytes")
        emitted_bytes += _num(m, "emitted_bytes")
        saved_bytes += _num(m, "saved_bytes")
        latencies.append(_num(m, "elapsed_ms"))
    return {
        "runs": runs,
        "pass": passed,
        "fail": failed,
        "timeout": timeouts,
        "passthrough": passthrough,
        "log_bytes": log_bytes,
        "emitted_bytes": emitted_bytes,
        "saved_bytes": saved_bytes,
        "save_pct": _pct(saved_bytes, log_bytes),
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
    }


def _summarize_ae_graph(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_sub: Counter[str] = Counter()
    zero_hits = parse_error_queries = 0
    latencies: list[int] = []
    for r in rows:
        m = r.get("m") if isinstance(r.get("m"), dict) else {}
        by_sub[str(m.get("subcommand") or "unknown")] += 1
        if _num(m, "hits") == 0:
            zero_hits += 1
        if _num(m, "parse_errors") > 0:
            parse_error_queries += 1
        latencies.append(_num(m, "elapsed_ms"))
    return {
        "queries": len(rows),
        "by_subcommand": dict(by_sub.most_common(12)),
        "zero_hits": zero_hits,
        "parse_error_queries": parse_error_queries,
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
    }


def _summarize_post_edit(rows: list[dict[str, Any]]) -> dict[str, Any]:
    events = Counter(str(r.get("event") or "") for r in rows)
    by_ext: Counter[str] = Counter()
    total_issues = 0
    for r in rows:
        m = r.get("m") if isinstance(r.get("m"), dict) else {}
        if ext := str(m.get("ext") or ""):
            by_ext[ext] += 1
        total_issues += _num(m, "issues")
    return {
        "checks": len(rows),
        "clean": events["clean"],
        "lint_issues": events["lint_issues"],
        "errors": events["error"],
        "total_issues": total_issues,
        "by_ext": dict(by_ext.most_common(10)),
    }


def _merge_model_counts(by_model: dict[str, dict[str, int]], models: Any) -> None:
    if not isinstance(models, dict):
        return
    for model_name, vals in models.items():
        if not isinstance(vals, dict):
            continue
        bucket = by_model.setdefault(
            str(model_name),
            {"steps": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0},
        )
        for field in ("steps", "input_tokens", "cache_read_tokens", "output_tokens"):
            bucket[field] += _num(vals, field)


def _summarize_usage_audit(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fields = (
        "input_tokens", "cache_read_tokens", "output_tokens", "raw_tool_bytes",
        "hook_denials", "tool_errors", "duplicate_reads", "unindexed_rg_calls",
        "python_search_workarounds", "polling_loops", "ae_tool_calls",
    )
    totals = {k: 0 for k in fields}
    by_model: dict[str, dict[str, int]] = {}
    for r in rows:
        m = r.get("m") if isinstance(r.get("m"), dict) else {}
        for k in fields:
            totals[k] += _num(m, k)
        _merge_model_counts(by_model, m.get("models"))
    return {
        "sessions": len(rows),
        **totals,
        "cache_hit_pct": _pct(totals["cache_read_tokens"], totals["input_tokens"] + totals["cache_read_tokens"]),
        "by_model": by_model,
    }


def summarize_events(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate ae-telemetry/v1 rows into a structured per-tool summary."""
    by_tool: dict[str, list[dict[str, Any]]] = {}
    repos: set[str] = set()
    sessions: set[str] = set()
    dates: list[str] = []
    for row in rows:
        by_tool.setdefault(str(row.get("tool") or ""), []).append(row)
        if repo_h := str(row.get("repo_hash") or ""):
            repos.add(repo_h)
        if sess := str(row.get("session_hash") or row.get("session") or ""):
            sessions.add(sess)
        if d := str(row.get("date") or ""):
            dates.append(d)
    date_range = [min(dates), max(dates)] if dates else []
    return {
        "total_events": len(rows),
        "unique_repos": len(repos),
        "unique_sessions": len(sessions),
        "date_range": date_range,
        "efficiency_guard": _summarize_guard(by_tool.get("efficiency_guard", [])),
        "quiet_run": _summarize_quiet_run(by_tool.get("quiet_run", [])),
        "ae_graph": _summarize_ae_graph(by_tool.get("ae_graph", [])),
        "post_edit_check": _summarize_post_edit(by_tool.get("post_edit_check", [])),
        "usage_audit": _summarize_usage_audit(by_tool.get("usage_audit", [])),
    }


def _target_path(args: argparse.Namespace) -> Path:
    if args.central:
        return Path(args.ae).resolve() / ROLLUP_REL
    return Path(args.repo).resolve() / LOCAL_REL


def _format_report(summary: dict[str, Any]) -> str:
    dr = f"{summary['date_range'][0]}..{summary['date_range'][1]}" if summary["date_range"] else "-"
    lines = [
        f"TELEMETRY events={summary['total_events']} repos={summary['unique_repos']} sessions={summary['unique_sessions']} dates={dr}"
    ]
    g = summary["efficiency_guard"]
    if g["total"]:
        lines.append(
            f"efficiency_guard\ttotal={g['total']}\tallow={g['allow']}\tdeny={g['deny']}\t"
            f"loop_stop={g['loop_stop']}\tdeny_pct={g['deny_pct']}"
        )
        if g["by_rule"]:
            lines.append("  rules\t" + " ".join(f"{k}={v}" for k, v in g["by_rule"].items()))
        if g["top_denied_cmds"]:
            lines.append("  denied_cmds\t" + " ".join(f"{k}={v}" for k, v in g["top_denied_cmds"].items()))
    q = summary["quiet_run"]
    if q["runs"]:
        lines.append(
            f"quiet_run\truns={q['runs']}\tpass={q['pass']}\tfail={q['fail']}\ttimeout={q['timeout']}\t"
            f"saved_bytes={q['saved_bytes']}\tsave_pct={q['save_pct']}\tp50_ms={q['p50_ms']}\tp95_ms={q['p95_ms']}"
        )
    ag = summary["ae_graph"]
    if ag["queries"]:
        lines.append(
            f"ae_graph\tqueries={ag['queries']}\tzero_hits={ag['zero_hits']}\t"
            f"parse_err={ag['parse_error_queries']}\tp50_ms={ag['p50_ms']}\tp95_ms={ag['p95_ms']}"
        )
        if ag["by_subcommand"]:
            lines.append("  subcmds\t" + " ".join(f"{k}={v}" for k, v in ag["by_subcommand"].items()))
    pe = summary["post_edit_check"]
    if pe["checks"]:
        lines.append(
            f"post_edit_check\tchecks={pe['checks']}\tclean={pe['clean']}\t"
            f"lint={pe['lint_issues']}\terrors={pe['errors']}\tissues={pe['total_issues']}"
        )
    ua = summary["usage_audit"]
    if ua["sessions"]:
        lines.append(
            f"usage_audit\tsessions={ua['sessions']}\tin={ua['input_tokens']}\tcache_pct={ua['cache_hit_pct']}\t"
            f"out={ua['output_tokens']}\tbytes={ua['raw_tool_bytes']}\tdenials={ua['hook_denials']}\t"
            f"errors={ua['tool_errors']}\tae={ua['ae_tool_calls']}\trg={ua['unindexed_rg_calls']}\t"
            f"dup={ua['duplicate_reads']}\tpy_walk={ua['python_search_workarounds']}\tpoll={ua['polling_loops']}"
        )
        for model_name, vals in sorted(ua["by_model"].items()):
            lines.append(
                f"  model\t{model_name}\tsteps={vals['steps']}\tin={vals['input_tokens']}\t"
                f"cache={vals['cache_read_tokens']}\tout={vals['output_tokens']}"
            )
    return "\n".join(lines)


def _cmd_report(args: argparse.Namespace) -> int:
    rows = read_events(_target_path(args), since_days=args.since_days)
    summary = summarize_events(rows)
    if args.json:
        print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    else:
        print(_format_report(summary))
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    rows = read_events(_target_path(args), since_days=args.since_days)
    if args.format == "jsonl":
        for row in rows:
            print(json.dumps(row, sort_keys=True, separators=(",", ":")))
        return 0
    buf = io.StringIO()
    cols = ("time", "date", "tool", "event", "platform", "repo_hash", "session_hash", "session", "metrics_json")
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for row in rows:
        writer.writerow({
            "time": row.get("time", ""),
            "date": row.get("date", ""),
            "tool": row.get("tool", ""),
            "event": row.get("event", ""),
            "platform": row.get("platform", ""),
            "repo_hash": row.get("repo_hash", ""),
            "session_hash": row.get("session_hash", ""),
            "session": row.get("session", ""),
            "metrics_json": json.dumps(row.get("m", {}), sort_keys=True, separators=(",", ":")),
        })
    sys.stdout.write(buf.getvalue())
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    path = _target_path(args)
    all_rows = read_events(path, since_days=None)
    kept = read_events(path, since_days=args.keep_days)
    dropped = len(all_rows) - len(kept)
    if path.is_file():
        if kept:
            content = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in kept)
            path.write_text(content, encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    print(f"TELEMETRY_PRUNED kept={len(kept)} dropped={dropped}")
    return 0


def _add_scope_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default=os.getcwd())
    parser.add_argument("--ae", default=str(AE_ROOT))
    parser.add_argument("--central", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="telemetry_log.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("report", help="Summarize runtime telemetry")
    _add_scope_args(p_rep)
    p_rep.add_argument("--since-days", type=int, default=None)
    p_rep.add_argument("--json", action="store_true")
    p_rep.set_defaults(func=_cmd_report)

    p_exp = sub.add_parser("export", help="Export telemetry rows as JSONL or CSV")
    _add_scope_args(p_exp)
    p_exp.add_argument("--since-days", type=int, default=None)
    p_exp.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    p_exp.set_defaults(func=_cmd_export)

    p_prn = sub.add_parser("prune", help="Drop telemetry rows older than --keep-days")
    _add_scope_args(p_prn)
    p_prn.add_argument("--keep-days", type=int, default=90)
    p_prn.set_defaults(func=_cmd_prune)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
