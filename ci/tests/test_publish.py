import json
from pathlib import Path
import tempfile
import unittest
import zipfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repository = "owner/overlay"
        self.commit = "a" * 40
        self.run = {
            "id": 123, "workflow_id": 45, "head_branch": "main",
            "head_sha": self.commit, "head_repository": {"full_name": self.repository},
            "repository": {"full_name": self.repository}, "event": "push",
            "status": "completed", "conclusion": "success", "run_attempt": 2,
        }
        self.filename = "alpha-1.0_1.x86_64.xbps"
        self.data = b"fixture"
        package = self.root / self.filename
        package.write_bytes(self.data)
        self.hash = publish.digest(package)
        self.manifest = {
            "schema": 1, "architecture": "x86_64", "repository": self.repository,
            "commit": self.commit, "event": "push", "run_id": 123, "attempt": 2,
            "upstream": "b" * 40,
            "sources": {"alpha": {"status": "built", "packages": {self.filename: self.hash}},
                        "beta": {"status": "restricted", "packages": {}}},
        }

    def jobs(self):
        names = ["Select packages", "Lint templates", "Verify build"]
        names.extend("Build packages (" + arch + ")" for arch in publish.ARCHES)
        return [{"name": name, "status": "completed", "conclusion": "success"}
                for name in names]

    def validate_run(self, run=None, jobs=None):
        return publish.validate_run(run or self.run, jobs or self.jobs(), {"id": 45},
                                    self.repository, self.commit, 123)

    def test_run_identity_and_full_matrix(self):
        self.assertEqual(self.validate_run(), 2)
        for key, value in (("event", "pull_request"), ("head_sha", "b" * 40),
                           ("head_branch", "feature"), ("conclusion", "failure"),
                           ("workflow_id", 99)):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.validate_run(run={**self.run, key: value})
        jobs = self.jobs()
        jobs[2]["name"] = "Verify selected build"
        with self.assertRaises(ValueError):
            self.validate_run(jobs=jobs)
        with self.assertRaises(ValueError):
            self.validate_run(jobs=self.jobs()[:-1])

    def test_records_and_integrity(self):
        path = self.root / "publication.tsv"
        valid = f"alpha\tbuilt\t-\t-\nalpha\tpackage\t{self.filename}\t{self.hash}\nbeta\trestricted\t-\t-\n"
        path.write_text(valid)
        self.assertEqual(publish.manifest_records(path, ["alpha", "beta"]),
                         self.manifest["sources"])
        for bad in (valid.replace("x86_64", "aarch64"),
                    valid.replace("alpha\tbuilt", "alpha\trestricted"),
                    valid.replace("beta", "gamma"), valid + valid):
            path.write_text(bad)
            with self.assertRaises(ValueError):
                publish.manifest_records(path, ["alpha", "beta"])

    def test_overlay_source_and_subpackage_ownership(self):
        tree = self.root / "srcpkgs"
        for name in ("alpha", "beta"):
            (tree / name).mkdir(parents=True)
            (tree / name / "template").touch()
        (tree / "alpha-devel").symlink_to("alpha")
        publish.validate_overlay(self.manifest["sources"], tree)
        self.manifest["sources"]["alpha"]["packages"]["alpha-devel-1.0_1.noarch.xbps"] = self.hash
        publish.validate_overlay(self.manifest["sources"], tree)
        self.manifest["sources"]["alpha"]["packages"]["beta-1.0_1.noarch.xbps"] = self.hash
        with self.assertRaises(ValueError):
            publish.validate_overlay(self.manifest["sources"], tree)

    def extract(self, data=None, extra=None):
        archive = self.root / "artifact.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("publication.json", json.dumps(self.manifest))
            z.writestr(self.filename, self.data if data is None else data)
            z.writestr("dependency-1.0_1.x86_64.xbps", b"unapproved")
            if extra:
                z.writestr(extra, b"unsafe")
        return publish.extract_artifact(archive, self.root / "output",
                                        self.repository, self.commit, self.run, 2)

    def test_extract_only_allowed(self):
        self.assertEqual(self.extract(), self.manifest)
        self.assertEqual({p.name for p in (self.root / "output").iterdir()},
                         {"publication.json", self.filename})

    def test_wrong_attempt(self):
        self.manifest["attempt"] = 1
        with self.assertRaises(ValueError):
            self.extract()

    def test_bad_digest(self):
        with self.assertRaises(ValueError):
            self.extract(data=b"tampered")

    def test_unsafe_zip_member(self):
        with self.assertRaises(ValueError):
            self.extract(extra="../evil")
