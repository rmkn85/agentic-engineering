#!/usr/bin/env python3
"""Record, list, and resolve local tool/index defects via .agent-cache/hook-incidents.jsonl."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import sys
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("tool_feedback.py requires Python 3.12+")

SYMPTOMS = ("missing-symbol", "missing-output", "platform-error", "wrong-scope", "other")
INCIDENTS_REL = Path(".agent-cache") / "hook-incidents.jsonl"
RESOLVED_REL = Path(".agent-cache") / "hook-incidents-resolved.jsonl"


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _make_id(tool: str, symptom: str, detail: str) -> str:
    raw = f"{tool}:{symptom}:{detail[:400]}".encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:12]


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    except (OSError, ValueError):
        return []
    return rows


def record_tool_defect(
    root: Path,
    tool: str,
    symptom: str,
    detail: str,
    repro: str = "",
) -> str:
    """Append a deduplicated hook-incident/v1 tool_defect row and return its ID."""
    norm_symptom = symptom if symptom in SYMPTOMS else "other"
    clipped = detail.strip()[:400]
    defect_id = _make_id(tool, norm_symptom, clipped)
    path = root / INCIDENTS_REL
    recent = _read_jsonl(path)[-10:]
    for row in recent:
        if (
            row.get("kind") == "tool_defect"
            and row.get("tool") == tool
            and row.get("symptom") == norm_symptom
            and row.get("detail") == clipped
        ):
            return str(row.get("id") or defect_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "schema": "hook-incident/v1",
        "id": defect_id,
        "kind": "tool_defect",
        "tool": tool,
        "symptom": norm_symptom,
        "detail": clipped,
        "repro": repro.strip()[:240],
        "platform": f"{platform.system().lower()}/{platform.machine().lower()}",
        "session": "default",
        "time": _utc_now(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return defect_id


def list_tool_defects(root: Path) -> list[dict]:
    """Return open tool_defect rows from .agent-cache/hook-incidents.jsonl."""
    return [row for row in _read_jsonl(root / INCIDENTS_REL) if row.get("kind") == "tool_defect"]


def resolve_tool_defect(root: Path, defect_id: str, fix: str) -> dict | None:
    """Remove matching defect ID from active incidents and append to resolved log."""
    path = root / INCIDENTS_REL
    rows = _read_jsonl(path)
    kept: list[dict] = []
    matched: dict | None = None
    for row in rows:
        if row.get("kind") == "tool_defect" and row.get("id") == defect_id and matched is None:
            matched = row
        else:
            kept.append(row)
    if matched is None:
        return None
    if kept:
        path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in kept), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    resolved = {**matched, "status": "resolved", "fix": fix.strip()[:400], "resolved_at": _utc_now()}
    res_path = root / RESOLVED_REL
    res_path.parent.mkdir(parents=True, exist_ok=True)
    with res_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(resolved, sort_keys=True) + "\n")
    return resolved


def _cmd_report(args: argparse.Namespace) -> int:
    root = Path(args.repo).resolve()
    defect_id = record_tool_defect(root, args.tool, args.symptom, args.detail, args.repro)
    print(
        f"TOOL_DEFECT_LOGGED id={defect_id} tool={args.tool} symptom={args.symptom} "
        f'file={INCIDENTS_REL.as_posix()} next="Fix in agentic-engineering with a regression test if editable, else report to user"'
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    rows = list_tool_defects(Path(args.repo).resolve())
    if args.json:
        print(json.dumps({"count": len(rows), "items": rows}, separators=(",", ":")))
        return 0
    print(f"TOOL_DEFECTS count={len(rows)}")
    for r in rows:
        print(f"{r.get('id', '-')}\t{r.get('time', '-')}\t{r.get('tool', '-')}\t{r.get('symptom', '-')}\t{r.get('platform', '-')}\t{r.get('detail', '')}")
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    resolved = resolve_tool_defect(Path(args.repo).resolve(), args.id, args.fix)
    if resolved is None:
        print(f"TOOL_DEFECT_NOT_FOUND id={args.id}", file=sys.stderr)
        return 1
    print(f"TOOL_DEFECT_RESOLVED id={args.id} tool={resolved.get('tool', '-')} file={RESOLVED_REL.as_posix()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tool_feedback.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("report", help="Record a tool defect for SessionStart/Stop visibility")
    p_rep.add_argument("--repo", default=os.getcwd())
    p_rep.add_argument("--tool", required=True)
    p_rep.add_argument("--symptom", choices=SYMPTOMS, required=True)
    p_rep.add_argument("--detail", required=True)
    p_rep.add_argument("--repro", default="")
    p_rep.set_defaults(func=_cmd_report)

    p_lst = sub.add_parser("list", help="List open tool defects")
    p_lst.add_argument("--repo", default=os.getcwd())
    p_lst.add_argument("--json", action="store_true")
    p_lst.set_defaults(func=_cmd_list)

    p_res = sub.add_parser("resolve", help="Mark a tool defect resolved after fixing it")
    p_res.add_argument("--repo", default=os.getcwd())
    p_res.add_argument("--id", required=True)
    p_res.add_argument("--fix", required=True)
    p_res.set_defaults(func=_cmd_resolve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
