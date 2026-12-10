#!/usr/bin/env python3
"""Run an explicit trusted native check from fresh and stale disposable clones.

This verifies committed source, not model behavior, remote auth or deployment.
It changes no contributor checkout and never pushes or installs dependencies.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import os
import re
import shlex
from urllib.parse import unquote, urlsplit
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time


class TrialFailure(Exception):
    pass


def environment(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    # Do not inherit personal config, credentials, PYTHONPATH or virtualenv hints.
    # PATH/base tools are deliberately retained: this is not a security sandbox.
    env = {key: os.environ[key] for key in
           ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")
           if key in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home),
               XDG_CONFIG_HOME=str(home / "config"), XDG_CACHE_HOME=str(home / "cache"),
               TMPDIR=str(home), TMP=str(home), TEMP=str(home),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath",
               GIT_CONFIG_VALUE_0=os.devnull,
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               npm_config_userconfig=os.devnull, npm_config_cache=str(home / "npm"),
               PIP_CACHE_DIR=str(home / "pip"), UV_CACHE_DIR=str(home / "uv"))
    return env


def run(command: list[str], cwd: Path, env: dict[str, str], log: Path,
        timeout: int) -> float:
    started = time.monotonic()
    with log.open("wb") as output:
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=output,
                                       stderr=subprocess.STDOUT,
                                       start_new_session=os.name == "posix")
        except OSError as error:
            raise TrialFailure("required_executable_unavailable") from error
        try:
            code = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
            raise TrialFailure("command_timeout") from error
    if code:
        raise TrialFailure(f"command_exit_{code}")
    return round(time.monotonic() - started, 3)


def git(cwd: Path, env: dict[str, str], *args: str) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(cwd), *args], env=env,
                                       stderr=subprocess.DEVNULL, text=True,
                                       timeout=30).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise TrialFailure("source_identity_or_history_unavailable") from error


def markdown_targets(text: str):
    """Yield destinations from visible inline and reference-style Markdown links."""
    visible = re.sub(r"(?ms)^( *`{3,}| *~{3,})[^\n]*\n.*?^\1[ \t]*$", "", text)
    visible = re.sub(r"`[^`\n]*`", "", visible)
    destination = r'(<[^>\n]+>|[^\s)]+)'
    definition = re.compile(r'^ {0,3}\[([^\]\n]+)\]:[ \t]*' + destination + r'[^\n]*$', re.M)
    def label(value):
        return " ".join(value.casefold().split())
    references = {label(key): target for key, target in definition.findall(visible)}
    visible = definition.sub("", visible)
    links = re.compile(r'(?<!!)\[([^\]\n]*)\](?:\([ \t]*' + destination
                       + r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*\)|\[([^\]\n]*)\]|(?![\[(]))""")
    for match in links.finditer(visible):
        title, target, reference = match.groups()
        target = target or references.get(label(reference or title))
        if target:
            yield target.strip("<>")


def entry_route(root: Path, entry: str, source: str, command: list[str],
                env: dict[str, str]) -> dict:
    """Check local tracked Markdown navigation, not model comprehension."""
    if entry not in ("README.md", "AGENTS.md"):
        raise TrialFailure("entry_must_be_root_readme_or_agents")
    tracked = set(git(root, env, "ls-files", "-z").split("\0"))
    pending, seen = deque([entry]), set()
    reached_source = False
    command_documented = False
    while pending and not (reached_source and command_documented):
        name = pending.popleft()
        if name in seen or name not in tracked:
            continue
        path = root / name
        if any(p.is_symlink() for p in [path, *path.parents] if p != root):
            continue
        seen.add(name)
        if name == source and path.is_file():
            reached_source = True
        if path.suffix.lower() != ".md":
            continue
        text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
        # An exact example can be an inline code span, a command on its own
        # line, or a short instruction. A longer target is a different check.
        examples = re.findall(r"`([^`\n]+)`", text) + [
            re.sub(r"^(?:run|execute)\s+", "", line.strip(), flags=re.I).removesuffix(".")
            for line in text.splitlines()
        ]
        command_documented |= shlex.join(command) in examples
        for target in markdown_targets(text):
            try:
                target = urlsplit(target.strip("<>"))
            except ValueError:
                continue
            if target.scheme or target.netloc or not target.path:
                continue
            linked = path.parent / unquote(target.path)
            if any(p.is_symlink() for p in [linked, *linked.parents] if p != root):
                continue
            try:
                pending.append(linked.resolve().relative_to(root).as_posix())
            except ValueError:
                continue
    if not reached_source or not command_documented:
        raise TrialFailure("native_entry_route_missing")
    return {"entry": entry, "source": source, "command_documented": True,
            "scope": "tracked_local_navigation_and_executed_native_command"}


def exercise(source: Path, command: list[str], output: Path, timeout: int,
             entry: str = None, route_source: str = None, cold_only: bool = False) -> dict:
    started = time.monotonic()
    receipt = {"schema": 1, "scope": "committed_source_native_check",
               "state": "failed", "command": command, "scenarios": [],
               "limits": ["not_remote_auth", "not_model_or_IDE_trial",
                          "not_dependency_install_or_deployment", "not_a_sandbox"]}
    work = output / "execution"
    owns_work = False
    try:
        work.mkdir(mode=0o700)
        owns_work = True
        env = environment(work / "control-home")
        source = Path(git(source, env, "rev-parse", "--show-toplevel"))
        candidate = git(source, env, "rev-parse", "HEAD")
        tree = git(source, env, "rev-parse", "HEAD^{tree}")
        receipt.update(candidate=candidate, tree=tree)
        # Refuse a misleading pass of HEAD while the requested edits are uncommitted.
        if git(source, env, "status", "--porcelain=v1", "--untracked-files=normal"):
            raise TrialFailure("source_has_uncommitted_work")
        parent = None if cold_only else git(source, env, "rev-parse", "--verify", "HEAD^")
        receipt["stale_base"] = parent
        if cold_only:
            receipt["limits"].append("stale_checkout_not_tested")
        for scenario in (("cold",) if cold_only else ("cold", "stale")):
            row = {"name": scenario, "state": "failed"}
            receipt["scenarios"].append(row)
            clone = work / scenario
            log = output / f"{scenario}-clone.log"
            row["log"] = str(log)
            run(["git", "clone", "--no-local", "--no-hardlinks", "--no-checkout",
                 str(source), str(clone)], work, env, log, timeout)
            git(clone, env, "checkout", "--detach", candidate if scenario == "cold" else parent)
            sentinels = {}
            if scenario == "stale":
                # Test retained local files without editing versioned product source.
                for kind in ("untracked", "ignored"):
                    name = f".contributor-trial-{kind}"
                    if git(clone, env, "ls-tree", "-r", "--name-only", candidate, "--", name):
                        raise TrialFailure("trial_sentinel_collides_with_source")
                    target = clone / name
                    target.write_bytes(b"retain unrelated local work\n")
                    sentinels[target] = target.read_bytes()
                with (clone / ".git/info/exclude").open("a", encoding="utf-8") as excluded:
                    excluded.write("\n/.contributor-trial-ignored\n")
                log = output / "stale-refresh.log"
                row["log"] = str(log)
                run(["git", "-c", "merge.autoStash=false", "merge", "--ff-only",
                     "--no-overwrite-ignore", candidate], clone, env, log, timeout)
            if git(clone, env, "rev-parse", "HEAD") != candidate:
                raise TrialFailure("candidate_mismatch")
            native_env = environment(work / f"{scenario}-home")
            # Each clone is its own primary candidate, not the caller's workspace.
            if os.environ.get("GITHUB_ACTIONS") == "true":
                native_env.update(GITHUB_ACTIONS="true", GITHUB_SHA=candidate,
                                  GITHUB_WORKSPACE=str(clone))
            if entry is not None or route_source is not None:
                if not entry or not route_source:
                    raise TrialFailure("entry_and_route_source_required_together")
                row["entry_route"] = entry_route(clone, entry, route_source, command, native_env)
            log = output / f"{scenario}-native.log"
            row["log"] = str(log)
            native_started = time.monotonic()
            try:
                run(command, clone, native_env, log, timeout)
            finally:
                row["native_seconds"] = round(time.monotonic() - native_started, 3)
            if git(clone, env, "rev-parse", "HEAD") != candidate:
                raise TrialFailure("native_check_changed_candidate")
            if git(clone, env, "diff", "HEAD", "--"):
                raise TrialFailure("native_check_changed_tracked_source")
            if any(not path.exists() or path.read_bytes() != value
                   for path, value in sentinels.items()):
                raise TrialFailure("native_check_damaged_local_work")
            row.update(state="passed", retained_local_files=len(sentinels))
        if git(source, env, "rev-parse", "HEAD") != candidate:
            raise TrialFailure("source_advanced_during_trial")
        receipt["state"] = "passed"
    except KeyboardInterrupt as error:
        receipt.update(reason="trial_cancelled", signal=int(error.args[0]) if error.args else signal.SIGINT)
    except (TrialFailure, OSError) as error:
        receipt["reason"] = str(error) if isinstance(error, TrialFailure) else "trial_io_failure"
        if receipt["scenarios"]:
            log = Path(receipt["scenarios"][-1]["log"])
            try:
                with log.open("rb") as stream:
                    stream.seek(0, os.SEEK_END)
                    stream.seek(max(0, stream.tell() - 3000))
                    receipt["failure_excerpt"] = stream.read(3000).decode("utf-8", errors="replace")
            except OSError:
                # Losing diagnostics must not erase the original failure.
                receipt["evidence_error"] = "failure_log_unavailable"
    finally:
        if owns_work:
            try:
                shutil.rmtree(work)
            except OSError:
                receipt.update(check_state=receipt["state"], state="failed",
                               cleanup_error="trial_scratch_retained")
                receipt.setdefault("reason", "trial_scratch_retained")
    receipt["wall_seconds"] = round(time.monotonic() - started, 3)
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=".")
    parser.add_argument("--entry", choices=("README.md", "AGENTS.md"))
    parser.add_argument("--cold-only", action="store_true",
                        help="Exercise only a fresh checkout, including a repository's first commit")
    parser.add_argument("--route-source", help="Tracked source reachable through local Markdown links")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds per command")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not 1 <= args.timeout <= 3600:
        parser.error("provide -- COMMAND [ARGS]; timeout must be 1..3600 seconds")
    # Retain logs on failure/success. Never delete user-named output directories.
    try:
        output = Path(tempfile.mkdtemp(prefix="contributor-trial-"))
    except OSError:
        print(json.dumps({"schema": 1, "scope": "committed_source_native_check",
                          "state": "failed", "reason": "trial_storage_unavailable",
                          "command": command, "scenarios": []}, sort_keys=True))
        return 1
    result = exercise(Path(args.source).resolve(), command, output, args.timeout,
                      args.entry, args.route_source, args.cold_only)
    result["evidence_directory"] = str(output)
    try:
        (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except OSError:
        # Preserve check results, but do not certify evidence delivery.
        result["check_state"] = result["state"]
        result["state"] = "failed"
        result.setdefault("reason", "receipt_write_failed")
        result["evidence_error"] = "receipt_write_failed"
    print(json.dumps(result, sort_keys=True))
    if "signal" in result:
        return 128 + result["signal"]
    return 0 if result["state"] == "passed" else 1


if __name__ == "__main__":
    def cancel(signum, frame):
        raise KeyboardInterrupt(signum)

    signal.signal(signal.SIGTERM, cancel)
    raise SystemExit(main())
