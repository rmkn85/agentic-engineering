#!/usr/bin/env python3
"""Strict bounded-by-default efficiency gate with anti-loop circuit breaker."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shlex
import sys
import time
from pathlib import Path, PurePosixPath

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("efficiency_guard.py requires Python 3.12+")

TOOLS_DIR = Path(__file__).resolve().parent
AE_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import guard_command  # noqa: E402

BOUNDED_PYTHON_TOOLS = frozenset({
    "observation-recall.py", "symbol_index.py", "compact_probe.py", "telemetry_bin.py",
    "usage_audit.py", "repo_card.py", "toolchain.py", "post_edit_check.py",
    "adopt_efficiency.py", "work_audit.py", "work_resume.py", "finish_check.py",
    "agent_worktree.py", "check_guidance_budget.py", "check_hygiene.py",
    "check_findings.py", "check_review.py", "prove_guards.py",
    "check-outcome-controls.py", "control_activity.py", "control_evaluation.py",
    "control_runtime.py", "outcome_control.py", "project_work.py", "agent_hooks.py",
    "efficiency_guard.py", "guard_command.py", "instruction-footprint.py",
    "docs_result_cache.py", "blind_review.py", "external_practices.py",
    "knowledge.py", "build.py", "check-fresh.py", "lifecycle_inventory.py",
    "ae_jq.py", "ae_graph.py", "quiet_run.py", "tool_feedback.py", "telemetry_log.py",
})
BOUNDED_DIRECT_BINS = frozenset({
    "quiet-run", "ast-grep", "sg", "jq", "ae-jq", "ae-graph", "duckdb",
    "mkdir", "rm", "cp", "mv", "touch", "chmod", "ln", "cd", "echo", "printf", "true", "false",
})
BOUNDED_MAKE_TARGETS = frozenset({
    "help", "resume", "check-quiet", "guidance-budget", "guidance-delta",
    "audit-self", "findings", "hygiene", "work-validate", "work-build",
    "toolchain-doctor", "toolchain-prepare", "gd-check", "gd-fix", "check-gdquality",
})
TERSE_GIT_SUBS = frozenset({
    "rev-parse", "symbolic-ref", "merge-base", "add", "commit",
    "switch", "branch", "fetch", "ls-remote", "rebase", "merge",
})
CODE_EXT_RE = re.compile(r"\.(?:py|js|mjs|cjs|ts|tsx|jsx|gd|sql|rs|go|java|cs|c|h|cpp|hpp|rb|sh)\b", re.I)
PROBE_TARGET_RE = re.compile(r"(?:^|/)(?:\.?venv|node_modules/\.bin)(?:/|$)")
POLL_HEADS = frozenset({"ls", "tail", "head", "ps", "pgrep", "stat", "cat", "top", "ss", "lsof"})
INTERPRETERS = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|ae-python)$")
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
LOG_RECALL_PREFIXES = (".agent-cache/", "/tmp/")
PIPE_DATA_PRODUCERS = frozenset({"ffprobe", "cat", "sqlite3", "jq", "ae-jq", "duckdb"})
PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "-Q"})
XARGS_VALUE_FLAGS = frozenset({"-n", "-P", "-I", "-L", "-d", "-E", "-J", "-s", "-a"})
_JQ_TWO_ARG_FLAGS = frozenset({"--arg", "--argjson", "--rawfile", "--slurpfile"})
_JQ_ONE_ARG_FLAGS = frozenset({"-f", "--from-file", "-L", "--library-path", "--indent"})
_RG_VALUE_FLAGS = frozenset({"-e", "-f", "-g", "-t", "-T", "-m", "-A", "-B", "-C", "--glob", "--type", "--max-count"})
_PY_SEARCH_EVASION_RE = re.compile(
    r"\bos\.walk\s*\(|\.rglob\s*\(|glob\.glob\([^)]*recursive\s*=\s*True|"
    r"subprocess\.[A-Za-z_]+\(\s*\[?\s*['\"](?:rg|find|which)['\"]"
)


def _ae_quiet_run(ae_root: Path) -> str:
    return str(ae_root / "tools" / "quiet-run")


def _load_repo_efficiency_cfg(repo: Path) -> dict:
    cfg_path = repo / ".agent" / "efficiency.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _log_incident(repo: Path, kind: str, session: str, rule_id: str, command: str, reason: str) -> None:
    cache = repo / ".agent-cache"
    cache.mkdir(parents=True, exist_ok=True)
    row = {
        "schema": "hook-incident/v1",
        "kind": kind,
        "tool": "efficiency_guard",
        "session": session,
        "rule_id": rule_id,
        "command": command[:300],
        "reason": reason,
        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    with (cache / "hook-incidents.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _load_state(repo: Path) -> dict:
    path = repo / ".agent-cache" / "hook-state.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(repo: Path, state: dict) -> None:
    cache = repo / ".agent-cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "hook-state.json").write_text(json.dumps(state, sort_keys=True), encoding="utf-8")


def reset_session_blocks(repo: Path, session: str) -> None:
    state = _load_state(repo)
    sess = state.get(session)
    if isinstance(sess, dict):
        sess["consecutive_blocks"] = 0
        sess["last_rule"] = ""
        sess["last_cmd_hash"] = ""
        _save_state(repo, state)


def _strip_var_assigns(words: list[str]) -> list[str]:
    idx = 0
    while idx < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[idx]):
        idx += 1
    return words[idx:]


def _strip_env_prefix(tokens: list[str]) -> tuple[list[str], bool]:
    """Strip leading VAR= and plain `env` wrapper/flags without stripping `command`; report `env -S`."""
    idx = 0
    saw_split = False
    while idx < len(tokens):
        tok = tokens[idx]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        if PurePosixPath(tok).name == "env":
            idx += 1
            while idx < len(tokens) and (tokens[idx].startswith("-") or "=" in tokens[idx]):
                opt = tokens[idx]
                if opt == "--":
                    idx += 1
                    break
                if opt == "-S" or opt.startswith("--split-string") or guard_command.cluster(opt, "S"):
                    saw_split = True
                idx += 2 if opt in ("-u", "-C", "--unset", "--chdir") and idx + 1 < len(tokens) else 1
            continue
        break
    return tokens[idx:], saw_split


def _resolve_tool_bin(tool_name: str, repo: Path | None, ae_root: Path) -> str:
    try:
        tools_dir = str(ae_root / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import toolchain

        info = toolchain.doctor(repo=repo or ae_root)
        if info.get("ready"):
            cand = Path(info["bin_dir"]) / tool_name
            if cand.is_file():
                return str(cand)
    except (ImportError, OSError, ValueError):
        pass
    return tool_name


def _extract_rg_pattern(args: list[str]) -> str:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            return args[idx + 1] if idx + 1 < len(args) else ""
        if tok in ("-e", "--regexp") and idx + 1 < len(args):
            return args[idx + 1]
        if tok in _RG_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return ""


def _rewrite_find(args: list[str], ae_root: Path) -> str:
    target = next((a for a in args if not a.startswith("-")), ".")
    return f"Try: python3 {ae_root}/tools/compact_probe.py dir {shlex.quote(target)}"


def _rewrite_code_grep(args: list[str], ae_root: Path, repo: Path | None) -> str:
    pat = _extract_rg_pattern(args)
    repo_str = shlex.quote(str(repo or "."))
    if pat:
        return (
            "Use `ae-graph` / `ast-grep` for code/DDL or `observation-recall.py` for logs. "
            f"Try: {ae_root}/tools/ae-graph find {shlex.quote(pat)} --repo {repo_str}"
        )
    return (
        "Use `ae-graph` / `ast-grep` for code/DDL or `observation-recall.py` for logs. "
        f"Try: {ae_root}/tools/ae-graph map --repo {repo_str}"
    )


def _extract_python_c_code(args: list[str]) -> str:
    for idx, tok in enumerate(args):
        if tok == "--":
            return ""
        if tok == "-c" and idx + 1 < len(args):
            return args[idx + 1]
        if tok.startswith("-c") and len(tok) > 2:
            return tok[2:]
    return ""


def _check_python_c_evasion(unwrapped: list[str], ae_root: Path, repo: Path | None) -> tuple[bool, str | None]:
    if not unwrapped or not INTERPRETERS.match(PurePosixPath(unwrapped[0]).name):
        return True, None
    code = _extract_python_c_code(unwrapped[1:])
    if code and _PY_SEARCH_EVASION_RE.search(code):
        repo_str = shlex.quote(str(repo or "."))
        return False, (
            "efficiency-guard (code_grep): avoid python -c repo walking/grepping. "
            f"Try: {ae_root}/tools/ae-graph find <query> --repo {repo_str} "
            f"or python3 {ae_root}/tools/compact_probe.py dir ."
        )
    return True, None


def _is_env_probe(
    raw_words: list[str],
    words: list[str],
    ae_root: Path = AE_ROOT,
) -> tuple[str, str] | None:
    raw_clean, saw_split = _strip_env_prefix(raw_words)
    doctor_hint = f"Try: python3 {ae_root}/tools/toolchain.py doctor"
    if saw_split:
        return ("env_probe", f"Do not invoke `env -S`; pass direct bounded commands or wrap with `quiet-run --`. {doctor_hint}")
    for candidate in (raw_clean, words):
        if candidate:
            c0 = PurePosixPath(candidate[0]).name
            if c0 == "command" and any(a in ("-v", "-V") for a in candidate[1:]):
                return ("env_probe", f"Use Turn-0 Runtime Card instead of `command -v` probing. {doctor_hint}")
            if c0 == "type" and len(candidate) > 1:
                return ("env_probe", f"Use Turn-0 Runtime Card instead of `type` probing. {doctor_hint}")
    if not words:
        return None
    name, args = PurePosixPath(words[0]).name, words[1:]
    if name in ("which", "whereis"):
        return ("env_probe", f"Use Turn-0 Runtime Card / repo entrypoints instead of `which`. {doctor_hint}")
    if name in ("ls", "test", "[", "stat", "readlink", "realpath", "find") and any(PROBE_TARGET_RE.search(a) for a in args):
        return ("env_probe", f"Use Turn-0 Runtime Card / repo entrypoints instead of probing .venv or node_modules/.bin. {doctor_hint}")
    return None


def _is_allowed_rg_target(args: list[str]) -> bool:
    positionals = [a for a in args if not a.startswith("-")]
    if not positionals or len(positionals) < 2:
        return False
    targets = positionals[1:]
    for tgt in targets:
        if tgt.startswith(LOG_RECALL_PREFIXES) or ".agent-cache/" in tgt:
            continue
        if tgt.endswith((".md", ".txt", ".rst", ".log", ".json", ".jsonl")) and not tgt.startswith("."):
            continue
        return False
    return True


def _is_code_grep_or_find(
    words: list[str],
    before: str,
    ae_root: Path = AE_ROOT,
    repo: Path | None = None,
) -> tuple[str, str] | None:
    if not words:
        return None
    name = PurePosixPath(words[0]).name
    args = words[1:]
    if name == "find":
        return ("code_grep", _rewrite_find(args, ae_root))
    if name in ("rg", "grep", "egrep", "fgrep", "ag"):
        joined = " ".join(args)
        positionals = [a for a in args if not a.startswith("-")]
        if before == "|" and len(positionals) <= 1 and not CODE_EXT_RE.search(joined):
            return None
        if CODE_EXT_RE.search(joined) or not _is_allowed_rg_target(args):
            return ("code_grep", _rewrite_code_grep(args, ae_root, repo))
    return None


def _is_polling_command(words: list[str]) -> tuple[str, str] | None:
    if not words:
        return None
    name = PurePosixPath(words[0]).name
    args = words[1:]
    if name in ("sleep", "watch"):
        return ("polling", f"Do not poll with `{name}`; wait for reactive completion.")
    if name == "tail" and any(a in ("-f", "-F", "--follow") for a in args):
        return ("polling", "Do not follow logs with `tail -f`; use `quiet-run` + `observation-recall.py`.")
    return None


def _xargs_inner(words: list[str]) -> list[str]:
    idx = 1
    while idx < len(words):
        tok = words[idx]
        if tok == "--":
            return words[idx + 1 :]
        if tok.startswith("-"):
            opt = tok[:2] if len(tok) > 2 and not tok.startswith("--") else tok
            idx += 2 if opt in XARGS_VALUE_FLAGS and idx + 1 < len(words) and tok == opt else 1
            continue
        return words[idx:]
    return []


def _check_hard_forbidden(
    raw_words: list[str],
    before: str,
    ae_root: Path = AE_ROOT,
    repo: Path | None = None,
) -> tuple[str, str] | None:
    words = guard_command.unwrap(list(raw_words), {})
    hit = _is_env_probe(raw_words, words, ae_root)
    if hit:
        return hit
    effective_before = "" if any(PurePosixPath(t).name == "xargs" for t in raw_words) else before
    if words and PurePosixPath(words[0]).name == "xargs":
        inner = _xargs_inner(words)
        if inner:
            return _check_hard_forbidden(inner, "", ae_root, repo)
    return _is_code_grep_or_find(words, effective_before, ae_root, repo) or _is_polling_command(words)


def _is_bounded_git(args: list[str]) -> bool:
    idx = 0
    while idx < len(args) and args[idx].startswith("-"):
        opt = args[idx].split("=", 1)[0]
        idx += 2 if opt in ("-C", "-c") and "=" not in args[idx] and idx + 1 < len(args) else 1
    if idx >= len(args):
        return True
    sub, rest = args[idx], args[idx + 1 :]
    if sub in TERSE_GIT_SUBS:
        return True
    if sub == "status":
        return any(a in ("-s", "--short", "-sb", "--porcelain") for a in rest)
    if sub == "diff":
        return any(a in ("--stat", "--numstat", "--name-status", "--name-only") for a in rest)
    if sub == "show":
        return any(a in ("--stat", "--name-status", "--name-only") for a in rest)
    if sub == "log":
        has_oneline = any(a == "--oneline" or a.startswith("--format") for a in rest)
        has_limit = any(a == "-n" or re.fullmatch(r"-\d+|--max-count=\d+", a) for a in rest)
        return has_oneline and has_limit
    if sub == "checkout":
        return "-b" in rest
    return False


def _is_bounded_make(raw_word: str, args: list[str], repo_cfg: dict) -> bool:
    if raw_word.endswith("/tools/make") or raw_word == "tools/make":
        return True
    extra = set(repo_cfg.get("bounded_make_targets", [])) if isinstance(repo_cfg.get("bounded_make_targets"), list) else set()
    allowed = BOUNDED_MAKE_TARGETS | extra
    idx = 0
    filtered: list[str] = []
    while idx < len(args):
        tok = args[idx]
        if tok in ("-C", "-f", "-I", "-j", "-o", "-W"):
            idx += 2
            continue
        if not tok.startswith("-") and "=" not in tok:
            filtered.append(tok)
        idx += 1
    targets = filtered or ["help"]
    return all(t in allowed for t in targets)


def _is_trusted_python_script(tok: str, repo_cfg: dict, ae_root: Path) -> bool:
    posix = PurePosixPath(tok)
    if posix.name not in BOUNDED_PYTHON_TOOLS:
        return False
    if posix.is_absolute():
        res = Path(tok).resolve(strict=False)
        repo = repo_cfg.get("_repo")
        roots = [ae_root.resolve() / "tools"]
        if isinstance(repo, Path):
            roots.extend((repo.resolve() / "tools", repo.resolve() / "scripts"))
        return any(res.is_relative_to(r) for r in roots)
    parts = posix.parts
    return len(parts) >= 2 and parts[-2] in ("tools", "scripts") and not tok.startswith("/tmp")


def _is_bounded_python(args: list[str], repo_cfg: dict, ae_root: Path) -> bool:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            idx += 1
            break
        if tok in PYTHON_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            if tok in ("-c", "-m") or tok.startswith(("-c", "-m")):
                return False
            idx += 1
            continue
        return _is_trusted_python_script(tok, repo_cfg, ae_root)
    if idx < len(args):
        return _is_trusted_python_script(args[idx], repo_cfg, ae_root)
    return False


def _shell_heredoc_bodies(command: str) -> list[str]:
    bodies: list[str] = []
    delimiter: str | None = None
    buf: list[str] = []
    active = False
    for line in command.split("\n"):
        if delimiter is not None:
            if line.strip() in (delimiter, delimiter + ")"):
                if active:
                    bodies.append("\n".join(buf))
                delimiter, buf, active = None, [], False
            else:
                buf.append(line)
            continue
        match = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
        if match:
            delimiter = match.group(2)
            seg = re.split(r"[;&(]", line[: match.start()])[-1].split()
            active = any(PurePosixPath(t).name in SHELLS for t in seg)
    return bodies


def _extract_shell_c_script(args: list[str]) -> str | None:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            return None
        if tok == "-c" or guard_command.cluster(tok, "c"):
            return args[idx + 1] if idx + 1 < len(args) else None
        if not tok.startswith("-"):
            return None
        idx += 1
    return None


def _check_forbidden_script(script: str, ae_root: Path = AE_ROOT, repo: Path | None = None) -> tuple[str, str] | None:
    text, executed = guard_command.split_heredocs(script)
    for sub in guard_command.substitutions(text) + executed + _shell_heredoc_bodies(script):
        if hit := _check_forbidden_script(sub, ae_root, repo):
            return hit
    for words, before in guard_command.simple_commands(guard_command.tokens(text)):
        if hit := _check_hard_forbidden(words, before, ae_root, repo):
            return hit
    return None


def _check_quiet_run_stage(args: list[str], ae_root: Path = AE_ROOT, repo: Path | None = None) -> tuple[bool, str | None]:
    inner = list(args)
    while inner and inner[0].startswith("-") and inner[0] != "--":
        flag = inner.pop(0)
        if flag == "--timeout" and inner:
            inner.pop(0)
    if inner and inner[0] == "--":
        inner = inner[1:]
    if not inner:
        return True, None
    if forbidden := _check_hard_forbidden(inner, "", ae_root, repo):
        return False, f"efficiency-guard ({forbidden[0]}): {forbidden[1]}"
    unwrapped = guard_command.unwrap(list(inner), {})
    if unwrapped and PurePosixPath(unwrapped[0]).name in SHELLS:
        if (script := _extract_shell_c_script(unwrapped[1:])) is not None:
            if nested := _check_forbidden_script(script, ae_root, repo):
                return False, f"efficiency-guard ({nested[0]}): {nested[1]}"
    return _check_python_c_evasion(unwrapped, ae_root, repo)


def _is_bounded_special_cmd(words: list[str], repo_cfg: dict, ae_root: Path) -> tuple[bool, str | None] | None:
    name, args = PurePosixPath(words[0]).name, words[1:]
    if name == "make":
        if _is_bounded_make(words[0], args, repo_cfg):
            return True, None
        return False, f"efficiency-guard (unbounded): wrap `make` via `{_ae_quiet_run(ae_root)} -- {shlex.join(words)}`"
    if name == "git":
        if _is_bounded_git(args):
            return True, None
        return False, (
            "efficiency-guard (unbounded): use terse git flags (`status -sb`, `diff --stat`, "
            f"`log --oneline -n N`) or `{_ae_quiet_run(ae_root)} -- {shlex.join(words)}`"
        )
    if INTERPRETERS.match(name):
        if _is_bounded_python(args, repo_cfg, ae_root):
            return True, None
        return False, f"efficiency-guard (unbounded): wrap `{name}` via `{_ae_quiet_run(ae_root)} -- {shlex.join(words)}`"
    if name in ("rg", "grep", "egrep", "fgrep", "ag") and _is_allowed_rg_target(args):
        return True, None
    return None


def _is_bounded_stage(raw_words: list[str], repo_cfg: dict, ae_root: Path) -> tuple[bool, str | None]:
    words = guard_command.unwrap(list(raw_words), {})
    if not words:
        return True, None
    name, args = PurePosixPath(words[0]).name, words[1:]
    base_name = name[:-4] if name.lower().endswith((".cmd", ".exe")) else name
    if name == "quiet-run":
        return _check_quiet_run_stage(args, ae_root, repo_cfg.get("_repo"))
    if base_name in BOUNDED_DIRECT_BINS or name in ("test", "["):
        return True, None
    if (words[0] == "./dev" or words[0].endswith("/dev")) and args and args[0] in ("resume", "check-quiet"):
        return True, None
    special = _is_bounded_special_cmd(words, repo_cfg, ae_root)
    if special is not None:
        return special
    if name == "bash" and args and PurePosixPath(args[0]).name == "quiet-run" and not any(
        guard_command.cluster(a, "c") for a in args
    ):
        return _is_bounded_stage(args, repo_cfg, ae_root)
    return False, f"efficiency-guard (unbounded): wrap `{name}` via `{_ae_quiet_run(ae_root)} -- {shlex.join(words)}`"


def _group_pipelines(simple_cmds: list[tuple[list[str], str]]) -> list[list[tuple[list[str], str]]]:
    groups: list[list[tuple[list[str], str]]] = []
    current: list[tuple[list[str], str]] = []
    for words, before in simple_cmds:
        if before in ("|", "|&") and current:
            current.append((words, before))
        else:
            if current:
                groups.append(current)
            current = [(words, before)]
    if current:
        groups.append(current)
    return groups


def _is_compact_jq(args: list[str]) -> bool:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("--", "--args", "--jsonargs"):
            return False
        if tok in _JQ_TWO_ARG_FLAGS:
            idx += 3
            continue
        if tok in _JQ_ONE_ARG_FLAGS:
            idx += 2
            continue
        if tok.startswith(("-L", "-f")) and len(tok) > 2:
            idx += 1
            continue
        if tok in ("--raw-output", "--raw-output0", "--compact-output", "--join-output", "--version", "-V", "--help", "-h"):
            return True
        if tok.startswith("-") and not tok.startswith("--") and any(ch in tok[1:] for ch in ("r", "c", "j")):
            return True
        idx += 1
    return False


def _rewrite_verbose_jq(pipeline: list[tuple[list[str], str]], repo_cfg: dict, ae_root: Path) -> str | None:
    for raw_words, _ in pipeline:
        words = guard_command.unwrap(list(raw_words), {})
        if words and PurePosixPath(words[0]).name == "jq" and not _is_compact_jq(words[1:]):
            jq_args = shlex.join(words[1:])
            ae_jq = _resolve_tool_bin("ae-jq", repo_cfg.get("_repo"), ae_root)
            return (
                "efficiency-guard (verbose_jq): pretty-printed jq wastes tokens. "
                f"Try: {ae_jq} {jq_args} (or jq -c {jq_args})"
            )
    return None


def _check_verbose_jq(pipeline: list[tuple[list[str], str]]) -> str | None:
    for raw_words, _ in pipeline:
        words = guard_command.unwrap(list(raw_words), {})
        if words and PurePosixPath(words[0]).name == "jq" and not _is_compact_jq(words[1:]):
            return (
                "efficiency-guard (verbose_jq): pretty-printed jq wastes tokens; "
                "use `ae-jq` (auto TSV/rounding/row-cap) or pass `jq -c` / `jq -r`."
            )
    return None


def _is_reduction_pipeline(pipeline: list[tuple[list[str], str]], repo_cfg: dict, ae_root: Path) -> bool:
    if len(pipeline) <= 1:
        return False
    last_words = guard_command.unwrap(list(pipeline[-1][0]), {})
    last_name = PurePosixPath(last_words[0]).name if last_words else ""
    first_words = guard_command.unwrap(list(pipeline[0][0]), {})
    first_name = PurePosixPath(first_words[0]).name if first_words else ""
    if last_name in ("ae-jq", "jq", "duckdb"):
        if len(pipeline) != 2:
            return False
        head_ok, _ = _is_bounded_stage(pipeline[0][0], repo_cfg, ae_root)
        return head_ok or first_name in PIPE_DATA_PRODUCERS
    if last_name not in ("head", "tail", "wc"):
        return False
    if len(pipeline) == 2 and (
        first_name == "cat" or (first_name == "git" and len(first_words) > 1 and first_words[1] == "ls-files")
    ):
        return True
    return all(_is_bounded_stage(stage[0], repo_cfg, ae_root)[0] for stage in pipeline[:-1])


def _collect_nested_scripts(command: str) -> list[str]:
    text, executed = guard_command.split_heredocs(command)
    for body in _shell_heredoc_bodies(command):
        if body not in executed:
            executed.append(body)
    return guard_command.substitutions(text) + executed


def _evaluate_command_text(command: str, repo_cfg: dict, ae_root: Path) -> tuple[bool, str, str]:
    for inner in _collect_nested_scripts(command):
        ok, rule_id, reason = _evaluate_command_text(inner, repo_cfg, ae_root)
        if not ok:
            return ok, rule_id, reason

    simple = guard_command.simple_commands(guard_command.tokens(command))
    repo = repo_cfg.get("_repo")
    for pipeline in _group_pipelines(simple):
        for words, before in pipeline:
            forbidden = _check_hard_forbidden(words, before, ae_root, repo)
            if forbidden:
                return False, forbidden[0], f"efficiency-guard ({forbidden[0]}): {forbidden[1]}"
        if verbose_jq := _check_verbose_jq(pipeline):
            return False, "verbose_jq", _rewrite_verbose_jq(pipeline, repo_cfg, ae_root) or verbose_jq
        if _is_reduction_pipeline(pipeline, repo_cfg, ae_root):
            continue
        for words, _ in pipeline:
            ok, msg = _is_bounded_stage(words, repo_cfg, ae_root)
            if not ok:
                return False, "unbounded", msg or "efficiency-guard: unbounded command"
    return True, "allow", ""


def _log_guard_telemetry(
    repo: Path,
    ae_root: Path,
    session: str,
    command: str,
    event: str,
    rule_id: str,
) -> None:
    try:
        import telemetry_log

        words = guard_command.unwrap(guard_command.tokens(command), {})
        cmd_head = telemetry_log.sanitize_token(words[0]) if words else ""
        telemetry_log.record_event(
            repo,
            "efficiency_guard",
            event,
            {"rule_id": rule_id, "cmd_head": cmd_head},
            session=session,
            ae_root=ae_root,
        )
    except (ImportError, OSError, ValueError):
        pass


def _record_and_maybe_trip(
    repo: Path,
    session: str,
    command: str,
    allowed: bool,
    rule_id: str,
    reason: str,
    *,
    ae_root: Path = AE_ROOT,
) -> tuple[bool, str]:
    now = time.time()
    cmd_hash = hashlib.sha256(command.strip().encode("utf-8")).hexdigest()[:16]
    state = _load_state(repo)
    sess = state.setdefault(session, {})
    if not isinstance(sess, dict):
        sess = {}
        state[session] = sess

    if allowed:
        words = guard_command.unwrap(guard_command.tokens(command), {})
        head = PurePosixPath(words[0]).name if words else ""
        if head in POLL_HEADS and sess.get("last_poll_hash") == cmd_hash and (now - float(sess.get("last_poll_ts", 0))) < 60.0:
            allowed = False
            rule_id = "polling"
            reason = "efficiency-guard (polling): repeated status/listing check within 60s; wait for reactive completion."
        else:
            if head in POLL_HEADS:
                sess["last_poll_hash"] = cmd_hash
                sess["last_poll_ts"] = now
            sess["consecutive_blocks"] = 0
            sess["last_rule"] = ""
            sess["last_cmd_hash"] = ""
            _save_state(repo, state)
            _log_guard_telemetry(repo, ae_root, session, command, "allow", rule_id)
            return True, ""

    blocks = int(sess.get("consecutive_blocks", 0)) + 1
    same_repeat = sess.get("last_rule") == rule_id and sess.get("last_cmd_hash") == cmd_hash
    sess["consecutive_blocks"] = blocks
    sess["last_rule"] = rule_id
    sess["last_cmd_hash"] = cmd_hash
    _save_state(repo, state)

    if blocks >= 3 or same_repeat:
        loop_msg = (
            f"LOOP_STOP: blocked {blocks}x consecutively ({rule_id}). "
            "Do NOT attempt workarounds or repeat retries. Report this exact blocked command and reason "
            f"to the user/coordinator immediately (logged in .agent-cache/hook-incidents.jsonl). Detail: {reason}"
        )
        _log_incident(repo, "loop_stop", session, rule_id, command, reason)
        _log_guard_telemetry(repo, ae_root, session, command, "loop_stop", rule_id)
        return False, loop_msg
    _log_guard_telemetry(repo, ae_root, session, command, "deny", rule_id)
    return False, reason


def evaluate(
    command: str,
    repo: Path,
    *,
    session: str = "default",
    ae_root: Path = AE_ROOT,
) -> tuple[bool, str]:
    """Evaluate `command` under bounded-by-default efficiency rules and circuit breaker."""
    resolved_repo = repo.resolve()
    resolved_ae = ae_root.resolve()
    try:
        repo_cfg = _load_repo_efficiency_cfg(resolved_repo)
        repo_cfg["_repo"] = resolved_repo
        allowed, rule_id, reason = _evaluate_command_text(command or "", repo_cfg, resolved_ae)
        return _record_and_maybe_trip(resolved_repo, session, command or "", allowed, rule_id, reason, ae_root=resolved_ae)
    except Exception as exc:
        err = f"HOOK_ERROR efficiency_guard: {exc}"
        _log_incident(resolved_repo, "hook_error", session, "hook_error", command or "", str(exc))
        return False, err


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--command", required=True)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--session", default="default")
    ap.add_argument("--ae", default=str(AE_ROOT))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    allowed, reason = evaluate(args.command, Path(args.repo), session=args.session, ae_root=Path(args.ae))
    if args.json:
        print(json.dumps({"allowed": allowed, "reason": reason}))
    elif not allowed:
        print(reason, file=sys.stderr)
    return 0 if allowed else 2


if __name__ == "__main__":
    raise SystemExit(main())
