#!/usr/bin/env python3
"""Run tools/tests/test_*.py modules in a bounded worker pool with isolated TMPDIR."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tools" / "tests"
RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)


def _worker_count() -> int:
    raw = os.environ.get("AE_TEST_WORKERS", "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value > 0:
            return min(value, os.cpu_count() or value)
    return min(4, os.cpu_count() or 2)


def _run_module(path: Path, timeout_s: int, verbose: bool) -> dict[str, object]:
    module = f"tools.tests.{path.stem}"
    cmd = [sys.executable, "-m", "unittest", module]
    if verbose:
        cmd.append("-v")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"ae-test-{path.stem}-") as tmpdir:
        env = os.environ.copy()
        env["TMPDIR"] = tmpdir
        env["TEMP"] = tmpdir
        env["TMP"] = tmpdir
        try:
            proc = subprocess.run(
                cmd,
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            return {
                "module": module,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "elapsed": time.monotonic() - started,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return {
                "module": module,
                "returncode": 124,
                "stdout": stdout,
                "stderr": stderr,
                "elapsed": time.monotonic() - started,
                "timed_out": True,
            }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true", help="Pass -v to each unittest module run.")
    parser.add_argument("--timeout", type=int, default=120, help="Per-module timeout in seconds (default: 120).")
    args = parser.parse_args(argv)

    modules = sorted(TESTS_DIR.glob("test_*.py"))
    if not modules:
        print("run_tests: no test_*.py modules found", file=sys.stderr)
        return 1

    workers = _worker_count()
    started = time.monotonic()
    results: dict[str, dict[str, object]] = {}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_run_module, path, args.timeout, args.verbose): path for path in modules}
        for future in as_completed(futures):
            result = future.result()
            results[str(result["module"])] = result

    total_tests = 0
    failures: list[dict[str, object]] = []
    for path in modules:
        module = f"tools.tests.{path.stem}"
        res = results[module]
        stderr = str(res["stderr"])
        stdout = str(res["stdout"])
        match = RAN_RE.search(stderr)
        count = int(match.group(1)) if match else 0
        total_tests += count
        elapsed = float(res["elapsed"])
        status = "PASS" if res["returncode"] == 0 else ("TIMEOUT" if res["timed_out"] else "FAIL")
        print(f"{status} {module} tests={count} elapsed={elapsed:.2f}s")
        if args.verbose and stdout.strip():
            print(stdout, end="" if stdout.endswith("\n") else "\n")
        if res["returncode"] != 0:
            failures.append(res)

    for res in failures:
        print(f"\n=== {res['module']} (exit={res['returncode']}) ===", file=sys.stderr)
        if str(res["stdout"]).strip():
            print(res["stdout"], file=sys.stderr, end="" if str(res["stdout"]).endswith("\n") else "\n")
        if str(res["stderr"]).strip():
            print(res["stderr"], file=sys.stderr, end="" if str(res["stderr"]).endswith("\n") else "\n")

    wall = time.monotonic() - started
    print(f"Ran {total_tests} tests across {len(modules)} modules in {wall:.2f}s (workers={workers})")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
