#!/usr/bin/env python3
"""Print a bounded cold-start or post-compaction resume view across task trackers.

Supports Git-managed tasks (project-work work/tasks/*.json + work/frontier.json,
standalone work/tasks/*.json, backlog.json, tasks.json), Beads (.beads/issues.jsonl
or read-only bd), and GitHub Issues/Projects (read-only gh). Strictly read-only:
never invokes remote trackers unless explicitly configured with a read-only
tasks_command or explicitly requested via --tracker.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import project_work
import work_audit

TRACKERS = ("auto", "project-work", "git-json", "beads", "github")
ACTIVE_STATUSES = {"in-progress", "in_progress", "doing", "active"}


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _safe_child(root: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/"):
        return None
    resolved_root = root.resolve()
    target = root / rel
    try:
        target_resolved = target.resolve()
    except OSError:
        return None
    if resolved_root not in target_resolved.parents and target_resolved != resolved_root:
        return None
    return target


def _work_tasks_json_files(root: Path) -> list[Path]:
    tasks_dir = root / "work" / "tasks"
    if not tasks_dir.is_dir() or tasks_dir.is_symlink():
        return []
    return [
        path
        for path in sorted(tasks_dir.glob("*.json"))
        if path.is_file() and not path.is_symlink()
    ]


def _repo_label(root: Path) -> str:
    probe = project_work._git_output(root, "remote", "get-url", "origin")
    if probe is not None and probe.returncode == 0:
        url = probe.stdout.strip().removesuffix(".git")
        match = re.search(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", url)
        if match:
            return match.group(1)
    return root.name


def _validate_configured_command(cfg: dict) -> list[str] | None:
    if "tasks_command" not in cfg or cfg["tasks_command"] is None:
        return None
    command = cfg["tasks_command"]
    if not work_audit.read_only_tracker(command):
        allowed = ", ".join(" ".join(p) for p in work_audit.READ_ONLY_TRACKER_PREFIXES)
        raise ValueError(
            f"Refused unsafe tasks_command {command!r}: only read-only tracker queries run ({allowed})"
        )
    return command


def detect_tracker(root: Path, cfg: dict | None = None) -> str:
    """Detect repository task tracker offline unless audit.json configures tasks_command."""
    cfg = cfg if cfg is not None else work_audit.config(root)
    command = _validate_configured_command(cfg)
    if command:
        exe = Path(command[0]).name
        if exe == "bd":
            return "beads"
        if exe == "gh":
            return "github"
    if (root / "work" / "frontier.json").is_file() and (root / "work" / "tasks").is_dir():
        return "project-work"
    if (root / ".beads" / "issues.jsonl").is_file():
        return "beads"
    configured_tasks = cfg.get("tasks")
    if isinstance(configured_tasks, str):
        candidate = _safe_child(root, configured_tasks)
        if candidate is not None and candidate.exists():
            return "git-json"
    if _work_tasks_json_files(root) or (root / "backlog.json").is_file() or (root / "tasks.json").is_file():
        return "git-json"
    return "none"


def _run_tracker_command(root: Path, command: list[str]) -> str:
    try:
        result = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except OSError as error:
        raise RuntimeError(f"Tracker command failed ({command[0]}): {error}") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"Tracker command timed out ({command[0]})") from error
    if result.returncode != 0:
        detail = _clean(result.stderr or result.stdout) or f"exit {result.returncode}"
        raise RuntimeError(f"Tracker command failed ({' '.join(command[:3])}): {detail}")
    return result.stdout


def _load_git_json_tasks(root: Path, cfg: dict) -> list[dict]:
    candidates: list[str] = []
    if isinstance(cfg.get("tasks"), str):
        candidates.append(cfg["tasks"])
    candidates.extend(["work/tasks", "backlog.json", "tasks.json"])
    for rel in candidates:
        target = _safe_child(root, rel)
        if target is None or not target.exists():
            continue
        if target.is_dir():
            raw_rows: list[Any] = []
            for path in sorted(target.glob("*.json")):
                if path.is_file() and not path.is_symlink():
                    raw_rows.extend(work_audit._parse_task_text(path.read_text(encoding="utf-8", errors="replace")))
            tasks = work_audit.normalize_task_rows(raw_rows)
            if tasks:
                return tasks
        elif target.is_file() and not target.is_symlink():
            text = target.read_text(encoding="utf-8", errors="replace")
            tasks = work_audit.normalize_task_rows(work_audit._parse_task_text(text))
            if tasks:
                return tasks
    return []


def _load_beads_tasks(root: Path, cfg: dict) -> list[dict]:
    command = _validate_configured_command(cfg)
    if command and Path(command[0]).name == "bd":
        raw = _run_tracker_command(root, command)
        return work_audit.normalize_task_rows(work_audit._parse_task_text(raw))
    jsonl = root / ".beads" / "issues.jsonl"
    if jsonl.is_file() and not jsonl.is_symlink():
        raw = jsonl.read_text(encoding="utf-8", errors="replace")
        return work_audit.normalize_task_rows(work_audit._parse_task_text(raw))
    if (root / ".beads").is_dir():
        raw = _run_tracker_command(root, ["bd", "list", "--json"])
        return work_audit.normalize_task_rows(work_audit._parse_task_text(raw))
    raise RuntimeError("No .beads/ tracker found; pass --tracker auto or configure .agent/audit.json")


def _load_github_tasks(root: Path, cfg: dict, max_tasks: int) -> list[dict]:
    command = _validate_configured_command(cfg)
    if command and Path(command[0]).name == "gh":
        raw = _run_tracker_command(root, command)
        return work_audit.normalize_task_rows(work_audit._parse_task_text(raw))
    limit = str(max(max_tasks * 4, 20))
    raw = _run_tracker_command(
        root,
        [
            "gh",
            "issue",
            "list",
            "--state",
            "open",
            "--limit",
            limit,
            "--json",
            "number,title,state,updatedAt,labels,assignees,url",
        ],
    )
    return work_audit.normalize_task_rows(work_audit._parse_task_text(raw))


def _summarize_generic_tasks(tasks: list[dict], max_tasks: int) -> dict[str, Any]:
    by_id = {t["id"]: t for t in tasks}
    active: list[dict] = []
    ready: list[dict] = []
    blocked: list[dict] = []

    for t in tasks:
        if t["status"] in work_audit.CLOSED:
            continue
        local_deps = [d for d in t["deps"] if not ("/" in d and "#" in d)]
        foreign_deps = [d for d in t["deps"] if "/" in d and "#" in d]
        waiting_on = [
            d for d in local_deps if d not in by_id or by_id[d]["status"] not in work_audit.CLOSED
        ] + [f"{d} (external)" for d in foreign_deps]
        item = {
            "id": t["id"],
            "title": t["title"],
            "status": t["status"],
            "updated": t["updated"],
            "labels": t["labels"],
            "waitingOn": waiting_on,
            "summary": t["summary"],
            "nextAction": t["next_action"],
            "url": t["url"],
        }
        if t["status"] in ACTIVE_STATUSES:
            active.append(item)
        elif t["status"] == "blocked" or waiting_on:
            blocked.append(item)
        else:
            ready.append(item)

    return {
        "active": active[:max_tasks],
        "ready": ready[:max_tasks],
        "blocked": blocked[:max_tasks],
        "totalActive": len(active),
        "totalReady": len(ready),
        "totalBlocked": len(blocked),
        "totalOpen": len(active) + len(ready) + len(blocked),
    }


def _git_header(git_info: dict[str, Any]) -> str:
    if not git_info["available"]:
        return "git=unavailable"
    text = (
        f"branch={_clean(git_info['branch'])} head={_clean(git_info['head'] or 'unborn')} "
        f"dirty={git_info['modified']}m/{git_info['untracked']}u worktrees={git_info['worktreeCount']}"
    )
    if git_info["linkedWorktrees"]:
        linked = ", ".join(f"{w['branch']}@{w['dir']}" for w in git_info["linkedWorktrees"])
        text += f" linked=[{linked}]"
    return text


def resume_payload(
    root: Path,
    tracker: str = "auto",
    workspace: Path | None = None,
    max_tasks: int = 5,
) -> dict[str, Any]:
    """Build a bounded resume payload for any supported task tracker."""
    root = root.resolve()
    max_tasks = max(1, int(max_tasks))
    cfg = work_audit.config(root)
    _validate_configured_command(cfg)
    selected = detect_tracker(root, cfg) if tracker == "auto" else tracker

    if selected == "project-work":
        ws = (workspace if workspace is not None else root).resolve()
        state = project_work.snapshot(project_work.discover(ws, [root]))
        payload = project_work.resume_payload(state, root, max_tasks=max_tasks)
        payload["tracker"] = "project-work"
        return payload

    if selected == "git-json":
        tasks = _load_git_json_tasks(root, cfg)
    elif selected == "beads":
        tasks = _load_beads_tasks(root, cfg)
    elif selected == "github":
        tasks = _load_github_tasks(root, cfg, max_tasks)
    elif selected == "none":
        tasks = []
    else:
        raise ValueError(f"Unsupported tracker: {selected}")

    summary = _summarize_generic_tasks(tasks, max_tasks)
    return {
        "tracker": selected,
        "repository": _repo_label(root),
        "root": str(root),
        "git": project_work._git_state(root),
        **summary,
    }


def format_resume(payload: dict[str, Any]) -> str:
    """Format a bounded human/agent-readable resume summary."""
    tracker = payload.get("tracker", "none")
    if tracker == "project-work":
        text = project_work.format_resume(payload)
        lines = text.splitlines()
        if lines and " | " in lines[0] and "tracker=" not in lines[0]:
            head, tail = lines[0].split(" | ", 1)
            lines[0] = f"{head} | tracker=project-work {tail}"
        return "\n".join(lines)

    out = [f"{payload['repository']} | tracker={tracker} {_git_header(payload['git'])}"]
    if tracker == "none":
        out.append("Tracker: none detected (offline check; pass --tracker github|beads if applicable)")
        return "\n".join(out)

    for label, key, total_key in (
        ("Active", "active", "totalActive"),
        ("Ready", "ready", "totalReady"),
        ("Blocked", "blocked", "totalBlocked"),
    ):
        out.append(f"{label}:")
        items = payload[key]
        if not items:
            out.append("  none")
            continue
        for item in items:
            meta = f"[{item['status']}"
            if item.get("updated"):
                meta += f" updated={item['updated']}"
            meta += "]"
            labels = f" ({', '.join(item['labels'])})" if item.get("labels") else ""
            out.append(f"  {item['id']} {meta} {_clean(item['title'])}{labels}")
            if item.get("waitingOn"):
                out.append(f"    Waiting: {', '.join(item['waitingOn'])}")
            if item.get("summary"):
                out.append(f"    Summary: {_clean(item['summary'])}")
            if item.get("nextAction"):
                out.append(f"    Next: {_clean(item['nextAction'])}")
            if item.get("url"):
                out.append(f"    URL: {item['url']}")
        extra = payload[total_key] - len(items)
        if extra > 0:
            out.append(f"  ... {extra} more {label.lower()} task(s)")
    return "\n".join(out)


def _resume_card_text(root: Path) -> str:
    try:
        tools_dir = str(Path(__file__).resolve().parent)
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import repo_card

        return repo_card.format_card(repo_card.build_card(root))
    except (ImportError, OSError, ValueError):
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Target repository root")
    parser.add_argument(
        "--tracker",
        choices=TRACKERS,
        default="auto",
        help="Task tracker backend (default: auto offline detection)",
    )
    parser.add_argument("--workspace", type=Path, help="Optional workspace parent for project-work dependencies")
    parser.add_argument("--max-tasks", type=int, default=5, help="Maximum tasks shown per section")
    parser.add_argument("--no-card", action="store_true", help="Omit Turn-0 RUNTIME_CARD from text output")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output")
    args = parser.parse_args(argv)

    try:
        payload = resume_payload(
            args.root,
            tracker=args.tracker,
            workspace=args.workspace,
            max_tasks=args.max_tasks,
        )
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(format_resume(payload))
        if not args.no_card and (card_text := _resume_card_text(args.root)):
            print("\n" + card_text)
    if payload.get("tracker") == "project-work":
        return int(any(bool(r["errors"]) for r in payload.get("repositories", [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
