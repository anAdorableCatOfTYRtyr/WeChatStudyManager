import importlib.util
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile


SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "make_source_release.py"
SPEC = importlib.util.spec_from_file_location("wsm_source_release", SCRIPT)
RELEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELEASE)


@unittest.skipUnless(shutil.which("git"), "需要 Git 复现源码快照")
class SourceReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q")
        for relative in RELEASE.REQUIRED:
            path = self.root / relative
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"version approved\n")
        self.script = self.root / "packaging" / SCRIPT.name
        shutil.copyfile(SCRIPT, self.script)
        self.git("add", "--", ".")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", *args], check=True, cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
        )

    def export(self, target):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(self.script), "--output", str(target)],
            cwd=self.root, capture_output=True, encoding="utf-8", timeout=15,
        )

    def test_zip_uses_only_staged_bytes_and_is_reproducible(self):
        readme = self.root / "README.md"
        readme.write_bytes(b"not staged\n")
        (self.root / "untracked.txt").write_bytes(b"not staged\n")
        first = self.root / "first.zip"
        result = self.export(first)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(first) as output:
            self.assertEqual(output.read("WeChatStudyManager/README.md"), b"version approved\n")
            self.assertNotIn("WeChatStudyManager/untracked.txt", output.namelist())
        os.utime(readme, (1_700_000_000, 1_700_000_000))
        second = self.root / "second.zip"
        result = self.export(second)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_personal_path_in_staging_cannot_be_hidden_by_worktree_edit(self):
        readme = self.root / "README.md"
        example = chr(92).join(("C:", "Users", "FixtureProfile", "Downloads"))
        readme.write_text(example, encoding="utf-8")
        self.git("add", "--", "README.md")
        readme.write_bytes(b"apparently clean\n")
        target = self.root / "blocked.zip"

        result = self.export(target)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("本机用户目录", result.stderr)
        self.assertNotIn("FixtureProfile", result.stderr)
        self.assertFalse(target.exists())
