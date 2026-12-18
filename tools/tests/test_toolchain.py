"""Offline contract and security tests for tools/toolchain.py."""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import toolchain  # noqa: E402


def _make_targz(members: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind == tarfile.SYMTYPE:
                info.linkname = "/etc/passwd"
            else:
                info.size = len(data)
                info.mode = 0o755
            tf.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    return buf.getvalue()


def _make_zip(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return buf.getvalue()


class ToolchainTests(unittest.TestCase):
    def test_python_312_and_tomllib_available(self):
        self.assertGreaterEqual(sys.version_info, (3, 12))
        self.assertEqual(tomllib.loads('a = 1')["a"], 1)

    def test_lock_files_valid_and_multiplatform(self):
        data, lock_sha = toolchain.load_lock()
        self.assertEqual(len(lock_sha), 64)
        for tool in ("uv", "rg", "jq", "duckdb"):
            targets = data["tools"][tool]["targets"]
            for plat in ("linux_x86_64", "linux_aarch64", "darwin_arm64", "darwin_x86_64", "windows_x86_64"):
                self.assertIn(plat, targets)
                self.assertEqual(len(targets[plat]["sha256"]), 64)

    def test_extract_verified_binary_rejects_digest_mismatch_and_traversal(self):
        payload = _make_targz([("pkg/bin", b"#!/bin/sh\necho ok\n", tarfile.REGTYPE)])
        digest = hashlib.sha256(payload).hexdigest()
        spec = {"binary_name": "bin", "archive_type": "tar.gz", "member": "pkg/bin", "sha256": digest, "max_bytes": 10000}
        self.assertEqual(toolchain.extract_verified_binary(payload, spec), b"#!/bin/sh\necho ok\n")

        bad_digest = dict(spec, sha256="0" * 64)
        with self.assertRaisesRegex(toolchain.ToolchainError, "SHA-256 mismatch"):
            toolchain.extract_verified_binary(payload, bad_digest)

        sym_payload = _make_targz([("pkg/evil", b"", tarfile.SYMTYPE), ("pkg/bin", b"x", tarfile.REGTYPE)])
        sym_spec = dict(spec, sha256=hashlib.sha256(sym_payload).hexdigest())
        with self.assertRaisesRegex(toolchain.ToolchainError, "disallowed link"):
            toolchain.extract_verified_binary(sym_payload, sym_spec)

        trav_zip = _make_zip([("../evil", b"x"), ("bin.exe", b"mz")])
        zspec = {"binary_name": "bin.exe", "archive_type": "zip", "member": "bin.exe",
                 "sha256": hashlib.sha256(trav_zip).hexdigest(), "max_bytes": 10000}
        with self.assertRaisesRegex(toolchain.ToolchainError, "Unsafe archive member"):
            toolchain.extract_verified_binary(trav_zip, zspec)

    def test_prepare_warm_cache_and_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_path = root / "toolchain.lock.json"
            uv_lock = root / "uv.lock"
            uv_lock.write_text("version = 1\n", encoding="utf-8")

            uv_tar = _make_targz([("uv-x86_64/uv", b"uvbin", tarfile.REGTYPE)])
            jq_raw = b"jqbin"
            lock_obj = {
                "schema": "agent-toolchain-lock/v1",
                "tools": {
                    "uv": {"targets": {"linux_x86_64": {
                        "url": "https://example.invalid/uv.tar.gz",
                        "sha256": hashlib.sha256(uv_tar).hexdigest(),
                        "archive_type": "tar.gz", "member": "uv-x86_64/uv",
                        "binary_name": "uv", "max_bytes": 10000,
                    }}},
                    "jq": {"targets": {"linux_x86_64": {
                        "url": "https://example.invalid/jq",
                        "sha256": hashlib.sha256(jq_raw).hexdigest(),
                        "archive_type": "raw", "member": "jq",
                        "binary_name": "jq", "max_bytes": 10000,
                    }}},
                },
            }
            lock_path.write_text(json.dumps(lock_obj), encoding="utf-8")
            cache_dir = root / "cache"
            missing = toolchain.doctor(cache_dir, plat="linux_x86_64", lock_path=lock_path, uv_lock_path=uv_lock)
            self.assertFalse(missing["ready"])
            self.assertTrue(missing["missing"])

            blobs = {"https://example.invalid/uv.tar.gz": uv_tar, "https://example.invalid/jq": jq_raw}
            fetches = []

            def fake_fetch(url: str, max_bytes: int) -> bytes:
                fetches.append(url)
                return blobs[url]

            def fake_sync(uv_bin: Path, venv_dir: Path, uv_proj: Path) -> None:
                vbin = venv_dir / "bin"
                vbin.mkdir(parents=True, exist_ok=True)
                for exe in ("python", "ast-grep", "sg", "ruff"):
                    p = vbin / exe
                    p.write_bytes(b"exe")
                    p.chmod(0o755)

            res1 = toolchain.prepare(
                cache_dir, plat="linux_x86_64", fetcher=fake_fetch, uv_syncer=fake_sync,
                lock_path=lock_path, uv_lock_path=uv_lock, uv_project_dir=root,
            )
            self.assertFalse(res1["cached"])
            self.assertEqual(len(fetches), 2)

            res2 = toolchain.prepare(
                cache_dir, plat="linux_x86_64", fetcher=fake_fetch, uv_syncer=fake_sync,
                lock_path=lock_path, uv_lock_path=uv_lock, uv_project_dir=root,
            )
            self.assertTrue(res2["cached"])
            self.assertEqual(len(fetches), 2)

            ready = toolchain.doctor(cache_dir, plat="linux_x86_64", lock_path=lock_path, uv_lock_path=uv_lock)
            self.assertTrue(ready["ready"])
            self.assertIn("sg", ready["tools"])
            self.assertIn("ae-python", ready["tools"])


if __name__ == "__main__":
    unittest.main()
