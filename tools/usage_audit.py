#!/usr/bin/env python3
"""Offline deterministic waste scanner over JSONL agent transcripts."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shlex
import sys

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("usage_audit.py requires Python 3.12+")

READ_TOOLS = frozenset({"read_file", "view_file", "view_file_outline", "read"})
WRITE_TOOLS = frozenset({
    "edit_file", "write_file", "replace_file_content", "multi_replace_file_content",
    "apply_patch", "write", "edit",
})
SHELL_TOOLS = frozenset({"run_command", "bash", "shell", "exec_command", "command_execution"})
POLL_TOOLS = frozenset({"manage_task", "command_status", "read_board", "task_status"})
SEARCH_TOOLS = frozenset({"grep_search", "find_by_name"})

BANNER_LINE_RE = re.compile(
    r"^(?:godot engine v|vulkan api|vulkan \d|opengl |metal:|direct3d|"
    r"forward\+|compatibility|mobile|renderer:|adapter:|gpu:|device:|"
    r"ffmpeg version|libav(?:util|codec|format|filter)|configuration:\s*--enable|"
    r"built with gcc|initializing (?:audio|render|display|video))",
    re.I,
)
POLL_CMD_RE = re.compile(r"(?:^|[;&|]\s*)(?:ls\s+-[la]*|tail\b|sleep\b|ps\b|watch\b)", re.I)
POLL_LOOP_RE = re.compile(r"\b(?:while|until|for)\b[\s\S]*\bsleep\b", re.I)
PHASE_DONE_JSON_RE = re.compile(r"PHASE_DONE\s+(\{.*\})")


def _parse_args(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {"raw": raw}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}


def _extract_calls_and_outputs(events: list[dict]) -> tuple[list[tuple[str, dict]], list[str]]:
    calls: list[tuple[str, dict]] = []
    outputs: list[str] = []
    seen_item_calls: set[str] = set()

    for ev in events:
        if not isinstance(ev, dict):
            continue

        ev_type = str(ev.get("type") or "")
        role = str(ev.get("role") or "").lower()
        source = str(ev.get("source") or "").upper()

        item = ev.get("item")
        if isinstance(item, dict):
            item_id = item.get("id")
            itype = str(item.get("type") or "")
            if itype == "command_execution":
                if not item_id or item_id not in seen_item_calls:
                    if item_id:
                        seen_item_calls.add(str(item_id))
                    calls.append(("run_command", {"CommandLine": str(item.get("command") or "")}))
                if ev_type == "item.completed" or "aggregated_output" in item or "output" in item:
                    out = item.get("aggregated_output") if item.get("aggregated_output") is not None else item.get("output")
                    if out:
                        outputs.append(str(out))
            elif itype in ("function_call", "mcp_tool_call", "tool_call"):
                if not item_id or item_id not in seen_item_calls:
                    if item_id:
                        seen_item_calls.add(str(item_id))
                    name = str(item.get("name") or item.get("tool") or "")
                    args = _parse_args(item.get("arguments") or item.get("args") or item.get("input"))
                    if name:
                        calls.append((name, args))
                for key in ("result", "output", "error"):
                    if item.get(key) is not None and ev_type != "item.started":
                        val = item[key]
                        outputs.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
            elif itype == "function_call_output" and item.get("output") is not None:
                outputs.append(str(item["output"]))

        tcs = ev.get("tool_calls")
        if isinstance(tcs, list):
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(tc.get("name") or tc.get("tool") or fn.get("name") or "")
                args = _parse_args(tc.get("arguments") or tc.get("args") or tc.get("input") or fn.get("arguments"))
                if name:
                    calls.append((name, args))
                for key in ("output", "result"):
                    if tc.get(key) is not None:
                        val = tc[key]
                        outputs.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))

        if not tcs and not isinstance(item, dict):
            direct_name = ev.get("tool") or ev.get("tool_name")
            if not direct_name and ("arguments" in ev or "args" in ev) and ev.get("name"):
                direct_name = ev.get("name")
            if direct_name:
                args = _parse_args(ev.get("arguments") or ev.get("args") or ev.get("input") or ev)
                calls.append((str(direct_name), args))
            elif isinstance(ev.get("command"), str):
                calls.append(("run_command", {"CommandLine": ev["command"]}))

        is_tool_event = (
            role == "tool"
            or source == "TOOL"
            or any(k in ev_type.lower() for k in ("tool_response", "tool_result", "tool_output", "command_output", "function_call_output"))
        )
        if not isinstance(item, dict):
            for key in ("aggregated_output", "tool_output", "output", "stdout", "stderr", "result"):
                if ev.get(key) is not None and not (key == "output" and ev_type == "PLANNER_RESPONSE"):
                    val = ev[key]
                    outputs.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
            if is_tool_event and ev.get("content") is not None and not any(k in ev for k in ("output", "stdout", "aggregated_output")):
                val = ev["content"]
                outputs.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))

    return calls, outputs


def _norm_banner_line(line: str) -> str:
    s = line.strip()
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b", "<TS>", s)
    s = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", s)
    return s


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
                norm = _norm_banner_line(stripped)
                banner_counts[norm] += 1
            elif (
                len(stripped) >= 24
                and not stripped.startswith(("test_", "{", "[", "+", "-", "diff ", "@@"))
                and "\t" not in stripped
                and not re.search(r"\b(ok|PASS|FAIL|ATB_OK|INDEX_OK|TELEMETRY_PASS)\b", stripped)
            ):
                norm = _norm_banner_line(stripped)
                line_outputs.setdefault(norm, set()).add(idx)
                line_totals[norm] += 1

    hits = 0
    counted_norms: set[str] = set()
    for norm, cnt in banner_counts.items():
        if cnt >= 2:
            hits += cnt - 1
            counted_norms.add(norm)
    for norm, out_ids in line_outputs.items():
        if norm in counted_norms:
            continue
        if len(out_ids) >= 2 and line_totals[norm] >= 3:
            hits += line_totals[norm] - 1
    return hits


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
            opener = None
            start_col = -1
            if stripped.startswith(("{", "[")):
                opener = stripped[0]
                start_col = len(line) - len(stripped)
            elif "ffprobe" in line and "{" in line:
                start_col = line.find("{")
                opener = "{"
            if opener is None:
                i += 1
                continue

            closer = "}" if opener == "{" else "]"
            depth = 0
            in_str = False
            esc = False
            buf: list[str] = [line[start_col:]]
            j = i
            matched_block: str | None = None
            while j < len(lines):
                seg = line[start_col:] if j == i else lines[j]
                if j > i:
                    buf.append(seg)
                for ch in seg:
                    if in_str:
                        if esc:
                            esc = False
                        elif ch == "\\":
                            esc = True
                        elif ch == '"':
                            in_str = False
                    else:
                        if ch == '"':
                            in_str = True
                        elif ch == opener:
                            depth += 1
                        elif ch == closer:
                            depth -= 1
                if depth == 0:
                    cand = "".join(buf).strip()
                    if "\n" in cand or '"streams"' in cand:
                        try:
                            json.loads(cand)
                            matched_block = cand
                        except json.JSONDecodeError:
                            pass
                    break
                if depth < 0 or len(buf) > 2000:
                    break
                j += 1

            if matched_block is not None:
                total += len(matched_block.encode("utf-8"))
                i = j + 1
            else:
                i += 1
    return total


def _shell_segments(cmd: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"(?:&&|\|\||;|\n)+", cmd) if seg.strip()]


_INDEX_EXEMPT = ("symbol_index.py", "observation-recall.py", "ae-graph", "ae_graph.py", "ast-grep", "sg")
_PY_SEARCH_EVASION_RE = re.compile(
    r"\bos\.walk\s*\(|\.rglob\s*\(|glob\.glob\([^)]*recursive\s*=\s*True|"
    r"subprocess\.[A-Za-z_]+\(\s*\[?\s*['\"](?:rg|find|which)['\"]"
)
_PY_INTERP_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")


def _is_python_search_segment(seg: str) -> bool:
    if not _PY_SEARCH_EVASION_RE.search(seg):
        return False
    try:
        tokens = shlex.split(seg)
    except ValueError:
        tokens = seg.split()
    has_py = any(_PY_INTERP_RE.match(Path(t).name) for t in tokens)
    return has_py and any(t == "-c" or t.startswith("-c") for t in tokens)


def _is_unindexed_rg_segment(seg: str) -> bool:
    if any(tok in seg for tok in _INDEX_EXEMPT):
        return False
    # Ignore downstream pipe filtering (e.g. `pytest | grep foo`)
    head = seg.split("|", 1)[0].strip()
    try:
        tokens = shlex.split(head)
    except ValueError:
        tokens = head.split()
    if not tokens:
        return False
    while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
        tokens = tokens[1:]
    if not tokens:
        return False
    prog = Path(tokens[0]).name
    if prog in ("rg", "ripgrep", "ag", "ack"):
        return True
    if prog == "git" and len(tokens) >= 2 and tokens[1] == "grep":
        return True
    if prog == "grep" and any(t.startswith("-") and ("r" in t[1:] or "R" in t[1:]) for t in tokens[1:]):
        return True
    return False


def _shell_read_target(seg: str) -> tuple[str, int | None, int | None] | None:
    head = seg.split("|", 1)[0].strip()
    try:
        tokens = shlex.split(head)
    except ValueError:
        return None
    if not tokens:
        return None
    prog = Path(tokens[0]).name
    if prog in ("cat", "head", "tail", "nl"):
        files = [t for t in tokens[1:] if not t.startswith("-")]
        if len(files) == 1 and not files[0].endswith(".log"):
            return Path(files[0]).as_posix(), None, None
    return None


def _is_poll_call(name: str, args: dict) -> tuple[bool, int]:
    low = name.lower()
    if low in POLL_TOOLS:
        act = str(args.get("Action") or args.get("action") or "").lower()
        if low == "manage_task" and act not in ("", "status", "list"):
            return False, 0
        return True, 0
    if low in SHELL_TOOLS:
        cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
        explicit_loops = 1 if POLL_LOOP_RE.search(cmd) else 0
        is_poll_cmd = bool(explicit_loops or POLL_CMD_RE.search(cmd))
        return is_poll_cmd, explicit_loops
    return False, 0


def audit_transcript(path: Path) -> dict[str, int]:
    events: list[dict] = []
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

    calls, outputs = _extract_calls_and_outputs(events)
    raw_tool_bytes = sum(len(o.encode("utf-8")) for o in outputs)
    repeated_banner_hits = _count_repeated_banners(outputs)
    verbose_json_bytes = _extract_verbose_json_bytes(outputs)

    polling_loops = 0
    poll_streak = 0
    streak_has_explicit_loop = False

    read_spans: dict[str, set[tuple[int | None, int | None]]] = {}
    duplicate_reads = 0
    unindexed_rg_calls = 0
    python_search_workarounds = 0
    hook_denials = sum(1 for o in outputs if "efficiency-guard (" in o or "LOOP_STOP:" in o)

    for name, args in calls:
        low = name.lower()
        is_poll, explicit_loops = _is_poll_call(name, args)
        if is_poll:
            poll_streak += 1
            if explicit_loops:
                polling_loops += explicit_loops
                streak_has_explicit_loop = True
        else:
            if poll_streak >= 2 and not streak_has_explicit_loop:
                polling_loops += 1
            poll_streak = 0
            streak_has_explicit_loop = False

        if low in READ_TOOLS:
            fpath = args.get("Path") or args.get("path") or args.get("AbsolutePath") or args.get("file_path")
            if isinstance(fpath, str) and fpath:
                norm = Path(fpath).as_posix()
                start = args.get("StartLine") or args.get("start_line")
                end = args.get("EndLine") or args.get("end_line")
                span = (int(start) if start is not None else None, int(end) if end is not None else None)
                seen = read_spans.setdefault(norm, set())
                if span in seen or (None, None) in seen:
                    duplicate_reads += 1
                else:
                    seen.add(span)
        elif low in WRITE_TOOLS:
            fpath = args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("file_path")
            if isinstance(fpath, str) and fpath:
                read_spans.pop(Path(fpath).as_posix(), None)
        elif low in SEARCH_TOOLS:
            unindexed_rg_calls += 1
        elif low in SHELL_TOOLS:
            cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
            if _is_python_search_segment(cmd):
                python_search_workarounds += 1
            for seg in _shell_segments(cmd):
                if _is_unindexed_rg_segment(seg):
                    unindexed_rg_calls += 1
                target = _shell_read_target(seg)
                if target is not None:
                    norm, start, end = target
                    seen = read_spans.setdefault(norm, set())
                    if (start, end) in seen:
                        duplicate_reads += 1
                    else:
                        seen.add((start, end))

    if poll_streak >= 2 and not streak_has_explicit_loop:
        polling_loops += 1

    return {
        "raw_tool_bytes": raw_tool_bytes,
        "polling_loops": polling_loops,
        "repeated_banner_hits": repeated_banner_hits,
        "verbose_json_bytes": verbose_json_bytes,
        "duplicate_reads": duplicate_reads,
        "unindexed_rg_calls": unindexed_rg_calls,
        "python_search_workarounds": python_search_workarounds,
        "hook_denials": hook_denials,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", required=True, help="Path to JSONL agent transcript")
    parser.add_argument("--extended", action="store_true", help="Always emit all extended counters")
    parser.add_argument("--json", action="store_true", help="Emit JSON scorecard")
    args = parser.parse_args(argv)
    tpath = Path(args.transcript)
    if not tpath.is_file():
        print(f"usage_audit: missing transcript: {tpath}", file=sys.stderr)
        return 2
    scores = audit_transcript(tpath)
    if args.json:
        print(json.dumps(scores, sort_keys=True))
        return 0
    base_keys = (
        "raw_tool_bytes",
        "polling_loops",
        "repeated_banner_hits",
        "verbose_json_bytes",
        "duplicate_reads",
        "unindexed_rg_calls",
    )
    for key in base_keys:
        print(f"{key}\t{scores[key]}")
    for key in ("python_search_workarounds", "hook_denials"):
        if args.extended or scores[key] > 0:
            print(f"{key}\t{scores[key]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
