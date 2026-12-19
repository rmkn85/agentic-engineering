#!/usr/bin/env python3
"""Offline deterministic waste scanner and telemetry extractor over JSONL agent transcripts."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("usage_audit.py requires Python 3.12+")

TOOLS_DIR = Path(__file__).resolve().parent
AE_ROOT = TOOLS_DIR.parent

READ_TOOLS = frozenset({"read_file", "view_file", "view_file_outline", "read"})
WRITE_TOOLS = frozenset({
    "edit_file", "write_file", "replace_file_content", "multi_replace_file_content",
    "apply_patch", "write", "edit",
})
SHELL_TOOLS = frozenset({"run_command", "bash", "shell", "exec_command", "command_execution"})
POLL_TOOLS = frozenset({"manage_task", "command_status", "read_board", "task_status"})
SEARCH_TOOLS = frozenset({"grep_search", "find_by_name"})
AE_EFFICIENCY_TOOLS = frozenset({
    "ae-graph", "ae_graph.py", "ae-jq", "ae_jq.py", "quiet-run", "quiet_run.py",
    "compact_probe.py", "symbol_index.py", "observation-recall.py",
    "tool_feedback.py", "telemetry_log.py", "ast-grep", "sg",
})
_DENIAL_MARKERS = ("tool call denied by pre-tool hook", "efficiency-guard (", "LOOP_STOP:")
_NON_GENERIC_DENIAL_MARKERS = ("efficiency-guard (", "LOOP_STOP:")
_INDEX_EXEMPT = ("symbol_index.py", "observation-recall.py", "ae-graph", "ae_graph.py", "ast-grep", "sg")
_BASE_KEYS = (
    "raw_tool_bytes", "polling_loops", "repeated_banner_hits",
    "verbose_json_bytes", "duplicate_reads", "unindexed_rg_calls",
)
_EXTENDED_KEYS = ("python_search_workarounds", "hook_denials")
_TELEMETRY_SCALAR_KEYS = (
    "user_turns", "planner_steps", "tool_calls_total", "ae_tool_calls",
    "tool_errors", "checkpoints", "truncated_outputs",
    "input_tokens", "cache_read_tokens", "cache_hit_pct", "output_tokens",
)

BANNER_LINE_RE = re.compile(
    r"^(?:godot engine v|vulkan api|vulkan \d|opengl |metal:|direct3d|"
    r"forward\+|compatibility|mobile|renderer:|adapter:|gpu:|device:|"
    r"ffmpeg version|libav(?:util|codec|format|filter)|configuration:\s*--enable|"
    r"built with gcc|initializing (?:audio|render|display|video))",
    re.IGNORECASE,
)
_AG_ENVELOPE_RE = re.compile(r"^(?:Created At|Completed At):\s+")
_AG_FRAMING_PREFIXES = (
    "Command exited with code ",
    "Command output:",
    "Showing lines ",
    "Encountered error in step execution:",
    "Tool is running as a background task",
    "No output from the command.",
)
_NUMBERED_FILE_LINE_RE = re.compile(r"^\d+:\s")
POLL_CMD_RE = re.compile(r"(?:^|[;&|]\s*)(?:ls\s+-[la]*|tail\b|sleep\b|ps\b|watch\b)", re.IGNORECASE)
POLL_LOOP_RE = re.compile(r"\b(?:while|until|for)\b[\s\S]*\bsleep\b", re.IGNORECASE)
PHASE_DONE_JSON_RE = re.compile(r"PHASE_DONE\s+(\{.*\})")
_PY_SEARCH_EVASION_RE = re.compile(
    r"\bos\.walk\s*\(|\.rglob\s*\(|glob\.glob\([^)]*recursive\s*=\s*True|"
    r"subprocess\.[A-Za-z_]+\(\s*\[?\s*['\"](?:rg|find|which)['\"]"
)
_PY_INTERP_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_SHELL_INTERP = frozenset({"bash", "sh", "zsh"})


@dataclass
class _Extracted:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    seen_item_calls: set[str] = field(default_factory=set)
    hook_denials: int = 0
    tool_errors: int = 0
    truncated_outputs: int = 0
    user_turns: int = 0
    planner_steps: int = 0
    checkpoints: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    models: dict[str, dict[str, int]] = field(default_factory=dict)
    timestamps: list[dt.datetime] = field(default_factory=list)


def _parse_args(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {"raw": raw}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}


def _strip_antigravity_envelope(text: str) -> str:
    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and _AG_ENVELOPE_RE.match(lines[idx]):
        idx += 1
    return "\n".join(lines[idx:])


def _as_output_text(val: Any) -> str:
    return val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)


def _add_output(acc: _Extracted, val: Any, *, check_denial: bool = True) -> None:
    text = _as_output_text(val)
    acc.outputs.append(text)
    if check_denial and any(m in text for m in _NON_GENERIC_DENIAL_MARKERS):
        acc.hook_denials += 1


def _safe_int(val: Any) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    return int(val)


def _record_timestamp(acc: _Extracted, ev: dict[str, Any]) -> None:
    raw = ev.get("created_at") or ev.get("timestamp")
    if not isinstance(raw, str) or not raw:
        return
    try:
        parsed = dt.datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        acc.timestamps.append(parsed)
    except ValueError:
        pass


def _record_tokens(acc: _Extracted, ev: dict[str, Any], ev_type: str) -> None:
    in_tok = _safe_int(ev.get("input_tokens"))
    cache_tok = _safe_int(ev.get("cache_read_tokens"))
    out_tok = _safe_int(ev.get("output_tokens"))
    if ev_type == "PLANNER_RESPONSE":
        acc.planner_steps += 1
        acc.input_tokens += in_tok
        acc.cache_read_tokens += cache_tok
        acc.output_tokens += out_tok
        model = ev.get("model")
        if isinstance(model, str) and model:
            bucket = acc.models.setdefault(
                model,
                {"steps": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0},
            )
            bucket["steps"] += 1
            bucket["input_tokens"] += in_tok
            bucket["cache_read_tokens"] += cache_tok
            bucket["output_tokens"] += out_tok
    elif ev_type == "CHECKPOINT":
        acc.checkpoints += 1
        acc.input_tokens += in_tok
        acc.cache_read_tokens += cache_tok
        acc.output_tokens += out_tok


def _record_item_call(acc: _Extracted, item_id: Any, name: str, args: dict[str, Any]) -> None:
    if item_id:
        key = str(item_id)
        if key in acc.seen_item_calls:
            return
        acc.seen_item_calls.add(key)
    if name:
        acc.calls.append((name, args))


def _extract_command_item(acc: _Extracted, item: dict[str, Any], ev_type: str) -> None:
    _record_item_call(acc, item.get("id"), "run_command", {"CommandLine": str(item.get("command") or "")})
    if ev_type == "item.completed" or "aggregated_output" in item or "output" in item:
        out = item.get("aggregated_output") if item.get("aggregated_output") is not None else item.get("output")
        if out:
            _add_output(acc, out)


def _extract_call_item(acc: _Extracted, item: dict[str, Any], ev_type: str) -> None:
    name = str(item.get("name") or item.get("tool") or "")
    args = _parse_args(item.get("arguments") or item.get("args") or item.get("input"))
    _record_item_call(acc, item.get("id"), name, args)
    if ev_type != "item.started":
        for key in ("result", "output", "error"):
            if item.get(key) is not None:
                _add_output(acc, item[key])


def _extract_item(acc: _Extracted, item: dict[str, Any], ev_type: str) -> None:
    itype = str(item.get("type") or "")
    if itype == "command_execution":
        _extract_command_item(acc, item, ev_type)
    elif itype in ("function_call", "mcp_tool_call", "tool_call"):
        _extract_call_item(acc, item, ev_type)
    elif itype == "function_call_output" and item.get("output") is not None:
        _add_output(acc, item["output"])


def _extract_tool_calls(acc: _Extracted, tcs: list[Any]) -> None:
    for tc in tcs:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = str(tc.get("name") or tc.get("tool") or fn.get("name") or "")
        args = _parse_args(tc.get("arguments") or tc.get("args") or tc.get("input") or fn.get("arguments"))
        if name:
            acc.calls.append((name, args))
        for key in ("output", "result"):
            if tc.get(key) is not None:
                _add_output(acc, tc[key])


def _extract_generic_event(acc: _Extracted, ev: dict[str, Any]) -> None:
    content = str(ev.get("content") or "")
    err = str(ev.get("error") or "")
    body = _strip_antigravity_envelope(content) if content else err
    if body:
        acc.outputs.append(body)
    truncated = ev.get("truncated_fields")
    if isinstance(truncated, list) and "content" in truncated:
        acc.truncated_outputs += 1
    is_error = ev.get("status") == "ERROR" or bool(err)
    if is_error:
        acc.tool_errors += 1
        combined = f"{err}\n{content}"
        if any(marker in combined for marker in _DENIAL_MARKERS):
            acc.hook_denials += 1


def _extract_direct_call_and_output(acc: _Extracted, ev: dict[str, Any], ev_type: str) -> None:
    direct_name = ev.get("tool") or ev.get("tool_name")
    if not direct_name and ("arguments" in ev or "args" in ev) and ev.get("name"):
        direct_name = ev.get("name")
    if direct_name:
        args = _parse_args(ev.get("arguments") or ev.get("args") or ev.get("input") or ev)
        acc.calls.append((str(direct_name), args))
    elif isinstance(ev.get("command"), str):
        acc.calls.append(("run_command", {"CommandLine": ev["command"]}))

    role = str(ev.get("role") or "").lower()
    source = str(ev.get("source") or "").upper()
    is_tool_event = (
        role == "tool"
        or source == "TOOL"
        or any(
            k in ev_type.lower()
            for k in ("tool_response", "tool_result", "tool_output", "command_output", "function_call_output")
        )
    )
    for key in ("aggregated_output", "tool_output", "output", "stdout", "stderr", "result"):
        if ev.get(key) is not None and not (key == "output" and ev_type == "PLANNER_RESPONSE"):
            _add_output(acc, ev[key])
    if is_tool_event and ev.get("content") is not None and not any(k in ev for k in ("output", "stdout", "aggregated_output")):
        _add_output(acc, ev["content"])


def _extract_events(events: list[dict[str, Any]]) -> _Extracted:
    acc = _Extracted()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("type") or "")
        _record_timestamp(acc, ev)
        if ev_type == "USER_INPUT":
            acc.user_turns += 1
        elif ev_type in ("PLANNER_RESPONSE", "CHECKPOINT"):
            _record_tokens(acc, ev, ev_type)
        elif ev_type == "GENERIC":
            _extract_generic_event(acc, ev)
            continue

        item = ev.get("item")
        if isinstance(item, dict):
            _extract_item(acc, item, ev_type)
        tcs = ev.get("tool_calls")
        if isinstance(tcs, list):
            _extract_tool_calls(acc, tcs)
        if not tcs and not isinstance(item, dict):
            _extract_direct_call_and_output(acc, ev, ev_type)
    return acc


def _norm_banner_line(line: str) -> str:
    s = line.strip()
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b", "<TS>", s)
    return re.sub(r"0x[0-9a-fA-F]+", "<HEX>", s)


def _is_banner_candidate(stripped: str) -> bool:
    if len(stripped) < 24 or "\t" in stripped or _NUMBERED_FILE_LINE_RE.match(stripped):
        return False
    if stripped.startswith(("test_", "{", "[", "+", "-", "diff ", "@@")) or stripped.startswith(_AG_FRAMING_PREFIXES):
        return False
    return not re.search(r"\b(ok|PASS|FAIL|ATB_OK|INDEX_OK|TELEMETRY_PASS)\b", stripped)


def _count_repeated_banners(outputs: list[str]) -> int:
    banner_counts: Counter[str] = Counter()
    line_outputs: dict[str, set[int]] = {}
    line_totals: Counter[str] = Counter()

    for idx, out in enumerate(outputs):
        for raw in out.splitlines():
            stripped = raw.strip()
            if not stripped:
                continue
            if BANNER_LINE_RE.search(stripped):
                banner_counts[_norm_banner_line(stripped)] += 1
            elif _is_banner_candidate(stripped):
                norm = _norm_banner_line(stripped)
                line_outputs.setdefault(norm, set()).add(idx)
                line_totals[norm] += 1

    counted_norms = {n for n, c in banner_counts.items() if c >= 2}
    hits = sum(banner_counts[n] - 1 for n in counted_norms)
    for norm, out_ids in line_outputs.items():
        if norm not in counted_norms and len(out_ids) >= 2 and line_totals[norm] >= 3:
            hits += line_totals[norm] - 1
    return hits


def _step_json_state(
    seg: str, opener: str, closer: str, depth: int, in_str: bool, esc: bool
) -> tuple[int, bool, bool]:
    for ch in seg:
        if in_str:
            in_str, esc = (True, False) if esc else (False, False) if ch == '"' else (True, ch == "\\")
        elif ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
    return depth, in_str, esc


def _scan_json_block(lines: list[str], start_idx: int, start_col: int, opener: str) -> tuple[str | None, int]:
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    buf: list[str] = []
    for j in range(start_idx, len(lines)):
        seg = lines[j][start_col:] if j == start_idx else lines[j]
        buf.append(seg)
        depth, in_str, esc = _step_json_state(seg, opener, closer, depth, in_str, esc)
        if depth == 0:
            cand = "".join(buf).strip()
            if "\n" not in cand and '"streams"' not in cand:
                return None, start_idx + 1
            try:
                json.loads(cand)
                return cand, j + 1
            except json.JSONDecodeError:
                return None, start_idx + 1
        if depth < 0 or len(buf) > 2000:
            break
    return None, start_idx + 1


def _extract_verbose_json_bytes(outputs: list[str]) -> int:
    total = 0
    for out in outputs:
        for m in PHASE_DONE_JSON_RE.finditer(out):
            try:
                json.loads(m.group(1))
                total += len(m.group(0).encode("utf-8"))
            except json.JSONDecodeError:
                pass
        lines = out.splitlines(keepends=True)
        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.lstrip()
            if stripped.startswith(("{", "[")):
                block, i = _scan_json_block(lines, i, len(line) - len(stripped), stripped[0])
            elif "ffprobe" in line and "{" in line:
                block, i = _scan_json_block(lines, i, line.find("{"), "{")
            else:
                block, i = None, i + 1
            if block is not None:
                total += len(block.encode("utf-8"))
    return total


def _shell_segments(cmd: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"(?:&&|\|\||;|\n)+", cmd) if seg.strip()]


def _split_tokens(text: str) -> list[str]:
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
        tokens = tokens[1:]
    return tokens


def _is_ae_tool_segment(seg: str) -> bool:
    tokens = _split_tokens(seg.split("|", 1)[0].strip())
    if not tokens:
        return False
    head = Path(tokens[0]).name
    if head in AE_EFFICIENCY_TOOLS:
        return True
    if _PY_INTERP_RE.match(head) or head in _SHELL_INTERP:
        for tok in tokens[1:]:
            if tok == "--":
                continue
            if tok.startswith("-"):
                if tok in ("-c", "-m"):
                    return False
                continue
            return Path(tok).name in AE_EFFICIENCY_TOOLS
    return False


def _is_python_search_segment(seg: str) -> bool:
    if not _PY_SEARCH_EVASION_RE.search(seg):
        return False
    tokens = _split_tokens(seg)
    has_py = any(_PY_INTERP_RE.match(Path(t).name) for t in tokens)
    return has_py and any(t == "-c" or t.startswith("-c") for t in tokens)


def _is_unindexed_rg_segment(seg: str) -> bool:
    if any(tok in seg for tok in _INDEX_EXEMPT):
        return False
    tokens = _split_tokens(seg.split("|", 1)[0].strip())
    if not tokens:
        return False
    prog = Path(tokens[0]).name
    if prog in ("rg", "ripgrep", "ag", "ack"):
        return True
    if prog == "git" and len(tokens) >= 2 and tokens[1] == "grep":
        return True
    return prog == "grep" and any(t.startswith("-") and ("r" in t[1:] or "R" in t[1:]) for t in tokens[1:])


def _shell_read_target(seg: str) -> tuple[str, int | None, int | None] | None:
    tokens = _split_tokens(seg.split("|", 1)[0].strip())
    if not tokens or Path(tokens[0]).name not in ("cat", "head", "tail", "nl"):
        return None
    files = [t for t in tokens[1:] if not t.startswith("-")]
    if len(files) == 1 and not files[0].endswith(".log"):
        return Path(files[0]).as_posix(), None, None
    return None


def _is_poll_call(name: str, args: dict[str, Any]) -> tuple[bool, int]:
    low = name.lower()
    if low in POLL_TOOLS:
        act = str(args.get("Action") or args.get("action") or "").lower()
        return (False, 0) if low == "manage_task" and act not in ("", "status", "list") else (True, 0)
    if low in SHELL_TOOLS:
        cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
        explicit_loops = 1 if POLL_LOOP_RE.search(cmd) else 0
        return bool(explicit_loops or POLL_CMD_RE.search(cmd)), explicit_loops
    return False, 0


def _update_poll_state(
    name: str, args: dict[str, Any], polling_loops: int, poll_streak: int, streak_has_explicit: bool
) -> tuple[int, int, bool]:
    is_poll, explicit = _is_poll_call(name, args)
    if is_poll:
        poll_streak += 1
        if explicit:
            return polling_loops + explicit, poll_streak, True
        return polling_loops, poll_streak, streak_has_explicit
    if poll_streak >= 2 and not streak_has_explicit:
        polling_loops += 1
    return polling_loops, 0, False


def _process_shell_call(
    args: dict[str, Any], read_spans: dict[str, set[tuple[int | None, int | None]]]
) -> tuple[int, int, int]:
    cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
    ae_c = rg_c = dup_c = 0
    for seg in _shell_segments(cmd):
        ae_c += int(_is_ae_tool_segment(seg))
        rg_c += int(_is_unindexed_rg_segment(seg))
        dup_c += _record_shell_read(read_spans, seg)
    return ae_c, rg_c, dup_c


def _analyze_calls(calls: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    polling_loops = poll_streak = duplicate_reads = unindexed_rg = py_workarounds = ae_calls = 0
    streak_has_explicit = False
    read_spans: dict[str, set[tuple[int | None, int | None]]] = {}

    for name, args in calls:
        low = name.lower()
        polling_loops, poll_streak, streak_has_explicit = _update_poll_state(
            name, args, polling_loops, poll_streak, streak_has_explicit
        )
        if low in READ_TOOLS:
            duplicate_reads += _record_read(read_spans, args)
        elif low in WRITE_TOOLS:
            fpath = args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("file_path")
            if isinstance(fpath, str) and fpath:
                read_spans.pop(Path(fpath).as_posix(), None)
        elif low in SEARCH_TOOLS:
            unindexed_rg += 1
        elif low in SHELL_TOOLS:
            cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
            py_workarounds += int(_is_python_search_segment(cmd))
            ae_c, rg_c, dup_c = _process_shell_call(args, read_spans)
            ae_calls += ae_c
            unindexed_rg += rg_c
            duplicate_reads += dup_c

    if poll_streak >= 2 and not streak_has_explicit:
        polling_loops += 1
    return {
        "polling_loops": polling_loops,
        "duplicate_reads": duplicate_reads,
        "unindexed_rg_calls": unindexed_rg,
        "python_search_workarounds": py_workarounds,
        "ae_tool_calls": ae_calls,
        "tool_counts": dict(Counter(name for name, _ in calls).most_common(12)),
    }


def _record_read(read_spans: dict[str, set[tuple[int | None, int | None]]], args: dict[str, Any]) -> int:
    fpath = args.get("Path") or args.get("path") or args.get("AbsolutePath") or args.get("file_path")
    if not isinstance(fpath, str) or not fpath:
        return 0
    norm = Path(fpath).as_posix()
    start = args.get("StartLine") or args.get("start_line")
    end = args.get("EndLine") or args.get("end_line")
    span = (int(start) if start is not None else None, int(end) if end is not None else None)
    seen = read_spans.setdefault(norm, set())
    if span in seen or (None, None) in seen:
        return 1
    seen.add(span)
    return 0


def _record_shell_read(read_spans: dict[str, set[tuple[int | None, int | None]]], seg: str) -> int:
    target = _shell_read_target(seg)
    if target is None:
        return 0
    norm, start, end = target
    seen = read_spans.setdefault(norm, set())
    if (start, end) in seen:
        return 1
    seen.add((start, end))
    return 0


def _load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                events.append(obj)
        except json.JSONDecodeError:
            continue
    return events


def audit_transcript_detailed(path: Path) -> dict[str, Any]:
    """Return waste scorecard and token/step/model telemetry for a JSONL transcript."""
    acc = _extract_events(_load_events(path))
    call_stats = _analyze_calls(acc.calls)
    raw_tool_bytes = sum(len(o.encode("utf-8")) for o in acc.outputs)
    scores = {
        "raw_tool_bytes": raw_tool_bytes,
        "polling_loops": call_stats["polling_loops"],
        "repeated_banner_hits": _count_repeated_banners(acc.outputs),
        "verbose_json_bytes": _extract_verbose_json_bytes(acc.outputs),
        "duplicate_reads": call_stats["duplicate_reads"],
        "unindexed_rg_calls": call_stats["unindexed_rg_calls"],
        "python_search_workarounds": call_stats["python_search_workarounds"],
        "hook_denials": acc.hook_denials,
    }
    first_ts = min(acc.timestamps) if acc.timestamps else None
    last_ts = max(acc.timestamps) if acc.timestamps else None
    duration_s = round((last_ts - first_ts).total_seconds(), 1) if first_ts and last_ts else 0.0
    total_prompt = acc.input_tokens + acc.cache_read_tokens
    cache_pct = round(100.0 * acc.cache_read_tokens / total_prompt, 1) if total_prompt > 0 else 0.0
    telemetry = {
        "user_turns": acc.user_turns,
        "planner_steps": acc.planner_steps,
        "checkpoints": acc.checkpoints,
        "truncated_outputs": acc.truncated_outputs,
        "tool_errors": acc.tool_errors,
        "input_tokens": acc.input_tokens,
        "cache_read_tokens": acc.cache_read_tokens,
        "cache_hit_pct": cache_pct,
        "output_tokens": acc.output_tokens,
        "models": acc.models,
        "tool_calls_total": len(acc.calls),
        "ae_tool_calls": call_stats["ae_tool_calls"],
        "tool_counts": call_stats["tool_counts"],
        "first_ts": first_ts.isoformat() if first_ts else "",
        "last_ts": last_ts.isoformat() if last_ts else "",
        "duration_s": duration_s,
    }
    return {"scores": scores, "telemetry": telemetry}


def audit_transcript(path: Path) -> dict[str, int]:
    """Return flat integer waste scorecard for a JSONL transcript."""
    return audit_transcript_detailed(path)["scores"]


def infer_session_id(path: Path) -> str:
    """Infer session identifier from Antigravity brain log path or filename stem."""
    if path.parent.name == "logs" and path.parent.parent.name == ".system_generated":
        return path.parent.parent.parent.name
    return path.stem


def _discover_antigravity_transcripts(brain_dir: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for logs_dir in sorted(brain_dir.glob("*/.system_generated/logs")):
        full = logs_dir / "transcript_full.jsonl"
        compact = logs_dir / "transcript.jsonl"
        target = full if full.is_file() else (compact if compact.is_file() else None)
        if target is not None:
            found.append((logs_dir.parent.parent.name, target))
    return found


def _record_audit_telemetry(
    path: Path,
    detailed: dict[str, Any],
    repo: Path,
    ae_root: Path,
) -> None:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    import telemetry_log

    scores = detailed["scores"]
    tel = detailed["telemetry"]
    session_id = infer_session_id(path)
    dedupe_key = f"audit:{session_id}:{tel['planner_steps']}:{tel['output_tokens']}:{scores['raw_tool_bytes']}"
    metrics = {
        **scores,
        **{k: tel[k] for k in _TELEMETRY_SCALAR_KEYS},
        "duration_s": tel["duration_s"],
        "models": tel["models"],
    }
    telemetry_log.record_event(
        repo, "usage_audit", "transcript_audit", metrics,
        session=session_id, ae_root=ae_root, dedupe_key=dedupe_key,
    )


def _session_date(path: Path, telemetry: dict[str, Any]) -> dt.date:
    last_ts = telemetry.get("last_ts") or ""
    if isinstance(last_ts, str) and last_ts:
        try:
            return dt.datetime.fromisoformat(last_ts).date()
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.UTC).date()


def _format_single_output(detailed: dict[str, Any], args: argparse.Namespace) -> str:
    scores = detailed["scores"]
    tel = detailed["telemetry"]
    if args.json:
        return json.dumps({**scores, "telemetry": tel}, sort_keys=True)
    lines = [f"{key}\t{scores[key]}" for key in _BASE_KEYS]
    for key in _EXTENDED_KEYS:
        if args.extended or args.telemetry or scores[key] > 0:
            lines.append(f"{key}\t{scores[key]}")
    if args.telemetry:
        for key in _TELEMETRY_SCALAR_KEYS:
            lines.append(f"{key}\t{tel[key]}")
        for model_name, vals in sorted(tel["models"].items()):
            lines.append(
                f"model\t{model_name}\tsteps={vals['steps']}\tin={vals['input_tokens']}\t"
                f"cache={vals['cache_read_tokens']}\tout={vals['output_tokens']}"
            )
    return "\n".join(lines)


def _format_scan_output(rows: list[dict[str, Any]], as_json: bool) -> str:
    tot_in = sum(r["in_tok"] for r in rows)
    tot_cache = sum(r["cache_tok"] for r in rows)
    tot_prompt = tot_in + tot_cache
    total = {
        "sessions": len(rows),
        "steps": sum(r["steps"] for r in rows),
        "in_tok": tot_in,
        "cache_pct": round(100.0 * tot_cache / tot_prompt, 1) if tot_prompt > 0 else 0.0,
        "out_tok": sum(r["out_tok"] for r in rows),
        "tool_bytes": sum(r["tool_bytes"] for r in rows),
        "denials": sum(r["denials"] for r in rows),
        "errors": sum(r["errors"] for r in rows),
        "ae_calls": sum(r["ae_calls"] for r in rows),
        "rg_calls": sum(r["rg_calls"] for r in rows),
        "dup_reads": sum(r["dup_reads"] for r in rows),
    }
    if as_json:
        return json.dumps({"sessions": rows, "total": total}, sort_keys=True)
    header = "session\tdate\tsteps\tin_tok\tcache_pct\tout_tok\ttool_bytes\tdenials\terrors\tae_calls\trg_calls\tdup_reads"
    lines = [header]
    for r in rows:
        lines.append(
            f"{r['session'][:12]}\t{r['date']}\t{r['steps']}\t{r['in_tok']}\t{r['cache_pct']}\t"
            f"{r['out_tok']}\t{r['tool_bytes']}\t{r['denials']}\t{r['errors']}\t"
            f"{r['ae_calls']}\t{r['rg_calls']}\t{r['dup_reads']}"
        )
    lines.append(
        f"TOTAL({total['sessions']})\t-\t{total['steps']}\t{total['in_tok']}\t{total['cache_pct']}\t"
        f"{total['out_tok']}\t{total['tool_bytes']}\t{total['denials']}\t{total['errors']}\t"
        f"{total['ae_calls']}\t{total['rg_calls']}\t{total['dup_reads']}"
    )
    return "\n".join(lines)


def _run_scan(args: argparse.Namespace) -> int:
    raw_dir = args.scan_antigravity or os.environ.get("ANTIGRAVITY_BRAIN_DIR") or ""
    brain_dir = Path(raw_dir) if raw_dir else (Path.home() / ".gemini" / "antigravity" / "brain")
    if not brain_dir.is_dir():
        print(f"usage_audit: missing Antigravity brain directory: {brain_dir}", file=sys.stderr)
        return 2
    cutoff = (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=args.since_days)) if args.since_days is not None else None
    rows: list[dict[str, Any]] = []
    for session_id, tpath in _discover_antigravity_transcripts(brain_dir):
        detailed = audit_transcript_detailed(tpath)
        sdate = _session_date(tpath, detailed["telemetry"])
        if cutoff is not None and sdate < cutoff:
            continue
        if args.log_telemetry:
            _record_audit_telemetry(tpath, detailed, Path(args.repo), Path(args.ae))
        sc, tel = detailed["scores"], detailed["telemetry"]
        rows.append({
            "session": session_id,
            "date": sdate.isoformat(),
            "steps": tel["planner_steps"],
            "in_tok": tel["input_tokens"],
            "cache_tok": tel["cache_read_tokens"],
            "cache_pct": tel["cache_hit_pct"],
            "out_tok": tel["output_tokens"],
            "tool_bytes": sc["raw_tool_bytes"],
            "denials": sc["hook_denials"],
            "errors": tel["tool_errors"],
            "ae_calls": tel["ae_tool_calls"],
            "rg_calls": sc["unindexed_rg_calls"],
            "dup_reads": sc["duplicate_reads"],
        })
    print(_format_scan_output(rows, args.json))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", default=None, help="Path to JSONL agent transcript")
    parser.add_argument(
        "--scan-antigravity",
        nargs="?",
        const="",
        default=None,
        help="Scan Antigravity brain directory transcripts (prefers transcript_full.jsonl)",
    )
    parser.add_argument("--since-days", type=int, default=None, help="Filter --scan-antigravity by age in days")
    parser.add_argument("--extended", action="store_true", help="Always emit all extended counters")
    parser.add_argument("--telemetry", action="store_true", help="Emit extended counters and token/model telemetry")
    parser.add_argument("--json", action="store_true", help="Emit JSON scorecard")
    parser.add_argument("--log-telemetry", action="store_true", help="Append audit telemetry to telemetry_log")
    parser.add_argument("--repo", default=os.getcwd(), help="Repository root for --log-telemetry")
    parser.add_argument("--ae", default=str(AE_ROOT), help="agentic-engineering root for --log-telemetry")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    has_single = args.transcript is not None
    has_scan = args.scan_antigravity is not None
    if has_single == has_scan:
        print("usage_audit: pass exactly one of --transcript or --scan-antigravity", file=sys.stderr)
        return 2
    if has_scan:
        return _run_scan(args)
    tpath = Path(args.transcript)
    if not tpath.is_file():
        print(f"usage_audit: missing transcript: {tpath}", file=sys.stderr)
        return 2
    detailed = audit_transcript_detailed(tpath)
    if args.log_telemetry:
        _record_audit_telemetry(tpath, detailed, Path(args.repo), Path(args.ae))
    print(_format_single_output(detailed, args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
