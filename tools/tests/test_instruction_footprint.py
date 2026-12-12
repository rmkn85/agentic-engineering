"""Instruction inventory preserves rows while pruning excluded traversal."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('footprint', Path(__file__).resolve().parents[1] / 'instruction-footprint.py')
footprint = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = footprint
SPEC.loader.exec_module(footprint)


class FootprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.expected = {'AGENTS.md', 'untracked/CLAUDE.md', '.github/copilot-instructions.md',
                         '.github/instructions/test.instructions.md', '.cursor/rules/test.mdc',
                         '.claude/rules/test.md', 'skills/demo/SKILL.md'}
        for name in self.expected | {'ordinary.txt', 'local/plain.md'}:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('same fixture\n')
        for ignored in footprint.IGNORED_DIRS:
            path = self.root / ignored / 'nested/AGENTS.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('excluded\n')

    def test_exact_inventory_and_excluded_subtrees_never_scanned(self):
        original = os.scandir
        visited = []

        def guarded_scan(path):
            relative = Path(path).relative_to(self.root)
            self.assertFalse(any(part in footprint.IGNORED_DIRS for part in relative.parts))
            visited.append(relative.as_posix())
            return original(path)

        with mock.patch('os.scandir', guarded_scan):
            found = list(footprint.iter_files(self.root))
        self.assertEqual({p.relative_to(self.root).as_posix() for p in found}, self.expected)
        self.assertIn('untracked', visited)
        entries = sorted((footprint.inspect(p, self.root) for p in found), key=lambda e:e.path)
        self.assertEqual([e.path for e in entries], sorted(self.expected))
        self.assertEqual(footprint.totals(entries)['files'], len(self.expected))
        self.assertTrue(all(e.bytes == len(b'same fixture\n') for e in entries))

    def test_ordinary_files_are_classified_before_file_stats(self):
        original = Path.is_file
        checked = []

        def guarded_stat(path):
            self.assertIsNotNone(footprint.classify(path, self.root))
            checked.append(path)
            return original(path)

        with mock.patch.object(Path, 'is_file', guarded_stat):
            found = list(footprint.iter_files(self.root))
        self.assertEqual(set(checked), set(found))

    def test_file_symlinks_included_broken_links_and_directory_symlinks_not_followed(self):
        alias = self.root / 'alias'
        alias.mkdir()
        try:
            (alias / 'AGENTS.md').symlink_to(self.root / 'AGENTS.md')
            (alias / 'CLAUDE.md').symlink_to(self.root / 'missing')
            (self.root / 'directory-link').symlink_to(self.root / 'untracked', target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        found = {p.relative_to(self.root).as_posix() for p in footprint.iter_files(self.root)}
        self.assertEqual(found, self.expected | {'alias/AGENTS.md'})
        incumbent = {p.relative_to(self.root).as_posix() for p in self.root.rglob('*')
                     if p.is_file() and not any(part in footprint.IGNORED_DIRS for part in p.relative_to(self.root).parts)
                     and footprint.classify(p,self.root) is not None}
        self.assertEqual(found, incumbent)

    def test_staged_and_worktree_artifact_dirs_are_ignored(self):
        for directory in ('.development', '.verification', '.worktrees', '.godot'):
            self.assertIn(directory, footprint.IGNORED_DIRS)
            staged = self.root / directory / 'sub/AGENTS.md'
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_text('staged copy\n')
        found = {p.relative_to(self.root).as_posix() for p in footprint.iter_files(self.root)}
        self.assertEqual(found, self.expected)

    def test_runtime_and_data_dirs_are_ignored(self):
        for directory in ('.service', '.tmp', '.uv-cache', 'Data'):
            self.assertIn(directory, footprint.IGNORED_DIRS)
            runtime_file = self.root / directory / 'nested/AGENTS.md'
            runtime_file.parent.mkdir(parents=True, exist_ok=True)
            runtime_file.write_text('runtime copy\n')
        found = {p.relative_to(self.root).as_posix() for p in footprint.iter_files(self.root)}
        self.assertEqual(found, self.expected)
