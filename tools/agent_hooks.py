#!/usr/bin/env python3
"""Native lifecycle adapters for audit, finish gate, efficiency guard, and post-edit lint.

Scope: cooperative local agents, reviewed host hooks and maintained Make targets.
Discovery and hook trust belong to the host. A configured file or this program's
own receipt is not proof that a host invoked it. No model or network calls occur.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("agent_hooks.py requires Python 3.12+")

TOOLS = Path(__file__).resolve().parent
AE_ROOT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def invoke(name: str, root: Path, *args: str, event: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS / name), "--root", str(root), *args],
        input=json.dumps(event) if event is not None else None,
        capture_output=True, text=True, timeout=600, check=False,
    )


def _session_id(payload: dict) -> str:
    sid = payload.get("session_id") or payload.get("conversationId") or "default"
    return str(sid)


def _log_incident(root: Path, host: str, event_name: str, detail: str, session: str = "default") -> None:
    try:
        folder = root / ".agent-cache"
        folder.mkdir(parents=True, exist_ok=True)
        row = {
            "schema": "hook-incident/v1",
            "kind": "hook_error",
            "host": host,
            "event": event_name,
            "session": session,
            "detail": detail[:400],
            "time": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        with (folder / "hook-incidents.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass


def _recent_incidents(root: Path, session: str | None = None) -> list[dict]:
    path = root / ".agent-cache" / "hook-incidents.jsonl"
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict) and (session is None or item.get("session") in (None, session, "default")):
                rows.append(item)
    except (OSError, ValueError):
        return []
    return rows


def record(root: Path, host: str, event: str, payload: dict, response: dict) -> None:
    folder = root / ".agent"
    folder.mkdir(exist_ok=True)
    decision = response.get("decision") or response.get("permission") or "continue"
    row = {
        "schema": "agent-hook-event/v1",
        "host": host,
        "event": event,
        "session": payload.get("session_id") or payload.get("conversationId"),
        "turn": payload.get("turn_id") or payload.get("stepIdx"),
        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
        "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "decision": decision,
    }
    with (folder / "hook-events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, sort_keys=True) + "\n")


CAPABILITY_DOC_CANDIDATES = (
    "capabilities/CAPABILITIES.md",
    "deps/gamedev/capabilities/CAPABILITIES.md",
)
MAX_CAP_LINES = 35
MAX_CAP_BYTES = 3500


def _build_runtime_card(root: Path) -> str:
    try:
        import repo_card
        return repo_card.format_card(repo_card.build_card(root, AE_ROOT))
    except Exception as exc:
        return f"RUNTIME_CARD_ERROR: {exc}"


def _parse_capabilities_table(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    active: list[tuple[str, str, str]] = []
    future: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5 or cells[0].lower() == "domain" or set(cells[0]) <= {"-", ":", " "}:
            continue
        domain, status, gd_ep, web_ep, owns = cells[0], cells[1].lower(), cells[2], cells[3], cells[4]
        if status == "future":
            future.append(domain)
            continue
        surfs = [name for name, val in (("gd", gd_ep), ("web", web_ep)) if val and val != "-"]
        tag = f" [{'/'.join(surfs)}]" if surfs else ""
        snippet = owns if len(owns) <= 120 else owns[:117].rstrip(" ,;") + "..."
        active.append((domain, tag, snippet))
    return active, future


def _bound_cap_lines(lines: list[str], rel: str) -> str:
    out: list[str] = []
    used = 0
    truncated = False
    suffix = f"... (truncated; read {rel})"
    budget = MAX_CAP_BYTES - len(suffix.encode("utf-8")) - 1
    for line in lines:
        need = len(line.encode("utf-8")) + (1 if out else 0)
        if len(out) >= MAX_CAP_LINES - 1 or used + need > budget:
            truncated = True
            break
        out.append(line)
        used += need
    if truncated:
        out.append(suffix)
    return "\n".join(out)


def _build_capabilities_summary(root: Path) -> str:
    doc: Path | None = None
    rel = ""
    for cand in CAPABILITY_DOC_CANDIDATES:
        path = root / cand
        if path.is_file():
            doc = path
            rel = cand
            break
    if doc is None:
        return ""
    try:
        text = doc.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    reg_path = doc.parent / "REGISTRY.json"
    reg_note = f" registry={Path(rel).parent.as_posix()}/REGISTRY.json" if reg_path.is_file() else ""
    header = f"CAPABILITIES (source={rel}{reg_note}):"
    active, future = _parse_capabilities_table(text)
    if active or future:
        lines = [header]
        for domain, tag, snippet in active:
            lines.append(f"- {domain}{tag}: {snippet}" if snippet else f"- {domain}{tag}")
        if future:
            lines.append(f"FUTURE ({len(future)}): {', '.join(future)}")
        lines.append(f"Read {rel}{' or REGISTRY.json' if reg_note else ''} before adding shared runtime helpers.")
        return _bound_cap_lines(lines, rel)
    raw_lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return ""
    return _bound_cap_lines([header, *raw_lines], rel)


def _collect_start_triggers(root: Path, report: dict) -> list[str]:
    triggers = []
    if any(f.get("kind") in {"loop", "repeat"} for f in report.get("findings", [])):
        triggers.append("repetition")
    if (root / ".agent/goal.json").exists() and (root / ".agent/goal-status.json").exists():
        inspected = invoke("finish_check.py", root, "--inspect")
        if json.loads(inspected.stdout).get("state") != "verified":
            triggers.append("stale-evidence")
    for trigger in triggers:
        marked = invoke("finish_check.py", root, "--trigger", trigger)
        if marked.returncode:
            raise ValueError("cannot record correction trigger: " + marked.stderr[-1000:])
    return triggers


def _format_start_response(host: str, context: str) -> dict:
    if host == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": context}}]}
    if host == "cursor":
        return {"additionalContext": context}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def start(root: Path, host: str = "codex") -> dict:
    result = invoke("work_audit.py", root, "--json")
    if result.returncode:
        raise ValueError("work audit failed: " + result.stderr[-1000:])
    report = json.loads(result.stdout)
    triggers = _collect_start_triggers(root, report)
    focus = report.get("focus", "Inspect the current task and acceptance.")
    context = "Work audit: " + focus
    if triggers:
        context += " A corrective obligation is recorded: " + ", ".join(triggers) + "."
    if card_text := _build_runtime_card(root):
        context += "\n\n" + card_text
    if caps_text := _build_capabilities_summary(root):
        context += "\n\n" + caps_text
    if incidents := _recent_incidents(root):
        context += f"\nHOOK_INCIDENTS_PRESENT count={len(incidents)} path={root / '.agent-cache' / 'hook-incidents.jsonl'}"
    return _format_start_response(host, context)


def _extract_shell_command(host: str, payload: dict) -> str | None:
    if host == "antigravity":
        tc = payload.get("toolCall")
        if isinstance(tc, dict) and tc.get("name") == "run_command":
            args = tc.get("args")
            if isinstance(args, dict) and isinstance(args.get("CommandLine"), str):
                return args["CommandLine"]
        return None
    if host == "cursor":
        cmd = payload.get("command")
        return cmd if isinstance(cmd, str) else None
    if payload.get("tool_name") == "Bash":
        ti = payload.get("tool_input")
        if isinstance(ti, dict) and isinstance(ti.get("command"), str):
            return ti["command"]
    return None


def _allow_pre_tool(host: str) -> tuple[dict, int]:
    if host == "antigravity":
        return {"decision": "allow"}, 0
    if host == "cursor":
        return {"permission": "allow"}, 0
    return {}, 0


def _deny_pre_tool(host: str, reason: str) -> tuple[dict, int]:
    if host == "antigravity":
        return {"decision": "deny", "reason": reason}, 0
    if host == "cursor":
        return {"permission": "deny", "userMessage": reason, "agentMessage": reason}, 0
    print(reason, file=sys.stderr)
    return {"decision": "block", "reason": reason}, 2


def pre_tool(root: Path, host: str, payload: dict, cwd: str) -> tuple[dict, int]:
    cmd = _extract_shell_command(host, payload)
    if cmd is None:
        return _allow_pre_tool(host)
    import efficiency_guard
    import guard_command

    safety = guard_command.violation(cmd, {"cwd": cwd})
    if safety:
        return _deny_pre_tool(host, f"guard: refused ({safety}). Ask the owner if this is really required.")

    allowed, reason = efficiency_guard.evaluate(cmd, root, session=_session_id(payload), ae_root=AE_ROOT)
    if not allowed:
        return _deny_pre_tool(host, reason)
    return _allow_pre_tool(host)


def _extract_edited_path(host: str, payload: dict) -> str | None:
    if host == "antigravity":
        tc = payload.get("toolCall")
        if isinstance(tc, dict) and tc.get("name") in ("write_file", "edit_file"):
            args = tc.get("args")
            if isinstance(args, dict):
                val = args.get("Path") or args.get("TargetFile")
                return val if isinstance(val, str) else None
        return None
    if payload.get("tool_name") in ("Write", "Edit", "MultiEdit"):
        ti = payload.get("tool_input")
        if isinstance(ti, dict) and isinstance(ti.get("file_path"), str):
            return ti["file_path"]
    return None


def post_edit(root: Path, host: str, payload: dict) -> dict:
    import efficiency_guard
    import post_edit_check

    efficiency_guard.reset_session_blocks(root, _session_id(payload))
    edited = _extract_edited_path(host, payload)
    if not edited:
        return {}
    _, msg = post_edit_check.check_file(root, Path(edited), AE_ROOT)
    if not msg:
        return {}
    if host == "antigravity":
        cache = root / ".agent-cache"
        cache.mkdir(parents=True, exist_ok=True)
        pending = cache / "pending-lint.txt"
        with pending.open("a", encoding="utf-8") as fh:
            fh.write(msg.rstrip() + "\n")
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}


def pre_invoke(root: Path) -> dict:
    pending = root / ".agent-cache" / "pending-lint.txt"
    if not pending.is_file():
        return {}
    try:
        text = pending.read_text(encoding="utf-8").strip()
        pending.unlink(missing_ok=True)
    except OSError as exc:
        return {"injectSteps": [{"systemMessage": {"systemMessage": f"HOOK_ERROR pending-lint read failed: {exc}"}}]}
    if not text:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def _incidents_digest(incidents: list[dict]) -> str:
    return hashlib.sha256(json.dumps(incidents, sort_keys=True).encode("utf-8")).hexdigest()


def _load_hook_state(root: Path) -> dict:
    path = root / ".agent-cache" / "hook-state.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _incident_seen(root: Path, host: str, session: str, digest: str) -> bool:
    entry = _load_hook_state(root).get(f"stop:{host}:{session}")
    return isinstance(entry, dict) and entry.get("reported_digest") == digest


def _mark_incident_seen(root: Path, host: str, session: str, digest: str) -> None:
    try:
        cache = root / ".agent-cache"
        cache.mkdir(parents=True, exist_ok=True)
        state = _load_hook_state(root)
        state[f"stop:{host}:{session}"] = {"reported_digest": digest}
        (cache / "hook-state.json").write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def _incident_summary(incidents: list[dict], suffix: str) -> str:
    last = incidents[-1]
    source = last.get("tool") or last.get("event")
    detail = last.get("detail") or last.get("reason")
    return f"HOOK_INCIDENTS ({len(incidents)}): {last.get('kind')} in {source}: {detail}. {suffix}"


def _stop_antigravity(root: Path, session: str, event: dict, response: dict, incidents: list[dict]) -> dict:
    if response.get("decision") == "block":
        reason = response.get("reason", "Finish gate unmet.")
        if incidents:
            reason = f"{reason} | HOOK_INCIDENTS ({len(incidents)}): see .agent-cache/hook-incidents.jsonl."
        return {"decision": "continue", "reason": reason}
    if not incidents or event.get("continuationActive"):
        return {}
    digest = _incidents_digest(incidents)
    if _incident_seen(root, "antigravity", session, digest):
        return {}
    _mark_incident_seen(root, "antigravity", session, digest)
    return {"decision": "continue", "reason": _incident_summary(incidents, "Acknowledge and report to the user.")}


def stop(root: Path, event: dict, host: str = "codex") -> dict:
    result = invoke("finish_check.py", root, "--hook", event=event)
    if result.returncode:
        raise ValueError("finish gate failed: " + (result.stderr or result.stdout)[-1000:])
    response = json.loads(result.stdout) if result.stdout.strip() else {"continue": True}
    if not isinstance(response, dict):
        raise ValueError("finish gate returned no object")

    session = _session_id(event)
    incidents = _recent_incidents(root, session)
    if host == "antigravity":
        return _stop_antigravity(root, session, event, response, incidents)

    if incidents:
        inc_msg = _incident_summary(incidents, "Acknowledge and report to the user before finishing.")
        digest = _incidents_digest(incidents)
        already = bool(
            event.get("stop_hook_active")
            or event.get("continuationActive")
            or _incident_seen(root, host, session, digest)
        )
        if response.get("decision") == "block":
            response["reason"] = f"{response.get('reason', 'Finish gate unmet.')} | {inc_msg}"
        elif not already:
            _mark_incident_seen(root, host, session, digest)
            return {"decision": "block", "reason": inc_msg}
        else:
            notice = f"Hook incidents recorded ({len(incidents)}): see .agent-cache/hook-incidents.jsonl."
            existing = response.get("systemMessage")
            response["systemMessage"] = f"{existing} | {notice}" if existing else notice
    return response


def _report_incidents(root: Path) -> int:
    rows = _recent_incidents(root)
    if not rows:
        print("INCIDENTS count=0")
        return 0
    print(f"INCIDENTS count={len(rows)}")
    for row in rows[-10:]:
        print(f"{row.get('time')} {row.get('kind')} {row.get('tool')} {row.get('detail') or row.get('reason')}")
    return 1


def _resolve_repo_root(cwd: str) -> Path:
    location = Path(cwd).resolve(strict=True)
    repository = subprocess.run(
        ["git", "-C", str(location), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if repository.returncode == 0 and repository.stdout.strip():
        return Path(repository.stdout.strip()).resolve(strict=True)
    if (location / ".agent").is_dir() or (location / ".agents").is_dir():
        return location
    raise ValueError("hook working directory must belong to a repository or workspace")


def _dispatch_event(root: Path, host: str, event_name: str, payload: dict, cwd: str) -> tuple[dict, int]:
    if event_name == "start":
        return start(root, host=host), 0
    if event_name == "pre-tool":
        return pre_tool(root, host, payload, cwd)
    if event_name == "post-edit":
        return post_edit(root, host, payload), 0
    if event_name == "pre-invoke":
        return pre_invoke(root), 0
    return stop(root, payload, host=host), 0


def _error_response(host: str, event_name: str, error: Exception) -> tuple[dict, int]:
    msg = f"HOOK_ERROR ({event_name}): {error}"
    if event_name == "pre-tool":
        if host == "antigravity":
            return {"decision": "deny", "reason": msg}, 0
        if host == "cursor":
            return {"permission": "deny", "userMessage": msg, "agentMessage": msg}, 0
        print(msg, file=sys.stderr)
        return {"decision": "block", "reason": msg}, 2
    if host == "antigravity":
        if event_name == "stop":
            return {"decision": "continue", "reason": msg}, 0
        return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, 0
    return {
        "continue": False,
        "stopReason": "Outcome controls unavailable: " + str(error),
        "systemMessage": "Goal NOT verified; repair the native hook before relying on its result.",
    }, 0


def _initial_root(args_root: str | None) -> Path | None:
    if not args_root:
        return None
    try:
        return _resolve_repo_root(args_root)
    except (OSError, ValueError):
        return Path(args_root).resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("antigravity", "claude", "codex", "cursor"), required=True)
    parser.add_argument(
        "--event",
        choices=("start", "pre-tool", "post-edit", "pre-invoke", "stop", "report-incidents"),
        required=True,
    )
    parser.add_argument("--root")
    args = parser.parse_args(argv)
    if args.event == "report-incidents":
        root = Path(args.root or os.getcwd()).resolve()
        return _report_incidents(root)

    root = _initial_root(args.root)
    payload: dict = {}
    exit_code = 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            raise ValueError("hook input must be an object")
        cwd = args.root or payload.get("cwd") or (payload.get("workspace_roots") or [None])[0]
        if not isinstance(cwd, str) or not cwd:
            raise ValueError("hook input must identify its working directory")
        root = _resolve_repo_root(cwd)
        response, exit_code = _dispatch_event(root, args.host, args.event, payload, cwd)
        if args.event in ("start", "stop"):
            record(root, args.host, args.event, payload, response)
    except Exception as error:
        if root is not None:
            _log_incident(root, args.host, args.event, str(error), _session_id(payload))
        response, exit_code = _error_response(args.host, args.event, error)
    if response or args.event != "pre-tool" or exit_code == 0:
        if args.event != "pre-tool" or args.host in ("antigravity", "cursor"):
            print(json.dumps(response))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
