import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "download_cache", Path(__file__).resolve().parents[1] / "download-cache.py")
cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache)


class DownloadCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, data=b"fixture"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_detect_added_changed_and_deleted_files(self):
        empty = cache.fingerprint(self.root)
        path = self.write("hostdir/repocache-x86_64/tool.xbps")
        first = cache.fingerprint(self.root)
        self.assertNotEqual(first, empty)
        path.write_bytes(b"changed")
        self.assertNotEqual(cache.fingerprint(self.root), first)
        path.unlink()
        self.assertEqual(cache.fingerprint(self.root), empty)

    def test_ignores_timestamps_and_build_outputs(self):
        path = self.write("xbps/tool.xbps")
        first = cache.fingerprint(self.root)
        os.utime(path, (1234, 1234))
        self.write("hostdir/binpkgs/result.xbps")
        self.write("hostdir/cargo/compiled")
        self.write("hostdir/masterdir/file")
        self.assertEqual(cache.fingerprint(self.root), first)

    def test_prunes_only_old_sources(self):
        now = 100 * 24 * 60 * 60
        old = self.write("hostdir/sources/pkg/old.tar.gz")
        new = self.write("hostdir/sources/pkg/new.tar.gz")
        binary = self.write("hostdir/repocache-x86_64/tool.xbps")
        for path in (old, binary):
            os.utime(path, (1, 1))
        os.utime(new, (now, now))
        cache.prune_sources(self.root, now)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue(binary.exists())

    def test_ignores_symlinks(self):
        path = self.write("outside")
        sources = self.root / "hostdir/sources"
        sources.mkdir(parents=True)
        (sources / "link").symlink_to(path)
        empty = cache.fingerprint(self.root)
        path.write_bytes(b"changed")
        cache.prune_sources(self.root, 10000000000)
        self.assertTrue(path.exists())
        self.assertEqual(cache.fingerprint(self.root), empty)
