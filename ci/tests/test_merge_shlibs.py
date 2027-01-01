import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "merge-shlibs.sh"


class MergeShlibsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.map = self.root / "shlibs"
        self.srcpkgs = self.root / "srcpkgs"
        self.srcpkgs.mkdir()
        self.original = "libsystem.so.1 system-1.0_1\n"
        self.map.write_text(self.original)

    def fragment(self, pkg, text):
        directory = self.srcpkgs / pkg
        directory.mkdir()
        (directory / "shlibs").write_text(text)

    def run_merge(self):
        return subprocess.run(
            ["bash", str(SCRIPT), str(self.map), str(self.srcpkgs)],
            capture_output=True, text=True,
        )

    def test_merge_and_skip_subpackage_symlink(self):
        self.fragment("foo", "# comment\nlibfoo.so.4 libfoo-2.0_1\n")
        (self.srcpkgs / "libfoo").symlink_to("foo", target_is_directory=True)
        result = self.run_merge()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.map.read_text(),
            self.original + "\nlibfoo.so.4 libfoo-2.0_1\n",
        )

    def test_no_fragments(self):
        self.assertEqual(self.run_merge().returncode, 0)
        self.assertEqual(self.map.read_text(), self.original)

    def test_collision_with_upstream(self):
        self.fragment("foo", "libsystem.so.1 foo-2.0_1\n")
        self.assertNotEqual(self.run_merge().returncode, 0)
        self.assertEqual(self.map.read_text(), self.original)

    def test_collision_between_fragments(self):
        self.fragment("foo", "libfoo.so.4 foo-2.0_1\n")
        self.fragment("bar", "libfoo.so.4 bar-2.0_1\n")
        self.assertNotEqual(self.run_merge().returncode, 0)
        self.assertEqual(self.map.read_text(), self.original)

    def test_invalid_entry(self):
        self.fragment("foo", "libfoo.so.4 foo\n")
        self.assertNotEqual(self.run_merge().returncode, 0)
        self.assertEqual(self.map.read_text(), self.original)


if __name__ == "__main__":
    unittest.main()
