#!/usr/bin/env python3
"""Idempotent 1-command efficiency hook, gitignore, and readiness installer."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("adopt_efficiency.py requires Python 3.12+")

TOOLS_DIR = Path(__file__).resolve().parent
AE_ROOT = TOOLS_DIR.parent
TEMPLATES_DIR = AE_ROOT / "templates" / "hooks"


def _portable_ae_tools(repo: Path, ae_root: Path) -> tuple[str, str, str]:
    """Return `(for_antigravity_agents_dir, for_claude, for_repo_root)` strings."""
    ae_tools = ae_root.resolve() / "tools"
    repo_res = repo.resolve()
    if ae_tools.is_relative_to(repo_res):
        rel = ae_tools.relative_to(repo_res).as_posix()
        rel_agents = os.path.relpath(ae_tools, repo_res / ".agents").replace("\\", "/")
        return rel_agents, f"$CLAUDE_PROJECT_DIR/{rel}", f"$(git rev-parse --show-toplevel 2>/dev/null || pwd)/{rel}"
    if ae_root.resolve().parent == repo_res.parent:
        rel_repo = os.path.relpath(ae_tools, repo_res).replace("\\", "/")
        rel_agents = os.path.relpath(ae_tools, repo_res / ".agents").replace("\\", "/")
        return rel_agents, f"$CLAUDE_PROJECT_DIR/{rel_repo}", f"$(git rev-parse --show-toplevel 2>/dev/null || pwd)/{rel_repo}"
    abs_str = str(ae_tools)
    return abs_str, abs_str, abs_str


def _load_template(name: str, ae_tools_value: str) -> dict:
    raw = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
    rendered = raw.replace("{{AE_TOOLS}}", ae_tools_value)
    return json.loads(rendered)


def _merge_hook_entries(existing: list, incoming: list, marker: str = "agent_hooks.py") -> list:
    preserved = [
        item for item in existing
        if not (isinstance(item, dict) and marker in json.dumps(item))
    ]
    return list(incoming) + preserved


def _merge_antigravity(target_path: Path, template: dict) -> dict:
    current = json.loads(target_path.read_text(encoding="utf-8")) if target_path.is_file() else {}
    if not isinstance(current, dict):
        current = {}
    current["agentic-engineering"] = template["agentic-engineering"]
    return current


def _merge_grouped_events(existing: list, incoming: list, marker: str = "agent_hooks.py") -> list:
    if not isinstance(existing, list):
        return list(incoming)
    preserved: list = []
    for group in existing:
        if not isinstance(group, dict):
            continue
        if isinstance(group.get("hooks"), list):
            kept = [h for h in group["hooks"] if not (isinstance(h, dict) and marker in json.dumps(h))]
            if kept:
                preserved.append({**group, "hooks": kept})
        elif marker not in json.dumps(group):
            preserved.append(group)
    return list(incoming) + preserved


def _merge_claude_or_codex(target_path: Path, template: dict) -> dict:
    current = json.loads(target_path.read_text(encoding="utf-8")) if target_path.is_file() else {}
    if not isinstance(current, dict):
        current = {}
    hooks = current.get("hooks") if isinstance(current.get("hooks"), dict) else {}
    tpl_hooks = template["hooks"]

    for event in ("SessionStart", "PreInvocation", "Stop"):
        if event in tpl_hooks:
            hooks[event] = _merge_grouped_events(hooks.get(event, []), tpl_hooks[event])

    for event in ("PreToolUse", "PostToolUse"):
        if event not in tpl_hooks:
            continue
        existing_groups = list(hooks.get(event, [])) if isinstance(hooks.get(event), list) else []
        for tpl_group in tpl_hooks[event]:
            matcher = tpl_group.get("matcher")
            matched = next(
                (g for g in existing_groups if isinstance(g, dict) and g.get("matcher") == matcher),
                None,
            )
            if matched is None:
                existing_groups.append(tpl_group)
            else:
                matched["hooks"] = _merge_hook_entries(matched.get("hooks", []), tpl_group["hooks"])
        hooks[event] = existing_groups

    current["hooks"] = hooks
    return current


def _merge_cursor(target_path: Path, template: dict) -> dict:
    current = json.loads(target_path.read_text(encoding="utf-8")) if target_path.is_file() else {}
    if not isinstance(current, dict):
        current = {}
    current.setdefault("version", template.get("version", 1))
    hooks = current.get("hooks") if isinstance(current.get("hooks"), dict) else {}
    for event, entries in template["hooks"].items():
        hooks[event] = _merge_hook_entries(hooks.get(event, []), entries)
    current["hooks"] = hooks
    return current


def _plan_changes(repo: Path, ae_root: Path) -> tuple[dict[Path, str], bool]:
    ag_val, cl_val, cx_val = _portable_ae_tools(repo, ae_root)
    targets = {
        repo / ".agents" / "hooks.json": _merge_antigravity(repo / ".agents" / "hooks.json", _load_template("antigravity.hooks.json", ag_val)),
        repo / ".claude" / "settings.json": _merge_claude_or_codex(repo / ".claude" / "settings.json", _load_template("claude.settings.json", cl_val)),
        repo / ".codex" / "hooks.json": _merge_claude_or_codex(repo / ".codex" / "hooks.json", _load_template("codex.hooks.json", cx_val)),
        repo / ".cursor" / "hooks.json": _merge_cursor(repo / ".cursor" / "hooks.json", _load_template("cursor.hooks.json", cx_val)),
    }
    updates: dict[Path, str] = {}
    for path, desired_obj in targets.items():
        desired_text = json.dumps(desired_obj, indent=2) + "\n"
        existing_text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if existing_text != desired_text:
            updates[path] = desired_text

    gitignore = repo / ".gitignore"
    gi_text = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    gi_lines = {ln.strip() for ln in gi_text.splitlines()}
    needs_gi = ".agent-cache/" not in gi_lines and ".agent-cache" not in gi_lines
    if needs_gi:
        sep = "" if not gi_text or gi_text.endswith("\n") else "\n"
        updates[gitignore] = gi_text + sep + ".agent-cache/\n"
    return updates, bool(updates)


def adopt(repo: Path, ae_root: Path = AE_ROOT, *, check_only: bool = False) -> dict:
    """Install or verify efficiency hooks, gitignore, and toolchain readiness."""
    resolved = repo.resolve()
    ae_res = ae_root.resolve()
    if str(ae_res / "tools") not in sys.path:
        sys.path.insert(0, str(ae_res / "tools"))
    import repo_card
    import toolchain

    updates, drifted = _plan_changes(resolved, ae_res)
    if not check_only:
        for path, text in updates.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    tc = toolchain.doctor(repo=resolved)
    card = repo_card.build_card(resolved, ae_res)
    return {
        "repo": str(resolved),
        "hosts": ["antigravity", "claude", "codex", "cursor"],
        "changed": [p.relative_to(resolved).as_posix() for p in sorted(updates)],
        "drifted": drifted,
        "toolchain_ready": tc["ready"],
        "toolchain_action": tc.get("action", ""),
        "lint_caps": card["lint_caps"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--ae", default=str(AE_ROOT))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = adopt(Path(args.repo), Path(args.ae), check_only=args.check)
    if args.json:
        print(json.dumps(res))
    elif args.check and res["drifted"]:
        print(f"ADOPT_DRIFT repo={res['repo']} pending={','.join(res['changed'])}")
    else:
        tc_state = "ready" if res["toolchain_ready"] else "missing"
        print(f"ADOPT_OK repo={Path(res['repo']).name} hosts={','.join(res['hosts'])} updated={len(res['changed'])} toolchain={tc_state}")
    return 1 if (args.check and res["drifted"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
