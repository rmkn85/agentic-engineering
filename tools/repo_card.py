#!/usr/bin/env python3
"""Emit a compact Turn-0 Runtime Card for any repository using stdlib only."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("repo_card.py requires Python 3.12+")

AE_ROOT = Path(__file__).resolve().parents[1]
PRIORITY_TARGETS = (
    "resume", "check-quiet", "check", "test", "lint", "format",
    "gd-check", "gd-fix", "hygiene", "work-build", "work-validate",
    "guidance-budget", "prove",
)


def _git_info(root: Path) -> tuple[str, str]:
    branch = "nogit"
    head = "-"
    b = subprocess.run(["git", "-C", str(root), "symbolic-ref", "--short", "HEAD"], capture_output=True, text=True, check=False)
    if b.returncode == 0 and b.stdout.strip():
        branch = b.stdout.strip()
    h = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False)
    if h.returncode == 0 and h.stdout.strip():
        head = h.stdout.strip()
    return branch, head


def _make_targets(makefile: Path) -> list[str]:
    if not makefile.is_file():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw in makefile.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw or raw.startswith(("\t", "#", ".")) or "=" in raw.split(":", 1)[0]:
            continue
        if m := re.match(r"^([A-Za-z0-9_.-]+(?:\s+[A-Za-z0-9_.-]+)*)\s*:(?!=)", raw):
            for tok in m.group(1).split():
                if "$(" not in tok and tok not in seen:
                    seen.add(tok)
                    found.append(tok)
    prioritized = [t for t in PRIORITY_TARGETS if t in seen]
    rest = [t for t in found if t not in prioritized]
    return (prioritized + rest)[:14]


def _read_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _discover_entrypoints(root: Path) -> dict:
    make_tgts = _make_targets(root / "Makefile")
    pkg = _read_json(root / "package.json")
    npm_scripts = sorted(pkg.get("scripts", {}).keys())[:10] if isinstance(pkg.get("scripts"), dict) else []
    pyproj = _read_toml(root / "pyproject.toml")
    py_scripts = sorted(pyproj.get("project", {}).get("scripts", {}).keys())[:8]
    wrappers: list[str] = []
    if (root / "dev").is_file():
        wrappers.append("./dev")
    if (root.parent / "tools" / "make").is_file():
        wrappers.append("../tools/make")
    if (root / "tools" / "make").is_file():
        wrappers.append("./tools/make")
    if (root / ".venv").is_dir():
        wrappers.append("venv=.venv")
    allowed = _read_json(root / "configs" / "allowed-activities.json")
    allow_count = len(allowed.get("activities", [])) if isinstance(allowed.get("activities"), list) else 0
    return {
        "make": make_tgts,
        "npm": npm_scripts,
        "pyproject_scripts": py_scripts,
        "wrappers": wrappers,
        "allowed_activities": allow_count,
    }


def _ruff_summary(ruff_cfg: dict) -> str:
    if not ruff_cfg:
        return ""
    lint = ruff_cfg.get("lint", {}) if isinstance(ruff_cfg.get("lint"), dict) else {}
    mccabe = lint.get("mccabe", {}) if isinstance(lint.get("mccabe"), dict) else {}
    pylint = lint.get("pylint", {}) if isinstance(lint.get("pylint"), dict) else {}
    parts: list[str] = []
    if "line-length" in ruff_cfg:
        parts.append(f"line<={ruff_cfg['line-length']}")
    if "max-complexity" in mccabe:
        parts.append(f"C901<={mccabe['max-complexity']}")
    for key, code in (("max-branches", "PLR0912"), ("max-locals", "PLR0914"), ("max-args", "PLR0913"), ("max-statements", "PLR0915")):
        if key in pylint:
            parts.append(f"{code}<={pylint[key]}")
    select = lint.get("select") or ruff_cfg.get("select")
    if isinstance(select, list) and select and not parts:
        parts.append("select=" + ",".join(str(x) for x in select[:6]))
    return f"ruff({' '.join(parts)})" if parts else ("ruff(configured)" if ruff_cfg else "")


def _pytest_summary(pyproj: dict) -> str:
    ini = pyproj.get("tool", {}).get("pytest", {}).get("ini_options", {})
    if not isinstance(ini, dict) or not ini:
        return ""
    parts: list[str] = []
    if ini.get("addopts"):
        opts = " ".join(str(x) for x in ini["addopts"]) if isinstance(ini["addopts"], list) else str(ini["addopts"])
        parts.append(f'addopts="{opts}"')
    if isinstance(ini.get("filterwarnings"), list):
        parts.append(f"filterwarnings={len(ini['filterwarnings'])}")
    return f"pytest({' '.join(parts)})" if parts else "pytest(configured)"


def _gdlint_summary(root: Path) -> str:
    has_gd = (root / "project.godot").is_file() or any(root.glob("*.gd"))
    candidates = ("gdlintrc", ".gdlintrc", "../gdlintrc") if has_gd else ("gdlintrc", ".gdlintrc")
    for rel in candidates:
        path = (root / rel).resolve()
        if path.is_file():
            caps: list[str] = []
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if m := re.match(r"^(max-line-length|max-file-lines|max-returns|function-arguments-number|max-public-methods)\s*:\s*(\d+)", line):
                    short = {"max-line-length": "line", "max-file-lines": "file", "max-returns": "returns", "function-arguments-number": "args", "max-public-methods": "methods"}[m.group(1)]
                    caps.append(f"{short}<={m.group(2)}")
            if caps:
                return f"gdlint({' '.join(caps)})"
    return ""


def _eslint_and_clippy_summary(root: Path) -> list[str]:
    out: list[str] = []
    eslint = _read_json(root / ".eslintrc.json")
    rules = eslint.get("rules", {}) if isinstance(eslint.get("rules"), dict) else {}
    eparts: list[str] = []
    for name in ("complexity", "max-lines-per-function", "max-params"):
        val = rules.get(name)
        if isinstance(val, list) and len(val) >= 2:
            eparts.append(f"{name}={val[1]}")
    if eparts:
        out.append(f"eslint({' '.join(eparts)})")
    clippy = _read_toml(root / "clippy.toml")
    cparts = [f"{k}={clippy[k]}" for k in ("cognitive-complexity-threshold", "too-many-arguments-threshold") if k in clippy]
    if cparts:
        out.append(f"clippy({' '.join(cparts)})")
    return out


def _lint_caps(root: Path) -> list[str]:
    pyproj = _read_toml(root / "pyproject.toml")
    ruff_cfg = pyproj.get("tool", {}).get("ruff", {}) if isinstance(pyproj.get("tool"), dict) else {}
    for name in ("ruff.toml", ".ruff.toml"):
        if not ruff_cfg:
            ruff_cfg = _read_toml(root / name)
    items = [s for s in (_ruff_summary(ruff_cfg), _pytest_summary(pyproj), _gdlint_summary(root), *_eslint_and_clippy_summary(root)) if s]
    return items


def _repo_map_lines(root: Path, ae_tools: Path) -> list[str]:
    try:
        if str(ae_tools) not in sys.path:
            sys.path.insert(0, str(ae_tools))
        from ae_graph.queries import read_turn0_repo_map
        return read_turn0_repo_map(root, ae_tools)
    except (ImportError, OSError, sqlite3.Error, ValueError):
        return []


def _central_defect_count(resolved: Path, ae_resolved: Path) -> int:
    if resolved != ae_resolved:
        return 0
    try:
        tools_dir = str(ae_resolved / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from tool_feedback import list_central_defects

        return len(list_central_defects(ae_resolved))
    except (ImportError, OSError, ValueError):
        return 0


def build_card(root: Path, ae_root: Path = AE_ROOT) -> dict:
    """Build structured runtime card dictionary for repository at `root`."""
    resolved = root.resolve()
    ae_resolved = ae_root.resolve()
    if str(ae_resolved / "tools") not in sys.path:
        sys.path.insert(0, str(ae_resolved / "tools"))
    import toolchain

    branch, head = _git_info(resolved)
    tc_info = toolchain.doctor(repo=resolved)
    return {
        "repo": resolved.name,
        "root": str(resolved),
        "branch": branch,
        "head": head,
        "entrypoints": _discover_entrypoints(resolved),
        "toolchain": tc_info,
        "lint_caps": _lint_caps(resolved),
        "ae_tools": str(ae_resolved / "tools"),
        "central_defects": _central_defect_count(resolved, ae_resolved),
        "repo_map": _repo_map_lines(resolved, ae_resolved / "tools"),
    }


def format_card(card: dict, platform_name: str | None = None) -> str:
    """Format runtime card into <= 16 dense lines for Turn-0 model injection."""
    ep = card["entrypoints"]
    ep_parts: list[str] = []
    if ep["make"]:
        ep_parts.append("make[" + ",".join(ep["make"]) + "]")
    if ep["npm"]:
        ep_parts.append("npm[" + ",".join(ep["npm"]) + "]")
    if ep["pyproject_scripts"]:
        ep_parts.append("scripts[" + ",".join(ep["pyproject_scripts"]) + "]")
    if ep["wrappers"]:
        ep_parts.append("wrappers[" + ",".join(ep["wrappers"]) + "]")
    if ep["allowed_activities"]:
        ep_parts.append(f"allowed={ep['allowed_activities']}")

    tc = card["toolchain"]
    tc_line = (
        f"READY bin={tc['bin_dir']}"
        if tc.get("ready")
        else f"MISSING -> {tc.get('action', 'run toolchain.py prepare')}"
    )
    caps_line = " | ".join(card["lint_caps"]) if card["lint_caps"] else "none-declared"
    ae = card["ae_tools"]
    is_win = (platform_name or sys.platform) == "win32"
    ae_graph = f"{ae}/ae-graph.cmd" if is_win else f"{ae}/ae-graph"
    quiet = f"{ae}/quiet-run.cmd" if is_win else f"{ae}/quiet-run"
    py_bin = "python" if is_win else "python3"

    lines = [
        f"RUNTIME_CARD {card['repo']} branch={card['branch']} head={card['head']} root={card['root']}",
        "ENTRYPOINTS: " + (" ".join(ep_parts) if ep_parts else "none"),
        f"TOOLCHAIN: {tc_line}",
        f"LINT_CAPS: {caps_line}",
        f"NAV: ast-grep(sg) | {ae_graph} map|find|outline|callers|callees|impact|neighbors|routes|schema|doctor --repo .",
        f"DATA: ae-jq (auto-TSV/rounded jq) | duckdb | {py_bin} {ae}/compact_probe.py dir|media",
        f"EXEC: {quiet} -- <cmd> | {ae}/observation-recall.py | {ae}/tool_feedback.py",
        "RULES: (1) Use ENTRYPOINTS/TOOLCHAIN directly; zero .venv/which probing. (2) Use ast-grep/ae-graph for code/DDL, ae-jq/duckdb for bulk data, quiet-run for unbounded commands. (3) No polling; if a tool fails on your OS, hides key output, or misses known/just-written code, never ignore it — log via tool_feedback.py, fix it if editable, or report it.",
    ]
    if (defect_n := int(card.get("central_defects", 0) or 0)) > 0:
        lines.append(f"DEFECTS: central={defect_n} -> {py_bin} {ae}/tool_feedback.py list --central")
    lines.extend(card.get("repo_map", [])[:5])
    return "\n".join(lines[:16])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--ae", default=str(AE_ROOT))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    card = build_card(Path(args.root), Path(args.ae))
    print(json.dumps(card) if args.json else format_card(card))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
