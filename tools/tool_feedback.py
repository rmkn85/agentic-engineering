#!/usr/bin/env python3
"""Record, list, and resolve local tool/index defects via .agent-cache/hook-incidents.jsonl."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("tool_feedback.py requires Python 3.12+")

AE_ROOT = Path(__file__).resolve().parents[1]
SYMPTOMS = ("missing-symbol", "missing-output", "platform-error", "wrong-scope", "other")
INCIDENTS_REL = Path(".agent-cache") / "hook-incidents.jsonl"
RESOLVED_REL = Path(".agent-cache") / "hook-incidents-resolved.jsonl"
CENTRAL_REL = Path(".agent-cache") / "cross-repo-defects.jsonl"
CENTRAL_RESOLVED_REL = Path(".agent-cache") / "cross-repo-defects-resolved.jsonl"
_EXT_RE = re.compile(r"\.[a-z0-9]{1,8}")
_KIND_RE = re.compile(r"[a-z0-9_-]{1,32}")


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


def _clean_ext(ext: str) -> str:
    val = ext.lower().strip()
    return val if _EXT_RE.fullmatch(val) else ""


def _clean_error_kind(symptom: str, error_kind: str) -> str:
    val = error_kind.lower().strip()
    return val if _KIND_RE.fullmatch(val) else symptom


def _record_central_rollup(
    ae_root: Path,
    defect_id: str,
    repo_root: Path,
    tool: str,
    symptom: str,
    ext: str,
    error_kind: str,
) -> None:
    """Append an anonymized tool-defect-rollup/v1 row (zero repo names, paths, symbols, or commands)."""
    repo_hash = hashlib.sha256(str(repo_root.resolve()).encode("utf-8", errors="replace")).hexdigest()[:8]
    safe_ext = _clean_ext(ext)
    safe_kind = _clean_error_kind(symptom, error_kind)
    path = ae_root / CENTRAL_REL
    for row in _read_jsonl(path)[-50:]:
        if (
            row.get("repo_hash") == repo_hash
            and row.get("tool") == tool
            and row.get("symptom") == symptom
            and row.get("ext") == safe_ext
            and row.get("error_kind") == safe_kind
        ):
            return
    entry = {
        "schema": "tool-defect-rollup/v1",
        "id": defect_id,
        "repo_hash": repo_hash,
        "tool": tool,
        "symptom": symptom,
        "ext": safe_ext,
        "error_kind": safe_kind,
        "platform": f"{platform.system().lower()}/{platform.machine().lower()}",
        "date": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        pass


def _should_record_central(root: Path, ae_root: Path | None) -> Path | None:
    if ae_root is not None:
        return ae_root
    try:
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if root.resolve().is_relative_to(tmp_root) and not AE_ROOT.resolve().is_relative_to(tmp_root):
            return None
    except OSError:
        pass
    return AE_ROOT


def record_tool_defect(
    root: Path,
    tool: str,
    symptom: str,
    detail: str,
    repro: str = "",
    *,
    ext: str = "",
    error_kind: str = "",
    ae_root: Path | None = None,
) -> str:
    """Append a deduplicated hook-incident/v1 tool_defect row and anonymized central rollup."""
    norm_symptom = symptom if symptom in SYMPTOMS else "other"
    clipped = detail.strip()[:400]
    defect_id = _make_id(tool, norm_symptom, clipped)
    central_ae = _should_record_central(root, ae_root)
    path = root / INCIDENTS_REL
    for row in _read_jsonl(path):
        if row.get("kind") == "tool_defect" and (
            row.get("id") == defect_id
            or (
                row.get("tool") == tool
                and row.get("symptom") == norm_symptom
                and row.get("detail") == clipped
            )
        ):
            found_id = str(row.get("id") or defect_id)
            if central_ae is not None:
                _record_central_rollup(central_ae, found_id, root, tool, norm_symptom, ext, error_kind)
            return found_id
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
    if central_ae is not None:
        _record_central_rollup(central_ae, defect_id, root, tool, norm_symptom, ext, error_kind)
    return defect_id


def list_tool_defects(root: Path) -> list[dict]:
    """Return open tool_defect rows from .agent-cache/hook-incidents.jsonl."""
    return [row for row in _read_jsonl(root / INCIDENTS_REL) if row.get("kind") == "tool_defect"]


def list_central_defects(ae_root: Path = AE_ROOT) -> list[dict]:
    """Return open anonymized tool-defect-rollup/v1 rows from ae_root/.agent-cache/cross-repo-defects.jsonl."""
    return [row for row in _read_jsonl(ae_root / CENTRAL_REL) if row.get("schema") == "tool-defect-rollup/v1"]


def _resolve_from_file(path: Path, res_path: Path, defect_id: str, fix: str, kind_check: str | None) -> dict | None:
    rows = _read_jsonl(path)
    kept: list[dict] = []
    matched: list[dict] = []
    for row in rows:
        is_match = (kind_check is None or row.get("kind") == kind_check) and row.get("id") == defect_id
        if is_match:
            matched.append(row)
        else:
            kept.append(row)
    if not matched:
        return None
    if kept:
        path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in kept), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    now = _utc_now()
    clipped_fix = fix.strip()[:400]
    resolved_rows = [{**item, "status": "resolved", "fix": clipped_fix, "resolved_at": now} for item in matched]
    res_path.parent.mkdir(parents=True, exist_ok=True)
    with res_path.open("a", encoding="utf-8") as fh:
        for resolved in resolved_rows:
            fh.write(json.dumps(resolved, sort_keys=True) + "\n")
    return resolved_rows[0]


def resolve_central_defect(ae_root: Path, defect_id: str, fix: str) -> dict | None:
    """Resolve matching defect ID in the anonymized central rollup log."""
    return _resolve_from_file(ae_root / CENTRAL_REL, ae_root / CENTRAL_RESOLVED_REL, defect_id, fix, None)


def resolve_tool_defect(root: Path, defect_id: str, fix: str, *, ae_root: Path = AE_ROOT) -> dict | None:
    """Remove matching defect ID from active incidents (and central rollup if present)."""
    resolved = _resolve_from_file(root / INCIDENTS_REL, root / RESOLVED_REL, defect_id, fix, "tool_defect")
    if resolved is not None:
        resolve_central_defect(ae_root, defect_id, fix)
    return resolved


def _cmd_report(args: argparse.Namespace) -> int:
    root = Path(args.repo).resolve()
    ae_root = Path(args.ae).resolve() if args.ae else None
    defect_id = record_tool_defect(
        root, args.tool, args.symptom, args.detail, args.repro,
        ext=args.ext, error_kind=args.error_kind, ae_root=ae_root,
    )
    print(
        f"TOOL_DEFECT_LOGGED id={defect_id} tool={args.tool} symptom={args.symptom} "
        f'file={INCIDENTS_REL.as_posix()} next="Fix in agentic-engineering with a regression test if editable, else report to user"'
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    ae_root = Path(args.ae).resolve()
    rows = list_central_defects(ae_root) if args.central else list_tool_defects(Path(args.repo).resolve())
    if args.json:
        print(json.dumps({"count": len(rows), "items": rows}, separators=(",", ":")))
        return 0
    print(f"TOOL_DEFECTS count={len(rows)}")
    for r in rows:
        if args.central:
            print(f"{r.get('id', '-')}\t{r.get('date', '-')}\t{r.get('tool', '-')}\t{r.get('symptom', '-')}\t{r.get('error_kind', '-')}\t{r.get('ext', '-')}\t{r.get('platform', '-')}")
        else:
            print(f"{r.get('id', '-')}\t{r.get('time', '-')}\t{r.get('tool', '-')}\t{r.get('symptom', '-')}\t{r.get('platform', '-')}\t{r.get('detail', '')}")
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    ae_root = Path(args.ae).resolve()
    if args.central:
        resolved = resolve_central_defect(ae_root, args.id, args.fix)
        res_file = CENTRAL_RESOLVED_REL.as_posix()
    else:
        resolved = resolve_tool_defect(Path(args.repo).resolve(), args.id, args.fix, ae_root=ae_root)
        res_file = RESOLVED_REL.as_posix()
    if resolved is None:
        print(f"TOOL_DEFECT_NOT_FOUND id={args.id}", file=sys.stderr)
        return 1
    print(f"TOOL_DEFECT_RESOLVED id={args.id} tool={resolved.get('tool', '-')} file={res_file}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tool_feedback.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("report", help="Record a tool defect for SessionStart/Stop visibility")
    p_rep.add_argument("--repo", default=os.getcwd())
    p_rep.add_argument("--ae", default=None)
    p_rep.add_argument("--tool", required=True)
    p_rep.add_argument("--symptom", choices=SYMPTOMS, required=True)
    p_rep.add_argument("--detail", required=True)
    p_rep.add_argument("--repro", default="")
    p_rep.add_argument("--ext", default="")
    p_rep.add_argument("--error-kind", default="")
    p_rep.set_defaults(func=_cmd_report)

    p_lst = sub.add_parser("list", help="List open tool defects")
    p_lst.add_argument("--repo", default=os.getcwd())
    p_lst.add_argument("--ae", default=str(AE_ROOT))
    p_lst.add_argument("--central", action="store_true")
    p_lst.add_argument("--json", action="store_true")
    p_lst.set_defaults(func=_cmd_list)

    p_res = sub.add_parser("resolve", help="Mark a tool defect resolved after fixing it")
    p_res.add_argument("--repo", default=os.getcwd())
    p_res.add_argument("--ae", default=str(AE_ROOT))
    p_res.add_argument("--central", action="store_true")
    p_res.add_argument("--id", required=True)
    p_res.add_argument("--fix", required=True)
    p_res.set_defaults(func=_cmd_resolve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
