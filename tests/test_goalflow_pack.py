#!/usr/bin/env python3
"""Offline temporary-fixture tests for deterministic safe packaging."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("goalflow_pack", ROOT / "scripts" / "goalflow_pack.py")
assert SPEC is not None and SPEC.loader is not None
goalflow_pack = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(goalflow_pack)


class GoalFlowPackTests(unittest.TestCase):
    @staticmethod
    def temporary_path(temporary: tempfile.TemporaryDirectory[str], *parts: str) -> Path:
        return Path(temporary.name).resolve().joinpath(*parts)

    def make_source(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        temporary = tempfile.TemporaryDirectory()
        source = self.temporary_path(temporary, "goalflow-source")
        (source / ".codex-plugin").mkdir(parents=True)
        (source / ".codex-plugin" / "plugin.json").write_text('{"name":"goalflow"}\n', encoding="utf-8")
        (source / "scripts").mkdir()
        (source / "scripts" / "main.py").write_text("print('safe')\n", encoding="utf-8")
        (source / "README.md").write_text("GoalFlow\n", encoding="utf-8")
        return temporary, source

    def test_repeat_archives_are_byte_identical_and_metadata_is_fixed(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            first = self.temporary_path(temporary, "first.zip")
            second = self.temporary_path(temporary, "second.zip")
            first_result = goalflow_pack.build_archive(source, first)
            second_result = goalflow_pack.build_archive(source, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(first_result["sha256"], second_result["sha256"])
            self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), first_result["sha256"])
            with zipfile.ZipFile(first) as archive:
                names = archive.namelist()
                self.assertEqual(names, ["goalflow-source/", "goalflow-source/.codex-plugin/plugin.json", "goalflow-source/README.md", "goalflow-source/scripts/main.py"])
                self.assertTrue(all(item.date_time == goalflow_pack.FIXED_TIMESTAMP for item in archive.infolist()))
                self.assertTrue(all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist()))
                self.assertEqual({name.split("/", 1)[0] for name in names}, {"goalflow-source"})

    def test_default_exclusions_are_not_read_or_packaged(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            excluded = {
                ".git/config": "git data",
                ".hg/store": "hg data",
                ".pytest_cache/state": "cache",
                "build/output.bin": "build",
                "dist/release.bin": "dist",
                ".codex-runtime/state.json": "runtime",
                "plan/artifacts/history.json": "artifact",
                "plan/tasks/task.json": "task",
                "plan/orchestration/state.json": "control",
                ".env": "must never be read",
                "api-token.txt": "must never be read",
                "id_ed25519": "must never be read",
            }
            for relative, payload in excluded.items():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(payload, encoding="utf-8")
            output = self.temporary_path(temporary, "safe.zip")
            goalflow_pack.build_archive(source, output)
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
            self.assertEqual(names, ["goalflow-source/", "goalflow-source/.codex-plugin/plugin.json", "goalflow-source/README.md", "goalflow-source/scripts/main.py"])

    def test_rejects_unsafe_root_names_and_output_inside_source(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            output = self.temporary_path(temporary, "safe.zip")
            for root_name in ("../escape", "/absolute", "bad/name", "bad\\name", "NUL", "secret-root"):
                with self.subTest(root_name=root_name), self.assertRaises(goalflow_pack.PackError):
                    goalflow_pack.build_archive(source, output, root_name=root_name)
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack.build_archive(source, source / "inside.zip")

    def test_rejects_source_root_ancestor_link_before_writing_output(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            real_parent = self.temporary_path(temporary, "real-source-parent")
            real_parent.mkdir()
            source.rename(real_parent / source.name)
            linked_parent = self.temporary_path(temporary, "linked-source-parent")
            try:
                linked_parent.symlink_to(real_parent, target_is_directory=True)
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            output = self.temporary_path(temporary, "safe.zip")
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack.build_archive(linked_parent / source.name, output)
            self.assertFalse(output.exists())

    def test_rejects_output_parent_ancestor_link_without_writing_through_it(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            real_parent = self.temporary_path(temporary, "real-output-parent")
            real_parent.mkdir()
            linked_parent = self.temporary_path(temporary, "linked-output-parent")
            try:
                linked_parent.symlink_to(real_parent, target_is_directory=True)
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            output = linked_parent / "safe.zip"
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack.build_archive(source, output)
            self.assertFalse(output.exists())
            self.assertFalse((real_parent / "safe.zip").exists())

    def test_rejects_links_special_files_and_case_aliases(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            output = self.temporary_path(temporary, "safe.zip")
            link = source / "linked"
            try:
                link.symlink_to(source / "README.md")
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack.build_archive(source, output)
            link.unlink()
            if hasattr(os, "mkfifo"):
                fifo = source / "pipe"
                os.mkfifo(fifo)
                try:
                    with self.assertRaises(goalflow_pack.PackError):
                        goalflow_pack.build_archive(source, output)
                finally:
                    fifo.unlink()
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack._assert_case_unique([type("Entry", (), {"name": "Readme"})(), type("Entry", (), {"name": "README"})()], ())

    def test_rejects_hard_link_alias_and_malformed_member_component(self) -> None:
        temporary, source = self.make_source()
        with temporary:
            os.link(source / "README.md", source / "README-copy.md")
            with self.assertRaises(goalflow_pack.PackError):
                goalflow_pack.build_archive(source, self.temporary_path(temporary, "safe.zip"))
            for component in ("", ".", "..", "a/b", "a\\b", "C:drive", "file. "):
                with self.subTest(component=component), self.assertRaises(goalflow_pack.PackError):
                    goalflow_pack._validate_component(component)


if __name__ == "__main__":
    unittest.main(verbosity=2)
